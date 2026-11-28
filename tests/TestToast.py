"""提示条定位测试：必须避开圆环，也必须避开已打开的菜单。

1.1.2 的真实缺陷：菜单打开时点「开机自启」，提示被菜单压住半截
（提示默认贴在圆环上方，而菜单正好盖住那一带）。
"""

import logging
import sys
import unittest
from pathlib import Path

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtCore import QPoint, QRect  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.Toast import ToastWindow  # noqa: E402


# 构造一个不输出内容的日志器
def buildQuietLogger() -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger("LegionRingToast")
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


class TestToastPlacement(unittest.TestCase):
    """提示条位置：默认贴圆环上方，冲突时整体上移/左右让位。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.toast: ToastWindow = ToastWindow(buildQuietLogger())

    def tearDown(self) -> None:
        self.toast.hide()
        self.toast.deleteLater()

    def rectOf(self, point: QPoint) -> QRect:
        """按提示条当前尺寸构造矩形。"""
        return QRect(point, self.toast.size())

    def gapTo(self, toastRect: QRect, ring: QRect) -> int:
        """两个矩形之间的曼哈顿间距（边缘相接/相交时为 0）。"""
        dx: int = max(
            0, max(ring.left() - toastRect.right(), toastRect.left() - ring.right())
        )
        dy: int = max(
            0, max(ring.top() - toastRect.bottom(), toastRect.top() - ring.bottom())
        )
        return dx + dy

    def testPlacedAboveAnchorWhenNothingToAvoid(self) -> None:
        """没有避让区时，贴在锚点上方居中。"""
        anchor: QPoint = QPoint(600, 600)
        self.toast.showMessage("测试提示", anchor, 1000, [])
        position: QPoint = self.toast.pos()
        self.assertLess(position.y(), anchor.y())
        self.assertAlmostEqual(
            position.x() + self.toast.width() // 2, anchor.x(), delta=2
        )

    def testAvoidsRingRect(self) -> None:
        """只有圆环时，提示不能压住圆环。"""
        anchor: QPoint = QPoint(600, 600)
        ring: QRect = QRect(580, 590, 40, 40)
        self.toast.showMessage("测试提示", anchor, 1000, [ring])
        self.assertFalse(
            self.rectOf(self.toast.pos()).intersects(ring), "提示压住了圆环"
        )

    def testAvoidsTallMenuAboveRing(self) -> None:
        """菜单盖住圆环上方时：提示要贴到圆环旁边，既不能被压住也不能跑远。

        1.1.2 的原始缺陷是「提示被菜单压住半截」；2026-11-13 用户又反馈
        「提示跳到离圆环很远的地方」，所以这里同时守两条：不压菜单、不离圆环太远。
        """
        anchor: QPoint = QPoint(600, 800)
        ring: QRect = QRect(580, 800, 40, 40)
        menu: QRect = QRect(300, 400, 300, 396)
        self.toast.showMessage("已开启开机自启（计划任务）", anchor, 1000, [ring, menu])
        toastRect: QRect = self.rectOf(self.toast.pos())
        self.assertFalse(toastRect.intersects(menu), "提示压住了菜单")
        self.assertFalse(toastRect.intersects(ring), "提示压住了圆环")
        self.assertLessEqual(
            self.gapTo(toastRect, ring), 80, "提示离圆环太远，又回到旧缺陷"
        )

    def testKeepsCloseToRingEvenWithWideMenu(self) -> None:
        """菜单又宽又高时不能被推到菜单外侧（旧实现按并集算 rightMost 就会跑远）。"""
        anchor: QPoint = QPoint(300, 800)
        ring: QRect = QRect(280, 800, 40, 40)
        menu: QRect = QRect(0, 400, 300, 396)
        self.toast.showMessage(
            "已开启自由拖动：按住 Shift 再拖动", anchor, 1000, [ring, menu]
        )
        toastRect: QRect = self.rectOf(self.toast.pos())
        self.assertFalse(toastRect.intersects(menu), "提示压住了菜单")
        self.assertFalse(toastRect.intersects(ring), "提示压住了圆环")
        self.assertLessEqual(self.gapTo(toastRect, ring), 80, "提示被推到了菜单外侧")
        screen = QApplication.primaryScreen().availableGeometry()
        self.assertTrue(screen.contains(toastRect), "提示跑出屏幕工作区")

    def testStaysInsideAvailableScreen(self) -> None:
        """锚点贴着屏幕底/右边缘时，提示仍要完整落在工作区内。"""
        screen = QApplication.primaryScreen().availableGeometry()
        anchor: QPoint = QPoint(screen.right() - 2, screen.bottom() - 2)
        ring: QRect = QRect(anchor.x() - 20, anchor.y() - 20, 40, 40)
        self.toast.showMessage("边界测试", anchor, 1000, [ring])
        toastRect: QRect = self.rectOf(self.toast.pos())
        self.assertGreaterEqual(toastRect.left(), screen.left())
        self.assertGreaterEqual(toastRect.top(), screen.top())
        self.assertLessEqual(toastRect.right(), screen.right())
        self.assertLessEqual(toastRect.bottom(), screen.bottom())

    def testAnchoredToControlGoesOutsideMenu(self) -> None:
        """锚定到菜单里的开关行时，提示要落在菜单外侧并与该行垂直对齐。

        2026-11-13 用户反馈：点菜单里的「开机自启」，提示被挤到菜单左上角外侧
        （离圆环约 1000 DIP），因为候选只围绕圆环生成、菜单把四周全挡住了。
        """
        anchor: QPoint = QPoint(600, 800)
        ring: QRect = QRect(580, 800, 40, 40)
        menu: QRect = QRect(560, 300, 272, 470)
        row: QRect = QRect(580, 700, 232, 32)
        self.toast.showMessage(
            "已开启开机自启（计划任务）", anchor, 1000, [ring, menu], anchorRect=row
        )
        toastRect: QRect = self.rectOf(self.toast.pos())
        self.assertFalse(toastRect.intersects(menu), "提示压住了菜单")
        self.assertFalse(toastRect.intersects(ring), "提示压住了圆环")
        self.assertLessEqual(
            abs(toastRect.center().y() - row.center().y()), 40, "提示没有与操作行对齐"
        )

    def testEmptyTextDoesNothing(self) -> None:
        """空文案不弹窗。"""
        self.toast.showMessage("", QPoint(100, 100), 1000, [])
        self.assertFalse(self.toast.isVisible())


if __name__ == "__main__":
    unittest.main()
