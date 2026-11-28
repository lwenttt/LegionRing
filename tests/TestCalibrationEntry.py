"""校准入口回归测试：主菜单平铺收纳 + `--calibrate` 命令行入口。

背景：1.0.1 曾把「校准模式值」收进「更多」子菜单；1.0.5 起用户要求去掉「更多」，
把图标大小 / 校准模式值 / 开机自启三项直接平铺到右键菜单主列表，并与档位区之间用分界线隔开。
`--calibrate` 作为额外的命令行重跑入口保留，方便换机或换驱动后重校准。

本文件全部使用假 WMI 客户端与临时目录，**绝不调用真实 SetSmartFanMode**，
也绝不创建计划任务或写注册表。
"""

import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtGui import QAction  # noqa: E402
from PySide6.QtWidgets import QApplication, QMenu  # noqa: E402

import core.CalibrationCli as calibrationCli  # noqa: E402
from core.CalibrationCli import (  # noqa: E402
    EXIT_MISMATCH,
    EXIT_NO_ADMIN,
    EXIT_NO_CURRENT,
    EXIT_OK,
    runCalibrationCli,
)
from core.Config import RingConfig  # noqa: E402
from core.ModeModel import MODE_LABELS, RingMode  # noqa: E402
from core.WmiControl import (  # noqa: E402
    WmiErrorKind,
    WmiReadResult,
    WmiWriteResult,
)

CALIBRATE_MENU_TEXT: str = "校准模式值"

# 菜单里四个档位项应显示的文案（带圆点前缀）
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
    """返回（必要时创建）唯一的 QApplication。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class FakeWmiService:
    """假 WmiService：读回上次写入值，可切换成读失败。"""

    def __init__(self, logger: logging.Logger, timeoutMs: int = 5000, parent=None) -> None:
        del timeoutMs, parent
        self.logger: logging.Logger = logger
        """日志器"""
        self.writeCalls: list[int] = []
        """写入值列表"""
        self.lastWrittenValue: int = 2
        """最近一次写入值（读回时回显）"""
        self.isReadFailing: bool = False
        """为真时读回一律失败（模拟硬件读不到）"""

    def start(self) -> None:
        """无需启动。"""

    def isReadIdle(self) -> bool:
        """默认空闲。"""
        return True

    def readSmartFanModeAsync(self, callback):
        """立即回调读结果。"""
        if self.isReadFailing:
            callback(
                WmiReadResult(value=None, errorKind=WmiErrorKind.ERROR, message="模拟读失败")
            )
        else:
            callback(WmiReadResult(value=self.lastWrittenValue, errorKind=WmiErrorKind.OK))
        return 1

    def readThermalModeAsync(self, callback):
        """空实现。"""
        return 1

    def readVersionAsync(self, callback):
        """空实现。"""
        return 1

    def writeSmartFanModeAsync(self, value, callback):
        """记录写入并立即回调成功。"""
        self.writeCalls.append(int(value))
        self.lastWrittenValue = int(value)
        callback(WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK))
        return len(self.writeCalls)

    def shutdown(self) -> None:
        """空实现。"""


class FakeCliClient:
    """假 WmiClient：同步读写，读回上次写入值。"""

    def __init__(self, currentValue: int = 2) -> None:
        self.currentValue: int = currentValue
        """进入校准时设备报告的原始值"""
        self.writeCalls: list[int] = []
        """写入值列表"""
        self.lastWritten: int | None = None
        """最近一次写入值"""
        self.isCurrentUnknown: bool = False
        """为真时首次读取就失败（模拟读不到当前值）"""
        self.readbackShift: int = 0
        """非 0 时读回值 = 写入值 + 该偏移（模拟回读不一致）"""

    def readSmartFanMode(self) -> WmiReadResult:
        """返回当前值（首次为 currentValue，之后回显写入值）。"""
        if self.lastWritten is None:
            if self.isCurrentUnknown:
                return WmiReadResult(
                    value=None, errorKind=WmiErrorKind.DENIED, message="模拟读不到当前值"
                )
            return WmiReadResult(value=self.currentValue, errorKind=WmiErrorKind.OK)
        return WmiReadResult(value=self.lastWritten + self.readbackShift, errorKind=WmiErrorKind.OK)

    def writeSmartFanMode(self, value: int) -> WmiWriteResult:
        """记录写入并返回成功。"""
        self.writeCalls.append(int(value))
        self.lastWritten = int(value)
        return WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK)

    def invalidate(self) -> None:
        """空实现。"""


class TestCalibrationMenuEntry(unittest.TestCase):
    """校准项收进 Shift + 右键的隐藏入口，常规菜单不再出现。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingCalibrationEntry")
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

    # ---------- 常规菜单：没有校准行 ----------

    def testMenuLayoutMatchesDesign(self) -> None:
        """常规右键：2×2 四档 + 图标大小/圆角滑杆 + 主题 + 开机自启 + 退出，没有校准行。"""
        self.app.hasPermission = True
        self.app.onReadResult(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        panel = self.app.buildContextMenu()

        self.assertEqual([pill.text for pill in panel.modePills.values()], MODE_MENU_TEXTS)
        # 图标大小、圆角与主题在右侧外观列（默认收起，这里展开后再断言）
        self.assertIsNotNone(panel.appearanceRow, "缺少「外观」开关行")
        panel.setAppearanceVisible(True)
        self.assertIsNotNone(panel.autoStartRow, "缺少开机自启行")
        self.assertEqual(panel.exitRow.text, "退出")
        self.assertIsNone(panel.calibrationRow, "常规右键不该出现校准行")
        self.assertEqual(panel.iconSlider.values, [24, 32, 40, 48])
        self.assertEqual(panel.iconSlider.currentValue(), 32)
        self.assertEqual(panel.iconSlider.tickLabels, ["24", "32", "40", "48"])
        self.assertEqual(panel.cornerSlider.endLabels, ("矩形", "圆润"))
        self.assertIsNone(panel.cornerSlider.tickLabels, "圆角滑杆下方不标数值")
        self.assertEqual(
            panel.themeSegment.values,
            ["dark", "light", "mist", "purple", "gan", "zhe", "brown", "cha", "cyan", "yunlv", "xiang", "yao"],
        )
        self.assertEqual(
            [pill.text for pill in panel.themeSegment.buttons],
            ["曜黑", "叙白", "清透", "黛紫", "绀蓝", "赭红", "茶褐", "暖棕", "冷青", "筠绿", "缃黄", "瑶粉"],
        )

    def testShiftMenuAddsCalibrationRow(self) -> None:
        """Shift + 右键：多出「校准模式值」一行，其余结构不变。"""
        self.app.hasPermission = True
        self.app.onReadResult(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        panel = self.app.buildContextMenu(withCalibration=True)

        self.assertIsNotNone(panel.calibrationRow, "Shift 右键应出现校准行")
        self.assertEqual(panel.calibrationRow.text, CALIBRATE_MENU_TEXT)
        self.assertEqual(panel.calibrationRow.text, CALIBRATE_MENU_TEXT)
        self.assertTrue(panel.calibrationRow.isInteractive)
        # 校准行插入后，退出行仍在
        self.assertEqual(panel.exitRow.text, "退出")

    # ---------- 校准动作：写 1/2/3/224 ----------

    def testCalibrationRowTriggersCalibration(self) -> None:
        """点校准行要真的启动校准，写入序列 1/2/3/224，绝不写死值 4。"""
        import core.LegionRingApp as appModule

        self.app.hasPermission = True
        self.app.onReadResult(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        self.fakeWmi.autoRespondReads = True
        self.fakeWmi.autoRespondWrites = True

        panel = self.app.buildContextMenu(withCalibration=True)
        action = panel.calibrationRow
        self.assertIsNotNone(action)
        with mock.patch.object(
            appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()
        ):
            action.clicked.emit()

        self.assertEqual(
            self.fakeWmi.writeCalls[:4], [1, 2, 3, 224], "校准应按 1/2/3/224 执行"
        )
        self.assertNotIn(4, self.fakeWmi.writeCalls, "校准绝不允许写死值 4")
        self.assertFalse(self.app.isCalibrating, "校准应已收尾")

    def testCalibrationRowStaysAvailableAfterSuccess(self) -> None:
        """校准成功后（无需重启）再开 Shift 菜单，校准行仍在，且结果已落盘。"""
        import core.LegionRingApp as appModule

        self.app.hasPermission = True
        self.app.onReadResult(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        self.fakeWmi.lastWrittenValue = 2

        panel = self.app.buildContextMenu(withCalibration=True)
        action = panel.calibrationRow
        self.assertIsNotNone(action)
        with mock.patch.object(
            appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()
        ):
            action.clicked.emit()

        self.assertTrue(self.config.isCalibrated, "校准成功后配置应标记为已校准")
        self.assertEqual(
            self.fakeWmi.writeCalls, [1, 2, 3, 224, 2], "应写 1/2/3/224 并恢复原值 2"
        )
        saved: dict = json.loads(self.config.configPath.read_text(encoding="utf-8"))
        self.assertIs(saved.get("isCalibrated"), True, "isCalibrated 没有写进 config.json")

        panel = self.app.buildContextMenu(withCalibration=True)
        self.assertIsNotNone(panel.calibrationRow, "校准成功后仍应可重跑")

    def testCalibrationRowKeptAfterFailure(self) -> None:
        """校准失败（读不到值）：保持未校准，校准行仍可重跑。"""
        import core.LegionRingApp as appModule

        self.app.hasPermission = True
        self.app.onReadResult(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        self.fakeWmi.isReadFailing = True

        panel = self.app.buildContextMenu(withCalibration=True)
        action = panel.calibrationRow
        self.assertIsNotNone(action)
        with mock.patch.object(
            appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()
        ):
            action.clicked.emit()

        self.assertFalse(self.config.isCalibrated, "校准失败不应标记为已校准")
        self.assertNotIn(4, self.fakeWmi.writeCalls, "校准绝不允许写 4")
        panel = self.app.buildContextMenu(withCalibration=True)
        self.assertIsNotNone(panel.calibrationRow, "校准失败后必须能重跑")



class TestCalibrateCli(unittest.TestCase):
    """`--calibrate` 命令行入口：退出码与写入序列。"""

    def setUp(self) -> None:
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingCalibrateCli")
        self.configPath: Path = Path(self.tempDir.name) / "config.json"

    def tearDown(self) -> None:
        self.tempDir.cleanup()

    def runCli(self, client: FakeCliClient, isAdmin: bool = True) -> int:
        """在临时目录里跑一次 CLI，屏蔽真控制台与真等待。"""
        with mock.patch.object(calibrationCli, "ensureConsole"):
            return runCalibrationCli(
                baseDir=Path(self.tempDir.name),
                client=client,
                isAdmin=isAdmin,
                configPath=self.configPath,
                sleepFn=lambda seconds: None,
                waitMs=0,
            )

    def loadConfig(self) -> RingConfig:
        """重新从磁盘加载配置。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        return config

    def testCalibrateCliRejectsNonAdmin(self) -> None:
        """非管理员：退出码 2，且一次都不写。"""
        client = FakeCliClient(currentValue=2)
        exitCode: int = self.runCli(client, isAdmin=False)

        self.assertEqual(exitCode, EXIT_NO_ADMIN)
        self.assertEqual(client.writeCalls, [], f"非管理员竟然写了：{client.writeCalls}")
        self.assertFalse(self.configPath.exists(), "非管理员不应产生配置文件写入")
        self.assertNotIn(4, client.writeCalls)

    def testCalibrateCliWritesFourModesAndRestores(self) -> None:
        """管理员：写 1/2/3/224 并恢复原值，映射落盘，退出码 0。"""
        client = FakeCliClient(currentValue=2)
        exitCode: int = self.runCli(client)

        self.assertEqual(exitCode, EXIT_OK)
        self.assertEqual(
            client.writeCalls, [1, 2, 3, 224, 2], f"写入序列不对：{client.writeCalls}"
        )
        self.assertNotIn(4, client.writeCalls, "校准绝不允许写死值 4")

        config: RingConfig = self.loadConfig()
        self.assertTrue(config.isCalibrated, "isCalibrated 没有落盘")
        self.assertEqual(config.modeSetValue.get("quiet"), 1)
        self.assertEqual(config.modeSetValue.get("performance"), 3)

    def testCalibrateCliSkipsWriteWhenCurrentUnknown(self) -> None:
        """读不到当前值：退出码 3，且零写入。"""
        client = FakeCliClient(currentValue=2)
        client.isCurrentUnknown = True
        exitCode: int = self.runCli(client)

        self.assertEqual(exitCode, EXIT_NO_CURRENT)
        self.assertEqual(client.writeCalls, [], f"读不到当前值竟然写了：{client.writeCalls}")
        self.assertFalse(self.loadConfig().isCalibrated, "失败时不应标记为已校准")

    def testCalibrateCliReturnsFourWhenReadbackDiffers(self) -> None:
        """回读与写入不一致：退出码 4，先恢复原值，且不落盘映射。"""
        client = FakeCliClient(currentValue=2)
        client.readbackShift = 7
        exitCode: int = self.runCli(client)

        self.assertEqual(exitCode, EXIT_MISMATCH)
        self.assertEqual(client.writeCalls[0], 1, "应先写 1")
        self.assertEqual(client.writeCalls[-1], 2, "失败后必须尝试恢复原值 2")
        self.assertNotIn(4, client.writeCalls, "校准绝不允许写 4")

        config: RingConfig = self.loadConfig()
        self.assertFalse(config.isCalibrated, "失败时不应标记为已校准")

    def testCalibrateCliRestoresCustomOriginalValue(self) -> None:
        """原值是自定义（224）时，校准后应回写 224，而不是死值 4。"""
        client = FakeCliClient(currentValue=224)
        exitCode: int = self.runCli(client)

        self.assertEqual(exitCode, EXIT_OK)
        self.assertEqual(
            client.writeCalls, [1, 2, 3, 224, 224], f"写入序列不对：{client.writeCalls}"
        )
        self.assertNotIn(4, client.writeCalls, "绝不允许写死值 4")
        self.assertTrue(self.loadConfig().isCalibrated, "四档都读回一致时映射应落盘")

    def testCalibrateCliNeverWritesDeadValueFour(self) -> None:
        """无论原值是什么，全程都不得出现死值 4。"""
        for originalValue in (1, 2, 3, 224):
            client = FakeCliClient(currentValue=originalValue)
            exitCode: int = self.runCli(client)
            self.assertEqual(exitCode, EXIT_OK, f"原值 {originalValue} 时校准失败")
            self.assertNotIn(4, client.writeCalls, f"原值 {originalValue} 时写了死值 4")


if __name__ == "__main__":
    unittest.main()
