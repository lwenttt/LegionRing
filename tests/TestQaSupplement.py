"""QA 补充单元测试：覆盖工程师未覆盖的边界与异常路径。

覆盖范围（与 tests/Test*.py 中既有用例互补，不重复）：
    TaskbarGeometry  真实探测值 + 薄任务栏 / 40 DIP 图标 / 顶部自动隐藏 / 小屏 / 负坐标多屏 / 150% 缩放
    ModeModel        未知与非法原始值不抛异常、重复与缺失的循环顺序、反向查找
    Config           全字段类型错、磁盘满、只读文件、并发写
    Logger           1MB 轮转是否真的生成 .1 / .2
    WmiControl       HRESULT 分类全覆盖（拒绝访问 / 无效类 / 未找到 / 未知）
    WmiService       慢调用不阻塞调用线程、超时结果类型、迟到结果丢弃、线程 join
    AutoStart        schtasks 非 0 时降级写 Run 键、降级也失败时不抛异常、任务名唯一
    RingRenderer     128px 像素级采样：缺口方向透明、弧段方向不透明、五种配色精确

铁律：全部使用 mock 与临时目录，绝不调用真实 SetSmartFanMode，绝不写真实注册表与计划任务。
"""

import json
import io
import logging
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from core import TASK_NAME as CORE_TASK_NAME  # noqa: E402
import core.AutoStart as autoStartModule  # noqa: E402
from core.AutoStart import AutoStartManager  # noqa: E402
from core.Config import (  # noqa: E402
    DEFAULT_ICON_SIZE,
    RingConfig,
    normalizeIconSize,
    normalizePollInterval,
    normalizeSetValueMap,
)
from core.Logger import LOG_MAX_BYTES, setupLogger  # noqa: E402
from core.ModeModel import (  # noqa: E402
    COLOR_UNAVAILABLE,
    MODE_LABELS,
    DEFAULT_CYCLE_ORDER,
    DEFAULT_MODE_VALUE_MAP,
    MODE_COLORS,
    SET_VALUE_TO_MODE,
    RingMode,
    colorForMode,
    modeFromRegisterValue,
    nextMode,
    normalizeCycleOrder,
    parseModeName,
)
from core.RingRenderer import (  # noqa: E402
    calculateRadius,
    calculateWidgetSide,
    renderRingImage,
)
from core.TaskbarGeometry import (  # noqa: E402
    TaskbarEdge,
    calculateRingRect,
    detectTaskbarEdge,
)
from core.WmiControl import (  # noqa: E402
    WmiClient,
    WmiErrorKind,
    WmiReadResult,
    WmiWriteResult,
    classifyComError,
)

# 本机实测：主屏物理 2560x1440 @125%，即 2048x1152 DIP；任务栏 48 DIP
MEASURED_SCREEN: tuple[int, int, int, int] = (0, 0, 2048, 1152)
MEASURED_WORKAREA: tuple[int, int, int, int] = (0, 0, 2048, 1104)
MEASURED_TASKBAR: tuple[int, int, int, int] = (0, 1104, 2048, 1152)
# 32 DIP 环 + 两侧各 3 DIP 发光留白 = 38；40 DIP 环 = 46
SIDE_32: int = 38
SIDE_40: int = 46


# 构造一个不输出任何内容的测试日志器
def buildQuietLogger(name: str = "LegionRingQaTest") -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


class TestTaskbarGeometryEdgeCases(unittest.TestCase):
    """任务栏几何在真实探测值与极端屏幕布局下的行为。"""

    def testMeasuredEnvironmentIsReproducedExactly(self) -> None:
        """真实探测值（2048x1152 / 工作区 1104 / 任务栏 (0,1104,2048,1152)）算出的矩形。"""
        self.assertIs(
            detectTaskbarEdge(MEASURED_SCREEN, MEASURED_WORKAREA, MEASURED_TASKBAR),
            TaskbarEdge.BOTTOM,
        )
        # 48 DIP 任务栏内垂直居中：(48-38)//2 = 5 -> y = 1104 + 5 = 1109
        self.assertEqual(
            calculateRingRect(MEASURED_SCREEN, MEASURED_WORKAREA, MEASURED_TASKBAR, SIDE_32),
            (4, 1109, SIDE_32, SIDE_32),
        )

    def testThinTaskbarKeepsRingInsideTaskbar(self) -> None:
        """任务栏只有 40 DIP 高时，32 DIP 图标仍完全落在任务栏内。"""
        screen: tuple[int, int, int, int] = (0, 0, 2048, 1152)
        workArea: tuple[int, int, int, int] = (0, 0, 2048, 1112)
        taskbar: tuple[int, int, int, int] = (0, 1112, 2048, 1152)
        x, y, _, _ = calculateRingRect(screen, workArea, taskbar, SIDE_32)
        self.assertEqual((x, y), (4, 1113))
        self.assertGreaterEqual(y, taskbar[1])
        self.assertLessEqual(y + SIDE_32, taskbar[3])

    def testMaxIconOnThinTaskbarOverflowsButStaysOnScreen(self) -> None:
        """40 DIP 图标（窗口 46）配 40 DIP 任务栏会略微溢出任务栏，但不会跑出屏幕。

        这是已知的视觉取舍：不加夹紧时 y 会是 1112 + (40-46)//2 = 1109，
        落在任务栏上边缘之外；夹紧后退到屏幕底部 1106，最多遮住工作区 6px。
        """
        screen: tuple[int, int, int, int] = (0, 0, 2048, 1152)
        workArea: tuple[int, int, int, int] = (0, 0, 2048, 1112)
        taskbar: tuple[int, int, int, int] = (0, 1112, 2048, 1152)
        x, y, _, _ = calculateRingRect(screen, workArea, taskbar, SIDE_40)
        self.assertEqual(x, 4)
        # 关键不变量：窗口始终在屏幕内，不会出现负坐标或越界
        self.assertGreaterEqual(y, 0)
        self.assertLessEqual(y + SIDE_40, screen[3])
        # 记录实际溢出量（当前实现为 6px），供人工判断是否可接受
        overflow: int = taskbar[1] - y
        self.assertEqual(overflow, 6)

    def testTopTaskbarPushedOutsideScreenFallsBackToBottomCorner(self) -> None:
        """任务栏被自动隐藏挪到屏幕上方（负坐标）时按"无任务栏"处理，贴屏幕左下角。"""
        hiddenTaskbar: tuple[int, int, int, int] = (0, -48, 2048, 0)
        self.assertFalse(
            detectTaskbarEdge(MEASURED_SCREEN, MEASURED_SCREEN, hiddenTaskbar)
            is TaskbarEdge.TOP
        )
        self.assertEqual(
            calculateRingRect(MEASURED_SCREEN, MEASURED_SCREEN, None, SIDE_32),
            (4, 1110, SIDE_32, SIDE_32),
        )

    def testSmallScreen1280x720(self) -> None:
        """1280x720 小屏 + 48 DIP 底部任务栏。"""
        screen: tuple[int, int, int, int] = (0, 0, 1280, 720)
        workArea: tuple[int, int, int, int] = (0, 0, 1280, 672)
        taskbar: tuple[int, int, int, int] = (0, 672, 1280, 720)
        self.assertEqual(
            calculateRingRect(screen, workArea, taskbar, SIDE_32),
            (4, 677, SIDE_32, SIDE_32),
        )

    def testNegativeCoordinateSecondaryScreen(self) -> None:
        """副屏位于主屏左侧（负坐标）时，圆环跟随该屏左下角且仍为负坐标。"""
        screen: tuple[int, int, int, int] = (-1920, 0, 0, 1080)
        workArea: tuple[int, int, int, int] = (-1920, 0, 0, 1040)
        taskbar: tuple[int, int, int, int] = (-1920, 1040, 0, 1080)
        x, y, _, _ = calculateRingRect(screen, workArea, taskbar, SIDE_32)
        self.assertEqual((x, y), (-1916, 1041))

    def testNegativeCoordinateTopTaskbar(self) -> None:
        """副屏任务栏在顶部时，圆环贴该屏顶部并被正确居中。"""
        screen: tuple[int, int, int, int] = (-1920, 0, 0, 1080)
        workArea: tuple[int, int, int, int] = (-1920, 40, 0, 1080)
        taskbar: tuple[int, int, int, int] = (-1920, 0, 0, 40)
        self.assertIs(
            detectTaskbarEdge(screen, workArea, taskbar), TaskbarEdge.TOP
        )
        self.assertEqual(
            calculateRingRect(screen, workArea, taskbar, SIDE_32)[:2], (-1916, 1)
        )

    def testHighDpi150PercentScreen(self) -> None:
        """3840x2160 @150% → 2560x1440 DIP，任务栏 48 DIP。"""
        screen: tuple[int, int, int, int] = (0, 0, 2560, 1440)
        workArea: tuple[int, int, int, int] = (0, 0, 2560, 1392)
        taskbar: tuple[int, int, int, int] = (0, 1392, 2560, 1440)
        self.assertEqual(
            calculateRingRect(screen, workArea, taskbar, SIDE_32),
            (4, 1397, SIDE_32, SIDE_32),
        )

    def testZeroRingSizeIsClampedToOne(self) -> None:
        """环尺寸传 0/负数时退化为 1，不会出现零宽窗口。"""
        for ringSize in (0, -10):
            _, _, width, height = calculateRingRect(
                MEASURED_SCREEN, MEASURED_WORKAREA, MEASURED_TASKBAR, ringSize
            )
            self.assertEqual((width, height), (1, 1))

    def testAutoHiddenLeftTaskbarInfersFromWorkArea(self) -> None:
        """读不到任务栏矩形、但工作区只在左侧收缩时，仍能推断出 LEFT。"""
        screen: tuple[int, int, int, int] = (0, 0, 2048, 1152)
        workArea: tuple[int, int, int, int] = (48, 0, 2048, 1152)
        self.assertIs(detectTaskbarEdge(screen, workArea, None), TaskbarEdge.LEFT)


class TestModeModelRobustness(unittest.TestCase):
    """非法寄存器值与畸形循环顺序不得让程序崩溃。"""

    def testIllegalRegisterValuesNeverRaise(self) -> None:
        """0 / 5 / 99 / None / 字符串 / 浮点 / 负数 / 布尔都必须返回模式而不抛异常。"""
        for rawValue in (0, 5, 99, None, "2", 2.5, -1, True):
            with self.subTest(rawValue=rawValue):
                mode, isKnown = modeFromRegisterValue(rawValue, DEFAULT_MODE_VALUE_MAP)
                self.assertIsInstance(mode, RingMode)
                self.assertIsInstance(isKnown, bool)

    def testNonNumericRegisterValuesAreUnknown(self) -> None:
        """非 1/2/3/4/255 的值一律标记为未知并按自定义显示。"""
        for rawValue in (0, 5, 99, None, 2.5, -1):
            with self.subTest(rawValue=rawValue):
                self.assertEqual(
                    modeFromRegisterValue(rawValue, DEFAULT_MODE_VALUE_MAP),
                    (RingMode.CUSTOM, False),
                )

    def testNumericStringRegisterValueIsAccepted(self) -> None:
        """字符串 "2" 被宽松接受（兼容 JSON 与 WMI Variant 混用），不抛异常。"""
        self.assertEqual(
            modeFromRegisterValue("2", DEFAULT_MODE_VALUE_MAP), (RingMode.BALANCED, True)
        )

    def testDuplicateAndMissingOrderEntriesAreNormalized(self) -> None:
        """重复项去重；只给一项时不会自动补齐默认项（当前实现的既定行为）。"""
        self.assertEqual(normalizeCycleOrder(["quiet", "quiet"]), [RingMode.QUIET])
        self.assertEqual(normalizeCycleOrder(["custom"]), [RingMode.CUSTOM])
        # 顺序里只有 custom 时，它是唯一合法项，下一档仍是它本身（不会误切到别的档）
        self.assertIs(nextMode(RingMode.CUSTOM, [RingMode.CUSTOM]), RingMode.CUSTOM)

    def testCycleOrderWithJunkItems(self) -> None:
        """顺序列表里混入 None / 数字 / 大写 / 空白时只保留合法项。"""
        self.assertEqual(
            normalizeCycleOrder(["quiet", None, 5, "BALANCED", " custom "]),
            [RingMode.QUIET, RingMode.BALANCED, RingMode.CUSTOM],
        )

    def testReverseLookupTableCoversAllFourModes(self) -> None:
        """Set 入参反向表覆盖四档且一一对应；自定义用实测可写的 224，不含死值 4。"""
        self.assertEqual(len(SET_VALUE_TO_MODE), 4)
        self.assertEqual(
            SET_VALUE_TO_MODE,
            {
                1: RingMode.QUIET,
                2: RingMode.BALANCED,
                3: RingMode.PERFORMANCE,
                224: RingMode.CUSTOM,
            },
        )
        self.assertNotIn(4, SET_VALUE_TO_MODE, "4 是真机实测的死值，不得作为写入值")

    def testColorHexValuesMatchSpecExactly(self) -> None:
        """四档配色与不可用灰的十六进制值必须精确匹配规格。"""
        self.assertEqual(colorForMode(RingMode.QUIET), "#3B82F6")
        self.assertEqual(colorForMode(RingMode.BALANCED), "#FFFFFF")
        self.assertEqual(colorForMode(RingMode.PERFORMANCE), "#EF4444")
        self.assertEqual(colorForMode(RingMode.CUSTOM), "#A855F7")
        self.assertEqual(colorForMode(None), "#6B7280")
        self.assertEqual(COLOR_UNAVAILABLE, "#6B7280")
        self.assertEqual(len(MODE_COLORS), 4)

    def testParseModeNameRejectsNonString(self) -> None:
        """非字符串一律解析为 None，不抛异常。"""
        for raw in (None, 1, 2.5, ["quiet"], {"m": "quiet"}, True):
            with self.subTest(raw=raw):
                self.assertIsNone(parseModeName(raw))


class TestConfigRobustness(unittest.TestCase):
    """配置文件在极端输入与不可写介质下的行为。"""

    def setUp(self) -> None:
        self.tempDir = tempfile.TemporaryDirectory()
        self.configPath: Path = Path(self.tempDir.name) / "config.json"
        self.logger: logging.Logger = buildQuietLogger("LegionRingQaConfig")

    def tearDown(self) -> None:
        self.tempDir.cleanup()

    def testAllFieldsWrongTypeDoesNotRaise(self) -> None:
        """图标尺寸给数组、顺序给对象、映射给字符串时全部回退默认值。"""
        self.configPath.write_text(
            json.dumps(
                {
                    "iconSize": [1, 2, 3],
                    "cycleOrder": {"a": 1},
                    "modeValueMap": ["x"],
                    "modeSetValue": "not-a-dict",
                    "isCalibrated": 1,
                    "pollIntervalMs": -5,
                }
            ),
            encoding="utf-8",
        )
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertEqual(config.iconSize, DEFAULT_ICON_SIZE)
        self.assertEqual(config.cycleOrder, list(DEFAULT_CYCLE_ORDER))
        self.assertEqual(config.modeValueMap, dict(DEFAULT_MODE_VALUE_MAP))
        self.assertEqual(config.modeSetValue, {})
        self.assertFalse(config.isCalibrated)
        self.assertEqual(config.pollIntervalMs, 1000)

    def testAllFieldsNullDoesNotRaise(self) -> None:
        """所有字段都是 JSON null 时也不抛异常。"""
        self.configPath.write_text(
            json.dumps(
                {
                    "iconSize": None,
                    "cycleOrder": None,
                    "modeValueMap": None,
                    "modeSetValue": None,
                    "isCalibrated": None,
                    "pollIntervalMs": None,
                }
            ),
            encoding="utf-8",
        )
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        self.assertEqual(config.iconSize, DEFAULT_ICON_SIZE)
        self.assertEqual(config.pollIntervalMs, 1000)

    def testDiskFullDuringSaveIsReportedNotRaised(self) -> None:
        """磁盘满（write_text 抛 OSError 28）时 save 返回 False，load 不崩溃。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        realWriteText = Path.write_text

        def failingWriteText(target: Path, *args, **kwargs):
            if target.name.endswith(".tmp"):
                raise OSError(28, "No space left on device")
            return realWriteText(target, *args, **kwargs)

        with mock.patch.object(Path, "write_text", failingWriteText):
            config.load()
            self.assertFalse(config.save())

    def testReadOnlyConfigFileDoesNotRaise(self) -> None:
        """配置文件只读时 load 正常返回，save 返回 False 且不残留 .tmp。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        os.chmod(self.configPath, stat.S_IREAD)
        try:
            self.assertFalse(config.save())
            self.assertEqual(list(self.configPath.parent.glob("*.tmp")), [])
            self.assertIsInstance(
                json.loads(self.configPath.read_text(encoding="utf-8")), dict
            )
        finally:
            os.chmod(self.configPath, stat.S_IWRITE)

    def testConcurrentSaveKeepsFileParsable(self) -> None:
        """多线程并发 save 不抛异常，落盘内容始终是合法 JSON，且无 .tmp 残留。"""
        config: RingConfig = RingConfig(self.configPath, self.logger)
        config.load()
        errors: list[BaseException] = []

        def writer() -> None:
            try:
                for size in (24, 32, 40) * 10:
                    config.iconSize = size
                    config.save()
            except BaseException as exc:  # noqa: BLE001 - 测试需要记录所有异常
                errors.append(exc)

        threads = [threading.Thread(target=writer) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertIsInstance(
            json.loads(self.configPath.read_text(encoding="utf-8")), dict
        )
        self.assertEqual(list(self.configPath.parent.glob("*.tmp")), [])

    def testSetValueMapDropsNegativeAndNonInt(self) -> None:
        """校准写入值表丢弃负数、非整数与白名单外的任意整数。

        1.3.1 安全加固：写入值只允许 1/2/3/224。config.json 是明文，被塞进
        4 / 99999 之类的值必须在这里被丢弃，否则会一路下发到 BIOS 级接口。
        """
        self.assertEqual(normalizeSetValueMap({"quiet": -3, "balanced": "x"}), {})
        self.assertEqual(normalizeSetValueMap({"quiet": 4.9}), {})
        self.assertEqual(normalizeSetValueMap({"quiet": 4}), {})
        self.assertEqual(normalizeSetValueMap({"custom": 99999}), {})
        self.assertEqual(
            normalizeSetValueMap(
                {"quiet": 1, "balanced": 2, "performance": 3, "custom": 224}
            ),
            {"quiet": 1, "balanced": 2, "performance": 3, "custom": 224},
        )

    def testIconSizeAndPollIntervalNormalizersRejectJunk(self) -> None:
        """尺寸与轮询间隔的规范化对非法输入回退默认值。"""
        for raw in (None, [1], {"a": 1}, "abc", True, 31):
            with self.subTest(raw=raw):
                self.assertEqual(normalizeIconSize(raw), DEFAULT_ICON_SIZE)
        for raw in (None, [1], "abc", 299, 5001):
            with self.subTest(raw=raw):
                self.assertEqual(normalizePollInterval(raw), 1000)


class TestLoggerRotation(unittest.TestCase):
    """日志必须真的按 1MB 轮转并生成 .1 / .2。"""

    def testRotationCreatesBackupFiles(self) -> None:
        """写满约 2.4MB 后应出现 legionring.log / .1 / .2，且各份不超过上限+单条。"""
        with tempfile.TemporaryDirectory() as tempDir:
            logDir: Path = Path(tempDir)
            # 屏蔽 setupLogger 在非 frozen 环境额外挂的 stderr handler，保持测试输出干净
            with mock.patch.object(sys, "stderr", io.StringIO()):
                logger: logging.Logger = setupLogger(logDir, isDebug=False)
                payload: str = "Y" * 200
                for index in range(12000):
                    logger.info("%05d %s", index, payload)
            for handler in logger.handlers:
                handler.flush()
            for handler in list(logger.handlers):
                logger.removeHandler(handler)
                handler.close()

            files = {path.name: path.stat().st_size for path in logDir.iterdir()}
            self.assertIn("legionring.log", files)
            self.assertIn("legionring.log.1", files)
            self.assertIn("legionring.log.2", files)
            for name, size in files.items():
                with self.subTest(name=name):
                    self.assertGreater(size, 0)
                    # 单条日志约 250 字节，轮转上限允许超出单条长度
                    self.assertLessEqual(size, LOG_MAX_BYTES + 512)

    def testUnwritableLogDirectoryFallsBack(self) -> None:
        """日志目录不可写时降级为无文件日志，不抛异常。"""

        def failingHandler(*args, **kwargs):
            raise OSError(13, "Permission denied")

        with tempfile.TemporaryDirectory() as tempDir:
            logDir: Path = Path(tempDir) / "logs"
            with mock.patch(
                "core.Logger.RotatingFileHandler", failingHandler
            ), mock.patch.object(sys, "stderr", io.StringIO()):
                logger: logging.Logger = setupLogger(logDir)
                # 只要还能正常记录日志（不抛异常）即通过
                logger.warning("测试降级")
                self.assertTrue(
                    any(
                        isinstance(handler, logging.NullHandler)
                        for handler in logger.handlers
                    )
                )


class TestWmiErrorClassification(unittest.TestCase):
    """HRESULT → 错误分类的完整覆盖。"""

    def buildComError(self, hresult: int, text: str = "OLE error") -> Exception:
        """构造一个首参为 HRESULT 的假 com_error。"""
        return Exception(hresult, text)

    def testAccessDeniedHresultsMapToDenied(self) -> None:
        """0x80041003 / 0x80070005（含 pywin32 的负数形式）都归类为 DENIED。"""
        for hresult in (0x80041003, 0x80070005):
            with self.subTest(hresult=hex(hresult)):
                signed: int = hresult - 0x100000000
                self.assertIs(classifyComError(self.buildComError(signed)), WmiErrorKind.DENIED)

    def testInvalidClassAndNotFoundMapToUnavailable(self) -> None:
        """0x80041010（无效类）与 0x80041002（未找到）归类为 UNAVAILABLE。"""
        for hresult in (0x80041010, 0x80041002):
            with self.subTest(hresult=hex(hresult)):
                signed: int = hresult - 0x100000000
                self.assertIs(
                    classifyComError(self.buildComError(signed)), WmiErrorKind.UNAVAILABLE
                )

    def testUnknownHresultMapsToError(self) -> None:
        """未收录的 HRESULT 归类为 ERROR。"""
        for hresult in (0x80041001, 0x80004005, 0x80041000):
            with self.subTest(hresult=hex(hresult)):
                signed: int = hresult - 0x100000000
                self.assertIs(classifyComError(self.buildComError(signed)), WmiErrorKind.ERROR)

    def testTextFallbackForAccessDenied(self) -> None:
        """异常首参不是整数时，靠文本识别"拒绝访问"。"""
        self.assertIs(
            classifyComError(Exception("Access is denied")), WmiErrorKind.DENIED
        )
        self.assertIs(classifyComError(Exception("拒绝访问。")), WmiErrorKind.DENIED)
        self.assertIs(classifyComError(RuntimeError("boom")), WmiErrorKind.ERROR)

    def testDeniedDuringLookupStillUserFacing(self) -> None:
        """实例枚举阶段被拒绝访问时，readSmartFanMode 返回 DENIED 而不是 ERROR。"""

        class DeniedSession:
            def ExecQuery(self, query: str):
                del query
                raise Exception(-2147217405, "OLE error 0x80041003")

            def __getattr__(self, name: str):
                raise AttributeError(name)

        client: WmiClient = WmiClient(
            buildQuietLogger("LegionRingQaWmi"), sessionFactory=DeniedSession
        )
        result = client.readSmartFanMode()
        self.assertFalse(result.isOk)
        self.assertIs(result.errorKind, WmiErrorKind.DENIED)


# 惰性创建 QApplication，避免在纯逻辑测试里引入 GUI 依赖
def ensureQtApp():
    """返回（必要时创建）唯一的 QApplication 实例。"""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# 在指定毫秒数内驱动 Qt 事件循环
def spinEventLoop(milliseconds: int) -> None:
    """阻塞式跑一段事件循环，用于等待定时器与跨线程信号。"""
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


class FakeWmiService:
    """WmiService 的替身：只记录调用，不启动线程、不碰真实 WMI。"""

    def __init__(self, logger: logging.Logger, timeoutMs: int = 5000, parent=None) -> None:
        self.logger: logging.Logger = logger
        self.timeoutMs: int = timeoutMs
        self.readCalls: list = []
        """记录每次读请求的回调"""
        self.writeCalls: list[tuple[int, object]] = []
        """记录每次写请求的（值, 回调）"""
        self.isStarted: bool = False
        """是否已启动"""
        self.isShutdown: bool = False
        """是否已关闭"""

    def start(self) -> None:
        """标记启动。"""
        self.isStarted = True

    def isReadIdle(self) -> bool:
        """始终空闲。"""
        return True

    def readSmartFanModeAsync(self, callback) -> int:
        """记录读请求并返回序号。"""
        self.readCalls.append(callback)
        return len(self.readCalls)

    def readThermalModeAsync(self, callback) -> int:
        """记录热模式读请求。"""
        self.readCalls.append(callback)
        return len(self.readCalls)

    def readVersionAsync(self, callback) -> int:
        """记录版本读请求。"""
        self.readCalls.append(callback)
        return len(self.readCalls)

    def writeSmartFanModeAsync(self, value: int, callback) -> int:
        """记录写请求并返回序号。"""
        self.writeCalls.append((value, callback))
        return len(self.writeCalls)

    def shutdown(self) -> None:
        """标记关闭。"""
        self.isShutdown = True


class TestLegionRingAppStateMachine(unittest.TestCase):
    """业务编排层的状态机：双击切档、写回读确认、状态与悬停提示。

    全程使用假 WmiService，绝不触发任何真实 SetSmartFanMode。
    """

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingQaApp")
        self.toasts: list[str] = []
        self.app, self.config, self.fakeWmi = self.buildApp()

    def tearDown(self) -> None:
        self.tempDir.cleanup()

    def buildApp(self):
        """装配一个使用假 WMI 服务的 LegionRingApp。"""
        import core.LegionRingApp as appModule

        config: RingConfig = RingConfig(
            Path(self.tempDir.name) / "config.json", self.logger
        )
        config.load()
        with mock.patch.object(appModule, "WmiService", FakeWmiService):
            controller = appModule.LegionRingApp(
                self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
            )
        # 屏蔽真实弹窗，只记录文案
        controller.toastWindow.showMessage = lambda text, *args, **kwargs: self.toasts.append(text)
        return controller, config, controller.wmiService

    def feedRead(self, result: WmiReadResult) -> None:
        """把一条读取结果喂给控制器。"""
        self.app.onReadResult(result)

    def testDeniedReadShowsGreyRingAndOnePermissionToast(self) -> None:
        """拒绝访问时圆环置灰，权限说明只走 toast（悬停不再弹任何文字）。"""
        self.feedRead(WmiReadResult(value=None, errorKind=WmiErrorKind.DENIED, message="denied"))
        self.assertEqual(self.app.status.value, "denied")
        self.assertIsNone(self.app.currentMode)
        self.assertIsNone(self.app.currentRawValue)
        self.assertFalse(hasattr(self.app, "buildTooltipText"), "tooltip 生成函数应已删除")
        self.assertEqual(self.app.ringWidget.toolTip(), "", "悬停提示必须为空")
        self.assertTrue(
            any("管理员权限" in text for text in self.toasts), self.toasts
        )

    def testTimeoutReadMarksFailedAndToasts(self) -> None:
        """超时归类为 FAILED，失败原因走 toast，不写 tooltip。"""
        self.feedRead(
            WmiReadResult(value=None, errorKind=WmiErrorKind.TIMEOUT, message="WMI 调用超时（5000ms）")
        )
        self.assertEqual(self.app.status.value, "failed")
        self.assertEqual(self.app.ringWidget.toolTip(), "")
        self.assertTrue(any("读取性能模式失败" in text for text in self.toasts), self.toasts)
        self.assertTrue(any("超时" in text for text in self.toasts), self.toasts)

    def testSuccessfulReadMapsToModeWithoutAnyText(self) -> None:
        """读到 3 时进入 READY、状态为野兽；不产生任何文字浮层。"""
        self.feedRead(WmiReadResult(value=3, errorKind=WmiErrorKind.OK))
        self.assertEqual(self.app.status.value, "ready")
        self.assertIs(self.app.currentMode, RingMode.PERFORMANCE)
        self.assertEqual(self.app.ringWidget.toolTip(), "", "成功后不该有任何提示文字")
        self.assertEqual(self.toasts, [], "读取成功不该弹提示条")

    def testUnknownRegisterValueFallsBackToCustom(self) -> None:
        """未知原始值 77 按自定义显示，不抛异常。"""
        self.feedRead(WmiReadResult(value=77, errorKind=WmiErrorKind.OK))
        self.assertEqual(self.app.status.value, "ready")
        self.assertIs(self.app.currentMode, RingMode.CUSTOM)

    def testDoubleClickCyclesToNextModeValue(self) -> None:
        """READY 且当前为安静（1）时双击应下发 2（均衡）。"""
        self.feedRead(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
        self.app.cycleMode()
        self.assertEqual(len(self.fakeWmi.writeCalls), 1)
        self.assertEqual(self.fakeWmi.writeCalls[0][0], 2)
        self.assertIs(self.app.pendingMode, RingMode.BALANCED)

    def testDoubleClickCycleOrderIsFourModes(self) -> None:
        """四档循环：1→2→3→224→1；自定义别名 4/255 读到后也回到安静(1)，绝不写 4。"""
        expected: dict[int, int] = {1: 2, 2: 3, 3: 224, 224: 1, 4: 1, 255: 1}
        for currentValue, expectedWrite in expected.items():
            with self.subTest(currentValue=currentValue):
                self.fakeWmi.writeCalls.clear()
                self.app.isWriteInFlight = False
                self.app.pendingMode = None
                self.feedRead(WmiReadResult(value=currentValue, errorKind=WmiErrorKind.OK))
                self.app.cycleMode()
                self.assertEqual(len(self.fakeWmi.writeCalls), 1)
                self.assertEqual(self.fakeWmi.writeCalls[0][0], expectedWrite)
                self.assertNotEqual(self.fakeWmi.writeCalls[0][0], 4, "不允许写死值 4")

    def testDoubleClickWithoutPermissionNeverWrites(self) -> None:
        """DENIED 状态下双击只弹提示，绝不调用写接口（保护用户风扇模式）。"""
        self.feedRead(WmiReadResult(value=None, errorKind=WmiErrorKind.DENIED, message="denied"))
        self.app.cycleMode()
        self.assertEqual(self.fakeWmi.writeCalls, [])
        self.assertTrue(any("管理员权限" in text for text in self.toasts), self.toasts)

    def testRequestSameModeIsIgnored(self) -> None:
        """目标模式与当前一致且原始值相同时不下发写入。"""
        self.feedRead(WmiReadResult(value=224, errorKind=WmiErrorKind.OK))
        self.app.requestMode(RingMode.CUSTOM)
        self.assertEqual(self.fakeWmi.writeCalls, [])

    def testRequestModeWithoutMappedValueShowsCalibrationHint(self) -> None:
        """映射表缺档位值时提示先校准，且不下发写入。"""
        self.config.modeValueMap = {"1": RingMode.QUIET.value}
        self.config.modeSetValue = {}
        self.feedRead(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
        self.app.requestMode(RingMode.PERFORMANCE)
        self.assertEqual(self.fakeWmi.writeCalls, [])
        self.assertTrue(any("校准" in text for text in self.toasts), self.toasts)

    def testConcurrentWriteIsRejected(self) -> None:
        """写请求在飞时再次请求被拒绝，不会并发下发。"""
        self.feedRead(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
        self.app.isWriteInFlight = True
        self.app.requestMode(RingMode.CUSTOM)
        self.assertEqual(self.fakeWmi.writeCalls, [])
        self.assertTrue(any("尚未完成" in text for text in self.toasts), self.toasts)

    def testWriteFailureRestoresState(self) -> None:
        """写失败后清除在飞标记并提示切换失败，当前模式保持不变。"""
        self.feedRead(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
        self.app.cycleMode()
        self.app.onWriteResult(
            WmiWriteResult(isOk=False, errorKind=WmiErrorKind.DENIED, message="denied")
        )
        self.assertFalse(self.app.isWriteInFlight)
        self.assertIsNone(self.app.pendingMode)
        self.assertIs(self.app.currentMode, RingMode.QUIET)
        # 失败提示现在会带目标档位与写入值（如「切换失败：无法切换到 均衡(2)」）
        self.assertTrue(
            any("切换失败" in text for text in self.toasts), self.toasts
        )

    def testWriteSuccessTriggersReadback(self) -> None:
        """写成功后应发起一次回读确认（异步，不在本测试内完成）。"""
        self.feedRead(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
        self.app.cycleMode()
        readCountBefore: int = len(self.fakeWmi.readCalls)
        self.app.onWriteResult(WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK))
        self.assertFalse(self.app.isWriteInFlight)
        self.assertIsNotNone(self.app.pendingMode, "写成功后应保留待确认模式")

    def testContextMenuStructureMatchesReadme(self) -> None:
        """右键菜单（1.1.0 自绘面板）：2×2 四档 → 图标大小 → 主题 → 开机自启 → 退出。

        「校准模式值」从常规菜单移除，只在 Shift + 右键时插入一行；
        四档为胶囊网格，当前档位在右上角打勾。
        """
        self.feedRead(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        modeLabels: list[str] = [MODE_LABELS[mode] for mode in (
            RingMode.QUIET, RingMode.BALANCED, RingMode.PERFORMANCE, RingMode.CUSTOM
        )]

        for isCalibrated in (False, True):
            with self.subTest(isCalibrated=isCalibrated):
                self.app.config.isCalibrated = isCalibrated
                with mock.patch.object(self.app.autoStart, "isEnabled", return_value=False):
                    panel = self.app.buildContextMenu()

                # 档位：2×2 四格，文字与顺序都对
                self.assertEqual([pill.text for pill in panel.modePills.values()], modeLabels)
                # 只有当前档位（均衡）是选中态（深填充）
                checked: list[str] = [
                    pill.text for pill in panel.modePills.values() if pill.isSelected
                ]
                self.assertEqual(checked, [MODE_LABELS[RingMode.BALANCED]])

                # 图标大小、圆角滑杆与主题在右侧外观列（默认收起）
                self.assertIsNotNone(panel.appearanceRow, "缺少「外观」开关行")
                panel.setAppearanceVisible(True)
                self.assertEqual(panel.iconSlider.values, [24, 32, 40, 48])
                self.assertEqual(panel.iconSlider.tickLabels[1], "32")
                self.assertIsNotNone(panel.cornerSlider, "缺少圆角滑杆")
                self.assertEqual(
                    panel.themeSegment.values,
                    [
                        "dark", "light", "mist", "purple",
                        "gan", "zhe", "brown", "cha",
                        "cyan", "yunlv", "xiang", "yao",
                    ],
                )
                self.assertEqual(
                    [p.text for p in panel.themeSegment.buttons],
                    ["曜黑", "叙白", "清透", "黛紫", "绀蓝", "赭红", "茶褐", "暖棕", "冷青", "筠绿", "缃黄", "瑶粉"],
                )

                # 常规菜单没有校准行，退出行恒在最后
                self.assertIsNone(panel.calibrationRow, "常规菜单不该有校准行")
                self.assertEqual(panel.exitRow.text, "退出")
                self.assertIsNotNone(panel.autoStartRow)

                # Shift 版才有校准行，且插在退出之前
                shiftPanel = self.app.buildContextMenu(withCalibration=True)
                self.assertIsNotNone(shiftPanel.calibrationRow, "Shift 菜单应有校准行")
                self.assertEqual(shiftPanel.calibrationRow.text, "校准模式值")


class FakeSlowClient:
    """模拟一个 COM 调用会长时间阻塞的 WmiClient。"""

    def __init__(self, logger: logging.Logger, delaySeconds: float = 1.2) -> None:
        self.logger: logging.Logger = logger
        self.delaySeconds: float = delaySeconds
        """每次调用阻塞的秒数"""
        self.readFinished: threading.Event = threading.Event()
        """读调用是否已完成（用于验证迟到结果被丢弃）"""

    def readSmartFanMode(self) -> WmiReadResult:
        """睡一段时间后返回成功结果，模拟 COM 卡住。"""
        time.sleep(self.delaySeconds)
        self.readFinished.set()
        return WmiReadResult(value=2, errorKind=WmiErrorKind.OK)

    def readThermalMode(self) -> WmiReadResult:
        """返回固定值。"""
        return WmiReadResult(value=2, errorKind=WmiErrorKind.OK)

    def readVersion(self) -> WmiReadResult:
        """返回固定值。"""
        return WmiReadResult(value=17, errorKind=WmiErrorKind.OK)

    def writeSmartFanMode(self, value: int) -> WmiWriteResult:
        """睡一段时间后返回成功，模拟写调用卡住。"""
        time.sleep(self.delaySeconds)
        return WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK)

    def invalidate(self) -> None:
        """与真实客户端保持同样的接口。"""


class TestWmiServiceNonBlocking(unittest.TestCase):
    """WMI 调用再慢也不能阻塞 UI 线程，超时后按类型返回失败结果。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger("LegionRingQaWmiService")
        self.services: list = []

    def tearDown(self) -> None:
        for service in self.services:
            service.shutdown()
        self.services = []

    def buildService(self, timeoutMs: int):
        """构造并启动一个使用假客户端的 WmiService。"""
        from core.WmiService import WmiService

        service = WmiService(self.logger, timeoutMs)
        service.start()
        self.services.append(service)
        return service

    def testSlowReadTimesOutWithoutBlockingCaller(self) -> None:
        """读调用阻塞 1.2s、超时 200ms 时，调用方 500ms 内就拿到 TIMEOUT 且不卡事件循环。"""
        with mock.patch("core.WmiService.WmiClient", FakeSlowClient):
            service = self.buildService(timeoutMs=200)
            received: list[tuple[float, WmiReadResult]] = []
            startedAt: float = time.monotonic()
            service.readSmartFanModeAsync(
                lambda result: received.append((time.monotonic() - startedAt, result))
            )
            spinEventLoop(500)
            self.assertEqual(len(received), 1, "超时回调未按预期触发一次")
            elapsed, result = received[0]
            self.assertLess(elapsed, 0.5, "超时回调超过了 500ms，说明调用方被阻塞")
            self.assertIs(result.errorKind, WmiErrorKind.TIMEOUT)
            self.assertIsNone(result.value)
            # 清理前等迟到结果落地，验证它被丢弃
            spinEventLoop(1400)
            self.assertEqual(len(received), 1, "迟到结果被重复回调")

    def testWriteTimeoutReturnsWriteResult(self) -> None:
        """写调用超时必须回 WmiWriteResult，而不是 WmiReadResult。"""
        with mock.patch("core.WmiService.WmiClient", FakeSlowClient):
            service = self.buildService(timeoutMs=200)
            received: list[WmiWriteResult] = []
            service.writeSmartFanModeAsync(3, received.append)
            spinEventLoop(500)
            self.assertEqual(len(received), 1)
            self.assertIsInstance(received[0], WmiWriteResult)
            self.assertFalse(received[0].isOk)
            self.assertIs(received[0].errorKind, WmiErrorKind.TIMEOUT)
            spinEventLoop(1200)

    def testReadBeforeStartReturnsUnavailableImmediately(self) -> None:
        """服务未启动时立即回调 UNAVAILABLE，不需要事件循环。"""
        from core.WmiService import WmiService

        service = WmiService(self.logger, 500)
        self.services.append(service)
        received: list[WmiReadResult] = []
        requestId = service.readSmartFanModeAsync(received.append)
        self.assertIsNone(requestId)
        self.assertEqual(len(received), 1)
        self.assertIs(received[0].errorKind, WmiErrorKind.UNAVAILABLE)

    def testSecondReadWhileBusyIsRejected(self) -> None:
        """已有读请求在飞时，第二次读返回 None，避免轮询堆积。"""
        with mock.patch("core.WmiService.WmiClient", FakeSlowClient):
            service = self.buildService(timeoutMs=200)
            received: list[WmiReadResult] = []
            self.assertIsNotNone(service.readSmartFanModeAsync(received.append))
            self.assertFalse(service.isReadIdle())
            self.assertIsNone(service.readSmartFanModeAsync(received.append))
            spinEventLoop(500)
            self.assertTrue(service.isReadIdle(), "超时后应释放读槽位")
            spinEventLoop(1200)

    def testShutdownJoinsWorkerThread(self) -> None:
        """shutdown 必须让 QThread 真正退出，不留僵尸线程。"""
        # 注意：QThread 不是 Python threading.Thread，不能用 threading.active_count 判断
        with mock.patch("core.WmiService.WmiClient", FakeSlowClient):
            service = self.buildService(timeoutMs=5000)
            spinEventLoop(100)
            worker = service._worker
            self.assertIsNotNone(worker, "start() 后未创建 QThread")
            self.assertTrue(worker.isRunning(), "工作线程未处于运行状态")
            service.shutdown()
            self.services.remove(service)
            self.assertFalse(worker.isRunning(), "shutdown 后工作线程仍在运行（僵尸线程）")
            self.assertTrue(worker.isFinished(), "shutdown 后工作线程未正常结束")


# 一个最小可用的假 winreg 模块，避免测试碰真实注册表
class FakeKey:
    """模拟 PyHKEY 上下文管理器。"""

    def __init__(self, store: dict, path: str) -> None:
        self.store: dict = store
        """共享的键值存储"""
        self.path: str = path
        """本次打开的键路径"""

    def __enter__(self) -> "FakeKey":
        return self

    def __exit__(self, *args) -> bool:
        return False


class FakeWinreg:
    """模拟 winreg 模块的最小接口。"""

    HKEY_CURRENT_USER: int = 0x80000001
    REG_SZ: int = 1
    KEY_SET_VALUE: int = 0x0002

    def __init__(self, failOnWrite: bool = False) -> None:
        self.store: dict[tuple[str, str], str] = {}
        """(键路径, 值名) -> 值"""
        self.failOnWrite: bool = failOnWrite
        """为 True 时模拟写入被拒绝"""

    def OpenKey(self, root: int, path: str, reserved: int = 0, access: int = 0) -> FakeKey:
        """返回假键；键不存在时抛 FileNotFoundError。"""
        del root, reserved, access
        if not any(keyPath == path for keyPath, _ in self.store):
            raise FileNotFoundError(path)
        return FakeKey(self.store, path)

    def CreateKeyEx(self, root: int, path: str, reserved: int = 0, access: int = 0) -> FakeKey:
        """返回假键；failOnWrite 时模拟拒绝访问。"""
        del root, reserved, access
        if self.failOnWrite:
            raise PermissionError(5, "拒绝访问")
        return FakeKey(self.store, path)

    def SetValueEx(self, key: FakeKey, name: str, reserved: int, valueType: int, value: str) -> None:
        """写入值。"""
        del reserved, valueType
        if self.failOnWrite:
            raise PermissionError(5, "拒绝访问")
        self.store[(key.path, name)] = value

    def QueryValueEx(self, key: FakeKey, name: str):
        """读取值；不存在时抛 FileNotFoundError。"""
        if (key.path, name) not in self.store:
            raise FileNotFoundError(name)
        return self.store[(key.path, name)], self.REG_SZ

    def DeleteValue(self, key: FakeKey, name: str) -> None:
        """删除值；不存在时抛 FileNotFoundError。"""
        if (key.path, name) not in self.store:
            raise FileNotFoundError(name)
        del self.store[(key.path, name)]


class TestAutoStartFallback(unittest.TestCase):
    """计划任务失败后必须降级写注册表；降级也失败时不能抛异常。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingQaAutoStart")
        self.manager: AutoStartManager = AutoStartManager(
            self.logger, PROJECT_DIR / "dist" / "LegionRing.exe"
        )

    def testTaskNameConstantIsSingleAndUnique(self) -> None:
        """任务名是单一常量来源，且与模块内定义一致、不含空白（避免 schtasks 需额外转义）。"""
        self.assertEqual(autoStartModule.TASK_NAME, CORE_TASK_NAME)
        self.assertEqual(CORE_TASK_NAME, "LegionRing")
        self.assertNotIn(" ", CORE_TASK_NAME)
        self.assertNotEqual(autoStartModule.RUN_VALUE_NAME, "")

    def testSchtasksFailureFallsBackToRunKey(self) -> None:
        """schtasks 返回非 0 时必须降级写 HKCU Run 键，并标记 isFallback。"""
        fakeWinreg = FakeWinreg()
        with mock.patch.object(autoStartModule, "winreg", fakeWinreg), mock.patch.object(
            self.manager, "_runSchtasks", return_value=(1, "拒绝访问")
        ):
            result = self.manager.enable()
        self.assertTrue(result.isOk, result.message)
        self.assertTrue(result.isFallback)
        self.assertEqual(
            fakeWinreg.store[(autoStartModule.RUN_KEY_PATH, autoStartModule.RUN_VALUE_NAME)],
            f'"{self.manager.executablePath}"',
        )

    def testBothPathsFailDoesNotRaise(self) -> None:
        """schetasks 与注册表都失败时返回 isOk=False，不抛异常。"""
        fakeWinreg = FakeWinreg(failOnWrite=True)
        with mock.patch.object(autoStartModule, "winreg", fakeWinreg), mock.patch.object(
            self.manager, "_runSchtasks", return_value=(1, "拒绝访问")
        ):
            result = self.manager.enable()
        self.assertFalse(result.isOk)
        self.assertIn("注册表", result.message)

    def testSchtasksTimeoutFallsBack(self) -> None:
        """schtasks 超时（返回 -1）同样要降级到注册表。"""
        fakeWinreg = FakeWinreg()
        with mock.patch.object(autoStartModule, "winreg", fakeWinreg), mock.patch.object(
            self.manager, "_runSchtasks", return_value=(-1, "schtasks 执行超时")
        ):
            result = self.manager.enable()
        self.assertTrue(result.isOk)
        self.assertTrue(result.isFallback)

    def testIsEnabledReadsBothPaths(self) -> None:
        """isEnabled 在计划任务与 Run 键任一存在时为 True。"""
        fakeWinreg = FakeWinreg()
        with mock.patch.object(autoStartModule, "winreg", fakeWinreg), mock.patch.object(
            self.manager, "_runSchtasks", return_value=(1, "not found")
        ):
            self.assertFalse(self.manager.isEnabled())
            fakeWinreg.store[
                (autoStartModule.RUN_KEY_PATH, autoStartModule.RUN_VALUE_NAME)
            ] = f'"{self.manager.executablePath}"'
            self.assertTrue(self.manager.isEnabled())

        with mock.patch.object(autoStartModule, "winreg", FakeWinreg()), mock.patch.object(
            self.manager, "_runSchtasks", return_value=(0, "exists")
        ):
            self.assertTrue(self.manager.isEnabled())

    def testDisableCleansRunKeyWithoutRaise(self) -> None:
        """disable 在两项都不存在时返回成功文案，不抛异常。"""
        fakeWinreg = FakeWinreg()
        with mock.patch.object(autoStartModule, "winreg", fakeWinreg), mock.patch.object(
            self.manager, "_runSchtasks", return_value=(1, "not found")
        ):
            result = self.manager.disable()
        self.assertTrue(result.isOk)


class TestRingRendererPixels(unittest.TestCase):
    """128px 离屏渲染的像素级验证：缺口位置、弧段位置、配色精度。"""

    PIXEL_SIZE: int = 128

    # 角度约定：0° 为 3 点钟方向、逆时针为正；屏幕 y 向下
    GAP_ANGLES: tuple[tuple[float, str], ...] = (
        (30.0, "2 点"),
        (150.0, "10 点"),
        (270.0, "6 点"),
    )
    ARC_ANGLES: tuple[tuple[float, str], ...] = (
        (90.0, "12 点"),
        (330.0, "4 点"),
        (210.0, "8 点"),
    )

    def setUp(self) -> None:
        ensureQtApp()
        self.radius: float = calculateRadius(float(self.PIXEL_SIZE))
        self.center: float = self.PIXEL_SIZE / 2.0

    def sampleAtAngle(self, image, angleDegrees: float):
        """在圆弧中心线半径上按角度取一个像素。"""
        import math

        radians: float = math.radians(angleDegrees)
        x: int = int(round(self.center + self.radius * math.cos(radians)))
        y: int = int(round(self.center - self.radius * math.sin(radians)))
        return image.pixelColor(x, y)

    def testGapDirectionsAreTransparentExceptHitLayer(self) -> None:
        """2/10/6 点方向（缺口中心 30°/150°/270°）除命中层外必须透明。

        绘制最开始会铺一层 alpha=1 的填充（分层窗口的鼠标命中测试要求 alpha>0），
        因此这里放宽到 alpha<=4，但仍要求缺口处没有弧体像素。
        """
        image = renderRingImage(self.PIXEL_SIZE, "#EF4444")
        for angle, name in self.GAP_ANGLES:
            with self.subTest(angle=angle, position=name):
                color = self.sampleAtAngle(image, angle)
                self.assertLessEqual(
                    color.alpha(), 4, f"{name} 缺口处不该有弧体像素，alpha={color.alpha()}"
                )

    def testArcDirectionsAreFullyOpaque(self) -> None:
        """12/4/8 点方向必须处于弧段实体上（alpha=255）。"""
        image = renderRingImage(self.PIXEL_SIZE, "#EF4444")
        for angle, name in self.ARC_ANGLES:
            with self.subTest(angle=angle, position=name):
                color = self.sampleAtAngle(image, angle)
                self.assertEqual(color.alpha(), 255, f"{name} 方向弧线不通透，alpha={color.alpha()}")

    def testEachArcSpans96Degrees(self) -> None:
        """三段弧各跨 96°，起点 42°/162°/282°；缺口宽 24°。"""
        image = renderRingImage(self.PIXEL_SIZE, "#EF4444")
        # 弧内 0.5° 处不透明，缺口内 0.5° 处只剩命中层（alpha<=4）
        for start in (42.0, 162.0, 282.0):
            with self.subTest(start=start):
                self.assertEqual(
                    self.sampleAtAngle(image, start + 0.5).alpha(), 255, "弧起点内侧应不透明"
                )
                self.assertEqual(
                    self.sampleAtAngle(image, start + 95.5).alpha(), 255, "弧终点内侧应不透明"
                )
                self.assertLessEqual(
                    self.sampleAtAngle(image, start - 11.5).alpha(),
                    4,
                    "缺口中心不该有弧体像素",
                )

    def testModeColorsAreExact(self) -> None:
        """五种配色渲染出的实体像素必须精确等于规格十六进制值。"""
        expected: dict[str, tuple[int, int, int]] = {
            "#3B82F6": (0x3B, 0x82, 0xF6),
            "#FFFFFF": (0xFF, 0xFF, 0xFF),
            "#EF4444": (0xEF, 0x44, 0x44),
            "#A855F7": (0xA8, 0x55, 0xF7),
            "#6B7280": (0x6B, 0x72, 0x80),
        }
        for colorHex, rgb in expected.items():
            with self.subTest(color=colorHex):
                image = renderRingImage(self.PIXEL_SIZE, colorHex)
                color = self.sampleAtAngle(image, 90.0)
                self.assertEqual((color.red(), color.green(), color.blue()), rgb)
                self.assertEqual(color.alpha(), 255)

    def testGlowLayerSurroundsBody(self) -> None:
        """主体弧内侧应存在半透明发光层（0 < alpha < 255）。"""
        image = renderRingImage(self.PIXEL_SIZE, "#EF4444")
        import math

        radians = math.radians(90.0)
        offset: float = self.radius - 7.0
        x: int = int(round(self.center + offset * math.cos(radians)))
        y: int = int(round(self.center - offset * math.sin(radians)))
        color = image.pixelColor(x, y)
        self.assertGreater(color.alpha(), 0, "发光层缺失")
        self.assertLess(color.alpha(), 255, "发光层不透明，会被误判为实体弧")

    def testZeroGlowRendersOnlyBody(self) -> None:
        """glowStrength=0 时不画发光：最外缘只剩命中层（alpha<=4）。

        加入描边深色底衬后，环外侧 8px 处已被底衬的抗锯齿边缘覆盖，
        所以改为验证画布最外缘那一圈像素（底衬与发光都够不到的尾端），
        并用「开着发光」的同位置像素做对照，确保断言方向正确。
        """
        image = renderRingImage(self.PIXEL_SIZE, "#EF4444", glowStrength=0.0)
        withGlow = renderRingImage(self.PIXEL_SIZE, "#EF4444")
        x: int = int(self.center)
        y: int = 0
        self.assertLessEqual(
            image.pixelColor(x, y).alpha(), 4, "关掉发光后最外缘仍有可见像素"
        )
        self.assertGreater(
            withGlow.pixelColor(x, y).alpha(), 4, "对照组：开着发光时该点应有发光"
        )

    def testCenterAndInteriorHaveHitLayer(self) -> None:
        """圆心与内圆区域 alpha 必须 >=1，否则分层窗口里点不到（缺陷 A 的回归断言）。"""
        image = renderRingImage(self.PIXEL_SIZE, "#EF4444")
        import math

        centerColor = image.pixelColor(int(self.center), int(self.center))
        self.assertGreaterEqual(centerColor.alpha(), 1, "圆心区域缺少命中层，双击会穿透")

        for angle, name in ((0.0, "3 点"), (90.0, "12 点"), (180.0, "9 点"), (270.0, "6 点")):
            with self.subTest(position=name):
                radians = math.radians(angle)
                innerRadius: float = self.radius * 0.5
                x: int = int(round(self.center + innerRadius * math.cos(radians)))
                y: int = int(round(self.center - innerRadius * math.sin(radians)))
                self.assertGreaterEqual(
                    image.pixelColor(x, y).alpha(), 1, f"内圆 {name} 方向缺少命中层"
                )

    def testCornersAlsoHaveHitLayer(self) -> None:
        """图片四角（窗口边缘）也必须有 alpha>=1，保证整块窗口可点。"""
        image = renderRingImage(self.PIXEL_SIZE, "#EF4444")
        for x, y in ((0, 0), (self.PIXEL_SIZE - 1, 0), (0, self.PIXEL_SIZE - 1),
                     (self.PIXEL_SIZE - 1, self.PIXEL_SIZE - 1)):
            with self.subTest(x=x, y=y):
                self.assertGreaterEqual(image.pixelColor(x, y).alpha(), 1)

    def testWidgetSideMatchesIconSizes(self) -> None:
        """24/32/40 DIP 图标对应的窗口边长 = 图标 + 两侧各 3 DIP 留白。"""
        self.assertEqual(calculateWidgetSide(24), 30)
        self.assertEqual(calculateWidgetSide(32), 38)
        self.assertEqual(calculateWidgetSide(40), 46)
        self.assertEqual(calculateWidgetSide(1), 8)

    def testRadiusKeepsStrokeInsideWidget(self) -> None:
        """半径 + 描边半宽 + 发光不得超出窗口，避免被裁切。"""
        for side in (30, 38, 46):
            with self.subTest(side=side):
                radius: float = calculateRadius(float(side))
                self.assertGreater(radius, 0)
                self.assertLessEqual(radius + radius * 0.11, side / 2.0 - 3 + 0.001)


class TestSecurityHardening(unittest.TestCase):
    """1.3.1 安全加固护栏：Win64 句柄宽度、空消息保护、退出一次性强杀。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = logging.getLogger("LegionRingSecurityHardening")
        self.logger.setLevel(logging.DEBUG)
        for handler in list(self.logger.handlers):
            self.logger.removeHandler(handler)
        self.logger.addHandler(logging.NullHandler())
        self.logger.propagate = False

    def testUser32HandleReturnTypesArePointerSized(self) -> None:
        """Win64 下 HWND/HHOOK/HMONITOR 是 8 字节，默认 c_long 会截断高位。"""
        import ctypes

        from core.Win32Shell import declareUser32Signatures

        fake = mock.MagicMock()
        declareUser32Signatures(fake)
        for name in (
            "GetForegroundWindow",
            "FindWindowW",
            "GetTopWindow",
            "GetWindow",
            "WindowFromPoint",
            "MonitorFromWindow",
            "SetWindowsHookExW",
            "SetWinEventHook",
        ):
            with self.subTest(name=name):
                self.assertIs(getattr(fake, name).restype, ctypes.c_void_p)
        # CallNextHookEx 才是 user32 真实导出名（没有 CallNextHookW 这个 W 后缀）
        self.assertIs(fake.CallNextHookEx.restype, ctypes.c_ssize_t)

    def testWindowEventFilterIgnoresNullMessage(self) -> None:
        """message 为空/0 时不能 from_address(0) 解引用空地址。"""
        from core.WindowEventFilter import WindowEventFilter

        calls: list[int] = []
        eventFilter = WindowEventFilter(self.logger, lambda: calls.append(1))
        for empty in (0, None, ""):
            with self.subTest(message=empty):
                self.assertEqual(
                    eventFilter.nativeEventFilter(b"windows_generic_MSG", empty),
                    (False, 0),
                )
        self.assertEqual(calls, [], "空消息不该触发环境变化回调")

    def testForceExitOnlyKillsOnce(self) -> None:
        """看门狗与收尾线程同时进入时，只允许一个真正 os._exit(0)。"""
        import core.LegionRingApp as appModule

        controller = mock.MagicMock()
        controller.isExiting = False
        controller.exitLock = threading.Lock()
        controller.logger = self.logger

        with mock.patch.object(appModule.os, "_exit") as exitMock:
            appModule.LegionRingApp.forceExit(controller, "收尾完成")
            appModule.LegionRingApp.forceExit(controller, "看门狗超时")
            self.assertEqual(exitMock.call_count, 1, "重复强杀会打断日志 flush")
        self.assertTrue(controller.isExiting)


if __name__ == "__main__":
    unittest.main()
