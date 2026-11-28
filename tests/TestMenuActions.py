"""菜单动作回归测试（缺陷 E/F/G）：必须真实派发控件点击，不能只查文案。

背景（用户真机日志）：
    21:43:21 [INFO] 开机自启操作：目标状态=False      ← 用户点的是「开启」
    21:43:21 [INFO] 自启操作成功：开机自启本来就是关闭状态
根因：`autoStartAction.triggered.connect(partial(self.toggleAutoStart))`。
`partial` 没有可内省的签名，PySide6 把它当"无参槽"连接，`triggered(bool checked)` 的
`checked` 被丢掉 → 永远调用 `toggleAutoStart(False)`。

本文件用 **真实 trigger()** 覆盖菜单里全部五个动作，防止再出现"只测了菜单文案、
真点下去是坏的"这种漏测。全部 mock AutoStart，绝不创建计划任务、绝不写注册表。
"""

import json
import logging
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtCore import QEventLoop, QPoint, QTimer  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.AutoStart import AutoStartManager, AutoStartResult  # noqa: E402
from core.Config import RingConfig  # noqa: E402
from core.ModeModel import RingMode  # noqa: E402
from core.WmiControl import WmiErrorKind, WmiReadResult, WmiWriteResult  # noqa: E402


# 驱动一小段 Qt 事件循环（用于让后台线程的信号回到主线程）
def spinEventLoop(milliseconds: int) -> None:
    """阻塞式跑指定毫秒的事件循环。"""
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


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
    """返回（必要时创建）唯一的 QApplication。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class FakeWmiService:
    """假 WmiService：只记录调用。"""

    def __init__(self, logger: logging.Logger, timeoutMs: int = 5000, parent=None) -> None:
        del timeoutMs, parent
        self.logger: logging.Logger = logger
        """日志器"""
        self.writeCalls: list[int] = []
        """写入值列表"""
        self.lastWrittenValue: int = 2
        """最近一次写入值"""
        self.autoRespondReads: bool = False
        """读取是否立即回调"""
        self.autoRespondWrites: bool = False
        """写入是否立即回调成功"""

    def start(self) -> None:
        """无需启动。"""

    def isReadIdle(self) -> bool:
        """默认空闲。"""
        return True

    def readSmartFanModeAsync(self, callback):
        """记录并可选立即回调读取。"""
        if self.autoRespondReads:
            callback(WmiReadResult(value=self.lastWrittenValue, errorKind=WmiErrorKind.OK))
        return 1

    def readThermalModeAsync(self, callback):
        """空实现。"""
        return 1

    def readVersionAsync(self, callback):
        """空实现。"""
        return 1

    def writeSmartFanModeAsync(self, value, callback):
        """记录写入并可选立即回调。"""
        self.writeCalls.append(int(value))
        self.lastWrittenValue = int(value)
        if self.autoRespondWrites:
            callback(WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK))
        return len(self.writeCalls)

    def shutdown(self) -> None:
        """空实现。"""


class TestMenuActions(unittest.TestCase):
    """右键菜单五个动作的真实触发行为。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingMenuActions")
        self.toasts: list[str] = []
        self.app, self.config, self.fakeWmi = self.buildApp()

    def tearDown(self) -> None:
        self.app.isQuitting = True
        self.tempDir.cleanup()

    def buildApp(self):
        """装配使用假 WMI 服务的控制器。"""
        import core.LegionRingApp as appModule

        config: RingConfig = RingConfig(Path(self.tempDir.name) / "config.json", self.logger)
        config.load()
        with mock.patch.object(appModule, "WmiService", FakeWmiService):
            controller = appModule.LegionRingApp(
                self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
            )
        controller.toastWindow.showMessage = lambda text, *args, **kwargs: self.toasts.append(text)
        # 绝不让异步复核真的去跑 schtasks
        controller.autoStart.isEnabled = lambda: controller.isAutoStartEnabled
        return controller, config, controller.wmiService

    def openAppearance(self):
        """构建面板并展开右侧外观列（默认是收起的）。"""
        panel = self.app.buildContextMenu()
        panel.setAppearanceVisible(True)
        return panel

    def readReadyState(self) -> None:
        """让控制器进入 READY（读到一个确定的模式）。"""
        self.app.onReadResult(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))

    # ---------- 缺陷 E：开机自启 ----------

    def testAutoStartRowTogglesEnableWhenCurrentlyOff(self) -> None:
        """缓存为「关闭」时点开机自启必须去开启（用户遇到的原始 bug）。"""
        self.app.isAutoStartEnabled = False
        panel = self.app.buildContextMenu()
        self.assertFalse(panel.autoStartRow.switch.isOn, "前置条件：开关应为关")
        with mock.patch.object(
            self.app.autoStart,
            "enable",
            return_value=AutoStartResult(isOk=True, message="已开启开机自启（计划任务）"),
        ) as enableMock, mock.patch.object(self.app.autoStart, "disable") as disableMock:
            panel.autoStartRow.switch.toggled.emit()
            # 开关操作已改为后台线程，结果经 autoStartToggled 信号回主线程才落地 toast，
            # 跑一小段事件循环把信号送回来，否则这里看到的是空列表。
            spinEventLoop(200)

        self.assertEqual(enableMock.call_count, 1, "点「开启」没有调用 enable")
        self.assertEqual(disableMock.call_count, 0, "点「开启」竟然调用了 disable")
        self.assertTrue(self.app.isAutoStartEnabled, "成功后缓存应变为 True")
        self.assertTrue(any("已开启" in text for text in self.toasts), self.toasts)

    def testAutoStartRowTogglesDisableWhenCurrentlyOn(self) -> None:
        """缓存为「开启」时点该行必须去关闭。"""
        self.app.isAutoStartEnabled = True
        panel = self.app.buildContextMenu()
        self.assertTrue(panel.autoStartRow.switch.isOn, "前置条件：开关应为开")
        with mock.patch.object(self.app.autoStart, "enable") as enableMock, mock.patch.object(
            self.app.autoStart,
            "disable",
            return_value=AutoStartResult(isOk=True, message="已关闭开机自启"),
        ) as disableMock:
            panel.autoStartRow.switch.toggled.emit()

        self.assertEqual(disableMock.call_count, 1, "点「关闭」没有调用 disable")
        self.assertEqual(enableMock.call_count, 0, "点「关闭」竟然调用了 enable")
        self.assertFalse(self.app.isAutoStartEnabled, "成功后缓存应变为 False")

    def testAutoStartTriggerUsesOppositeOfCache(self) -> None:
        """onAutoStartTriggered 的目标状态恒为缓存取反，不看任何界面勾选值。"""
        targets: list[bool] = []
        with mock.patch.object(self.app, "toggleAutoStart", side_effect=targets.append):
            self.app.isAutoStartEnabled = False
            self.app.onAutoStartTriggered()
            self.app.isAutoStartEnabled = True
            self.app.onAutoStartTriggered()
        self.assertEqual(targets, [True, False])

    # ---------- 图标大小 ----------

    def testIconSegmentAppliesChosenSize(self) -> None:
        """拖滑杆到任一档要真的改尺寸并落盘。"""
        for index, expectedSize in ((0, 24), (2, 40), (3, 48)):
            with self.subTest(size=expectedSize):
                panel = self.openAppearance()
                slider = panel.iconSlider
                self.assertIsNotNone(slider)
                self.assertEqual(slider.values, [24, 32, 40, 48])
                slider._commitIndex(index)
                self.assertEqual(self.config.iconSize, expectedSize)
                self.assertEqual(self.app.ringWidget.ringSize, expectedSize)

    def testIconSegmentPassesExactArgument(self) -> None:
        """滑杆触发时传的是精确的尺寸整数，不是字符串。"""
        received: list[int] = []
        with mock.patch.object(self.app, "setIconSize", side_effect=received.append):
            panel = self.openAppearance()
            panel.iconSlider._commitIndex(0)
        self.assertEqual(received, [24])

    # ---------- 圆角 ----------

    def testCornerSliderAppliesChosenCorner(self) -> None:
        """拖圆角滑杆要改 config.panelCorner 并原地联动面板，不重建控件。"""
        from core.CapsuleMenu import CORNER_STEPS
        panel = self.openAppearance()
        slider = panel.cornerSlider
        self.assertIsNotNone(slider)
        self.assertEqual(slider.values, list(CORNER_STEPS))
        contentBefore = panel._content
        for index, expected in enumerate(CORNER_STEPS):
            with self.subTest(corner=expected):
                slider._commitIndex(index)
                self.assertEqual(self.config.panelCorner, expected)
                self.assertEqual(panel._panelCorner, expected)
                self.assertIs(panel._content, contentBefore, "圆角切换不该重建面板")

    # ---------- 主题 ----------

    def testThemeSegmentSwitchesAndPersists(self) -> None:
        """点主题分段要落到 config.menuTheme 并写盘。"""
        panel = self.openAppearance()
        self.assertEqual(self.config.menuTheme, "dark", "前置条件：默认黑主题")
        panel.themeSegment.buttons[panel.themeSegment.values.index("light")].clicked.emit()
        self.assertEqual(self.config.menuTheme, "light")
        reloaded = json.loads(self.config.configPath.read_text(encoding="utf-8"))
        self.assertEqual(reloaded.get("menuTheme"), "light")

    def testThemeSegmentRebuildsWithNewTheme(self) -> None:
        """换主题后重新构建面板，面板底色跟着变（这里点「黛紫」）。"""
        panel = self.openAppearance()
        panel.themeSegment.buttons[panel.themeSegment.values.index("purple")].clicked.emit()
        self.assertEqual(self.config.menuTheme, "purple")
        panel = self.openAppearance()
        self.assertEqual(panel._theme.name, "purple")

    def testMistThemeSwitchesAndPersists(self) -> None:
        """第三十轮：第 3 个按钮「清透」走同一条切换链路（config 落盘 + 面板换肤）。"""
        panel = self.openAppearance()
        mistIndex: int = panel.themeSegment.values.index("mist")
        self.assertEqual(panel.themeSegment.buttons[mistIndex].text, "清透")
        panel.themeSegment.buttons[mistIndex].clicked.emit()
        self.assertEqual(self.config.menuTheme, "mist")
        reloaded = json.loads(self.config.configPath.read_text(encoding="utf-8"))
        self.assertEqual(reloaded.get("menuTheme"), "mist")
        panel = self.openAppearance()
        self.assertEqual(panel._theme.name, "mist")
        self.assertLess(panel._theme.panel, "\uffff")  # 令牌存在即可，具体 alpha 由 TestMenuTheme 守

    def testNewColorThemesSwitchAndPersist(self) -> None:
        """第三十轮新增的三档纯换色主题：按钮文案、落盘、换肤全部正确。"""
        expected = [(3, "黛紫", "purple"), (6, "茶褐", "brown"), (8, "冷青", "cyan")]
        for index, label, value in expected:
            with self.subTest(theme=value):
                panel = self.openAppearance()
                self.assertEqual(panel.themeSegment.buttons[index].text, label)
                panel.themeSegment.buttons[index].clicked.emit()
                self.assertEqual(self.config.menuTheme, value)
                reloaded = json.loads(self.config.configPath.read_text(encoding="utf-8"))
                self.assertEqual(reloaded.get("menuTheme"), value)
                panel = self.openAppearance()
                self.assertEqual(panel._theme.name, value)

    def testThemeSwitchRefreshesOpenPanelImmediately(self) -> None:
        """点主题分段后，已打开的面板要立刻换肤，不需要关掉重开。"""
        panel = self.openAppearance()
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        panel.show()
        QApplication.processEvents()
        self.assertEqual(panel._theme.name, "dark", "前置条件：默认黑主题")

        panel.themeSegment.buttons[panel.themeSegment.values.index("light")].clicked.emit()
        # 刷新是延到下一轮事件循环做的（避免删掉正在派发事件的控件）
        QApplication.processEvents()

        self.assertEqual(self.config.menuTheme, "light")
        self.assertEqual(panel._theme.name, "light", "面板没有实时换肤")
        self.assertTrue(panel.isVisible(), "换肤时不该把面板关掉")
        # 换肤后外观列仍在（重建过一轮），主题分段仍可用
        self.assertTrue(panel.isAppearanceVisible, "换肤不该收起外观列")
        self.assertIsNotNone(panel.themeSegment)
        panel.hide()

    def testThemeSwitchDoesNotRebuildClosedPanel(self) -> None:
        """面板没打开时切主题不该报错，也不该把面板弹出来。"""
        panel = self.openAppearance()
        panel.hide()
        panel.themeSegment.buttons[panel.themeSegment.values.index("mist")].clicked.emit()
        QApplication.processEvents()
        self.assertEqual(self.config.menuTheme, "mist")
        self.assertFalse(panel.isVisible())

    # ---------- 校准行 ----------

    def testCalibrationRowStartsCalibration(self) -> None:
        """Shift 菜单里的校准行要真的启动校准，写入 1/2/3/224（绝不写 4）。"""
        import core.LegionRingApp as appModule

        self.app.hasPermission = True
        self.readReadyState()
        self.fakeWmi.autoRespondReads = True
        self.fakeWmi.autoRespondWrites = True

        panel = self.app.buildContextMenu(withCalibration=True)
        self.assertIsNotNone(panel.calibrationRow, "Shift 菜单应有校准行")
        with mock.patch.object(
            appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()
        ):
            panel.calibrationRow.clicked.emit()

        self.assertEqual(self.fakeWmi.writeCalls[:4], [1, 2, 3, 224], "校准没有按 1/2/3/224 执行")
        self.assertNotIn(4, self.fakeWmi.writeCalls, "校准绝不允许写 4")
        self.assertFalse(self.app.isCalibrating, "校准应已收尾")

    # ---------- 面板生命周期 ----------

    def testMenuPanelIsReusedAndRebuilt(self) -> None:
        """面板常驻复用：多次构建返回同一实例，但每次都按最新状态重建。"""
        first = self.app.buildContextMenu()
        second = self.app.buildContextMenu()
        self.assertIs(first, second, "面板应常驻复用，不该每次新建")
        self.assertIs(self.app.menuPanel, first)

        self.readReadyState()
        panel = self.app.buildContextMenu()
        self.assertTrue(panel.modePills[RingMode.BALANCED].isSelected, "重建后当前档位应为选中态")

    # ---------- 缺陷 F：退出 ----------

    def testQuitRowDoesNotRaise(self) -> None:
        """点退出必须走到退出流程且不抛异常。"""
        import core.LegionRingApp as appModule

        panel = self.app.buildContextMenu()
        self.assertEqual(panel.exitRow.text, "退出")
        with mock.patch.object(appModule.threading, "Thread"), mock.patch.object(
            appModule.threading, "Timer"
        ), mock.patch.object(appModule.QApplication, "quit"), mock.patch.object(
            appModule.os, "_exit"
        ):
            panel.exitRow.clicked.emit()

        self.assertTrue(self.app.isQuitting, "退出流程没有被触发")

    def testModePillsPassOnlyTheMode(self) -> None:
        """档位胶囊触发时只传模式，不附加任何多余参数。"""
        self.readReadyState()
        received: list[RingMode] = []
        with mock.patch.object(self.app, "requestMode", side_effect=received.append):
            panel = self.app.buildContextMenu()
            panel.modePills[RingMode.PERFORMANCE].clicked.emit()
        self.assertEqual(received, [RingMode.PERFORMANCE])


class TestAutoStartSemantics(unittest.TestCase):
    """缺陷 G：自启操作的返回值语义与失败日志。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingAutoStartSemantics")
        self.manager: AutoStartManager = AutoStartManager(
            self.logger, PROJECT_DIR / "dist" / "LegionRing.exe"
        )

    def testDisableReturnsFailureWhenTaskDeletionFails(self) -> None:
        """删除计划任务失败时必须返回 isOk=False（旧实现会谎报成功）。"""
        import core.AutoStart as autoStartModule

        results: list[tuple[int, str]] = [(0, "任务存在"), (1, "拒绝访问")]
        with mock.patch.object(
            self.manager, "_runSchtasks", side_effect=results
        ), mock.patch.object(
            self.manager, "isRunKeyRegistered", return_value=False
        ):
            result = self.manager.disable()

        self.assertFalse(result.isOk, f"删任务失败却报成功：{result.message}")
        self.assertIn("删除计划任务失败", result.message)

    def testDisableReturnsNoOpMessageWhenNothingRegistered(self) -> None:
        """本来就关闭且没有任何自启项时，给出明确的"无需操作"文案。"""
        with mock.patch.object(
            self.manager, "isTaskRegistered", return_value=False
        ), mock.patch.object(self.manager, "isRunKeyRegistered", return_value=False):
            result = self.manager.disable()
        self.assertTrue(result.isOk)
        self.assertEqual(result.message, "开机自启本来就是关闭状态")

    def testEnableMessagesDistinguishTaskAndFallback(self) -> None:
        """开启成功的文案要能区分「计划任务」与「注册表降级」。

        第九轮起计划任务走 `/Create /XML`，成功后会回读校验设置，
        所以这里要给 Create 和随后的 Query 各准备一次返回。
        """
        import core.AutoStart as autoStartModule
        from tests.TestTaskXml import VALID_XML

        with mock.patch.object(
            self.manager, "isTaskRegistered", return_value=True
        ), mock.patch.object(
            self.manager, "_runSchtasks", side_effect=[(0, "成功"), (0, VALID_XML)]
        ):
            taskResult = self.manager.enable()
        self.assertTrue(taskResult.isOk)
        self.assertIn("计划任务", taskResult.message)
        self.assertFalse(taskResult.isFallback)

        with mock.patch.object(
            self.manager, "isTaskRegistered", return_value=False
        ), mock.patch.object(
            self.manager, "_runSchtasks", return_value=(1, "拒绝访问")
        ), mock.patch.object(
            autoStartModule.winreg, "CreateKeyEx", create=True
        ) as createKeyMock:
            createKeyMock.side_effect = OSError("被拦")
            fallbackResult = self.manager.enable()
        self.assertFalse(fallbackResult.isOk)
        self.assertIn("注册表", fallbackResult.message)

    def testSchtasksFailureLogCarriesCommandAndReturnCode(self) -> None:
        """schtasks 失败时日志必须含完整命令、返回码与输出，便于排查。

        用假的 subprocess.run 结果，避免真的去调用被安全策略拦截的 schtasks。
        """
        fakeCompleted = subprocess.CompletedProcess(
            args=["schtasks"],
            returncode=1,
            stdout=b"ERROR: cannot find the task file",
            stderr=b"",
        )
        with mock.patch.object(
            subprocess, "run", return_value=fakeCompleted
        ), self.assertLogs(self.logger, level="WARNING") as captured:
            returnCode, output = self.manager._runSchtasks(["/Query", "/TN", "LegionRing"])

        self.assertEqual(returnCode, 1)
        self.assertIn("cannot find", output)
        joined: str = "\n".join(captured.output)
        self.assertIn("schtasks", joined)
        self.assertIn("/Query", joined, joined)
        self.assertIn("返回码=1", joined)
        self.assertIn("cannot find", joined, "日志没有带 stdout")

    def testSchtasksTimeoutLogCarriesCommand(self) -> None:
        """schtasks 超时时日志要带完整命令行。"""
        with mock.patch.object(
            subprocess, "run", side_effect=subprocess.TimeoutExpired(cmd="schtasks", timeout=1)
        ), self.assertLogs(self.logger, level="ERROR") as captured:
            returnCode, _ = self.manager._runSchtasks(["/Create", "/TN", "LegionRing"])
        self.assertEqual(returnCode, -1)
        joined: str = "\n".join(captured.output)
        self.assertIn("/Create", joined, joined)
        self.assertIn("超时", joined)

    def testToggleLogsExpectedVersusActual(self) -> None:
        """toggleAutoStart 成功后要打印「期望 vs 实际」复核日志。"""
        ensureQtApp()
        tempDir = tempfile.TemporaryDirectory()
        self.addCleanup(tempDir.cleanup)
        import core.LegionRingApp as appModule

        config: RingConfig = RingConfig(Path(tempDir.name) / "config.json", self.logger)
        config.load()
        with mock.patch.object(appModule, "WmiService", FakeWmiService):
            controller = appModule.LegionRingApp(
                self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
            )
        controller.autoStart.isEnabled = lambda: True
        controller.toastWindow.showMessage = lambda *args, **kwargs: None

        with self.assertLogs(self.logger, level="INFO") as captured:
            with mock.patch.object(
                controller.autoStart,
                "enable",
                return_value=AutoStartResult(isOk=True, message="已开启开机自启（计划任务）"),
            ):
                controller.toggleAutoStart(True)
            # 复核在后台线程里做，跑一小段事件循环把信号送回主线程
            spinEventLoop(400)

        joined: str = "\n".join(captured.output)
        self.assertIn("复核", joined, joined)
        self.assertIn("期望=开启", joined, joined)
        self.assertIn("实际=开启", joined, joined)
        controller.isQuitting = True


if __name__ == "__main__":
    unittest.main()
