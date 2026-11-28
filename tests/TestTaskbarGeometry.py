"""任务栏几何计算的单元测试：覆盖底部/左侧/顶部/右侧与自动隐藏。

坐标全部用 DIP，尺寸取本机实测值：屏幕 2048x1152、任务栏 48 DIP。
"""

import unittest

from core.TaskbarGeometry import (
    TaskbarEdge,
    calculateRingRect,
    clampRect,
    detectTaskbarEdge,
    isRectInside,
    makeRect,
)

# 2560x1440 物理分辨率、125% 缩放后的主屏 DIP 矩形
SCREEN_RECT: tuple[int, int, int, int] = (0, 0, 2048, 1152)
# 32 DIP 环 + 两侧各 3 DIP 发光留白
RING_SIDE: int = 38


class TestTaskbarGeometry(unittest.TestCase):
    """几何函数在四种停靠方向下的行为。"""

    def testBottomTaskbarMatchesMeasuredEnvironment(self) -> None:
        """底部任务栏：x 贴屏幕左边 +4，y 在任务栏厚度内垂直居中。"""
        taskbar: tuple[int, int, int, int] = (0, 1104, 2048, 1152)
        workArea: tuple[int, int, int, int] = (0, 0, 2048, 1104)
        self.assertIs(
            detectTaskbarEdge(SCREEN_RECT, workArea, taskbar), TaskbarEdge.BOTTOM
        )
        x, y, width, height = calculateRingRect(SCREEN_RECT, workArea, taskbar, RING_SIDE)
        self.assertEqual((x, y, width, height), (4, 1109, RING_SIDE, RING_SIDE))

    def testLeftTaskbarPlacesRingInTaskbarColumn(self) -> None:
        """左侧任务栏：x 在任务栏厚度内居中，y 贴屏幕顶部 +4。"""
        taskbar: tuple[int, int, int, int] = (0, 0, 48, 1152)
        workArea: tuple[int, int, int, int] = (48, 0, 2048, 1152)
        self.assertIs(
            detectTaskbarEdge(SCREEN_RECT, workArea, taskbar), TaskbarEdge.LEFT
        )
        x, y, width, height = calculateRingRect(SCREEN_RECT, workArea, taskbar, RING_SIDE)
        self.assertEqual((x, y, width, height), (5, 4, RING_SIDE, RING_SIDE))

    def testTopTaskbarPlacesRingVerticallyCentered(self) -> None:
        """顶部任务栏：y 在任务栏厚度内居中。"""
        taskbar: tuple[int, int, int, int] = (0, 0, 2048, 48)
        workArea: tuple[int, int, int, int] = (0, 48, 2048, 1152)
        self.assertIs(
            detectTaskbarEdge(SCREEN_RECT, workArea, taskbar), TaskbarEdge.TOP
        )
        x, y, _, _ = calculateRingRect(SCREEN_RECT, workArea, taskbar, RING_SIDE)
        self.assertEqual((x, y), (4, 5))

    def testRightTaskbarPlacesRingInRightColumn(self) -> None:
        """右侧任务栏：x 在右侧任务栏内居中。"""
        taskbar: tuple[int, int, int, int] = (2000, 0, 2048, 1152)
        workArea: tuple[int, int, int, int] = (0, 0, 2000, 1152)
        self.assertIs(
            detectTaskbarEdge(SCREEN_RECT, workArea, taskbar), TaskbarEdge.RIGHT
        )
        x, y, _, _ = calculateRingRect(SCREEN_RECT, workArea, taskbar, RING_SIDE)
        self.assertEqual((x, y), (2005, 4))

    def testAutoHideTaskbarFallsBackToScreenCorner(self) -> None:
        """任务栏自动隐藏：读不到任务栏时贴屏幕左下角。"""
        workArea: tuple[int, int, int, int] = SCREEN_RECT
        self.assertIs(
            detectTaskbarEdge(SCREEN_RECT, workArea, None), TaskbarEdge.UNKNOWN
        )
        x, y, _, _ = calculateRingRect(SCREEN_RECT, workArea, None, RING_SIDE)
        self.assertEqual((x, y), (4, 1110))

    def testWorkAreaOnlyInferenceWithoutTaskbarRect(self) -> None:
        """没有任务栏矩形但工作区有收缩时，仍能推断出底部。"""
        workArea: tuple[int, int, int, int] = (0, 0, 2048, 1104)
        self.assertIs(
            detectTaskbarEdge(SCREEN_RECT, workArea, None), TaskbarEdge.BOTTOM
        )

    def testClampKeepsRingInsideScreen(self) -> None:
        """超大尺寸时矩形被夹到屏幕原点，不会出现负坐标。"""
        smallScreen: tuple[int, int, int, int] = (0, 0, 100, 100)
        clamped = clampRect(40, 40, 200, 200, smallScreen)
        self.assertEqual(clamped, (0, 0, 200, 200))

    def testMakeRectNormalizesReversedInput(self) -> None:
        """反向输入会被规范化成正矩形。"""
        self.assertEqual(makeRect(10, 20, 0, 5), (0, 5, 10, 20))

    def testIsRectInsideHandlesTolerance(self) -> None:
        """贴边矩形被视为在屏幕内，越界过多则不在。"""
        self.assertTrue(isRectInside((0, 1104, 2048, 1152), SCREEN_RECT))
        self.assertFalse(isRectInside((0, 1200, 2048, 1250), SCREEN_RECT))


if __name__ == "__main__":
    unittest.main()
