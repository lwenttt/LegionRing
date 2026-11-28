"""第二十四轮：右键热区从"环自身矩形"扩大到"环周围的任务栏条带"。

背景（真机反馈）：
    环在任务栏左下角，用户右击环**边上**的任务栏区域时同样期望唤出菜单，
    但那里不属于指示环窗口，点击落给了任务栏（弹出任务栏系统菜单）。
    正常人不会点到环附近去开任务栏设置，所以放大到环附近的任务栏条带不带来误触。

本文件只测纯函数 calculateClickHotRect 的几何规则。
"""

import sys
import unittest
from pathlib import Path

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from core.TaskbarGeometry import calculateClickHotRect  # noqa: E402

SCREEN = (0, 0, 1920, 1080)
# 底部任务栏：高 48，横向
TASKBAR = (0, 1032, 1920, 1080)
# 环窗口 38x38，贴在左下角：与 calculateRingRect 的 margin=4 一致
RING = (4, 1037, 42, 1075)


class TestClickHotRect(unittest.TestCase):
    """热区扩展规则。"""

    def testExpandsAlongTaskbarLength(self) -> None:
        """有任务栏 → 沿长度方向两侧各扩 padAlong。"""
        hot = calculateClickHotRect(RING, TASKBAR, SCREEN, 28, 12)
        # 环贴屏幕左边缘，左侧扩展会被夹到 0（不能越出屏幕）；右侧应完整扩展
        self.assertEqual(hot[0], max(0, RING[0] - 28), "左侧没有扩展")
        self.assertEqual(hot[2], RING[2] + 28, "右侧没有扩展")

    def testStaysWithinTaskbarThickness(self) -> None:
        """厚度方向不越出任务栏（否则会吃到桌面/窗口）。"""
        hot = calculateClickHotRect(RING, TASKBAR, SCREEN, 28, 12)
        self.assertGreaterEqual(hot[1], TASKBAR[1], "热区越出任务栏上沿")
        self.assertLessEqual(hot[3], TASKBAR[3], "热区越出任务栏下沿")

    def testClampedToScreen(self) -> None:
        """贴屏幕左边缘时热区不越出屏幕。"""
        hot = calculateClickHotRect(RING, TASKBAR, SCREEN, 28, 12)
        self.assertGreaterEqual(hot[0], SCREEN[0], "热区越出屏幕左边")

    def testFallbackWhenNoTaskbar(self) -> None:
        """任务栏无效（自动隐藏）→ 四边等量兜底扩展。"""
        hot = calculateClickHotRect(RING, None, SCREEN, 28, 12)
        # 左下角贴边，左/下扩展会被夹到屏幕内；右/上应完整扩展
        self.assertEqual(hot[0], max(0, RING[0] - 12))
        self.assertEqual(hot[1], RING[1] - 12)
        self.assertEqual(hot[2], RING[2] + 12)
        self.assertEqual(hot[3], min(SCREEN[3], RING[3] + 12))

    def testVerticalTaskbarExpandsVertically(self) -> None:
        """纵向任务栏（左侧）→ 沿纵向扩展、横向限制在任务栏内。"""
        screen = (0, 0, 1920, 1080)
        taskbar = (0, 0, 48, 1080)
        ring = (5, 4, 43, 42)
        hot = calculateClickHotRect(ring, taskbar, screen, 28, 12)
        # 环贴屏幕顶边，向上扩展被夹到 0；向下应完整扩展
        self.assertEqual(hot[1], max(0, ring[1] - 28), "纵向没有扩展")
        self.assertEqual(hot[3], ring[3] + 28, "纵向没有扩展")
        self.assertGreaterEqual(hot[0], taskbar[0])
        self.assertLessEqual(hot[2], taskbar[2])

    def testNeverSmallerThanRing(self) -> None:
        """任何情况下热区都不该小于环本身。"""
        for taskbar in (TASKBAR, None):
            hot = calculateClickHotRect(RING, taskbar, SCREEN, 28, 12)
            self.assertLessEqual(hot[0], RING[0])
            self.assertLessEqual(hot[1], RING[1])
            self.assertGreaterEqual(hot[2], RING[2])
            self.assertGreaterEqual(hot[3], RING[3])

    def testPointBesideRingInsideHotArea(self) -> None:
        """环右侧 20px、仍在任务栏内的点 → 落在热区内（本次需求的核心场景）。"""
        hot = calculateClickHotRect(RING, TASKBAR, SCREEN, 28, 12)
        x, y = RING[2] + 20, (RING[1] + RING[3]) // 2
        self.assertTrue(hot[0] <= x < hot[2] and hot[1] <= y < hot[3], "环边上的点没被覆盖")

    def testFarTaskbarPointNotCovered(self) -> None:
        """任务栏远处的点（如右下角托盘）→ 不在热区内，不误触。"""
        hot = calculateClickHotRect(RING, TASKBAR, SCREEN, 28, 12)
        x, y = 1800, 1050
        self.assertFalse(hot[0] <= x < hot[2] and hot[1] <= y < hot[3], "误覆盖了远处任务栏")


if __name__ == "__main__":
    unittest.main()
