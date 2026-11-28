"""交互层回归测试：模式未知禁止切换、失败退避、提示冷却、退出兜底。

背景（真机实测）：
    1. 模式读不到时双击直接猜了第一档去写 → 可能把用户机器切到不想去的模式；
    2. 失败提示每秒重弹、又长又常驻，把圆环盖住，用户点不到「退出」；
    3. 每秒一条失败日志，一分钟刷 60 行；
    4. 点退出可能卡住不退。

铁律：全程假 WmiService，绝不调用真实 SetSmartFanMode。
"""

import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from core.Config import RingConfig  # noqa: E402
from core.ModeModel import MODE_LABELS, RingMode  # noqa: E402
from core.WmiControl import WmiErrorKind, WmiReadResult, WmiWriteResult  # noqa: E402

# 菜单里四个档位胶囊应显示的文案（纯标签，1.0.6 起已去掉圆点前缀）
MODE_MENU_TEXTS: list[str] = [
    MODE_LABELS[mode]
    for mode in (RingMode.QUIET, RingMode.BALANCED, RingMode.PERFORMANCE, RingMode.CUSTOM)
]


# 构造一个不输出内容的日志器
def buildQuietLogger(name: str) -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


# 惰性创建 QApplication
def ensureQtApp():
    """返回（必要时创建）唯一的 QApplication 实例。"""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class FakeWmiService:
    """模拟 WmiService：只记录调用，不碰真实 WMI。"""

    def __init__(self, logger: logging.Logger, timeoutMs: int = 5000, parent=None) -> None:
        del timeoutMs, parent
        self.logger: logging.Logger = logger
        """日志器"""
        self.readCalls: list = []
        """读请求回调列表"""
        self.writeCalls: list = []
        """写入值列表"""
        self.shutdownCalls: int = 0
        """shutdown 调用次数"""
        self.autoRespondWrites: bool = False
        """为 True 时写入立即回调成功（用于驱动校准时序）"""
        self.autoRespondReads: bool = False
        """为 True 时读取立即回调（值取最近一次写入值，模拟设备已切换）"""
        self.lastWrittenValue: int = 2
        """最近一次写入值"""

    def start(self) -> None:
        """无需启动。"""

    def isReadIdle(self) -> bool:
        """默认空闲。"""
        return True

    def readSmartFanModeAsync(self, callback):
        """记录读请求，必要时立即回调。"""
        self.readCalls.append(callback)
        if self.autoRespondReads:
            callback(
                WmiReadResult(value=self.lastWrittenValue, errorKind=WmiErrorKind.OK)
            )
        return len(self.readCalls)

    def readThermalModeAsync(self, callback):
        """记录热模式读请求。"""
        return 1

    def readVersionAsync(self, callback):
        """记录版本读请求。"""
        return 1

    def writeSmartFanModeAsync(self, value, callback):
        """记录写入值，必要时立即回调成功。"""
        self.writeCalls.append(int(value))
        self.lastWrittenValue = int(value)
        if self.autoRespondWrites:
            callback(WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK))
        return len(self.writeCalls)

    def shutdown(self) -> None:
        """记录关闭次数。"""
        self.shutdownCalls += 1


class TestAppInteractionGuards(unittest.TestCase):
    """模式未知、退避、提示冷却与退出兜底。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingInteraction")
        self.toasts: list[str] = []
        self.app, self.config, self.fakeWmi = self.buildApp()

    def tearDown(self) -> None:
        self.app.isQuitting = True  # 阻止 tearDown 期间任何收尾线程动作
        self.tempDir.cleanup()

    def buildApp(self):
        """装配一个使用假 WMI 服务的 LegionRingApp。"""
        import core.LegionRingApp as appModule

        config: RingConfig = RingConfig(Path(self.tempDir.name) / "config.json", self.logger)
        config.load()
        with mock.patch.object(appModule, "WmiService", FakeWmiService):
            controller = appModule.LegionRingApp(
                self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
            )
        controller.toastWindow.showMessage = lambda text, *args, **kwargs: self.toasts.append(text)
        return controller, config, controller.wmiService

    def feedRead(self, result: WmiReadResult) -> None:
        """把一条读取结果喂给控制器。"""
        self.app.onReadResult(result)

    # ---------- 缺陷 2：模式未知不得盲切 ----------

    def testDoubleClickDoesNothingWhenModeUnknown(self) -> None:
        """当前模式未知时双击不产生任何写入，只提示一次。"""
        self.feedRead(WmiReadResult(value=None, errorKind=WmiErrorKind.ERROR, message="boom"))
        self.toasts.clear()
        self.app.cycleMode()

        self.assertEqual(self.fakeWmi.writeCalls, [], "模式未知时绝不允许写入")
        self.assertTrue(any("模式未知" in text for text in self.toasts), self.toasts)

    def testDoubleClickBeforeFirstReadDoesNothing(self) -> None:
        """启动后还没读到模式时双击同样不写。"""
        self.app.cycleMode()
        self.assertEqual(self.fakeWmi.writeCalls, [])

    def testRequestModeDoesNothingWhenModeUnknown(self) -> None:
        """菜单项即使被程序调用，模式未知时也不写。"""
        self.feedRead(WmiReadResult(value=None, errorKind=WmiErrorKind.TIMEOUT, message="超时"))
        self.app.requestMode(RingMode.PERFORMANCE)
        self.assertEqual(self.fakeWmi.writeCalls, [])

    def testContextMenuDisablesModeItemsWhenModeUnknown(self) -> None:
        """模式未知时四个档位胶囊全部置灰，避免用户点了以为生效。"""
        self.feedRead(WmiReadResult(value=None, errorKind=WmiErrorKind.ERROR, message="boom"))
        panel = self.app.buildContextMenu()
        pills = list(panel.modePills.values())
        self.assertEqual(len(pills), 4)
        self.assertEqual([pill.text for pill in pills], MODE_MENU_TEXTS)
        for pill in pills:
            self.assertFalse(pill.isInteractive, f"{pill.text} 应被禁用")

    def testContextMenuEnablesModeItemsWhenReady(self) -> None:
        """读到模式后四个档位胶囊恢复可点。"""
        self.feedRead(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        panel = self.app.buildContextMenu()
        for pill in panel.modePills.values():
            self.assertTrue(pill.isInteractive, f"{pill.text} 应可点")

    # ---------- 缺陷 3：退避 / 日志限流 / 提示冷却 ----------

    def testPollIntervalBacksOffExponentiallyAndCaps(self) -> None:
        """连续失败时轮询间隔按 1s→2s→4s→8s→10s 退避，成功后退回基准值。"""
        base: int = self.app.basePollIntervalMs
        self.assertEqual(base, 1000)

        expected: list[int] = [2000, 4000, 8000, 10000, 10000]
        for index, expectedInterval in enumerate(expected, start=1):
            self.feedRead(WmiReadResult(value=None, errorKind=WmiErrorKind.TIMEOUT, message="超时"))
            self.assertEqual(self.app.consecutiveFailures, index)
            self.assertEqual(
                self.app.pollTimer.interval(),
                expectedInterval,
                f"第 {index} 次失败后的间隔不正确",
            )

        self.feedRead(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        self.assertEqual(self.app.consecutiveFailures, 0)
        self.assertEqual(self.app.pollTimer.interval(), base)

    def testRepeatedFailuresLogOnlyOncePerWindow(self) -> None:
        """连续 20 次失败只应产生 1 条 WARNING，而不是 20 条。"""
        root = logging.getLogger("LegionRingInteraction")
        with self.assertLogs(root, level="WARNING") as captured:
            for _ in range(20):
                self.feedRead(
                    WmiReadResult(value=None, errorKind=WmiErrorKind.ERROR, message="同样的错误")
                )
        warningCount: int = sum(1 for line in captured.output if "读取模式失败" in line)
        self.assertEqual(warningCount, 1, f"日志没有被限流：{captured.output}")

    def testToastCooldownSuppressesRepeats(self) -> None:
        """同一类失败提示在冷却期内只弹一次。"""
        self.toasts.clear()
        for _ in range(5):
            self.feedRead(
                WmiReadResult(value=None, errorKind=WmiErrorKind.ERROR, message="同样的错误")
            )
        readFailureToasts = [text for text in self.toasts if "读取性能模式失败" in text]
        self.assertEqual(len(readFailureToasts), 1, f"提示条没有冷却：{self.toasts}")

    def testDeniedReadToastsOnceNotEveryTime(self) -> None:
        """拒绝访问的说明只弹一次（60 秒冷却）——悬停提示删除后这是唯一通道。"""
        self.toasts.clear()
        for _ in range(3):
            self.feedRead(
                WmiReadResult(value=None, errorKind=WmiErrorKind.DENIED, message="denied")
            )
        permissionToasts = [text for text in self.toasts if "管理员权限" in text]
        self.assertEqual(
            len(permissionToasts), 1, f"权限提示应在冷却期内只弹一次：{self.toasts}"
        )

    def testNoTooltipApiRemains(self) -> None:
        """tooltip 机制必须彻底移除：窗口 toolTip 为空、应用层没有文案构造函数。"""
        self.assertEqual(self.app.ringWidget.toolTip(), "")
        self.assertFalse(hasattr(self.app, "buildTooltipText"), "buildTooltipText 应已删除")
        self.assertFalse(hasattr(self.app.ringWidget, "tooltipText"), "tooltipText 字段应已删除")

    def testToastTextIsTruncated(self) -> None:
        """超长错误文案会被截断，避免提示条宽到压住圆环。"""
        self.toasts.clear()
        longMessage: str = "错误" * 200
        self.feedRead(WmiReadResult(value=None, errorKind=WmiErrorKind.ERROR, message=longMessage))
        self.assertTrue(self.toasts, "应当弹一次失败提示")
        self.assertLess(len(self.toasts[0]), 100, f"提示条过长：{len(self.toasts[0])}")

    # ---------- 缺陷 4：退出 ----------

    def testQuitHidesWindowsAndStopsTimersWithoutBlocking(self) -> None:
        """退出先隐藏窗口、停定时器，把 WMI 收尾交给后台线程。"""
        import core.LegionRingApp as appModule

        with mock.patch.object(appModule.threading, "Thread") as fakeThread, mock.patch.object(
            appModule.threading, "Timer"
        ) as fakeTimer, mock.patch.object(appModule.QApplication, "quit") as quitMock, mock.patch.object(
            appModule.os, "_exit"
        ) as exitMock:
            self.app.pollTimer.start()
            self.app.quit()

        self.assertTrue(self.app.isQuitting)
        self.assertFalse(self.app.pollTimer.isActive(), "退出后轮询定时器应停止")
        self.assertFalse(self.app.positionTimer.isActive())
        quitMock.assert_called_once()
        self.assertTrue(fakeThread.called, "WMI 收尾应放到后台线程")
        self.assertTrue(fakeTimer.called, "应启动 3 秒兜底看门狗")
        self.assertEqual(exitMock.call_count, 0, "正常情况下不应立刻强杀")

    def testQuitIsIdempotent(self) -> None:
        """重复点退出只执行一次收尾。"""
        import core.LegionRingApp as appModule

        with mock.patch.object(appModule.threading, "Thread") as fakeThread, mock.patch.object(
            appModule.threading, "Timer"
        ), mock.patch.object(appModule.QApplication, "quit"), mock.patch.object(
            appModule.os, "_exit"
        ):
            self.app.quit()
            self.app.quit()

        self.assertEqual(fakeThread.call_count, 1, "收尾线程只应创建一次")

    def testForceExitAlwaysExitsProcess(self) -> None:
        """兜底路径必须真正结束进程（这里 mock 掉 os._exit）。"""
        import core.LegionRingApp as appModule

        with mock.patch.object(appModule.os, "_exit") as exitMock:
            self.app.forceExit("测试兜底")
        exitMock.assert_called_once_with(0)
        self.app.isQuitting = True


class TestCustomModeSwitchable(TestAppInteractionGuards):
    """自定义档位从 1.0.4 起可切换（真机实测 SetSmartFanMode(224) 可写并稳定保持）。

    继承上面的脚手架（setUp/buildApp/feedRead），复用同一个假 WmiService。
    """

    def testCycleGoesThroughFourModes(self) -> None:
        """连续 8 次双击：2→3→224→1→2→3→224→1，自定义参与循环。"""
        self.feedRead(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
        expected: list[int] = [2, 3, 224, 1, 2, 3, 224, 1]
        for index, expectedValue in enumerate(expected, start=1):
            self.app.cycleMode()
            self.assertEqual(
                self.fakeWmi.writeCalls[-1], expectedValue, f"第 {index} 次双击写错档位"
            )
            # 写入成功回调（清掉在飞标记），再模拟设备已切换、轮询读回新值
            self.app.onWriteResult(WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK))
            self.app.pendingMode = None
            self.app.pendingWriteValue = None
            self.feedRead(WmiReadResult(value=expectedValue, errorKind=WmiErrorKind.OK))
        self.assertNotIn(4, self.fakeWmi.writeCalls, "4 是死值，绝不允许写入")

    def testCycleFromCustomGoesToQuiet(self) -> None:
        """当前是自定义（Legion Zone 切来的 224）时，双击回到安静。"""
        self.feedRead(WmiReadResult(value=224, errorKind=WmiErrorKind.OK))
        self.assertIs(self.app.currentMode, RingMode.CUSTOM)
        self.app.cycleMode()
        self.assertEqual(self.fakeWmi.writeCalls, [1], "自定义状态双击应写安静(1)")

    def testRequestModeCustomWrites224(self) -> None:
        """requestMode(自定义) 应写入 224，而不是死值 4。"""
        self.feedRead(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        self.app.requestMode(RingMode.CUSTOM)
        self.assertEqual(self.fakeWmi.writeCalls, [224], "切换自定义必须写 224")
        self.assertEqual(self.app.pendingMode, RingMode.CUSTOM)

    def testContextMenuListsFourModes(self) -> None:
        """菜单按 2×2 网格列出四个档位，含自定模式。"""
        self.feedRead(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        panel = self.app.buildContextMenu()
        labels: list[str] = [pill.text for pill in panel.modePills.values()]
        self.assertEqual(labels, MODE_MENU_TEXTS)

    def testContextMenuHasNoReadOnlyNoticeWhenCustom(self) -> None:
        """当前处于自定模式时不再有任何只读说明行，四档都能点。"""
        self.feedRead(WmiReadResult(value=224, errorKind=WmiErrorKind.OK))
        panel = self.app.buildContextMenu()
        self.assertIsNone(panel.calibrationRow, "常规右键不该出现校准行")
        pills = list(panel.modePills.values())
        self.assertEqual([pill.text for pill in pills], MODE_MENU_TEXTS)
        for pill in pills:
            self.assertTrue(pill.isInteractive, "四档都应可点")
        self.assertTrue(pills[3].isSelected, "自定模式应为选中态")
        self.assertFalse(any(pill.isSelected for pill in pills[:3]), "其余三档不该是选中态")
        # 选中态靠更饱和的填充表达（深浅对比由 TestMenuTheme 断言）
        self.assertNotEqual(
            pills[3].fillColor.name(), pills[0].fillColor.name(), "选中档填充应与未选中不同"
        )

    def testCustomModeReadbackDisplayedAsCustom(self) -> None:
        """读到 224 / 255 / 4 都显示为自定义（不同机型的别名）。"""
        for rawValue in (224, 255, 4):
            self.feedRead(WmiReadResult(value=rawValue, errorKind=WmiErrorKind.OK))
            self.assertIs(
                self.app.currentMode, RingMode.CUSTOM, f"原始值 {rawValue} 未解析为自定义"
            )
        self.assertEqual(self.app.ringWidget.toolTip(), "", "悬停仍不显示任何文字")

    def testCalibrationWritesFourValues(self) -> None:
        """校准写 1/2/3/224，绝不写 4；结束后恢复原值。"""
        import core.LegionRingApp as appModule

        self.app.hasPermission = True
        self.feedRead(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        self.fakeWmi.autoRespondWrites = True
        self.fakeWmi.autoRespondReads = True

        # 把定时的 1.5 秒等待改成立即执行，让整个校准时序同步跑完
        with mock.patch.object(appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()):
            self.app.startCalibration()

        self.assertEqual(
            self.fakeWmi.writeCalls[:4], [1, 2, 3, 224], "校准序列应为 1/2/3/224"
        )
        self.assertNotIn(4, self.fakeWmi.writeCalls, "校准绝不允许写死值 4")
        self.assertFalse(self.app.isCalibrating, "校准应已收尾")


if __name__ == "__main__":
    unittest.main()
