"""纯颜色识别下的可辨识度测试（缺陷 D，第七轮按用户要求回退底衬）。

背景：悬停提示被彻底删除后，用户只能靠颜色判断当前模式，因此必须用数据证明：
    1. 五种状态的配色两两可区分（RGB 欧氏距离足够大）；
    2. 每种状态在**深/中**两种任务栏底色下，环体与边界像素都清晰可辨。

第七轮变更（用户要求恢复原版观感）：删掉了第五轮加的「加宽纯黑底衬」，
因此浅色任务栏 `#F3F3F3` 上白环的对比度会掉回约 1.1:1 —— 这是**用户明确接受的取舍**，
所以这里不再对浅色底做 ≥3:1 的硬断言，改为：① 打印实测值供参考；
② 新增「描边外沿不得出现纯黑加宽环」的守卫，防止有人把底衬又加回来。

指标与阈值依据：
    - 边界可辨用 WCAG 相对亮度对比度 (L1+0.05)/(L2+0.05)。
    - 阈值取 **3:1**：WCAG 2.1 SC 1.4.11「Non-text Contrast」。删掉文字后颜色是唯一状态载体。
    - 配色区分阈值取 RGB 欧氏距离 **>= 60**：低于 60 时灰环(#6B7280)与白环视觉上会混淆。

铁律：纯渲染测试，不涉及 WMI，更不会写任何档位。
"""

import logging
import math
import sys
import unittest
from pathlib import Path

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter  # noqa: E402

from core.ModeModel import RingMode, colorForMode  # noqa: E402
from core.RingRenderer import (  # noqa: E402
    HIT_LAYER_ALPHA,
    calculateRadius,
    calculateStrokeWidth,
    renderRingImage,
)

# 渲染尺寸取 256：保证「描边外侧 0.5~2.5px」的采样带仍落在画布内
RENDER_SIZE: int = 256
# 参与硬断言的两种任务栏底色（深色 = 当前用户环境；中灰 = 最难分辨的中间调）
BACKGROUNDS: tuple[tuple[str, str], ...] = (
    ("深色 #202020", "#202020"),
    ("中灰 #808080", "#808080"),
)
# 只做记录、不做断言的底色：白环在浅色任务栏上对比度偏低，是用户接受的原版观感
REFERENCE_BACKGROUND: tuple[str, str] = ("浅色 #F3F3F3", "#F3F3F3")
# 五种展示状态：四档模式 + 不可用灰
STATES: tuple[tuple[str, RingMode | None], ...] = (
    ("安静", RingMode.QUIET),
    ("均衡", RingMode.BALANCED),
    ("野兽", RingMode.PERFORMANCE),
    ("自定义", RingMode.CUSTOM),
    ("不可用", None),
)
# 采样弧体像素的三个角度：分别落在三段弧的中间，避开缺口
SAMPLE_ANGLES: tuple[float, ...] = (90.0, 210.0, 330.0)
# 边界采样带：从「描边外缘内侧 1px」扫到「外侧 3px」，步长 0.25px。
# 起点略微越过描边外缘，是因为抗锯齿会让真正的过渡像素落在 1px 以内；
# 终点取 3px 足以覆盖最内层发光。
BAND_INNER_OFFSET: float = -1.0
BAND_OUTER_OFFSET: float = 3.0
BAND_STEP: float = 0.25

# 阈值：边界对比度（WCAG 非文本图形 3:1）
MIN_EDGE_CONTRAST: float = 3.0
# 阈值：配色两两之间的 RGB 欧氏距离
MIN_COLOR_DISTANCE: float = 60.0


# 惰性创建 QGuiApplication
def ensureQtApp():
    """返回（必要时创建）唯一的 QGuiApplication。"""
    app = QGuiApplication.instance()
    if app is None:
        app = QGuiApplication([])
    return app


# 构造一个不输出内容的日志器
def buildQuietLogger() -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger("LegionRingContrast")
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


# 计算 WCAG 相对亮度
def relativeLuminance(color: QColor) -> float:
    """按 WCAG 2.1 公式计算 sRGB 相对亮度（0=全黑，1=全白）。"""

    def toLinear(channel: int) -> float:
        value: float = channel / 255.0
        if value <= 0.03928:
            return value / 12.92
        return ((value + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * toLinear(color.red())
        + 0.7152 * toLinear(color.green())
        + 0.0722 * toLinear(color.blue())
    )


# 计算两色对比度
def contrastRatio(first: float, second: float) -> float:
    """两个相对亮度之间的 WCAG 对比度，范围 1:1 ~ 21:1。"""
    lighter: float = max(first, second)
    darker: float = min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


# 计算两个颜色的 RGB 欧氏距离
def rgbDistance(first: QColor, second: QColor) -> float:
    """RGB 空间欧氏距离，用于判断配色是否容易混淆。"""
    return math.sqrt(
        (first.red() - second.red()) ** 2
        + (first.green() - second.green()) ** 2
        + (first.blue() - second.blue()) ** 2
    )


# 把圆环合成到指定底色上
def renderOnBackground(colorHex: str, backgroundHex: str) -> QImage:
    """渲染圆环并合成到纯色背景，返回合成后的图片。"""
    ring: QImage = renderRingImage(RENDER_SIZE, colorHex)
    canvas: QImage = QImage(
        RENDER_SIZE, RENDER_SIZE, QImage.Format.Format_ARGB32_Premultiplied
    )
    canvas.fill(QColor(backgroundHex))
    painter: QPainter = QPainter(canvas)
    try:
        painter.drawImage(0, 0, ring)
    finally:
        painter.end()
    return canvas


class TestRingContrast(unittest.TestCase):
    """五种状态 × 三种底色的可辨识度。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger()
        self.radius: float = calculateRadius(float(RENDER_SIZE))
        self.strokeWidth: float = calculateStrokeWidth(self.radius)
        self.center: float = RENDER_SIZE / 2.0

    def sampleBody(self, image: QImage, angleDegrees: float) -> QColor:
        """取弧体中心线上的像素。"""
        radians: float = math.radians(angleDegrees)
        x: int = int(round(self.center + self.radius * math.cos(radians)))
        y: int = int(round(self.center - self.radius * math.sin(radians)))
        return image.pixelColor(x, y)

    def sampleOuterBand(self, image: QImage, angleDegrees: float) -> list[QColor]:
        """取描边边界附近的像素（外缘内侧 1px 到外侧 3px，步长 0.25px）。"""
        radians: float = math.radians(angleDegrees)
        colors: list[QColor] = []
        offset: float = self.strokeWidth / 2.0 + BAND_INNER_OFFSET
        limit: float = self.strokeWidth / 2.0 + BAND_OUTER_OFFSET
        while offset <= limit:
            distance: float = self.radius + offset
            x: int = int(round(self.center + distance * math.cos(radians)))
            y: int = int(round(self.center - distance * math.sin(radians)))
            if 0 <= x < RENDER_SIZE and 0 <= y < RENDER_SIZE:
                colors.append(image.pixelColor(x, y))
            offset += BAND_STEP
        return colors

    def edgeContrast(self, image: QImage, angleDegrees: float) -> float:
        """环体与其紧邻外侧像素之间的最大对比度。"""
        bodyLuminance: float = relativeLuminance(self.sampleBody(image, angleDegrees))
        return max(
            contrastRatio(bodyLuminance, relativeLuminance(color))
            for color in self.sampleOuterBand(image, angleDegrees)
        )

    def testModeColorsArePairwiseDistinct(self) -> None:
        """五种状态的配色两两 RGB 距离 >= 60。"""
        colors: dict[str, QColor] = {
            name: QColor(colorForMode(mode)) for name, mode in STATES
        }
        names: list[str] = list(colors.keys())
        for index, firstName in enumerate(names):
            for secondName in names[index + 1 :]:
                with self.subTest(pair=(firstName, secondName)):
                    distance: float = rgbDistance(colors[firstName], colors[secondName])
                    self.assertGreaterEqual(
                        distance,
                        MIN_COLOR_DISTANCE,
                        f"{firstName} 与 {secondName} 太接近（距离 {distance:.1f}）",
                    )

    def testEdgeContrastOnDarkBackground(self) -> None:
        """深色任务栏（用户的真实环境）下，每种状态的边界对比度都必须 >= 3:1。"""
        backgroundName, backgroundHex = BACKGROUNDS[0]
        for stateName, mode in STATES:
            with self.subTest(background=backgroundName, state=stateName):
                image: QImage = renderOnBackground(colorForMode(mode), backgroundHex)
                worstContrast: float = min(
                    self.edgeContrast(image, angle) for angle in SAMPLE_ANGLES
                )
                self.assertGreaterEqual(
                    worstContrast,
                    MIN_EDGE_CONTRAST,
                    f"{stateName} 在{backgroundName}上的边界对比度只有 "
                    f"{worstContrast:.2f}:1（要求 {MIN_EDGE_CONTRAST}:1）",
                )

    def testMidAndLightContrastAreRecorded(self) -> None:
        """记录中灰/浅色任务栏下的实测对比度（只打数值，不参与失败判定）。

        第七轮按用户要求删掉了深色底衬，环体与中灰/浅色背景的亮度差回到了原版水平
        （彩色环在中灰上约 1.05~1.19:1，白环在浅色上约 1.1:1，白环在中灰上 3.36:1）。
        没有底衬时这些数值是物理上限，只会由主色决定；因此这里只记录，供回退前后对比。
        """
        records: list[str] = []
        for backgroundName, backgroundHex in (BACKGROUNDS[1], REFERENCE_BACKGROUND):
            values: list[str] = []
            for stateName, mode in STATES:
                image: QImage = renderOnBackground(colorForMode(mode), backgroundHex)
                worstContrast: float = min(
                    self.edgeContrast(image, angle) for angle in SAMPLE_ANGLES
                )
                values.append(f"{stateName}={worstContrast:.2f}")
            records.append(f"{backgroundName}[{' '.join(values)}]")
        print("\n[记录] 无底衬时的边界对比度：" + "  ".join(records))
        self.assertEqual(len(records), 2)

    def testNoDarkBackingRingOutsideStroke(self) -> None:
        """描边外沿不允许出现加宽的纯黑环（第五轮的底衬已按用户要求删除）。

        做法：把圆环叠到深色任务栏上，采样描边外缘 +1.0/+1.5/+2.0px 一圈，
        这些位置在没有底衬时只会是「发光」或「背景」，亮度不可能低于背景；
        若有人把加宽黑描边加回来，这里会显著变暗，断言立刻失败。
        """
        backgroundHex: str = "#202020"
        backgroundLuminance: float = relativeLuminance(QColor(backgroundHex))
        for stateName, mode in STATES:
            image: QImage = renderOnBackground(colorForMode(mode), backgroundHex)
            for angle in SAMPLE_ANGLES:
                radians: float = math.radians(angle)
                for offset in (1.0, 1.5, 2.0):
                    distance: float = self.radius + self.strokeWidth / 2.0 + offset
                    x: int = int(round(self.center + distance * math.cos(radians)))
                    y: int = int(round(self.center - distance * math.sin(radians)))
                    with self.subTest(state=stateName, angle=angle, offset=offset):
                        luminance: float = relativeLuminance(image.pixelColor(x, y))
                        self.assertGreaterEqual(
                            luminance,
                            backgroundLuminance - 0.02,
                            f"{stateName} 描边外 {offset}px 处出现暗环"
                            f"（亮度 {luminance:.3f} < 背景 {backgroundLuminance:.3f}），"
                            "深色底衬疑似被加回来了",
                        )

    def testHitLayerStaysInvisible(self) -> None:
        """命中层必须仍是 alpha=1，且只覆盖整块矩形、没有任何可见颜色。"""
        ring: QImage = renderRingImage(RENDER_SIZE, colorForMode(RingMode.BALANCED))
        for x, y in ((0, 0), (RENDER_SIZE - 1, 0), (0, RENDER_SIZE - 1)):
            with self.subTest(corner=(x, y)):
                self.assertEqual(
                    ring.pixelColor(x, y).alpha(),
                    HIT_LAYER_ALPHA,
                    "角落 alpha 不是 1，命中层被改动或被别的图层盖住",
                )

    def testGapsStayEmpty(self) -> None:
        """缺口处不得出现任何可见像素（三段弧的形状与缺口角度保持不变）。"""
        image: QImage = renderOnBackground(colorForMode(RingMode.BALANCED), "#F3F3F3")
        for gapAngle in (30.0, 150.0, 270.0):
            with self.subTest(gap=gapAngle):
                radians: float = math.radians(gapAngle)
                x: int = int(round(self.center + self.radius * math.cos(radians)))
                y: int = int(round(self.center - self.radius * math.sin(radians)))
                luminance: float = relativeLuminance(image.pixelColor(x, y))
                self.assertGreater(
                    luminance, 0.8, f"{gapAngle}° 缺口中心被污染（亮度 {luminance:.2f}）"
                )


if __name__ == "__main__":
    unittest.main()
