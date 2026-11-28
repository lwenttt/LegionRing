"""圆环悬停反馈测试：纯白档（均衡）以前 hover 前后像素完全一致。

背景：早期实现只靠 `QColor.lighter(118)` 表达悬停，但 #FFFFFF 已经封顶，
提亮后仍是 #FFFFFF，导致白色档悬停零反馈（用户实测指出）。

1.1.8 起四档共用同一套悬停机制：**描边加粗 ×1.10 + 发光 ×1.34**；
彩色档额外保留"提亮 18%"，白色提不亮所以少这一条——避免白色反馈比其它档夸张。
"""

import sys
import unittest
from pathlib import Path

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.ModeModel import MODE_COLORS  # noqa: E402
from core.RingRenderer import (  # noqa: E402
    HOVER_STROKE_FACTOR,
    calculateRadius,
    calculateStrokeWidth,
    renderRingImage,
)

RING_SIDE: int = 38
"""与真实窗口一致的绘制边长（32 DIP 环 + 两侧发光留白）"""


# 惰性创建 QApplication
def ensureQtApp():
    """返回（必要时创建）唯一的 QApplication 实例。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# 统计两张图在可见像素上的差异比例
def diffRatio(first: QImage, second: QImage, threshold: int = 8) -> float:
    """返回差异超过阈值的像素占比。"""
    total: int = 0
    changed: int = 0
    for y in range(first.height()):
        for x in range(first.width()):
            total += 1
            left = first.pixelColor(x, y)
            right = second.pixelColor(x, y)
            if max(
                abs(left.red() - right.red()),
                abs(left.green() - right.green()),
                abs(left.blue() - right.blue()),
                abs(left.alpha() - right.alpha()),
            ) > threshold:
                changed += 1
    return changed / total


class TestRingHover(unittest.TestCase):
    """四档圆环的悬停反馈是否都可见、白色档是否仍保持纯白。"""

    def setUp(self) -> None:
        ensureQtApp()

    def render(self, colorHex: str, isHovered: bool) -> QImage:
        """渲染一枚圆环并统一成可比较的格式。"""
        image = renderRingImage(RING_SIDE, colorHex, isHovered=isHovered)
        return image.convertToFormat(QImage.Format.Format_ARGB32)

    def testWhiteHoverIsVisible(self) -> None:
        """纯白档悬停必须能看出变化（旧实现这里是 0%）。"""
        normal = self.render("#FFFFFF", False)
        hovered = self.render("#FFFFFF", True)
        ratio = diffRatio(normal, hovered)
        self.assertGreater(ratio, 0.15, f"白色档悬停几乎没有变化（差异 {ratio:.1%}）")

    def testAllModesHaveVisibleHover(self) -> None:
        """四档都要有可辨识的悬停反馈，且量级接近。"""
        ratios: dict[str, float] = {}
        for mode, colorHex in MODE_COLORS.items():
            with self.subTest(mode=mode.value):
                ratios[mode.value] = diffRatio(
                    self.render(colorHex, False), self.render(colorHex, True)
                )
        for modeName, ratio in ratios.items():
            self.assertGreater(ratio, 0.10, f"{modeName} 悬停变化太小（{ratio:.1%}）")

    def testWhiteStaysPureWhite(self) -> None:
        """白色档悬停不能把颜色压灰或染色，只是线更粗、光更强。"""
        hovered = self.render("#FFFFFF", True)
        for y in range(hovered.height()):
            for x in range(hovered.width()):
                color = hovered.pixelColor(x, y)
                if color.alpha() < 200:
                    continue
                self.assertGreaterEqual(
                    min(color.red(), color.green(), color.blue()),
                    240,
                    f"({x},{y}) 白色档被染色：{color.name()}",
                )

    def testColoredHoverKeepsLightenBehaviour(self) -> None:
        """彩色档仍是"提亮"：悬停后最亮像素要比常态更亮。"""
        normal = self.render(MODE_COLORS[list(MODE_COLORS)[0]], False)
        hovered = self.render(MODE_COLORS[list(MODE_COLORS)[0]], True)

        def brightest(image: QImage) -> int:
            """取画面中最亮的红通道值（安静档是蓝色，取蓝通道更准，这里用蓝）。"""
            best = 0
            for y in range(image.height()):
                for x in range(image.width()):
                    color = image.pixelColor(x, y)
                    if color.alpha() > 200:
                        best = max(best, color.blue())
            return best

        self.assertGreater(brightest(hovered), brightest(normal), "彩色档悬停没有提亮")

    def testHoverStrokeFactorIsUnified(self) -> None:
        """四档共用同一个描边加粗系数（悬停机制一致）。"""
        radius = calculateRadius(float(RING_SIDE))
        self.assertAlmostEqual(
            calculateStrokeWidth(radius, True) / calculateStrokeWidth(radius, False),
            HOVER_STROKE_FACTOR,
            places=3,
        )
        self.assertAlmostEqual(HOVER_STROKE_FACTOR, 1.10, places=3)

    def testWhiteHoverIsNotStrongerThanColored(self) -> None:
        """白色档悬停的变化量不能明显大于彩色档（用户反馈"白色提亮过高"）。"""
        white = diffRatio(self.render("#FFFFFF", False), self.render("#FFFFFF", True))
        colored = [
            diffRatio(self.render(color, False), self.render(color, True))
            for color in MODE_COLORS.values()
        ]
        average = sum(colored) / len(colored)
        self.assertLessEqual(
            white, average * 1.15, f"白色悬停比彩色还夸张：{white:.1%} vs {average:.1%}"
        )


if __name__ == "__main__":
    unittest.main()
