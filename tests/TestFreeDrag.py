"""自由拖动（v1.0.0）：Shift+左键拖动、开关联动、关闸复位与配置持久化。

设计约定：
    - 只有「自由拖动开启」且「按住 Shift」同时成立时左键才能拖动；
    - 关掉开关立即吸附回任务栏并清空坐标，语义是「回到初始位置」；
    - 拖动与双击共用左键通道：**松开 Shift 即拖动结束**（位置就地锁定），
      拖动结束后不设任何冷却，紧接着的双击必须能切档；按住 Shift 的双击不切档。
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

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import core.RingWidget as ringWidgetModule  # noqa: E402 - 供 patch isShiftPressed 使用
from core.Config import RingConfig, normalizeCoordinate  # noqa: E402
from core.ModeModel import RingMode  # noqa: E402
from core.RingWidget import DRAG_THRESHOLD_DIP, RingWidget  # noqa: E402
from core.TaskbarGeometry import calculateRingRect, clampRect  # noqa: E402
from core.WmiControl import WmiErrorKind, WmiReadResult, WmiWriteResult  # noqa: E402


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


def ensureQtApp():
    """返回（必要时创建）唯一的 QApplication。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def makeMouseEvent(x: int, y: int, button=None):
    """构造只关心按下点/全局坐标的假鼠标事件。"""
    event = mock.MagicMock()
    event.button.return_value = Qt.MouseButton.LeftButton if button is None else button
    event.globalPosition.return_value.toPoint.return_value = QPoint(int(x), int(y))
    return event


def patchModifiers(modifiers):
    """把 Shift 键状态固定成给定修饰键。

    拖动判定改读 Win32 实时键状态（core.RingWidget.isShiftPressed），
    不再依赖 QApplication.keyboardModifiers 的缓存值，所以这里 patch 那个函数。
    """
    isShift: bool = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
    return mock.patch.object(ringWidgetModule, "isShiftPressed", return_value=isShift)


def makeRealReleaseEvent(globalX: int, globalY: int) -> QMouseEvent:
    """构造真实的左键松开事件。

    非拖动路径会落到 QWidget.mouseReleaseEvent，基类只接受真 QMouseEvent，
    用 MagicMock 会 TypeError，所以这里必须用真事件。
    """
    return QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        QPointF(10.0, 10.0),
        QPointF(float(globalX), float(globalY)),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


class FakeWmiService:
    """假 WmiService：只满足装配需要，不做任何真实调用。"""

    def __init__(self, logger: logging.Logger, timeoutMs: int = 5000, parent=None) -> None:
        del timeoutMs, parent
        self.logger: logging.Logger = logger

    def start(self) -> None:
        """无需启动。"""

    def isReadIdle(self) -> bool:
        """默认空闲。"""
        return True

    def readSmartFanModeAsync(self, callback):
        """空实现。"""
        return 1

    def readThermalModeAsync(self, callback):
        """空实现。"""
        return 1

    def readVersionAsync(self, callback):
        """空实现。"""
        return 1

    def writeSmartFanModeAsync(self, value, callback):
        """空实现。"""
        del value, callback
        return 1

    def shutdown(self) -> None:
        """空实现。"""


class TestNormalizeCoordinate(unittest.TestCase):
    """坐标校验函数。"""

    def testAcceptsIntAndNumericString(self) -> None:
        self.assertEqual(normalizeCoordinate(120), 120)
        self.assertEqual(normalizeCoordinate("120"), 120)
        self.assertEqual(normalizeCoordinate(-8), -8)

    def testRejectsNoneBoolAndGarbage(self) -> None:
        for raw in (None, True, False, "abc", object()):
            with self.subTest(raw=raw):
                self.assertIsNone(normalizeCoordinate(raw))

    def testRejectsOutOfRange(self) -> None:
        self.assertIsNone(normalizeCoordinate(-99999))
        self.assertIsNone(normalizeCoordinate(99999))


class TestConfigFreeDrag(unittest.TestCase):
    """config.json 的自由拖动字段。"""

    def setUp(self) -> None:
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingFreeDragCfg")
        self.configPath: Path = Path(self.tempDir.name) / "config.json"
        self.config: RingConfig = RingConfig(self.configPath, self.logger)
        self.config.load()

    def tearDown(self) -> None:
        self.tempDir.cleanup()

    def testDefaultsAreOffAndNoPosition(self) -> None:
        self.assertFalse(self.config.isFreeDragEnabled)
        self.assertIsNone(self.config.freeDragX)
        self.assertIsNone(self.config.freeDragY)

    def testToDictContainsFreeDragFields(self) -> None:
        payload: dict = self.config.toDict()
        self.assertIn("isFreeDragEnabled", payload)
        self.assertIn("freeDragX", payload)
        self.assertIn("freeDragY", payload)

    def testEnableAndPositionSurviveReload(self) -> None:
        self.assertTrue(self.config.setFreeDragEnabled(True))
        self.assertTrue(self.config.setFreeDragPosition(300, 260))
        reloaded: RingConfig = RingConfig(self.configPath, self.logger)
        reloaded.load()
        self.assertTrue(reloaded.isFreeDragEnabled)
        self.assertEqual((reloaded.freeDragX, reloaded.freeDragY), (300, 260))

    def testDisableKeepsPosition(self) -> None:
        """关闭＝锁定当前位置，坐标必须保留（2026-11-13 语义变更）。"""
        self.config.setFreeDragEnabled(True)
        self.config.setFreeDragPosition(300, 260)
        self.config.setFreeDragEnabled(False)
        self.assertFalse(self.config.isFreeDragEnabled)
        self.assertEqual(
            (self.config.freeDragX, self.config.freeDragY),
            (300, 260),
            "关掉开关不能清坐标，否则位置会跳回任务栏",
        )

    def testPositionIgnoredWhenDisabled(self) -> None:
        self.assertTrue(self.config.setFreeDragPosition(300, 260))
        self.assertIsNone(self.config.freeDragX)

    def testInvalidPositionRejectedWhenEnabled(self) -> None:
        self.config.setFreeDragEnabled(True)
        self.assertFalse(self.config.setFreeDragPosition(999999, 10))
        self.assertIsNone(self.config.freeDragX)

    def testLegacyConfigWithoutFieldsUsesDefaults(self) -> None:
        self.configPath.write_text('{"iconSize": 40}', encoding="utf-8")
        legacy: RingConfig = RingConfig(self.configPath, self.logger)
        legacy.load()
        self.assertFalse(legacy.isFreeDragEnabled)
        self.assertIsNone(legacy.freeDragX)
        self.assertEqual(legacy.iconSize, 40, "老配置其它字段不能被误伤")

    def testClearFreeDragPositionKeepsSwitchState(self) -> None:
        """启动复位只清坐标，不能顺带把开关关掉。"""
        self.config.setFreeDragEnabled(True)
        self.config.setFreeDragPosition(300, 260)
        self.assertTrue(self.config.clearFreeDragPosition())
        self.assertIsNone(self.config.freeDragX)
        self.assertIsNone(self.config.freeDragY)
        self.assertTrue(self.config.isFreeDragEnabled, "清坐标不该改动开关状态")

    def testClearWithoutPositionIsNoop(self) -> None:
        self.assertTrue(self.config.clearFreeDragPosition())
        self.assertIsNone(self.config.freeDragX)

    def testHalfPositionIsDropped(self) -> None:
        self.configPath.write_text(
            '{"isFreeDragEnabled": true, "freeDragX": 100}', encoding="utf-8"
        )
        cfg: RingConfig = RingConfig(self.configPath, self.logger)
        cfg.load()
        self.assertIsNone(cfg.freeDragX, "只有 X 没有 Y 时坐标应整体作废")
        self.assertIsNone(cfg.freeDragY)


class TestRingWidgetDrag(unittest.TestCase):
    """Shift+左键拖动的交互逻辑。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger("LegionRingFreeDragWidget")
        self.widget: RingWidget = RingWidget(32, self.logger)
        self.widget.move(100, 100)

    def tearDown(self) -> None:
        self.widget.hide()
        self.widget.deleteLater()

    def press(self, x: int, y: int) -> None:
        self.widget.mousePressEvent(makeMouseEvent(x, y))

    def moveTo(self, x: int, y: int) -> None:
        self.widget.mouseMoveEvent(makeMouseEvent(x, y))

    def release(self, x: int, y: int) -> None:
        self.widget.mouseReleaseEvent(makeMouseEvent(x, y))

    def testNotDraggableIgnoresShift(self) -> None:
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
        self.assertFalse(self.widget.isDraggingState)

    def testDraggableWithoutShiftDoesNotDrag(self) -> None:
        self.widget.setDraggable(True)
        with patchModifiers(Qt.KeyboardModifier.NoModifier):
            self.press(110, 110)
        self.assertFalse(self.widget.isDraggingState, "不按 Shift 时左键拖动必须无效")

    def testShiftPressStartsDragAndMovesWindow(self) -> None:
        self.widget.setDraggable(True)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.assertTrue(self.widget.isDraggingState)
            self.moveTo(150, 130)
            self.release(150, 130)
        # 按下点在窗口内的偏移是 (10, 10)，鼠标到 (150,130) 后窗口应落在 (140,120)
        self.assertEqual((self.widget.x(), self.widget.y()), (140, 120))

    def testBelowThresholdDoesNotMove(self) -> None:
        self.widget.setDraggable(True)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.moveTo(110 + DRAG_THRESHOLD_DIP - 1, 110)
        self.assertEqual((self.widget.x(), self.widget.y()), (100, 100))
        self.assertFalse(self.widget.didDrag, "阈值内位移不该算拖动")

    def testAboveThresholdMoves(self) -> None:
        self.widget.setDraggable(True)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.moveTo(110 + DRAG_THRESHOLD_DIP, 110)
        self.assertTrue(self.widget.didDrag)
        self.assertEqual(self.widget.x(), 100 + DRAG_THRESHOLD_DIP)

    def testDragFinishedEmittedOnlyWhenMoved(self) -> None:
        self.widget.setDraggable(True)
        received: list[QPoint] = []
        self.widget.dragFinished.connect(received.append)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.release(110, 110)
        self.assertEqual(received, [], "没移动不该上报位置")

        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.moveTo(160, 140)
            self.release(160, 140)
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0], QPoint(150, 130))

    def testShiftDoubleClickDoesNotCycleMode(self) -> None:
        self.widget.setDraggable(True)
        cycles: list[int] = []
        self.widget.modeCycleRequested.connect(lambda: cycles.append(1))
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.widget.mouseDoubleClickEvent(makeMouseEvent(110, 110))
        self.assertEqual(cycles, [], "Shift 已被拖动占用，不能拿去切档")

    def testDoubleClickRightAfterShiftReleaseCyclesMode(self) -> None:
        """松开 Shift 即拖动结束，紧接着的双击必须立刻能切档（互锁回归用例）。"""
        self.widget.setDraggable(True)
        cycles: list[int] = []
        self.widget.modeCycleRequested.connect(lambda: cycles.append(1))
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.moveTo(160, 140)
            self.release(160, 140)
        with patchModifiers(Qt.KeyboardModifier.NoModifier):
            self.widget.mouseDoubleClickEvent(makeMouseEvent(160, 140))
        self.assertEqual(len(cycles), 1, "Shift 已松开，双击必须能切档")

    def testDoubleClickAfterShiftReleaseWithoutLeftReleaseCycles(self) -> None:
        """Shift 先松、左键还按着时双击（左键松开后才双击），也必须能切档。"""
        self.widget.setDraggable(True)
        cycles: list[int] = []
        self.widget.modeCycleRequested.connect(lambda: cycles.append(1))
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.moveTo(160, 140)
        # Shift 松开 → 定时器判定拖动结束（左键可能还按着）
        with patchModifiers(Qt.KeyboardModifier.NoModifier):
            self.widget.checkShiftStillHeld()
            self.widget.mouseReleaseEvent(makeRealReleaseEvent(160, 140))
            self.widget.mouseDoubleClickEvent(makeMouseEvent(160, 140))
        self.assertEqual(len(cycles), 1)

    def testShiftReleaseEndsDragOnNextMove(self) -> None:
        """Shift 松开后的第一次移动只负责收尾，不能再挪窗口。"""
        self.widget.setDraggable(True)
        finished: list[QPoint] = []
        self.widget.dragFinished.connect(finished.append)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.moveTo(160, 140)
        self.assertEqual((self.widget.x(), self.widget.y()), (150, 130))
        with patchModifiers(Qt.KeyboardModifier.NoModifier):
            self.moveTo(220, 220)
        self.assertFalse(self.widget.isDraggingState, "Shift 松开后必须退出拖动状态")
        self.assertEqual(
            (self.widget.x(), self.widget.y()), (150, 130), "位置必须锁在 Shift 松开那一刻"
        )
        self.assertEqual(finished, [QPoint(150, 130)], "只上报一次锁定位置")

    def testShiftReleaseEndsDragByPollWithoutMouseMove(self) -> None:
        """鼠标不动、只松开 Shift：轮询也必须把拖动收尾并锁定位置。"""
        self.widget.setDraggable(True)
        finished: list[QPoint] = []
        self.widget.dragFinished.connect(finished.append)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.moveTo(160, 140)
        self.assertTrue(self.widget.shiftPollTimer.isActive(), "拖动中轮询定时器必须运行")
        with patchModifiers(Qt.KeyboardModifier.NoModifier):
            self.widget.checkShiftStillHeld()
        self.assertFalse(self.widget.isDraggingState)
        self.assertFalse(self.widget.shiftPollTimer.isActive(), "拖动结束后定时器必须停")
        self.assertEqual((self.widget.x(), self.widget.y()), (150, 130))
        self.assertEqual(finished, [QPoint(150, 130)])

    def testReleaseAfterShiftEndedDragDoesNotReportTwice(self) -> None:
        """Shift 已结束拖动，随后松开左键不得再次上报位置。"""
        self.widget.setDraggable(True)
        finished: list[QPoint] = []
        self.widget.dragFinished.connect(finished.append)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.moveTo(160, 140)
        with patchModifiers(Qt.KeyboardModifier.NoModifier):
            self.widget.checkShiftStillHeld()
            self.widget.mouseReleaseEvent(makeRealReleaseEvent(200, 200))
        self.assertEqual(len(finished), 1, "位置只允许上报一次")

    def testDisablingDraggableEndsActiveDrag(self) -> None:
        """拖动过程中关掉自由拖动开关，必须收尾并上报位置。"""
        self.widget.setDraggable(True)
        finished: list[QPoint] = []
        self.widget.dragFinished.connect(finished.append)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.moveTo(160, 140)
        self.widget.setDraggable(False)
        self.assertFalse(self.widget.isDraggingState)
        self.assertFalse(self.widget.shiftPollTimer.isActive())
        self.assertEqual(finished, [QPoint(150, 130)])

    def testShiftOnlyPressWithoutMoveDoesNotReport(self) -> None:
        """按住 Shift 只点一下不移动：不算拖动，也不上报位置。"""
        self.widget.setDraggable(True)
        finished: list[QPoint] = []
        self.widget.dragFinished.connect(finished.append)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
            self.release(110, 110)
        self.assertEqual(finished, [], "没移动不该上报位置")
        self.assertFalse(self.widget.shiftPollTimer.isActive())

    def testNormalDoubleClickStillCycles(self) -> None:
        cycles: list[int] = []
        self.widget.modeCycleRequested.connect(lambda: cycles.append(1))
        with patchModifiers(Qt.KeyboardModifier.NoModifier):
            self.widget.mouseDoubleClickEvent(makeMouseEvent(110, 110))
        self.assertEqual(len(cycles), 1, "普通双击切档不能被拖动改动")

    def testCursorFollowsDraggableState(self) -> None:
        self.assertEqual(self.widget.cursor().shape(), Qt.CursorShape.ArrowCursor)
        self.widget.setDraggable(True)
        self.assertEqual(self.widget.cursor().shape(), Qt.CursorShape.OpenHandCursor)
        with patchModifiers(Qt.KeyboardModifier.ShiftModifier):
            self.press(110, 110)
        self.assertEqual(self.widget.cursor().shape(), Qt.CursorShape.ClosedHandCursor)
        self.widget.setDraggable(False)
        self.assertEqual(self.widget.cursor().shape(), Qt.CursorShape.ArrowCursor)


class TestResolveRingPosition(unittest.TestCase):
    """定位分支：关闭走任务栏吸附，开启走保存坐标并夹紧到工作区。"""

    def setUp(self) -> None:
        ensureQtApp()
        import core.LegionRingApp as appModule

        self.appModule = appModule
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingFreeDragApp")
        self.config: RingConfig = RingConfig(
            Path(self.tempDir.name) / "config.json", self.logger
        )
        self.config.load()
        with mock.patch.object(appModule, "WmiService", FakeWmiService):
            self.app = appModule.LegionRingApp(
                self.logger, self.config, PROJECT_DIR, PROJECT_DIR / "app.py"
            )
        self.app.autoStart.isEnabled = lambda: False

    def tearDown(self) -> None:
        self.app.isQuitting = True
        self.tempDir.cleanup()

    def buildScreen(self):
        """返回 1920×1080、任务栏 48 DIP 的假主屏。"""
        screen = mock.MagicMock()
        screen.geometry.return_value = QRect(0, 0, 1920, 1080)
        screen.availableGeometry.return_value = QRect(0, 0, 1920, 1032)
        screen.devicePixelRatio.return_value = 1.0
        return screen

    def resolve(self) -> tuple[int, int] | None:
        screen = self.buildScreen()
        with mock.patch.object(
            self.appModule.QGuiApplication, "primaryScreen", return_value=screen
        ), mock.patch.object(
            self.appModule, "readPrimaryTaskbarRectPhysical", return_value=None
        ):
            return self.app.resolveRingPosition()

    def testDockedUsesTaskbarLayout(self) -> None:
        self.app.isFreeDragEnabled = False
        position = self.resolve()
        side: int = self.app.ringWidget.width()
        expected = calculateRingRect((0, 0, 1920, 1080), (0, 0, 1920, 1032), None, side)
        self.assertEqual(position, (expected[0], expected[1]))

    def testFreeDragUsesSavedPosition(self) -> None:
        self.config.setFreeDragEnabled(True)
        self.config.setFreeDragPosition(500, 400)
        self.app.isFreeDragEnabled = True
        self.assertEqual(self.resolve(), (500, 400))

    def testFreeDragClampsIntoWorkArea(self) -> None:
        self.config.setFreeDragEnabled(True)
        self.config.setFreeDragPosition(5000, 5000)
        self.app.isFreeDragEnabled = True
        side: int = self.app.ringWidget.width()
        clamped = clampRect(5000, 5000, side, side, (0, 0, 1920, 1032))
        self.assertEqual(self.resolve(), (clamped[0], clamped[1]))

    def testDisableKeepsPositionAndDoesNotReposition(self) -> None:
        """关闭只锁位置：不清坐标、不重排，环原地不动。"""
        self.config.setFreeDragEnabled(True)
        self.config.setFreeDragPosition(500, 400)
        self.app.isFreeDragEnabled = True
        self.app.ringWidget.setDraggable(True)

        with mock.patch.object(self.app, "reposition") as repositionMock:
            self.app.onFreeDragToggled()

        self.assertFalse(self.app.isFreeDragEnabled)
        self.assertEqual(
            (self.config.freeDragX, self.config.freeDragY),
            (500, 400),
            "关掉开关不能清坐标",
        )
        self.assertFalse(self.app.ringWidget.isDraggable, "锁定后不能再拖")
        self.assertEqual(repositionMock.call_count, 0, "位置没变，不该重排")

    def testDragFinishedPersistsPosition(self) -> None:
        self.config.setFreeDragEnabled(True)
        self.app.isFreeDragEnabled = True
        self.app.onRingDragFinished(QPoint(300, 260))
        self.assertEqual((self.config.freeDragX, self.config.freeDragY), (300, 260))

    def testDragFinishedIgnoredWhenDisabled(self) -> None:
        self.app.isFreeDragEnabled = False
        self.app.onRingDragFinished(QPoint(300, 260))
        self.assertIsNone(self.config.freeDragX)

    def testRepositionSkippedWhileDragging(self) -> None:
        """拖动过程中定时器不能抢位置，否则松手时记录到的是被拽回后的坐标。"""
        self.config.setFreeDragEnabled(True)
        self.config.setFreeDragPosition(500, 400)
        self.app.isFreeDragEnabled = True
        self.app.ringWidget.move(700, 600)
        self.app.ringWidget.isDraggingState = True
        try:
            with mock.patch.object(
                self.app.mouseGuard, "ensureAlive", return_value=False
            ), mock.patch.object(
                self.app, "syncFullscreenVisibility", return_value=False
            ), mock.patch.object(
                self.app, "enforceRingTopmost"
            ) as topmostMock:
                self.app.reposition()
            self.assertEqual(
                (self.app.ringWidget.x(), self.app.ringWidget.y()),
                (700, 600),
                "拖动中被 reposition 抢了位置",
            )
            self.assertEqual(topmostMock.call_count, 0)
        finally:
            self.app.ringWidget.isDraggingState = False

    def repositionWithEnv(self) -> None:
        """在可控的屏幕环境下跑一次 reposition。"""
        screen = self.buildScreen()
        with mock.patch.object(
            self.app.mouseGuard, "ensureAlive", return_value=False
        ), mock.patch.object(
            self.app, "syncFullscreenVisibility", return_value=False
        ), mock.patch.object(
            self.appModule.QGuiApplication, "primaryScreen", return_value=screen
        ), mock.patch.object(
            self.appModule, "readPrimaryTaskbarRectPhysical", return_value=None
        ), mock.patch.object(
            self.app, "enforceRingTopmost"
        ):
            self.app.reposition()

    def buildVisibleMenu(self):
        """构造一个「已弹出」的菜单（离屏显示，不会真的弹窗）。"""
        panel = self.app.buildContextMenu()
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        panel.show()
        return panel

    def testToggleOffKeepsMenu(self) -> None:
        """关闭自由拖动只是锁定位置，环没动，菜单不该被收起。"""
        self.config.setFreeDragEnabled(True)
        self.config.setFreeDragPosition(900, 500)
        self.app.isFreeDragEnabled = True
        self.app.ringWidget.setDraggable(True)
        panel = self.buildVisibleMenu()
        self.assertTrue(panel.isVisible())

        with mock.patch.object(self.app, "reposition"):
            self.app.onFreeDragToggled()

        self.assertFalse(self.app.isFreeDragEnabled)
        self.assertTrue(panel.isVisible(), "环没动，菜单不该被收起")
        panel.deleteLater()

    def testRepositionHidesStaleMenuWhenRingMoves(self) -> None:
        """环被 reposition 挪走时，贴边菜单要一起收起。"""
        panel = self.buildVisibleMenu()
        self.app.ringWidget.move(0, 0)  # 离开目标位置，保证这次 reposition 会 move
        self.repositionWithEnv()
        self.assertFalse(panel.isVisible(), "环移动后菜单仍残留")
        panel.deleteLater()

    def testRepositionKeepsMenuWhenRingStays(self) -> None:
        """环没动时不能误关菜单。"""
        self.repositionWithEnv()  # 先让环归位
        panel = self.buildVisibleMenu()
        self.repositionWithEnv()  # 位置不变
        self.assertTrue(panel.isVisible(), "环没有移动却把菜单关了")
        panel.deleteLater()

    def testFinishWarmupKeepsSavedPosition(self) -> None:
        """启动沿用上次的位置：坐标不清，环回到上次拖到的地方。"""
        self.config.setFreeDragEnabled(True)
        self.config.setFreeDragPosition(900, 500)
        self.app.isFreeDragEnabled = True

        with (
            mock.patch.object(self.app, "reposition"),
            mock.patch.object(self.app, "startSync"),
            mock.patch.object(self.app, "onReadResult"),
            mock.patch.object(self.app, "showToast"),
            mock.patch.object(self.app.foregroundWatcher, "install", return_value=False),
            mock.patch.object(self.app.mouseGuard, "install", return_value=False),
            mock.patch.object(self.app.positionTimer, "start"),
        ):
            self.app.finishWarmup(False)

        self.assertEqual(
            (self.config.freeDragX, self.config.freeDragY),
            (900, 500),
            "启动不该清坐标，位置必须持久化",
        )
        self.assertTrue(self.config.isFreeDragEnabled, "开关状态不该被启动流程改动")

    def testAutoStartRowRectNeedsVisibleMenu(self) -> None:
        """菜单没打开时拿不到行矩形，提示要回落到圆环定位。"""
        self.assertIsNone(self.app.autoStartRowRect(), "菜单没开就不该有锚定矩形")
        panel = self.buildVisibleMenu()
        rect = self.app.autoStartRowRect()
        self.assertIsNotNone(rect, "菜单开着时必须能拿到「开机自启」行的矩形")
        self.assertGreater(rect.width(), 0)
        self.assertGreater(rect.height(), 0)
        panel.deleteLater()

    def testMenuClosesAfterEachAction(self) -> None:
        """除主题与图标大小外，菜单里的动作点完后面板都要立即消失。"""
        cases = [
            ("档位", lambda p: p.modeSelected.emit(RingMode.BALANCED)),
            ("自由拖动", lambda p: p.freeDragToggled.emit()),
            ("复位", lambda p: p.positionResetRequested.emit()),
        ]
        for name, fire in cases:
            with self.subTest(action=name):
                panel = self.buildVisibleMenu()
                self.assertTrue(panel.isVisible())
                fire(panel)
                self.assertFalse(panel.isVisible(), f"{name} 点完菜单没收起")
                panel.hide()

    def testMenuStaysOpenAfterIconSizeChange(self) -> None:
        """切换图标大小要能在菜单里连续对比，不能收起来。"""
        panel = self.buildVisibleMenu()
        panel.iconSizeSelected.emit(40)
        self.assertTrue(panel.isVisible(), "换图标大小不该收起菜单")
        panel.hide()

    def testMenuStaysOpenAfterThemeChange(self) -> None:
        """切换主题是唯一的例外：面板要留着继续用。"""
        panel = self.buildVisibleMenu()
        panel.themeSelected.emit("cyan")
        self.assertTrue(panel.isVisible(), "换主题不该收起菜单")
        panel.hide()

    def testRefreshDoesNotHidePanel(self) -> None:
        """切主题后的原地刷新不能主动收起面板，否则没法连续对比主题。"""
        panel = self.buildVisibleMenu()
        self.app.refreshMenuPanel()
        self.assertTrue(panel.isVisible(), "refreshMenuPanel 把菜单收起了")
        panel.hide()

    def testResetPositionClearsCoords(self) -> None:
        """点击锁复位：清坐标并重排回任务栏。"""
        self.config.setFreeDragEnabled(True)
        self.config.setFreeDragPosition(900, 500)
        self.app.isFreeDragEnabled = True

        with mock.patch.object(self.app, "reposition") as repositionMock:
            self.app.onResetPosition()

        self.assertIsNone(self.config.freeDragX, "复位必须清掉坐标")
        self.assertIsNone(self.config.freeDragY)
        self.assertEqual(repositionMock.call_count, 1, "复位后必须重排一次")

    def testToggleOnDoesNotShowToast(self) -> None:
        """开启自由拖动不再弹 toast（提示已改成菜单里的常驻徽标）。"""
        toasts: list[str] = []
        self.app.toastWindow.showMessage = lambda text, *a, **k: toasts.append(text)
        with mock.patch.object(self.app, "reposition"):
            self.app.onFreeDragToggled()
        self.assertTrue(self.app.isFreeDragEnabled)
        self.assertFalse(
            any("Shift" in text for text in toasts), f"不该再有 Shift 提示 toast：{toasts}"
        )


class TestMenuFreeDragRow(unittest.TestCase):
    """菜单里的「自由拖动」行。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger("LegionRingFreeDragMenu")
        self.panels: list = []

    def tearDown(self) -> None:
        for panel in self.panels:
            panel.hide()
            panel.deleteLater()
        self.panels.clear()

    def build(self, enabled: bool, themeName: str = "dark", isDefault: bool = True):
        from core.CapsuleMenu import buildMenuPanel
        from core.ModeModel import SWITCHABLE_MODES

        panel = buildMenuPanel(
            logger=self.logger,
            themeName=themeName,
            switchableModes=list(SWITCHABLE_MODES),
            currentMode=None,
            iconSize=32,
            iconSizes=(24, 32, 40, 48),
            autoStartEnabled=False,
            freeDragEnabled=enabled,
            canSwitchModes=False,
            isCalibrating=False,
            showCalibration=False,
            isPositionDefault=isDefault,
        )
        # 离屏布局：不真正显示，但让 layout 跑起来（否则控件宽度还是默认值）
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        panel.show()
        QApplication.processEvents()
        self.panels.append(panel)
        return panel

    def testRowExistsWithCorrectState(self) -> None:
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                panel = self.build(enabled)
                self.assertIsNotNone(panel.freeDragRow)
                self.assertEqual(panel.freeDragRow.switch.isOn, enabled)

    def testSwitchEmitsSignal(self) -> None:
        panel = self.build(False)
        fired: list[int] = []
        panel.freeDragToggled.connect(lambda: fired.append(1))
        panel.freeDragRow.switch.setOn(True)
        panel.freeDragRow.switch.toggled.emit()
        self.assertEqual(len(fired), 1)

    def testHintBadgeShowsShiftClick(self) -> None:
        """「自由拖动」文字后面要挂常驻的 Shift+Click 徽标。"""
        panel = self.build(False)
        self.assertIsNotNone(panel.freeDragRow.hintLabel, "缺少操作提示徽标")
        self.assertEqual(panel.freeDragRow.hintLabel.text(), "Shift+Click")
        self.assertEqual(panel.freeDragRow.hintLabel.height(), 18)

    def testAutoStartRowHasNoHint(self) -> None:
        """只有自由拖动行带徽标，开机自启行不该有。"""
        panel = self.build(False)
        self.assertIsNone(panel.autoStartRow.hintLabel)

    def testHintInkFollowsTrack(self) -> None:
        """曜黑是白底，徽标文字要转深色；清透仍是蓝底白字。"""
        darkRow = self.build(False, themeName="dark").freeDragRow
        self.assertIn("color: #101014", darkRow.hintLabel.styleSheet())
        mistRow = self.build(False, themeName="mist").freeDragRow
        self.assertIn("color: #ffffff", mistRow.hintLabel.styleSheet().lower())
        lightRow = self.build(False, themeName="light").freeDragRow
        self.assertIn("color: #ffffff", lightRow.hintLabel.styleSheet().lower())

    def testResetActionAppearsWhenMoved(self) -> None:
        """环偏离原位时出现「复位 ›」胶囊按钮。"""
        panel = self.build(True, isDefault=False)
        self.assertIsNotNone(panel.resetRow, "环偏离原位却没有复位按钮")
        self.assertEqual(panel.resetRow.button.text(), "复位  ›")

    def testResetHiddenWhenAtDefault(self) -> None:
        """环在原位时不出现复位，与自由拖动开关状态无关。"""
        for enabled in (True, False):
            with self.subTest(freeDrag=enabled):
                panel = self.build(enabled, isDefault=True)
                self.assertIsNone(panel.resetRow, "在原位却显示了复位按钮")

    def testResetAppearsRegardlessOfFreeDrag(self) -> None:
        """只要偏离原位，开关开着或关着都要给复位入口。"""
        for enabled in (True, False):
            with self.subTest(freeDrag=enabled):
                panel = self.build(enabled, isDefault=False)
                self.assertIsNotNone(panel.resetRow, "偏离原位却缺少复位按钮")

    def testAutoStartFillsRowWhenAtDefault(self) -> None:
        """在原位时没有复位格，开机自启占满整行。"""
        panel = self.build(True, isDefault=True)
        self.assertEqual(
            panel.autoStartRow.width(),
            panel.freeDragRow.width(),
            "开机自启应当和自由拖动行一样宽（248）",
        )

    def testRoundedCornerUsesDwmNotMask(self) -> None:
        """圆角交给 DWM（系统抗锯齿），不能用 setMask（二值裁剪会让四角变锯齿）。"""
        panel = self.build(False)
        self.assertTrue(panel.mask().isEmpty(), "不该设置二值 mask，四角会变锯齿")

    def testLabelNotClipped(self) -> None:
        """行首文字必须完整显示：宽度要覆盖 Pill 绘制时左右各 12 的内边距。"""
        panel = self.build(False)
        row = panel.freeDragRow
        textWidth: int = row.label.fontMetrics().horizontalAdvance("自由拖动")
        self.assertGreaterEqual(
            row.label.width(), textWidth + 24, "「自由拖动」被裁切了"
        )

    def testFreeDragRowFitsInsidePanel(self) -> None:
        """说明胶囊 + 开关必须塞得进面板可用宽度，不能被压扁。"""
        from core.CapsuleMenu import CAPSULE_GAP, PANEL_PADDING, PANEL_WIDTH

        panel = self.build(False)
        row = panel.freeDragRow
        used: int = (
            row.label.width()
            + row.hintLabel.sizeHint().width()
            + row.switch.width()
            + CAPSULE_GAP
        )
        self.assertLessEqual(
            used, PANEL_WIDTH - PANEL_PADDING * 2, "行内元素总宽超出面板可用宽度"
        )

    def testAutoStartAndResetShareOneRow(self) -> None:
        """偏离原位时，开机自启与复位并排在同一行。"""
        panel = self.build(True, isDefault=False)
        self.assertIs(
            panel.autoStartRow.parentWidget(),
            panel.resetRow.parentWidget(),
            "开机自启与复位应并排在同一行",
        )

    def testResetButtonEmitsReset(self) -> None:
        """点复位胶囊要发出复位请求。"""
        panel = self.build(True, isDefault=False)
        fired: list[int] = []
        panel.positionResetRequested.connect(lambda: fired.append(1))
        panel.resetRow.button.clicked.emit()
        self.assertEqual(len(fired), 1, "点复位没有发出请求")

    def testFreeDragRowSitsAboveAutoStart(self) -> None:
        """顺序：自由拖动在上，开机自启（含复位）在下。"""
        panel = self.build(False)
        layout = panel.leftLayout
        indexes: dict[str, int] = {}
        for index in range(layout.count()):
            item = layout.itemAt(index).widget()
            if item is None:
                continue
            if item is panel.freeDragRow:
                indexes["freeDrag"] = index
            if item is panel.autoStartRow.parentWidget():
                indexes["autoStart"] = index
        self.assertIn("freeDrag", indexes)
        self.assertIn("autoStart", indexes)
        self.assertLess(indexes["freeDrag"], indexes["autoStart"], "自由拖动应该在上方")


if __name__ == "__main__":
    unittest.main()
