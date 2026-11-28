"""指示环命中区域回归测试（缺陷 A）。

背景：窗口用 `WA_TranslucentBackground` 后在 Windows 上是 `WS_EX_LAYERED` + 逐像素 alpha，
命中测试按 alpha 判定——alpha=0 的像素把鼠标消息直接穿透给下层窗口。
只画三段弧时圆环内部与缺口全是 alpha=0，用户反馈「只能点描边，中间点不到」。

修法是在绘制最开始铺一层 alpha=1 的填充。1.0.5 起用户要求热区改成
「圆环外缘的外切正方形」而不是整个窗口矩形（四角不再响应点击）。
本文件验证：
    1. 外切正方形内（圆心、内圆、方形四角）alpha 都 >= 1；
    2. 窗口四角（正方形之外）alpha == 0，鼠标消息穿透；
    3. 圆心/内圆/描边位置双击都能触发切档信号；
    4. 圆心/描边位置右键都能触发菜单信号；
    5. 单击仍然不触发任何动作（防误触行为不能回归）。
"""

import logging
import math
import sys
import unittest
from pathlib import Path

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QContextMenuEvent, QEnterEvent, QHelpEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QToolTip  # noqa: E402

from core.ModeModel import RingMode  # noqa: E402
from core.RingRenderer import calculateHitRect, calculateRadius, calculateStrokeWidth  # noqa: E402
from core.RingWidget import RingWidget  # noqa: E402

RING_SIZE_DIP: int = 32


# 构造一个不输出内容的日志器
def buildQuietLogger() -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger("LegionRingHitArea")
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
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestRingHitArea(unittest.TestCase):
    """命中层绘制与鼠标事件派发。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger()
        self.widget: RingWidget = RingWidget(RING_SIZE_DIP, self.logger)
        self.widget.applyState(RingMode.PERFORMANCE)
        self.cycleCount: int = 0
        self.menuPositions: list[QPoint] = []
        self.widget.modeCycleRequested.connect(self.onCycle)
        self.widget.menuRequested.connect(self.onMenu)

    def onCycle(self) -> None:
        """记录切档信号。"""
        self.cycleCount += 1

    def onMenu(self, position: QPoint) -> None:
        """记录菜单信号及其坐标。"""
        self.menuPositions.append(position)

    def makeDoubleClickEvent(self, position: QPoint) -> QMouseEvent:
        """构造一个左键双击事件。"""
        globalPosition: QPointF = QPointF(self.widget.mapToGlobal(position))
        return QMouseEvent(
            QEvent.Type.MouseButtonDblClick,
            QPointF(position),
            globalPosition,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )

    def makeRightClickContextEvent(self, position: QPoint) -> QContextMenuEvent:
        """构造一个右键菜单事件。"""
        globalPosition: QPoint = self.widget.mapToGlobal(position)
        return QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, position, globalPosition
        )

    def sendDoubleClick(self, position: QPoint) -> None:
        """把双击事件直接投递给窗口。"""
        QApplication.sendEvent(self.widget, self.makeDoubleClickEvent(position))

    def sendRightClick(self, position: QPoint) -> None:
        """把右键菜单事件直接投递给窗口。"""
        QApplication.sendEvent(self.widget, self.makeRightClickContextEvent(position))

    def centerPoint(self) -> QPoint:
        """窗口中心点。"""
        return QPoint(self.widget.width() // 2, self.widget.height() // 2)

    # ---------- 命中层像素 ----------

    def testHitRectCoversWholeWindow(self) -> None:
        """命中层铺满整块窗口：四角也必须 alpha>=1（贴着圆环点不会漏给任务栏）。"""
        image = self.widget.grab().toImage()
        # grab() 出来的是设备像素图，125% 缩放下 38 DIP 会变成 48 px，坐标必须换算
        dpr: float = image.devicePixelRatio()
        self.assertGreater(dpr, 0.0)
        center: QPoint = QPoint(image.width() // 2, image.height() // 2)
        radius: float = calculateRadius(float(self.widget.width()))

        self.assertGreaterEqual(
            image.pixelColor(center.x(), center.y()).alpha(), 1, "圆心缺少命中层"
        )
        # 内圆四个方向（r ≈ 0.5R）
        offsets: tuple[tuple[int, int, str], ...] = (
            (int(radius * 0.5 * dpr), 0, "右侧内圆"),
            (-int(radius * 0.5 * dpr), 0, "左侧内圆"),
            (0, int(radius * 0.5 * dpr), "下方内圆"),
            (0, -int(radius * 0.5 * dpr), "上方内圆"),
        )
        for dx, dy, name in offsets:
            with self.subTest(position=name):
                color = image.pixelColor(center.x() + dx, center.y() + dy)
                self.assertGreaterEqual(color.alpha(), 1, f"{name} 缺少命中层")

        # 圆环外侧（原「外切正方形以内的角」）：必须可点
        cornerOffset: int = int(round(radius * 0.85 * dpr))
        for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
            x: int = center.x() + dx * cornerOffset
            y: int = center.y() + dy * cornerOffset
            with self.subTest(outsideRing=(x, y)):
                self.assertGreaterEqual(
                    image.pixelColor(x, y).alpha(), 1, f"圆环外 ({x},{y}) 不可点"
                )

        # 窗口四角：1.1.0 起必须也能点（热区铺满整窗，避免误点到任务栏）。
        # 取「距边缘 1 DIP」的点，避开 DIP→设备像素四舍五入造成的半覆盖边界。
        edge: int = int(round(1.0 * dpr))
        for x, y in (
            (edge, edge),
            (image.width() - 1 - edge, edge),
            (edge, image.height() - 1 - edge),
            (image.width() - 1 - edge, image.height() - 1 - edge),
        ):
            with self.subTest(corner=(x, y)):
                self.assertGreaterEqual(
                    image.pixelColor(x, y).alpha(), 1, f"角落 ({x},{y}) 缺少命中层"
                )

    def testHitRectIsLargerThanRingDiameter(self) -> None:
        """热区要明显大于圆环外径（多给一圈留白），但不超出窗口。"""
        widgetSide: float = float(self.widget.width())
        hitRect: QRectF = calculateHitRect(widgetSide)
        radius: float = calculateRadius(widgetSide)
        ringOuterDiameter: float = (radius + calculateStrokeWidth(radius) / 2.0) * 2.0

        self.assertAlmostEqual(hitRect.width(), widgetSide, places=3)
        self.assertAlmostEqual(hitRect.height(), widgetSide, places=3)
        self.assertGreater(
            hitRect.width(),
            ringOuterDiameter,
            "热区应比圆环外径更大，否则贴边点击仍会漏给任务栏",
        )
        self.assertEqual((hitRect.left(), hitRect.top()), (0.0, 0.0))


    def testStrokeIsStillOpaque(self) -> None:
        """描边本身仍是实色，没有被命中层冲淡。"""
        image = self.widget.grab().toImage()
        center: QPoint = self.centerPoint()
        radius: float = calculateRadius(float(self.widget.width()))
        color = image.pixelColor(center.x(), center.y() - int(round(radius)))
        self.assertGreaterEqual(color.alpha(), 200, "描边被命中层冲淡了")

    # ---------- 双击 ----------

    def testDoubleClickAtCenterEmitsCycle(self) -> None:
        """圆心双击必须触发切档（缺陷 A 的核心回归）。"""
        self.sendDoubleClick(self.centerPoint())
        self.assertEqual(self.cycleCount, 1, "圆心双击没有触发切档")

    def testDoubleClickAtInnerPointsEmitsCycle(self) -> None:
        """内圆上下左右四点双击都要触发切档。"""
        center: QPoint = self.centerPoint()
        radius: float = calculateRadius(float(self.widget.width()))
        offset: int = int(radius * 0.5)
        points: tuple[QPoint, ...] = (
            QPoint(center.x() + offset, center.y()),
            QPoint(center.x() - offset, center.y()),
            QPoint(center.x(), center.y() + offset),
            QPoint(center.x(), center.y() - offset),
        )
        for position in points:
            with self.subTest(position=(position.x(), position.y())):
                before: int = self.cycleCount
                self.sendDoubleClick(position)
                self.assertEqual(self.cycleCount, before + 1, f"内圆点 {position} 双击没反应")

    def testDoubleClickOnStrokeStillWorks(self) -> None:
        """描边位置双击仍然正常。"""
        center: QPoint = self.centerPoint()
        radius: float = calculateRadius(float(self.widget.width()))
        self.sendDoubleClick(QPoint(center.x(), center.y() - int(round(radius))))
        self.assertEqual(self.cycleCount, 1)

    def testSingleLeftClickDoesNothing(self) -> None:
        """单击（含圆心）仍然不触发任何动作，防误触行为不能回归。"""
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(self.centerPoint()),
            QPointF(self.widget.mapToGlobal(self.centerPoint())),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(self.widget, press)
        self.assertEqual(self.cycleCount, 0)
        self.assertEqual(self.menuPositions, [])

    # ---------- 右键 ----------

    def testRightClickAtCenterEmitsMenu(self) -> None:
        """圆心右键必须弹出菜单（缺陷 A 的核心回归）。"""
        self.sendRightClick(self.centerPoint())
        self.assertEqual(len(self.menuPositions), 1, "圆心右键没有触发菜单")

    def testRightClickOnStrokeStillWorks(self) -> None:
        """描边位置右键仍然正常。"""
        center: QPoint = self.centerPoint()
        radius: float = calculateRadius(float(self.widget.width()))
        self.sendRightClick(QPoint(center.x(), center.y() + int(round(radius))))
        self.assertEqual(len(self.menuPositions), 1)

    def testRightClickAtCornerAlsoWorks(self) -> None:
        """窗口四角右键也要能开菜单（1.1.0 热区铺满整窗的回归）。"""
        self.sendRightClick(QPoint(2, 2))
        self.assertEqual(len(self.menuPositions), 1, "角落右键没有触发菜单")

    # ---------- 缺陷 C：悬停不弹任何文字 ----------

    def testHoverProducesNoTooltip(self) -> None:
        """进入/离开/工具提示事件都不得弹出任何文字浮层。"""
        localPosition: QPoint = self.centerPoint()
        globalPosition: QPointF = QPointF(self.widget.mapToGlobal(localPosition))
        enterEvent = QEnterEvent(
            QPointF(localPosition), QPointF(localPosition), globalPosition
        )
        QApplication.sendEvent(self.widget, enterEvent)
        QApplication.sendEvent(
            self.widget,
            QHelpEvent(QEvent.Type.ToolTip, localPosition, self.widget.mapToGlobal(localPosition)),
        )
        QApplication.sendEvent(self.widget, QEvent(QEvent.Type.Leave))

        self.assertEqual(self.widget.toolTip(), "", "窗口仍有 tooltip 文案")
        self.assertFalse(QToolTip.isVisible(), "屏幕上出现了工具提示浮层")
        self.assertFalse(hasattr(self.widget, "tooltipText"), "tooltipText 字段应已删除")

    def testHoverStillHighlights(self) -> None:
        """悬停提亮保留：进入后 isHovered=True，离开后恢复 False。"""
        localPosition: QPoint = self.centerPoint()
        QApplication.sendEvent(
            self.widget,
            QEnterEvent(
                QPointF(localPosition),
                QPointF(localPosition),
                QPointF(self.widget.mapToGlobal(localPosition)),
            ),
        )
        self.assertTrue(self.widget.isHovered, "悬停提亮没有生效")
        QApplication.sendEvent(self.widget, QEvent(QEvent.Type.Leave))
        self.assertFalse(self.widget.isHovered, "离开后没有恢复")
        self.assertFalse(QToolTip.isVisible(), "悬停过程弹出了文字浮层")


if __name__ == "__main__":
    unittest.main()
