"""圆环绘制算法：三段同心弧 + 外发光。被指示环窗口与图标生成器共用。

几何约定（与拯救者开机键的三圆环一致）：
    以 3 点钟方向为 0°，逆时针为正；
    三个缺口中心在 30° / 150° / 270°，缺口宽 24°；
    因此三段弧分别是 42°→138°、162°→258°、282°→378°，每段跨 96°。
"""

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen

# 三段弧的起始角度（度）
ARC_START_DEGREES: tuple[float, ...] = (42.0, 162.0, 282.0)
# 每段弧的跨度（度）
ARC_SPAN_DEGREES: float = 96.0
# 描边宽度占半径的比例
STROKE_RATIO_OF_RADIUS: float = 0.22
# 描边最小宽度（DIP），避免小尺寸时弧线细到看不见
MIN_STROKE_WIDTH: float = 1.4
# 外发光层：(额外加粗量, 不透明度)
# 外发光层次：(额外加粗量, 不透明度)。四层、由内到外逐级变淡，
# 比原来的三层突变更接近"自然晕开"的观感；最外层 3.0 刚好用满窗口预留的 3 DIP。
GLOW_LAYERS: tuple[tuple[float, int], ...] = ((3.0, 15), (2.2, 31), (1.4, 49), (0.7, 71))
# 悬停时的描边加粗系数（四档统一）
HOVER_STROKE_FACTOR: float = 1.10
# 悬停时的发光放大倍数（四档统一）
HOVER_GLOW_FACTOR: float = 1.34
# 悬停时的提亮档位（QColor.lighter 参数）
HOVER_LIGHTEN_FACTOR: int = 118
# 亮度超过这个值的颜色已经"提亮不动"了（典型是均衡档的纯白 #FFFFFF），
# 它只靠「加粗 + 增强发光」表达悬停，否则 hover 前后像素完全一致。
NEAR_WHITE_LIGHTNESS: float = 0.90
# 窗口四周为发光预留的留白（DIP）
GLOW_PADDING: int = 3
# 命中层的 alpha：1 肉眼不可见，但足以让分层窗口通过鼠标命中测试
HIT_LAYER_ALPHA: int = 1
# 绘制顺序固定为「命中层(alpha=1) → 三段弧外发光 → 彩色描边」。
# 第五轮曾在这里额外加过一层「加宽纯黑描边」来提升浅色任务栏上的对比度，
# 但它与外发光叠加后形成「灯罩外沿」的观感，用户要求恢复原版样式，已整体删除。
# 取舍：白色环在浅色任务栏上对比度偏低（约 1.1:1），这是用户明确接受的原版观感。


# 在整块绘制区域铺一层极低 alpha 的填充，保证分层窗口的命中测试通过
def paintHitLayer(painter: QPainter, rect: "QRectF | QRect") -> None:
    """填充指定区域（alpha=1）。

    背景：窗口用 WA_TranslucentBackground 后在 Windows 上是 WS_EX_LAYERED + 逐像素 alpha，
    命中测试按 alpha 判定——alpha=0 的像素会把鼠标消息直接穿透给下层窗口。
    只画弧线时，圆环内部与缺口处 alpha 全为 0，双击/右键都点不到。
    铺一层 alpha=1 的填充即可让这块区域都能接收鼠标事件，视觉上完全看不出来。

    Args:
        painter: 目标画笔。
        rect: 要填充的区域（窗口矩形或图片矩形）。
    """
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
    painter.fillRect(rect, QColor(0, 0, 0, HIT_LAYER_ALPHA))


# 计算圆环的点击热区：铺满整个窗口矩形
def calculateHitRect(widgetSide: float) -> QRectF:
    """返回指示环的点击热区（整块窗口矩形）。

    1.1.0 起热区不再是「外切正方形」而是整块窗口：用户反馈贴着圆环边缘点
    很容易漏到任务栏上，反而弹出任务栏菜单/设置。宁可多给一圈，
    所以把四周的发光留白（3 DIP）也算进命中区，边长 38（32 DIP 环）而不是 32。

    视觉上完全不可见：命中层 alpha=1，只有分层窗口的命中测试会用到它。

    Args:
        widgetSide: 窗口边长（DIP）。

    Returns:
        从 (0, 0) 起的整窗正方形。
    """
    side: float = max(1.0, float(widgetSide))
    return QRectF(0.0, 0.0, side, side)


# 计算圆环窗口边长：环尺寸 + 两侧发光留白
def calculateWidgetSide(ringSize: int) -> int:
    """把用户选的环尺寸换算成实际窗口边长。"""
    return max(8, int(ringSize) + GLOW_PADDING * 2)


# 计算在给定窗口边长下可用的圆弧半径
def calculateRadius(widgetSide: float) -> float:
    """由窗口边长推导圆弧半径（已为描边与发光留出空间）。

    Args:
        widgetSide: 窗口边长（DIP）。

    Returns:
        圆弧中心线半径，保证 半径 + 描边半宽 不超出留白后的可用区域。
    """
    usableHalf: float = widgetSide / 2.0 - GLOW_PADDING
    radius: float = usableHalf / (1.0 + STROKE_RATIO_OF_RADIUS / 2.0)
    return max(1.0, radius)


# 计算描边宽度
def calculateStrokeWidth(radius: float, isHovered: bool = False) -> float:
    """按半径比例给出描边宽度，悬停时略加粗。"""
    baseWidth: float = max(MIN_STROKE_WIDTH, radius * STROKE_RATIO_OF_RADIUS)
    return baseWidth * (HOVER_STROKE_FACTOR if isHovered else 1.0)


# 在指定画笔上绘制三段同心弧
def paintRing(
    painter: QPainter,
    center: QPointF,
    radius: float,
    color: QColor,
    isHovered: bool = False,
    glowStrength: float = 1.0,
) -> None:
    """绘制指示环。

    Args:
        painter: 已经开启抗锯齿的画笔。
        center: 圆心（逻辑坐标）。
        radius: 圆弧中心线半径。
        color: 主体颜色。
        isHovered: 悬停时提亮并略微加粗。
        glowStrength: 发光强度系数，0 表示不画发光（灰环时调低）。
    """
    arcRect: QRectF = QRectF(
        center.x() - radius,
        center.y() - radius,
        radius * 2.0,
        radius * 2.0,
    )
    isNearWhite: bool = QColor(color).lightnessF() >= NEAR_WHITE_LIGHTNESS
    # 悬停的两条反馈通道对四档**完全一致**：加粗 + 发光增强；
    # 白色只是少了"提亮"这一条（纯白提不亮），避免出现"白色反馈特别夸张"的失衡。
    effectiveGlow: float = glowStrength * HOVER_GLOW_FACTOR if isHovered else glowStrength
    strokeWidth: float = calculateStrokeWidth(radius, isHovered)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    # 步骤 1：先叠三层同色低透明度粗描边做外发光，深色任务栏上更醒目
    if effectiveGlow > 0.01:
        for extraWidth, alpha in GLOW_LAYERS:
            glowColor: QColor = QColor(color)
            glowColor.setAlpha(max(0, min(255, int(alpha * effectiveGlow))))
            glowPen: QPen = QPen(
                glowColor,
                strokeWidth + extraWidth * 2.0,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
            painter.setPen(glowPen)
            for startDegrees in ARC_START_DEGREES:
                painter.drawArc(
                    arcRect,
                    int(round(startDegrees * 16)),
                    int(round(ARC_SPAN_DEGREES * 16)),
                )

    # 步骤 2：画主体三段弧，圆头收尾保证缺口边缘干净
    #         注意：这里刻意**不加**深色底衬。第五轮曾加过一层加宽黑描边来提升浅色任务栏
    #         上的对比度，但那层黑边与外发光叠在一起会形成「灯罩外沿」的观感，
    #         用户明确要求恢复原版样式，所以保持原样：命中层 → 发光 → 彩色描边。
    bodyColor: QColor = QColor(color)
    if isHovered and not isNearWhite:
        bodyColor = bodyColor.lighter(HOVER_LIGHTEN_FACTOR)
    # 近白色档这里不动颜色：白就是白，改了反而脏；反馈交给上面的加粗与发光。
    bodyPen: QPen = QPen(
        bodyColor,
        strokeWidth,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
    )
    painter.setPen(bodyPen)
    for startDegrees in ARC_START_DEGREES:
        painter.drawArc(
            arcRect,
            int(round(startDegrees * 16)),
            int(round(ARC_SPAN_DEGREES * 16)),
        )


# 离屏渲染一枚圆环图片（用于生成 exe 图标与文档示意）
def renderRingImage(
    pixelSize: int,
    colorHex: str,
    isHovered: bool = False,
    glowStrength: float = 1.0,
) -> QImage:
    """把指示环画到一张透明背景的 QImage 上。

    Args:
        pixelSize: 图片边长（像素）。
        colorHex: 十六进制颜色，如 "#EF4444"。
        isHovered: 是否按悬停态渲染。
        glowStrength: 发光强度系数。

    Returns:
        Format_ARGB32_Premultiplied 的透明底图片。
    """
    side: int = max(4, int(pixelSize))
    image: QImage = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter: QPainter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # 步骤 1：先铺命中层，保证整张图任意位置 alpha >= 1
        paintHitLayer(painter, QRectF(0.0, 0.0, float(side), float(side)))
        center: QPointF = QPointF(side / 2.0, side / 2.0)
        radius: float = calculateRadius(float(side))
        paintRing(
            painter,
            center,
            radius,
            QColor(colorHex),
            isHovered=isHovered,
            glowStrength=glowStrength,
        )
    finally:
        painter.end()
    return image
