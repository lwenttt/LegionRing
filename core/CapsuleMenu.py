"""自绘右键菜单：圆角面板 + 2×2 胶囊网格 + 分段控件 + 开关行 + 退出行。

为什么不用 QMenu（结论写在 docs\\LegionRing-右键菜单风格备选方案.md 第十一节）：
    QMenu 只能「一行一个条目 + 行首图标列」，做不出网格与椭圆胶囊，圆角和内边距也不归你管。
    这里用 Qt::Popup 的普通 QWidget 自绘：只依赖 QtWidgets，不引入 QML / Graphics View。
    代价是键盘导航、失焦关闭、屏幕边缘翻转要自己写——都在本文件里。

坐标与尺寸全部以 DIP 为单位，Qt 会按系统缩放自动换算。
"""

import logging
import re

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QLineF,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QGuiApplication,
    QKeyEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from .MenuTheme import (
    ALL_MENU_THEMES,
    THEMES,
    MenuTheme,
    barColorFor,
    blend,
    contrastInk,
    mixColors,
    modePillColors,
    themeFor,
)
from .ModeModel import MODE_LABELS, MODE_SHORT_LABELS, SWITCHABLE_MODES, RingMode, colorForMode

# 面板与内部元素尺寸（DIP）。第二十七轮整体收窄：300 → 272（吃掉左右留白）
PANEL_WIDTH: int = 272
PANEL_RADIUS: int = 14
PANEL_PADDING: int = 12
GRID_GAP: int = 12
PILL_HEIGHT: int = 38
SEG_HEIGHT: int = 28
SEG_GAP: int = 6
ROW_HEIGHT: int = 32
ACTION_RADIUS: int = 8
LABEL_HEIGHT: int = 16
GROUP_GAP: int = 20
SUB_GAP: int = 6
EXIT_GAP: int = 16
SWITCH_WIDTH: int = 40
SWITCH_HEIGHT: int = 20
# 行内胶囊高度（「Shift+Click」说明胶囊）
HINT_HEIGHT: int = 18
# 「循环档位」行的小胶囊：高度 26、圆角取一半＝纯椭圆，与其它胶囊同一套形状语言
CYCLE_CHIP_HEIGHT: int = 26
CYCLE_CHIP_RADIUS: int = CYCLE_CHIP_HEIGHT // 2
# 胶囊之间的统一间距：文字→说明、说明→按钮都用它，保证左右留白一致
CAPSULE_GAP: int = 6
# 并排两行（开机自启 / 复位）之间的间距
ROW_PAIR_GAP: int = 8
# Pill 自绘时文字矩形左右各内缩 12 DIP，所以「不裁字」的最小宽度是文字宽 + 24，
# 再补上绘制路径两侧的总内缩（PILL_RECT_INSET × 2，第三十五轮补的）
PILL_TEXT_PADDING: int = 24
# Pill 绘制路径的内缩量：描边外沿要完整落在控件内（第三十四轮）。
# 外部按文字宽计算最小控件宽度时，必须补上它两侧的总内缩，否则末字被裁。
PILL_RECT_INSET: float = 1.5
# 标签靠右排时，标签与开关之间的固定间距：8 + 12(右内边距) = 20，
# 正好等于左侧标签（宽 80、文字左对齐）到开关的视觉间距
LABEL_TO_SWITCH_GAP: int = 8
# 弹层与屏幕边缘的最小距离
SCREEN_MARGIN: int = 8
# 分段控件里单个胶囊的最小宽度（三档时）
SEG_MIN_WIDTH: int = 72
# 四档（主题行）时每个胶囊的最小宽度：276 - 3×6 间距 = 258，四等分 ≈ 64
SEG_MIN_WIDTH_NARROW: int = 56
# 点缀竖条：宽 4、高 18、左侧内缩 8、圆角 2（长度沿用方案 B 的比例，约胶囊高 47%）
BAR_WIDTH: float = 4.0
BAR_HEIGHT: float = 18.0
BAR_INSET: float = 8.0
BAR_RADIUS: float = 2.0
# 保持色相/饱和度/透明度，只微调明度：金属渐变的亮端与暗端都靠它推出来
def shiftLightness(color: QColor, delta: float) -> QColor:  # noqa: N802 - 与 Qt 风格保持一致
    """返回明度偏移后的颜色（delta 为 HSL 明度增量，正数更亮）。"""
    hue, saturation, lightness, alpha = color.getHslF()
    if hue < 0:
        hue = 0.0
    return QColor.fromHslF(
        hue, saturation, min(max(lightness + delta, 0.0), 1.0), alpha
    )


# 选中态过渡时长（毫秒）：只插值颜色，不做缩放/位移，避免布局跳动
SELECTION_ANIM_MS: int = 160

# 两列并排时的列间距：左列放功能，右列放外观（图标大小 + 圆角 + 主题）
COLUMN_GAP: int = 8

# 圆角四档：滑杆从左到右的面板圆角值（DIP）。默认停在第 3 档 14，
# 与既有 PANEL_RADIUS=14 完全一致 —— 升级后老用户的观感不变。
CORNER_STEPS: tuple[int, ...] = (0, 6, 14, 22)
DEFAULT_PANEL_CORNER: int = 14
"""面板圆角默认档（与 Config 的 DEFAULT_PANEL_CORNER 对齐）"""


def cornerFor(base: float, panelCorner: int) -> float:
    """按面板圆角档缩放任意胶囊的圆角半径。

    规则是「取原值与档位上限的较小者」：14 档的上限 19.6 大于所有既有
    胶囊的原值（最大 19），所以默认档逐像素等于现状，零回归；0 档全直角，
    6 档偏方，22 档上限更高、胶囊依旧封顶，只有面板外框更圆。
    """
    return float(min(base, panelCorner * 1.4))


def qssWithCorner(qss: str, radius: float) -> str:
    """把一段 QSS 里的 border-radius 数值换成联动后的圆角。"""
    return re.sub(
        r"border-radius:\s*[0-9.]+px",
        f"border-radius: {radius:.1f}px",
        qss,
    )


# 滑杆尺寸：上半画轨道/刻度/滑块，下半画数值或端文字
SLIDER_TRACK_H: int = 20
SLIDER_LABEL_H: int = 14
SLIDER_HEIGHT: int = SLIDER_TRACK_H + SLIDER_LABEL_H
SLIDER_KNOB_R: float = 7.0
SLIDER_TRACK_THICK: float = 3.0
SLIDER_TICK_R: float = 3.5
"""档位刻度点半径：加大到滑块的一半左右，并配底环从轨道里抠出来，保证四个档位都看得清"""
SLIDER_INSET: float = 10.0
"""轨道左右端点内缩，给滑块留出不越界的空间"""


class TickSlider(QWidget):
    """四档自绘滑杆：轨道 + 刻度点 + 可拖动滑块，下方标数值或端文字。

    颜色全部来自菜单主题（与胶囊/开关同一套令牌），不含任何写死色值。
    支持点击定位、按住拖动、键盘左右调档；档位变化即时发 valueSelected，
    由调用方原地更新，不重建面板（避免整块「闪一下」）。
    """

    valueSelected = Signal(object)
    """档位值（图标大小为 DIP，圆角为 CORNER_STEPS 中的圆角值）"""

    def __init__(
        self,
        values: tuple[int, ...] | list[int],
        activeValue: int,
        theme: MenuTheme,
        parent: QWidget | None = None,
        tickLabels: list[str] | None = None,
        endLabels: tuple[str, str] | None = None,
    ) -> None:
        """tickLabels 给每个刻度下方标数值；endLabels 给左右两端标语义词。"""
        super().__init__(parent)
        self.values: list[int] = list(values)
        """四档业务值"""
        self._activeIndex: int = self._indexFor(activeValue)
        self.theme: MenuTheme = theme
        self.tickLabels: list[str] | None = tickLabels
        self.endLabels: tuple[str, str] | None = endLabels
        self.hasFocusRing: bool = False
        """键盘焦点环（与 Pill 同一套约定）"""
        self._dragging: bool = False
        self.setFixedHeight(SLIDER_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    # 找到某个业务值对应的档位索引
    def _indexFor(self, value: int) -> int:
        if value in self.values:
            return self.values.index(value)
        return 0

    # 当前档位值
    def currentValue(self) -> int:
        return self.values[self._activeIndex]

    # 某个档位圆心在控件内的 x 坐标
    def _tickX(self, index: int) -> float:
        count: int = len(self.values)
        if count <= 1:
            return self.width() / 2.0
        span: float = self.width() - 2 * SLIDER_INSET
        return SLIDER_INSET + span * index / (count - 1)

    # 由鼠标 x 反算最近档位（吸附）
    def _nearestIndex(self, x: float) -> int:
        span: float = self.width() - 2 * SLIDER_INSET
        if span <= 0:
            return 0
        ratio: float = (x - SLIDER_INSET) / span
        count: int = len(self.values)
        return max(0, min(count - 1, round(ratio * (count - 1))))

    # 外部同步选中态（像 Segmented.setActiveValue，不发信号）
    def setActiveValue(self, value: int) -> None:
        self._activeIndex = self._indexFor(value)
        self.update()

    # 切换主题后刷新配色
    def setTheme(self, theme: MenuTheme) -> None:
        self.theme = theme
        self.update()

    # 落到某档并派发信号（档位没变时不重复派发，避免拖动时刷屏）
    def _commitIndex(self, index: int) -> None:
        index = max(0, min(len(self.values) - 1, index))
        if index == self._activeIndex:
            return
        self._activeIndex = index
        self.update()
        self.valueSelected.emit(self.values[index])

    # 键盘左右调档
    def step(self, delta: int) -> None:
        self._commitIndex(self._activeIndex + delta)

    # 绘制轨道、刻度、滑块与标签
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt 约定的方法名
        """上半画滑杆，下半画数值/端文字；当前档标签加深加粗。"""
        del event
        painter: QPainter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            width: float = float(self.width())
            centerY: float = SLIDER_TRACK_H / 2.0
            left: float = SLIDER_INSET
            right: float = width - SLIDER_INSET
            knobX: float = self._tickX(self._activeIndex)

            offEdge: QColor = QColor(self.theme.segOffEdge)
            onEdge: QColor = QColor(self.theme.segOnEdge)
            onFill: QColor = QColor(self.theme.segOnFill)

            # 步骤 1：整条轨道底（未选中段）
            painter.setPen(QPen(offEdge, SLIDER_TRACK_THICK, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QLineF(QPointF(left, centerY), QPointF(right, centerY)))

            # 步骤 2：已走过的轨道（左端 → 滑块）用选中色加粗一点，形成进度感
            if knobX > left:
                painter.setPen(QPen(onEdge, SLIDER_TRACK_THICK + 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                painter.drawLine(QLineF(QPointF(left, centerY), QPointF(knobX, centerY)))

            # 步骤 3：四颗刻度点 —— 先铺一圈面板色底环把轨道断开，再画实色点；
            # 未到的用次文字色（与下方数值同色系），已走过的用选中色，都明显比轨道深
            painter.setPen(Qt.PenStyle.NoPen)
            tickR: float = SLIDER_TICK_R
            haloR: float = tickR + 1.4
            subInk: QColor = QColor(self.theme.subText)
            for index in range(len(self.values)):
                tickX: float = self._tickX(index)
                painter.setBrush(QColor(self.theme.panel))
                painter.drawEllipse(
                    QRectF(tickX - haloR, centerY - haloR, haloR * 2, haloR * 2)
                )
                painter.setBrush(onEdge if index <= self._activeIndex else subInk)
                painter.drawEllipse(
                    QRectF(tickX - tickR, centerY - tickR, tickR * 2, tickR * 2)
                )

            # 步骤 4：滑块 —— 面板色实心圆 + 选中描边（与开关圆钮同一套语言）
            painter.setBrush(onFill)
            painter.setPen(QPen(onEdge, 1.6))
            painter.drawEllipse(
                QRectF(knobX - SLIDER_KNOB_R, centerY - SLIDER_KNOB_R,
                       SLIDER_KNOB_R * 2, SLIDER_KNOB_R * 2)
            )

            # 步骤 5：下方标签
            labelTop: float = float(SLIDER_TRACK_H)
            labelH: float = float(SLIDER_LABEL_H)
            font: QFont = QFont(painter.font())
            font.setPixelSize(10)
            painter.setFont(font)
            if self.tickLabels is not None:
                for index, text in enumerate(self.tickLabels):
                    isActive: bool = index == self._activeIndex
                    activeFont: QFont = QFont(font)
                    activeFont.setWeight(QFont.Weight.DemiBold if isActive else QFont.Weight.Normal)
                    painter.setFont(activeFont)
                    painter.setPen(QColor(self.theme.text if isActive else self.theme.subText))
                    tickX = self._tickX(index)
                    painter.drawText(
                        QRectF(tickX - 18, labelTop, 36, labelH),
                        int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                        text,
                    )
            elif self.endLabels is not None:
                painter.setPen(QColor(self.theme.subText))
                painter.drawText(
                    QRectF(left - 4, labelTop, 60, labelH),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    self.endLabels[0],
                )
                painter.drawText(
                    QRectF(right - 56, labelTop, 60, labelH),
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    self.endLabels[1],
                )

            # 步骤 6：键盘焦点环
            if self.hasFocusRing:
                painter.setPen(QPen(QColor(255, 255, 255, 160), 1.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(
                    QRectF(1.5, 1.5, width - 3, SLIDER_TRACK_H - 3), 6, 6
                )
        finally:
            painter.end()

    # 按下即定位；同时开启拖动
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._commitIndex(self._nearestIndex(float(event.position().x())))
            event.accept()
            return
        super().mousePressEvent(event)

    # 拖动过程中逐档吸附
    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        if self._dragging:
            self._commitIndex(self._nearestIndex(float(event.position().x())))
            event.accept()
            return
        super().mouseMoveEvent(event)

    # 松手结束拖动
    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            event.accept()
            return
        super().mouseReleaseEvent(event)


class Pill(QWidget):
    """胶囊控件：圆角/椭圆底 + 文字 + 可选勾选。

    所有颜色都由外部注入（来自菜单主题），控件本身不持有任何写死的色值。
    """

    clicked = Signal()

    def __init__(
        self,
        text: str,
        fill: QColor,
        edge: QColor,
        ink: QColor,
        height: int = PILL_HEIGHT,
        cornerRadius: int | None = None,
        alignment: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignCenter,
        isSelected: bool = False,
        edgeWidth: float = 1.0,
        minWidth: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.text = text
        """胶囊文案"""
        self.fillColor = fill
        """填充色"""
        self.edgeColor = edge
        """描边色"""
        self.inkColor = ink
        """文字色"""
        self.hoverFill: QColor | None = None
        """悬停填充色（None 表示悬停不换底）"""
        self.hoverEdge: QColor | None = None
        """悬停描边色"""
        self.hoverInk: QColor | None = None
        """悬停文字色"""
        self.cornerRadius: float = float(height / 2 if cornerRadius is None else cornerRadius)
        """圆角半径，默认取高度一半（纯椭圆）"""
        self.baseCorner: float = self.cornerRadius
        """原始圆角，供圆角档位联动时按 cornerFor() 缩放（14 档保持原值）"""
        self.alignment: Qt.AlignmentFlag = alignment
        """文字对齐方式"""
        self.isSelected: bool = bool(isSelected)
        """是否处于选中态（选中靠近实心填充表达，不再画勾）"""
        self.plainColors: tuple[QColor, QColor, QColor] = (fill, edge, ink)
        """未选中时的三色"""
        self.selectedColors: tuple[QColor, QColor, QColor] = (fill, edge, ink)
        """选中时的三色（rebuild 时按状态写入）"""
        self.selectionProgress: float = 1.0 if isSelected else 0.0
        """选中过渡进度 0..1（只用于颜色插值，不影响任何尺寸）"""
        self._selectionAnim: QVariantAnimation | None = None
        self.barColor: QColor | None = None
        """未选中时左侧点缀标记的颜色（None 表示不画）"""
        self.barWidth: float = BAR_WIDTH
        """点缀标记宽度；档位胶囊用竖条，循环档位胶囊改成圆点"""
        self.barHeight: float = BAR_HEIGHT
        """点缀标记高度"""
        self.barRadius: float = BAR_RADIUS
        """点缀标记圆角；等于宽度一半时是圆形"""
        self.barInset: float = BAR_INSET
        """点缀标记距左边缘的距离"""
        self.rightText: str = ""
        """行尾右对齐的次文字（退出行用它显示版本号）"""
        self.rightInk: QColor | None = None
        """行尾次文字的颜色；None 表示跟随主文字色"""
        self.textPadding: int = 12
        """主文字左侧内缩；带竖条的小胶囊要留出竖条位置，所以可调"""
        self.edgeWidth: float = edgeWidth
        """描边宽度"""
        self.isInteractive: bool = True
        """是否可点（False 时置灰且不派发 clicked）"""
        self.isHovered: bool = False
        """鼠标是否悬停"""
        self.hasFocusRing: bool = False
        """是否绘制键盘焦点环"""
        self.setFixedHeight(int(height))
        self.setMinimumWidth(
            minWidth if minWidth is not None else (SEG_MIN_WIDTH if height == SEG_HEIGHT else 0)
        )
        self.setCursor(Qt.CursorShape.ArrowCursor if not self.isInteractive else Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    # 圆角档位联动：14 档保持原值，其余档按上限缩放
    def applyPanelCorner(self, panelCorner: int) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """按面板圆角档位重设本胶囊圆角并重绘。"""
        self.cornerRadius = cornerFor(self.baseCorner, panelCorner)
        self.update()

    # 尺寸建议：宽度由布局决定，高度固定
    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 约定的方法名
        """返回默认尺寸（宽 132、高为设定值）。"""
        return QSize(132, self.height())

    # 更新配色（悬停/选中状态变化时调用）
    def applyColors(self, fill: QColor, edge: QColor, ink: QColor) -> None:
        """刷新三色并重绘。"""
        self.fillColor = fill
        self.edgeColor = edge
        self.inkColor = ink
        self.update()

    # 写入「未选中 / 选中」两套颜色，并按需要播放过渡动画
    def setPalettes(
        self,
        plainColors: tuple[QColor, QColor, QColor],
        selectedColors: tuple[QColor, QColor, QColor],
        animate: bool = True,
    ) -> None:
        """设置双调色板；选中态从 0 平滑走到 1（仅颜色插值，不动尺寸）。"""
        self.plainColors = plainColors
        self.selectedColors = selectedColors
        self.applyColors(*self.currentColors())
        target: float = 1.0 if self.isSelected else 0.0
        if not animate or abs(self.selectionProgress - target) < 0.01:
            self.selectionProgress = target
            self.applyColors(*self.currentColors())
            return
        self.startSelectionAnimation(target)

    # 播放选中过渡（160ms，先快后慢）
    def startSelectionAnimation(self, target: float) -> None:
        """从当前进度过渡到目标进度。"""
        if self._selectionAnim is not None:
            self._selectionAnim.stop()
            self._selectionAnim.deleteLater()
        animation = QVariantAnimation(self)
        animation.setDuration(SELECTION_ANIM_MS)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.setStartValue(float(self.selectionProgress))
        animation.setEndValue(float(target))
        animation.valueChanged.connect(self.onSelectionProgress)
        animation.finished.connect(lambda: self.onSelectionProgress(target))
        self._selectionAnim = animation
        animation.start()

    # 进度变化：只重绘，不触发布局
    def onSelectionProgress(self, value: object) -> None:
        """接收动画进度并重绘。"""
        self.selectionProgress = float(value)
        self.applyColors(*self.currentColors())
        self.update()

    # 立刻结束过渡（测试与截图核对时用）
    def finishSelectionAnimation(self) -> None:
        """把过渡直接推到终点并停止动画。"""
        if self._selectionAnim is not None:
            self._selectionAnim.stop()
            self._selectionAnim.deleteLater()
            self._selectionAnim = None
        self.selectionProgress = 1.0 if self.isSelected else 0.0
        self.applyColors(*self.currentColors())
        self.update()

    # 当前应显示的三色（未选中 → 选中按进度插值）
    def currentColors(self) -> tuple[QColor, QColor, QColor]:
        """返回当前进度下的一组颜色。"""
        progress: float = self.selectionProgress
        return (
            mixColors(self.plainColors[0], self.selectedColors[0], progress),
            mixColors(self.plainColors[1], self.selectedColors[1], progress),
            mixColors(self.plainColors[2], self.selectedColors[2], progress),
        )

    # 设置置灰态：不可点、描边退成中性灰
    def setInteractive(self, isInteractive: bool, theme: MenuTheme) -> None:
        """切换可点/置灰两种外观。"""
        self.isInteractive = bool(isInteractive)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if self.isInteractive else Qt.CursorShape.ArrowCursor
        )
        if self.isInteractive:
            return
        if self.isSelected:
            # 选中 + 禁用：仍保留选中身份（略去饱和），否则"当前档位"就看不见了
            self.plainColors = self.selectedColors
            self.selectionProgress = 1.0
            self.applyColors(*self.selectedColors)
            return
        neutral: tuple[QColor, QColor, QColor] = (
            blend(theme.subText, theme.panel, 0.10),
            QColor("#6B7280"),
            QColor(theme.subText),
        )
        self.barColor = None
        self.plainColors = neutral
        self.selectedColors = neutral
        self.selectionProgress = 0.0
        self.applyColors(*neutral)

    # 绘制胶囊
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt 约定的方法名
        """画底、描边、文字、勾选与焦点环。"""
        del event
        painter: QPainter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            # 描边以路径为中心，外沿会多出半个线宽。选中态描边加粗到 2px 时，
            # 外沿越过控件边界被裁，纯椭圆两端就被削成方角 —— 表现为「切模式
            # 之后，新选中的那颗变形、没有圆角」。统一内缩 PILL_RECT_INSET
            # （覆盖 2px 描边外沿 1.0 + 抗锯齿余量 0.5），让所有状态共用同一条
            # 圆角路径，描边外沿都停在控件内 0.5 DIP，两端形状完全一致。
            # 注意：外部按文字宽算最小控件宽时必须补 PILL_RECT_INSET*2，否则
            # 卡最小宽的标签（「开机自启」）末字会被裁掉约 2 DIP（第三十五轮）。
            rect: QRectF = QRectF(self.rect()).adjusted(
                PILL_RECT_INSET, PILL_RECT_INSET,
                -PILL_RECT_INSET, -PILL_RECT_INSET,
            )
            radius: float = self.cornerRadius

            # 步骤 1：填充（悬停时用悬停色）
            fill: QColor = self.fillColor
            edge: QColor = self.edgeColor
            ink: QColor = self.inkColor
            if self.isHovered and self.isInteractive:
                fill = self.hoverFill if self.hoverFill is not None else fill
                edge = self.hoverEdge if self.hoverEdge is not None else edge
                ink = self.hoverInk if self.hoverInk is not None else ink
            if fill.alpha() > 0:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(fill)
                painter.drawRoundedRect(rect, radius, radius)

            # 步骤 1.5：左侧点缀竖条（选中态随进度淡出，避免实色底上多一条噪音）
            if self.barColor is not None:
                barAlpha: int = int(round(255 * (1.0 - self.selectionProgress)))
                if barAlpha > 4:
                    bar = QColor(self.barColor)
                    bar.setAlpha(barAlpha)
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(bar)
                    painter.drawRoundedRect(
                        QRectF(rect.left() + self.barInset,
                               rect.center().y() - self.barHeight / 2.0,
                               self.barWidth, self.barHeight),
                        self.barRadius, self.barRadius,
                    )

            # 步骤 2：描边（必须新建 QPen——上面 setPen(NoPen) 之后 painter.pen()
            #         取回的风格仍是 NoPen，直接改颜色会导致描边被静默跳过）
            edgePen = QPen(edge, self.edgeWidth)
            painter.setPen(edgePen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, radius, radius)

            # 步骤 3：文字（选中态加粗到 500，作为第三个不用看颜色的辨识信号）
            font = painter.font()
            font.setWeight(QFont.Weight.DemiBold if self.selectionProgress > 0.5 else QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(ink)
            textRect: QRectF = rect.adjusted(self.textPadding, 0, -12, 0)
            painter.drawText(textRect, int(self.alignment), self.text)

            # 步骤 3.5：行尾次文字（右对齐、比主文字小一号）
            if self.rightText:
                rightFont = QFont(font)
                pointSize: float = rightFont.pointSizeF()
                if pointSize > 0:
                    rightFont.setPointSizeF(max(pointSize - 1.0, 8.0))
                painter.setFont(rightFont)
                painter.setPen(self.rightInk if self.rightInk is not None else ink)
                painter.drawText(
                    textRect,
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
                    self.rightText,
                )

            # 步骤 4：键盘焦点环
            if self.hasFocusRing:
                painter.setPen(QPen(QColor(255, 255, 255, 160), 1.0))
                painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius - 1, radius - 1)
        finally:
            painter.end()

    # 进入：记录悬停并重绘
    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """鼠标进入时切到悬停配色。"""
        self.isHovered = True
        self.update()
        super().enterEvent(event)

    # 离开：恢复常态
    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """鼠标离开时恢复常态。"""
        self.isHovered = False
        self.update()
        super().leaveEvent(event)

    # 鼠标左键释放：在矩形内则派发点击
    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """左键释放且指针仍在控件内时发出 clicked。"""
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.isInteractive
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class Segmented(QWidget):
    """分段控件：一排等高胶囊，单选。"""

    valueSelected = Signal(object)

    def __init__(
        self,
        values: list[object],
        labels: list[str],
        activeValue: object,
        theme: MenuTheme,
        parent: QWidget | None = None,
        columns: int = 0,
    ) -> None:
        """columns > 0 时按每行 columns 个换行排成网格（主题行用 3 列），否则单行横排。"""
        super().__init__(parent)
        self.values: list[object] = list(values)
        """每个分段对应的业务值"""
        self.buttons: list[Pill] = []
        """分段胶囊（供测试与键盘导航使用）"""
        self.theme: MenuTheme = theme
        wrapping: bool = columns > 0
        rowCount: int = (len(values) + columns - 1) // columns if wrapping else 1
        # 换行网格里每行最多 3 个，宽度足够，用回标准最小宽；单行四档才需要窄胶囊
        # 换行网格里列数由调用方决定，按最窄档算才不会溢出：
        # 4 列时 4×56+3×6=242 ≤ 248 可用宽（用 72 会到 306，第 4 列被裁掉）
        minPillWidth: int = SEG_MIN_WIDTH_NARROW if wrapping else SEG_MIN_WIDTH
        if wrapping:
            # 所有项都进同一个网格：不满一行就空着右侧，不做居中/拉伸的特殊处理，
            # 列对齐比「看起来填满」更重要（用户明确要求绀蓝按普通排序）。
            grid: QGridLayout = QGridLayout(self)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(SEG_GAP)
            for columnIndex in range(columns):
                grid.setColumnStretch(columnIndex, 1)
        else:
            row: QHBoxLayout = QHBoxLayout(self)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(SEG_GAP)
        for index, (value, label) in enumerate(zip(values, labels)):
            isActive: bool = value == activeValue
            pill = Pill(
                label,
                self.segFill(isActive),
                self.segEdge(isActive),
                self.segInk(isActive),
                height=SEG_HEIGHT,
                minWidth=minPillWidth,
            )
            self.applyHoverStyle(pill, isActive)
            pill.clicked.connect(lambda target=value: self.onPillClicked(target))
            if wrapping:
                grid.addWidget(pill, index // columns, index % columns)
            else:
                row.addWidget(pill, 1)
            self.buttons.append(pill)
        self.setFixedHeight(
            SEG_HEIGHT if rowCount == 1 else rowCount * SEG_HEIGHT + SEG_GAP * (rowCount - 1)
        )

    # 悬停样式：与模式胶囊同一套规则——未选中才变，已选中保持不动
    def applyHoverStyle(self, pill: Pill, isActive: bool) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """给分段胶囊装上悬停反馈。

        与档位胶囊对齐的口径：
            * 未选中：悬停时底色微微抬起（用主题的 hoverFill），描边与文字不变；
            * 已选中：悬停不改变任何颜色（否则会和"选中"本身混淆）。
        """
        if isActive:
            pill.hoverFill = None
            pill.hoverEdge = None
            pill.hoverInk = None
            return
        pill.hoverFill = QColor(self.theme.hoverFill)
        pill.hoverEdge = None
        pill.hoverInk = None

    # 选中态的底色
    def segFill(self, isActive: bool) -> QColor:
        """选中填主题色块，未选中填该主题的 segOffFill（不透明主题=面板色，清透=全透明）。"""
        return QColor(self.theme.segOnFill) if isActive else QColor(self.theme.segOffFill)

    # 选中态的描边
    def segEdge(self, isActive: bool) -> QColor:
        """选中描边更深一档。"""
        return QColor(self.theme.segOnEdge) if isActive else QColor(self.theme.segOffEdge)

    # 选中态的文字
    def segInk(self, isActive: bool) -> QColor:
        """选中文字用主文字色，未选中用次文字色。"""
        return QColor(self.theme.segOnText) if isActive else QColor(self.theme.subText)

    # 刷新选中项
    def setActiveValue(self, activeValue: object) -> None:
        """把选中态切到指定值（描边同步加粗到 2px，与档位胶囊同一套辨识信号）。"""
        for value, pill in zip(self.values, self.buttons):
            isActive: bool = value == activeValue
            pill.edgeWidth = 2.0 if isActive else 1.0
            pill.applyColors(self.segFill(isActive), self.segEdge(isActive), self.segInk(isActive))
            self.applyHoverStyle(pill, isActive)

    # 圆角档位联动：把所有分段胶囊一起缩放（14 档保持原值）
    def applyPanelCorner(self, panelCorner: int) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        for pill in self.buttons:
            pill.applyPanelCorner(panelCorner)

    # 分段点击：更新高亮并对外发信号
    def onPillClicked(self, value: object) -> None:
        """先切高亮，再派发业务信号。"""
        self.setActiveValue(value)
        self.valueSelected.emit(value)


class Switch(QWidget):
    """开关控件：轨道 + 圆钮。"""

    toggled = Signal()

    def __init__(self, isOn: bool, theme: MenuTheme, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.isOn: bool = bool(isOn)
        """当前是否为开启"""
        self.theme: MenuTheme = theme
        self.cornerRadius: float = float(SWITCH_HEIGHT / 2)
        """轨道圆角，默认半高（纯椭圆）；随圆角档位联动"""
        self.baseCorner: float = self.cornerRadius
        self.setFixedSize(SWITCH_WIDTH, SWITCH_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    # 圆角档位联动
    def applyPanelCorner(self, panelCorner: int) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        self.cornerRadius = cornerFor(self.baseCorner, panelCorner)
        self.update()

    # 设置开关状态
    def setOn(self, isOn: bool) -> None:
        """更新状态并重绘。"""
        self.isOn = bool(isOn)
        self.update()

    # 绘制轨道与圆钮
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt 约定的方法名
        """按状态画轨道与钮。"""
        del event
        painter: QPainter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            track: QColor = QColor(self.theme.track) if self.isOn else QColor(self.theme.segOffEdge)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(track)
            painter.drawRoundedRect(
                QRectF(0, 0, SWITCH_WIDTH, SWITCH_HEIGHT),
                self.cornerRadius, self.cornerRadius,
            )
            # 开启态圆点跟随轨道反色：曜黑的纯白轨道上白点会直接消失；
            # 关闭态保持原有的白点不动（用户明确要求保留现状）
            knobColor: QColor = (
                contrastInk(self.theme.track) if self.isOn else QColor("#FFFFFF")
            )
            painter.setBrush(knobColor)
            knobX: float = SWITCH_WIDTH - 17.0 if self.isOn else 3.0
            painter.drawEllipse(QRectF(knobX, 3, 14, 14))
        finally:
            painter.end()

    # 点击切换状态
    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """左键释放时取反并派发 toggled。"""
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.setOn(not self.isOn)
            self.toggled.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class HoverLabel(QLabel):
    """能感知鼠标进出与点击的图标标签（QLabel 本身不提供这些信号）。"""

    hovered = Signal()
    """鼠标移入"""
    unhovered = Signal()
    """鼠标移出"""
    clicked = Signal()
    """左键点击"""

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """鼠标进入时通知外部。"""
        self.hovered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """鼠标离开时通知外部。"""
        self.unhovered.emit()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """左键在自身范围内释放时发点击信号。"""
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class SwitchRow(QWidget):
    """带开关的行为行（开机自启 / 自由拖动）。

    可选在文字后面挂两个同款小胶囊：一个只做说明（如「Shift+Click」），
    另一个是可点的动作胶囊。两者共用同一套配色与间距，视觉上成对。
    """

    resetRequested = Signal()
    """点击动作胶囊：请求把指示环归位到初始位置"""

    def __init__(
        self,
        text: str,
        isOn: bool,
        theme: MenuTheme,
        parent: QWidget | None = None,
        hint: str = "",
        action: str = "",
        actionHint: str = "",
        labelAlignRight: bool = False,
    ) -> None:
        super().__init__(parent)
        self.theme: MenuTheme = theme
        self.setFixedHeight(ROW_HEIGHT)
        self.hintLabel: QLabel | None = None
        """文字后的说明胶囊；没有时 None"""
        self.actionLabel: HoverLabel | None = None
        """说明胶囊后面的动作按钮；没有时 None"""
        layout: QHBoxLayout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # 间距一律显式控制：胶囊成对出现，前后留白必须一致
        layout.setSpacing(0)
        self.label: Pill = Pill(
            text,
            QColor(0, 0, 0, 0),
            QColor(0, 0, 0, 0),
            QColor(theme.text),
            height=ROW_HEIGHT,
            cornerRadius=ACTION_RADIUS,
            alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )
        # 文字区只做说明，点了没有任何反应：因此**不给悬停配色**，
        # 也不接收鼠标事件（否则鼠标移上去会出现"可点"的假象，用户实测指出这一点）。
        # 真正可交互的只有右侧开关和「退出」行。
        self.label.isInteractive = False
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # 三种排法，决定胶囊和开关落在哪：
        #   靠右对齐（复位）      → [stretch][标签][8][开关]
        #   带胶囊的整行（自由拖动）→ [标签拉伸][6][胶囊][6][开关]，标签吃掉剩余 ≈123
        #   半格里的普通行        → [标签最小宽][stretch][开关]
        # 「带胶囊的整行」**不能**靠尾部 stretch 把开关推右：那样标签会按 sizeHint 拿 132，
        # 剩余空间被吃光，胶囊直接粘在开关上（2026-11-13 用户截图确认过的坑）。
        textWidth: int = self.label.fontMetrics().horizontalAdvance(text)
        # + PILL_RECT_INSET*2：paintEvent 的路径内缩会把文字区两侧各吃掉一点，
        # 只按旧公式算时「开机自启」的末字「启」被裁（第三十四轮回归，第三十五轮修）
        minLabelWidth: int = (
            textWidth + PILL_TEXT_PADDING + int(PILL_RECT_INSET * 2)
        )
        self.switch: Switch = Switch(isOn, theme)

        capsuleQss: str = (
            "  border-radius: 9px;"
            "  padding: 0px 6px;"
            "  font-size: 11px;"
            "  font-weight: bold;"
        )
        inkName: str = contrastInk(theme.track).name()
        if hint:
            # 说明胶囊：轨道色做底 + 自动反色文字，纯展示不接收鼠标
            self.hintLabel = QLabel(hint, self)
            self.hintLabel.setObjectName("switchRowHint")
            self.hintLabel.setStyleSheet(
                "QLabel#switchRowHint {"
                f"  color: {inkName};"
                f"  background-color: {theme.track};"
                f"{capsuleQss}"
                "}"
            )
            self.hintLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.hintLabel.setFixedHeight(HINT_HEIGHT)
            self.hintLabel.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )
        if action:
            # 动作胶囊：与说明胶囊同底同字色，但可以点
            self.actionLabel = HoverLabel(action, self)
            self.actionLabel.setObjectName("switchRowAction")
            self.actionLabel.setStyleSheet(
                "QLabel#switchRowAction {"
                f"  color: {inkName};"
                f"  background-color: {theme.track};"
                f"{capsuleQss}"
                "}"
            )
            self.actionLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.actionLabel.setFixedHeight(HINT_HEIGHT)
            self.actionLabel.setCursor(Qt.CursorShape.PointingHandCursor)
            if actionHint:
                self.actionLabel.setToolTip(actionHint)
            self.actionLabel.clicked.connect(self.resetRequested.emit)

        if labelAlignRight:
            self.label.setFixedWidth(minLabelWidth)
            layout.addStretch(1)
            layout.addWidget(self.label)
            layout.addSpacing(LABEL_TO_SWITCH_GAP)
        elif self.hintLabel is not None or self.actionLabel is not None:
            layout.addWidget(self.label, 1)
            for capsule in (self.hintLabel, self.actionLabel):
                if capsule is None:
                    continue
                layout.addSpacing(CAPSULE_GAP)
                layout.addWidget(capsule, 0, Qt.AlignmentFlag.AlignVCenter)
            layout.addSpacing(CAPSULE_GAP)
        else:
            self.label.setFixedWidth(minLabelWidth)
            layout.addWidget(self.label)
            layout.addStretch(1)
        layout.addWidget(self.switch)

    # 圆角档位联动：标签、开关轨道与说明胶囊一起变
    def applyPanelCorner(self, panelCorner: int) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        self.label.applyPanelCorner(panelCorner)
        self.switch.applyPanelCorner(panelCorner)
        radius: float = cornerFor(9, panelCorner)
        for capsule in (self.hintLabel, self.actionLabel):
            if capsule is not None:
                capsule.setStyleSheet(qssWithCorner(capsule.styleSheet(), radius))


class ActionRow(QWidget):
    """只有右侧一个描边胶囊按钮的行（如「复位 ›」）。

    为什么用**空心描边**而不是 Shift+Click 那种实心胶囊：
        菜单里「图标大小」「主题」都是空心描边胶囊，用户已经把它们理解成"能点"；
        实心填充的是纯说明标签。空心 = 按钮、实心 = 标签，这是既有的视觉约定，
        不需要发明新样式（2026-11-14 与用户确认）。
    """

    clicked = Signal()
    """按钮被点击"""

    def __init__(
        self,
        text: str,
        theme: MenuTheme,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.theme: MenuTheme = theme
        self.setFixedHeight(ROW_HEIGHT)
        layout: QHBoxLayout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        # 靠右对齐：右边缘与左半格的开关右边缘在同一条竖线上
        layout.addStretch(1)

        baseQss: str = (
            "  border-radius: 9px;"
            "  padding: 0px 7px;"
            "  font-size: 11px;"
            f"  color: {theme.text};"
        )
        self.normalQss: str = (
            "QLabel#actionCapsule {"
            f"{baseQss}"
            "  background-color: transparent;"
            f"  border: 1px solid {theme.segOffEdge};"
            "}"
        )
        self.hoverQss: str = (
            "QLabel#actionCapsule {"
            f"{baseQss}"
            f"  background-color: {theme.hoverFill};"
            f"  border: 1px solid {theme.segOnEdge};"
            "}"
        )
        # 箭头用 › 而不是 →：更轻，不抢文字，也是桌面端菜单里常见的"可执行"暗示
        self.button: HoverLabel = HoverLabel(f"{text}  ›", self)
        self.button.setObjectName("actionCapsule")
        self.button.setStyleSheet(self.normalQss)
        self.button.setFixedHeight(HINT_HEIGHT)
        self.button.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.hovered.connect(lambda: self.button.setStyleSheet(self.hoverQss))
        self.button.unhovered.connect(lambda: self.button.setStyleSheet(self.normalQss))
        self.button.clicked.connect(self.clicked.emit)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)

    # 圆角档位联动：动作胶囊随面板一起变
    def applyPanelCorner(self, panelCorner: int) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        radius: float = cornerFor(9, panelCorner)
        self.normalQss = qssWithCorner(self.normalQss, radius)
        self.hoverQss = qssWithCorner(self.hoverQss, radius)
        self.button.setStyleSheet(self.normalQss)


class CapsuleMenu(QWidget):
    """自绘右键菜单弹层。"""

    modeSelected = Signal(object)
    """选择了某个档位（参数为 RingMode）"""
    iconSizeSelected = Signal(int)
    """选择了图标尺寸"""
    cornerSelected = Signal(int)
    """选择了面板圆角档位（值为 CORNER_STEPS 之一）"""
    themeSelected = Signal(str)
    """选择了菜单主题"""
    calibrationRequested = Signal()
    """请求校准（Shift + 右键时的那一行）"""
    autoStartToggled = Signal()
    """切换开机自启"""
    freeDragToggled = Signal()
    """切换自由拖动"""
    cycleModeToggled = Signal(object, bool)
    """循环档位：参数为（档位, 点击后是否应参与循环）"""
    positionResetRequested = Signal()
    """点击锁按钮：把指示环归位到初始位置"""
    quitRequested = Signal()
    """退出程序"""

    def __init__(self, logger: logging.Logger, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.logger: logging.Logger = logger
        """日志器"""
        self.modePills: dict[RingMode, Pill] = {}
        """四个档位胶囊（固定枚举顺序；与双击循环范围无关）"""
        self.iconSegment: Segmented | None = None
        """兼容旧调用：图标大小分段控件（已改为滑杆，展开时恒为 None）"""
        self.iconSlider: TickSlider | None = None
        """图标大小滑杆（24/32/40/48 四档）"""
        self.cornerSlider: TickSlider | None = None
        """圆角滑杆（矩形 → 圆润 四档）"""
        self.themeSegment: Segmented | None = None
        """主题分段控件"""
        self.autoStartRow: SwitchRow | None = None
        """开机自启行"""
        self.freeDragRow: SwitchRow | None = None
        """自由拖动行"""
        self.cyclePills: dict[RingMode, Pill] = {}
        """循环档位行的四个小胶囊"""
        self._cycleModes: list[RingMode] = list(SWITCHABLE_MODES)
        """当前参与循环的档位（点击时以它为准，不能用构建时捕获的值）"""
        self.calibrationRow: Pill | None = None
        """校准行（仅 Shift + 右键出现）"""
        self.exitRow: Pill | None = None
        """退出行"""
        self.leftLayout: QVBoxLayout | None = None
        """左列（功能）布局，供测试核对行序"""
        self.rightLayout: QVBoxLayout | None = None
        """右列（外观）布局，收起时为 None"""
        self._content: QWidget | None = None
        self._focusables: list[QWidget] = []
        self._focusIndex: int = -1
        self.isAppearanceVisible: bool = False
        """右侧外观列是否展开；默认收起，点「外观」行才展开"""
        self._lastRebuildArgs: dict[str, object] = {}
        """上一次 rebuild 的参数，切页时用它原地重建"""
        self.appearanceRow: Pill | None = None
        """左列的「外观」开关行"""
        self._theme: MenuTheme = themeFor("dark")
        self._panelCorner: int = DEFAULT_PANEL_CORNER
        """当前面板圆角档位；paintEvent 与所有胶囊联动都读它"""
        # 步骤 1：弹层窗口属性——无边框、透明底。
        # **必须用 Qt.Tool 而不是 Qt.Popup**：Popup 在 Windows 上不创建 per-pixel alpha
        # 合成层，`WA_TranslucentBackground` 会静默失效，圆角外侧只能露出窗口实底
        # （2026-11-14 实测：右下角先出现深色尖角 → 清透明无效 → setMask 又变成四角锯齿）。
        # 圆环和提示条都用 Qt.Tool，透明一直是正常的，这里对齐它们。
        # 点外部关闭改由 focusOutEvent 负责（Tool 没有 Popup 的自动关闭语义）。
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(PANEL_WIDTH)
        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

    # 按当前状态重建整块面板
    def rebuild(
        self,
        themeName: str,
        switchableModes: list[RingMode],
        currentMode: RingMode | None,
        iconSize: int,
        iconSizes: tuple[int, ...],
        autoStartEnabled: bool,
        freeDragEnabled: bool,
        canSwitchModes: bool,
        isCalibrating: bool,
        showCalibration: bool,
        isPositionDefault: bool = True,
        cycleModes: list[RingMode] | None = None,
        appVersion: str = "",
        appearanceVisible: bool | None = None,
        resize: bool = True,
        panelCorner: int = DEFAULT_PANEL_CORNER,
    ) -> None:
        """重建面板内容。

        Args:
            themeName: 主题名（dark/light/mist/purple/brown/cyan）。
            switchableModes: 2×2 网格展示的档位（固定为全部可切换档位,
                与「循环档位」无关——循环只决定双击轮转，不能少画按钮）。
            currentMode: 当前档位，None 表示未知。
            iconSize: 当前图标尺寸。
            iconSizes: 可选尺寸列表。
            autoStartEnabled: 开机自启当前状态。
            freeDragEnabled: 自由拖动当前状态（开启后可按住 Shift 拖动指示环）。
            canSwitchModes: 档位是否可点（模式未知/校准中为 False）。
            isCalibrating: 是否正在校准。
            showCalibration: 是否显示校准行（Shift + 右键）。
            isPositionDefault: 指示环是否停在初始位置（决定「复位」开关的状态）。
            cycleModes: 参与双击循环的档位；None 表示四档全参与。
            appVersion: 退出行右侧显示的版本号，空串表示不显示。
            panelCorner: 面板圆角档位（CORNER_STEPS 之一），联动面板与全部胶囊。
        """
        self._panelCorner = (
            panelCorner if panelCorner in CORNER_STEPS else DEFAULT_PANEL_CORNER
        )
        if appearanceVisible is not None:
            self.isAppearanceVisible = bool(appearanceVisible)
        self._lastRebuildArgs = {
            "themeName": themeName,
            "switchableModes": list(switchableModes),
            "currentMode": currentMode,
            "iconSize": iconSize,
            "iconSizes": iconSizes,
            "autoStartEnabled": autoStartEnabled,
            "freeDragEnabled": freeDragEnabled,
            "canSwitchModes": canSwitchModes,
            "isCalibrating": isCalibrating,
            "showCalibration": showCalibration,
            "isPositionDefault": isPositionDefault,
            "cycleModes": list(cycleModes) if cycleModes else None,
            "appVersion": appVersion,
            "panelCorner": self._panelCorner,
        }
        self._theme = themeFor(themeName)
        self.modePills = {}
        self.cyclePills = {}
        self.appearanceRow = None
        self.autoStartRow = None
        self.exitRow = None
        self.iconSegment = None
        self.iconSlider = None
        self.cornerSlider = None
        self.themeSegment = None
        self.freeDragRow = None
        self.resetRow = None
        self._focusables = []
        self._focusIndex = -1

        # 步骤 1：换掉旧内容。**先挂新内容再摘旧内容**：反过来会让布局短暂为空，
        # 窗口被压成高度 0 再长回来，换主题时肉眼就是闪一下。
        previousContent: QWidget | None = self._content
        content: QWidget = QWidget(self)
        self._content = content
        self.layout().addWidget(content)
        if previousContent is not None:
            self.layout().removeWidget(previousContent)
            previousContent.deleteLater()

        # 左右两列同时排：左列功能、右列外观（图标大小 + 主题）。
        # 两列各自装一个定宽容器，列宽恒等于「单列面板可用宽度」，不会互相挤压。
        columns: QHBoxLayout = QHBoxLayout(content)
        columns.setContentsMargins(PANEL_PADDING, PANEL_PADDING, PANEL_PADDING, PANEL_PADDING)
        columns.setSpacing(COLUMN_GAP)
        columnWidth: int = PANEL_WIDTH - PANEL_PADDING * 2
        leftBox: QWidget = QWidget(content)
        leftBox.setFixedWidth(columnWidth)
        column: QVBoxLayout = QVBoxLayout(leftBox)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.leftLayout = column
        columns.addWidget(leftBox)
        appearanceColumn: QVBoxLayout | None = None
        if self.isAppearanceVisible:
            rightBox: QWidget = QWidget(content)
            rightBox.setFixedWidth(columnWidth)
            appearanceColumn = QVBoxLayout(rightBox)
            appearanceColumn.setContentsMargins(0, 0, 0, 0)
            appearanceColumn.setSpacing(0)
            self.rightLayout = appearanceColumn
            columns.addWidget(rightBox)

        # 步骤 2：2×2 档位网格
        grid: QGridLayout = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(GRID_GAP)
        grid.setVerticalSpacing(GRID_GAP)
        for index, mode in enumerate(switchableModes[:4]):
            isSelected: bool = mode is currentMode
            plainFill, plainEdge, plainInk = modePillColors(self._theme, mode)
            selectedFill, selectedEdge, selectedInk = modePillColors(
                self._theme, mode, isSelected=True
            )
            pill = Pill(
                MODE_LABELS.get(mode, "未知"),
                plainFill,
                plainEdge,
                plainInk,
                height=PILL_HEIGHT,
                isSelected=isSelected,
                # 选中态描边加粗到 2px，是"选中"的第二个信号（第一个是近实心填充）
                edgeWidth=2.0 if isSelected else 1.0,
            )
            pill.setPalettes(
                (plainFill, plainEdge, plainInk),
                (selectedFill, selectedEdge, selectedInk),
                animate=False,
            )
            hoverFill, hoverEdge, hoverInk = modePillColors(
                self._theme, mode, isHovered=True, isSelected=isSelected
            )
            pill.hoverFill = hoverFill
            pill.hoverEdge = hoverEdge
            pill.hoverInk = hoverInk
            # 未选中才有竖条；选中态整格实色，竖条会在过渡里淡出
            pill.barColor = barColorFor(self._theme, mode)
            pill.setInteractive(canSwitchModes, self._theme)
            pill.clicked.connect(lambda target=mode: self.onModeClicked(target))
            grid.addWidget(pill, index // 2, index % 2)
            self.modePills[mode] = pill
            self._focusables.append(pill)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        column.addLayout(grid)
        column.addSpacing(GROUP_GAP)

        # 步骤 2.5：循环档位（哪几档参与双击循环；关掉的档不参与轮转）
        activeCycle: list[RingMode] = (
            list(cycleModes) if cycleModes else list(SWITCHABLE_MODES)
        )
        self._cycleModes = list(activeCycle)
        column.addWidget(self.buildLabel("循环档位"))
        column.addSpacing(SUB_GAP)
        cycleRow: QWidget = QWidget(self)
        cycleLayout: QHBoxLayout = QHBoxLayout(cycleRow)
        cycleLayout.setContentsMargins(0, 0, 0, 0)
        cycleLayout.setSpacing(CAPSULE_GAP)
        self.cyclePills = {}
        for mode in SWITCHABLE_MODES:
            isInCycle: bool = mode in activeCycle
            chipFill: QColor = QColor(
                self._theme.segOnFill if isInCycle else self._theme.segOffFill
            )
            chipEdge: QColor = QColor(
                self._theme.segOnEdge if isInCycle else self._theme.segOffEdge
            )
            chipInk: QColor = QColor(
                self._theme.segOnText if isInCycle else self._theme.subText
            )
            chip = Pill(
                MODE_SHORT_LABELS.get(mode, "未知"),
                chipFill,
                chipEdge,
                chipInk,
                height=CYCLE_CHIP_HEIGHT,
                cornerRadius=CYCLE_CHIP_RADIUS,
                alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
            chip.hoverFill = QColor(self._theme.hoverFill)
            chip.hoverEdge = QColor(self._theme.segOnEdge)
            # 圆点占 7~13、文字从 16 起；与档位胶囊的竖条同一套元素，只是形状不同
            chip.barWidth = 6.0
            chip.barHeight = 6.0
            chip.barRadius = 3.0
            chip.barInset = 7.0
            chip.textPadding = 16
            # 圆点用该档的代表色，与上方档位胶囊的竖条呼应；移出循环就不画
            chip.barColor = QColor(colorForMode(mode)) if isInCycle else None
            chip.clicked.connect(lambda target=mode: self.onCycleChipClicked(target))
            cycleLayout.addWidget(chip, 1)
            self.cyclePills[mode] = chip
            self._focusables.append(chip)
        column.addWidget(cycleRow)
        column.addSpacing(SUB_GAP)

        # 步骤 2.6：外观开关——控制右侧外观列的展开/收起（默认展开）
        self.appearanceRow = Pill(
            "外观",
            QColor(self._theme.segOffFill),
            QColor(self._theme.segOffEdge),
            QColor(self._theme.segOnText),
            height=ROW_HEIGHT,
            alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )
        self.appearanceRow.rightText = "‹" if self.isAppearanceVisible else "›"
        self.appearanceRow.rightInk = QColor(self._theme.subText)
        self.appearanceRow.hoverFill = QColor(self._theme.hoverFill)
        self.appearanceRow.hoverEdge = QColor(self._theme.segOnEdge)
        self.appearanceRow.clicked.connect(self.onAppearanceClicked)
        column.addWidget(self.appearanceRow)
        self._focusables.append(self.appearanceRow)
        column.addSpacing(GROUP_GAP)

        # 步骤 5：自由拖动（开启后按住 Shift + 左键才能拖动，单按左键仍然无效）
        self.freeDragRow = SwitchRow(
            "自由拖动",
            freeDragEnabled,
            self._theme,
            hint="Shift+Click",
        )
        self.freeDragRow.switch.toggled.connect(lambda: self.freeDragToggled.emit())
        column.addWidget(self.freeDragRow)
        self._focusables.append(self.freeDragRow.label)

        # 步骤 5.1：开机自启；**环偏离原位**时同一行右侧才出现「复位 ›」
        column.addSpacing(SUB_GAP)
        pairRow: QWidget = QWidget(self)
        pairLayout: QHBoxLayout = QHBoxLayout(pairRow)
        pairLayout.setContentsMargins(0, 0, 0, 0)
        pairLayout.setSpacing(ROW_PAIR_GAP)
        self.autoStartRow = SwitchRow("开机自启", autoStartEnabled, self._theme)
        self.autoStartRow.switch.setEnabled(not isCalibrating)
        self.autoStartRow.switch.toggled.connect(lambda: self.autoStartToggled.emit())
        pairLayout.addWidget(self.autoStartRow, 1)
        self._focusables.append(self.autoStartRow.label)
        if not isPositionDefault:
            # 只有环真的偏离原位时才有可复位的对象；在原位时这一格不出现，
            # 让开机自启占满整行。与自由拖动开关无关——关着开关也可能锁在别处。
            self.resetRow = ActionRow("复位", self._theme)
            self.resetRow.clicked.connect(
                lambda: self.positionResetRequested.emit()
            )
            pairLayout.addWidget(self.resetRow, 1)
        column.addWidget(pairRow)

        # 步骤 6：校准行——只有按住 Shift 右键才出现
        self.calibrationRow = None
        if showCalibration:
            column.addSpacing(EXIT_GAP)
            calibration = Pill(
                "校准模式值",
                QColor(self._theme.panel),
                QColor(self._theme.segOffEdge),
                QColor(self._theme.text),
                height=ROW_HEIGHT,
                cornerRadius=ACTION_RADIUS,
                alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
            calibration.hoverFill = QColor(self._theme.hoverFill)
            calibration.hoverEdge = QColor(self._theme.segOnEdge)
            calibration.clicked.connect(self.onCalibrationClicked)
            calibration.setInteractive(not isCalibrating, self._theme)
            column.addWidget(calibration)
            self.calibrationRow = calibration
            self._focusables.append(calibration)

        # 步骤 7：退出（浅红描边；文字左对齐，行尾右侧放版本号）
        column.addSpacing(EXIT_GAP)
        exitRow: Pill = Pill(
            "退出",
            QColor(0, 0, 0, 0),
            QColor(self._theme.exitEdge),
            QColor(self._theme.exitText),
            height=ROW_HEIGHT,
            cornerRadius=ACTION_RADIUS,
            alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
        )
        exitRow.rightText = appVersion
        exitRow.rightInk = QColor(self._theme.subText)
        exitRow.hoverFill = QColor(self._theme.exitHoverFill)
        exitRow.hoverEdge = QColor(self._theme.exitHoverEdge)
        exitRow.hoverInk = QColor(self._theme.exitHoverText)
        exitRow.clicked.connect(self.onQuitClicked)
        column.addWidget(exitRow)
        self.exitRow = exitRow
        self._focusables.append(exitRow)

        # 步骤 8：右列外观（图标大小 + 圆角 + 主题），与左列同时显示。
        # 高度由左列决定（356），右列把剩余空间用等权 stretch 摊到组间，
        # 不再把 140+ DIP 全堆在底部形成一整块空洞（用户截图红框）。
        if self.isAppearanceVisible and appearanceColumn is not None:
            self._addAppearanceRows(
                appearanceColumn, themeName, iconSize, iconSizes, self._panelCorner
            )
        # 步骤 8.5：圆角档位统一联动面板与所有胶囊。默认 14 档逐像素等于现状。
        for widget in content.findChildren(QWidget):
            applyCorner = getattr(widget, "applyPanelCorner", None)
            if callable(applyCorner):
                applyCorner(self._panelCorner)
        targetWidth: int = (
            PANEL_WIDTH * 2 + COLUMN_GAP if self.isAppearanceVisible else PANEL_WIDTH
        )
        self.setFixedWidth(targetWidth)
        if resize:
            # 先让布局算完再 adjustSize：新建的 content 还没激活布局时 sizeHint 是 0，
            # 直接 adjustSize 会把窗口压成高度 0，下一帧再长回来 —— 那就是「闪一下」。
            self.layout().activate()
            self.adjustSize()

    # 外观列内容：图标大小滑杆 + 圆角滑杆 + 主题网格
    def _addAppearanceRows(
        self,
        column: QVBoxLayout,
        themeName: str,
        iconSize: int,
        iconSizes: tuple[int, ...],
        panelCorner: int,
    ) -> None:
        """把外观三组填进右列，组间用等权 stretch 均匀分摊剩余高度。

        面板总高恒由左列决定（356）。这里不再在末尾单独 addStretch，
        而是把空白切成三份夹在各组之间，既保留正常空隙又不留整块空洞。
        """
        # 顶部留白与组间留白同源，等权分摊，避免「顶部空洞」或「底部大空白」
        column.addStretch(1)

        # 步骤 3：图标大小 —— 四档滑杆，下方标 24/32/40/48
        column.addWidget(self.buildLabel("图标大小"))
        column.addSpacing(SUB_GAP)
        self.iconSlider = TickSlider(
            list(iconSizes), iconSize, self._theme,
            tickLabels=[str(size) for size in iconSizes],
        )
        self.iconSlider.valueSelected.connect(
            lambda value: self.iconSizeSelected.emit(int(value))
        )
        column.addWidget(self.iconSlider)
        self._focusables.append(self.iconSlider)
        column.addStretch(1)

        # 步骤 3.5：圆角 —— 四档滑杆，下方只标「矩形 / 圆润」，不标数值
        column.addWidget(self.buildLabel("圆角"))
        column.addSpacing(SUB_GAP)
        self.cornerSlider = TickSlider(
            list(CORNER_STEPS), panelCorner, self._theme,
            endLabels=("矩形", "圆润"),
        )
        self.cornerSlider.valueSelected.connect(
            lambda value: self.cornerSelected.emit(int(value))
        )
        column.addWidget(self.cornerSlider)
        self._focusables.append(self.cornerSlider)
        column.addStretch(1)

        # 步骤 4：主题 —— 12 套按 4 列排成 3 行，保持既有网格不变
        column.addWidget(self.buildLabel("主题"))
        column.addSpacing(SUB_GAP)
        themeNames: list[str] = list(ALL_MENU_THEMES)
        themeLabels: list[str] = [THEMES[name].label for name in themeNames]
        self.themeSegment = Segmented(
            themeNames, themeLabels, themeName, self._theme, columns=4
        )
        self.themeSegment.valueSelected.connect(lambda value: self.themeSelected.emit(str(value)))
        column.addWidget(self.themeSegment)
        self._focusables.extend(self.themeSegment.buttons)
        column.addStretch(1)

    # 生成分组标签（11px 次文字色，整行居中，不参与交互）
    def buildLabel(self, text: str) -> Pill:  # noqa: N802 - 与 Qt 命名风格保持一致
        """返回一个不可交互的纯文字标签（水平居中）。"""
        label: Pill = Pill(
            text,
            QColor(0, 0, 0, 0),
            QColor(0, 0, 0, 0),
            # 标签比正文压一档、比纯次文字提一档：既不抢胶囊的注意力，也不至于糊在底色里
            blend(self._theme.text, self._theme.panel, 0.74),
            height=LABEL_HEIGHT,
            cornerRadius=0,
            alignment=Qt.AlignmentFlag.AlignCenter,
        )
        label.isInteractive = False
        return label

    # 档位点击：先关面板再通知，避免关闭动画期间仍可连点
    def onModeClicked(self, mode: RingMode) -> None:
        """派发档位选择。"""
        self.hide()
        self.modeSelected.emit(mode)

    # 校准行点击
    def onCalibrationClicked(self) -> None:
        """派发校准请求。"""
        self.hide()
        self.calibrationRequested.emit()

    # 原地刷新循环档位胶囊的配色（不重建面板，避免整块菜单闪一下）
    def applyCycleState(self, cycleModes: list[RingMode]) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """只更新循环档位四颗胶囊的配色与圆点，不动其它控件。

        以前这里走整块 rebuild：内容控件被销毁重建，面板会空一帧（用户看到「闪一下」）。
        四颗胶囊的存在与尺寸都不随状态变化，所以原地改颜色就够了。

        Args:
            cycleModes: 参与双击循环的档位。
        """
        self._cycleModes = list(cycleModes)
        activeModes: set[RingMode] = set(cycleModes)
        for mode, chip in self.cyclePills.items():
            isInCycle: bool = mode in activeModes
            chip.applyColors(
                QColor(self._theme.segOnFill if isInCycle else self._theme.segOffFill),
                QColor(self._theme.segOnEdge if isInCycle else self._theme.segOffEdge),
                QColor(self._theme.segOnText if isInCycle else self._theme.subText),
            )
            chip.barColor = QColor(colorForMode(mode)) if isInCycle else None
            chip.update()

    # 圆角档位切换：原地改所有控件圆角，不重建面板（避免「闪一下」）
    def applyPanelCorner(self, panelCorner: int) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """把面板与全部胶囊的圆角切到新档位，只重绘不改布局尺寸。"""
        if panelCorner not in CORNER_STEPS:
            return
        self._panelCorner = panelCorner
        if self._content is not None:
            for widget in self._content.findChildren(QWidget):
                applyCorner = getattr(widget, "applyPanelCorner", None)
                if callable(applyCorner):
                    applyCorner(panelCorner)
        self.update()

    # 每次弹出前把外观列收起来：菜单统一从「收起」状态开始
    def resetAppearanceVisible(self) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """把外观列复位为收起（不触发重建，由调用方随后的 rebuild 生效）。"""
        self.isAppearanceVisible = False

    # 「外观」行被点：展开 / 收起右侧外观列
    def onAppearanceClicked(self) -> None:
        """延迟一拍再重建，避免在点击处理里删掉正在派发事件的控件。"""
        QTimer.singleShot(0, lambda: self.setAppearanceVisible(not self.isAppearanceVisible))

    # 展开 / 收起右侧外观列：窗口宽度跟着变，窗口本身不关不重建
    def setAppearanceVisible(self, isVisible: bool) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """设置右侧外观列的显示状态并原地重建。

        Args:
            isVisible: True 展开，False 收起。
        """
        shouldShow: bool = bool(isVisible)
        if shouldShow == self.isAppearanceVisible:
            return
        self.isAppearanceVisible = shouldShow
        if self._lastRebuildArgs:
            self.rebuild(**self._lastRebuildArgs)
        # 重建销毁了焦点控件：必须把焦点交回面板，否则 focusOut 后
        # hideIfFocusLost 会把面板收起——表现为「点了没反应、菜单直接消失」
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.clearFocusRing()


    # 循环档位胶囊点击：按「此刻的真实状态」取反，交给应用层判断能否生效
    def onCycleChipClicked(self, mode: RingMode) -> None:
        """派发循环档位切换请求（不关面板，允许连续点几档）。

        必须在点击时读 `_cycleModes`：胶囊是长生命周期的，构建时捕获的状态
        在多次点击后会过期（曾导致「想加回来却发成了移出」）。
        """
        wasInCycle: bool = mode in self._cycleModes
        self.cycleModeToggled.emit(mode, not wasInCycle)

    # 退出行点击
    def onQuitClicked(self) -> None:
        """派发退出请求。"""
        self.hide()
        self.quitRequested.emit()

    # 在指定全局坐标弹出，自动做屏幕边缘翻转与夹紧
    def popupAt(self, globalPos: QPoint) -> None:  # noqa: N802 - 与 Qt 命名风格保持一致
        """把面板摆到鼠标位置附近并显示。"""
        self.adjustSize()
        screen = QGuiApplication.screenAt(globalPos) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        width: int = self.width()
        height: int = self.height()

        # 步骤 1：水平方向夹紧，不越出可用工作区
        x: int = min(max(globalPos.x(), area.left() + SCREEN_MARGIN), area.right() - width - SCREEN_MARGIN)
        # 步骤 2：默认向下展开，放不下就翻到上方（再夹紧一次）
        y: int = globalPos.y()
        if y + height > area.bottom() - SCREEN_MARGIN:
            y = globalPos.y() - height
        y = min(max(y, area.top() + SCREEN_MARGIN), area.bottom() - height - SCREEN_MARGIN)

        self.move(int(x), int(y))
        self.show()
        # Qt.Tool 窗口不保证自动抢焦点，而失焦关闭（focusOutEvent）依赖焦点，
        # 所以显式激活一次，否则点外部菜单不会收
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.PopupFocusReason)
        # 弹出时**不**点亮焦点环：默认聚焦第一项会把它画上一圈白线，
        # 和其余三格不一致（用户实测把那条线当成了"额外的边框"）。
        # 焦点仍在面板上，按方向键后才出现焦点环。
        self.clearFocusRing()

    # 显示时播放一次选中态淡入（构建阶段不播，避免还没画就播完）
    def showEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """面板出现时让当前档位从淡染渐变到近实心。"""
        super().showEvent(event)
        self.animateSelectionIn()
        # 兜底：Qt.Tool 窗口在某些环境下抢不到焦点，focusOutEvent 就不会来，
        # 所以另外挂一个全局点击判断，保证点面板外一定能收起
        app: QApplication | None = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """收起时摘掉全局事件过滤器，避免空转。"""
        app: QApplication | None = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().hideEvent(event)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 约定的方法名
        """点到面板范围之外就收起（替代 Qt.Popup 的自动关闭）。

        先按「事件目标是不是本面板的子控件」放行：滑杆拖动会派发一串
        MouseMove + 一次 MouseButtonPress，若只靠 globalPosition 判断，
        在高 DPI / 多显示器 / 边缘翻转导致坐标映射偏移时可能把点在面板内的
        操作误判为外部点击，直接把菜单收掉（拖动滑杆时尤其明显）。
        """
        if event.type() == QEvent.Type.MouseButtonPress:
            target: QWidget | None = obj if isinstance(obj, QWidget) else None
            if target is not None and (target is self or self.isAncestorOf(target)):
                return False
            try:
                globalPos: QPoint = event.globalPosition().toPoint()
            except AttributeError:
                return False
            if not self.geometry().contains(globalPos):
                self.hide()
        return False

    # 重置并播放选中过渡
    def animateSelectionIn(self) -> None:
        """把当前档位的过渡进度归零后播到 1（只改颜色，不动尺寸）。"""
        for pill in self.modePills.values():
            if not pill.isSelected:
                continue
            pill.selectionProgress = 0.0
            pill.applyColors(*pill.currentColors())
            pill.startSelectionAnimation(1.0)

    # 让所有过渡立刻结束（测试与截图核对用）
    def settleAnimations(self) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """把所有胶囊的过渡推到终点，便于确定性断言。"""
        for pill in self.modePills.values():
            pill.finishSelectionAnimation()

    # 绘制圆角面板底
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt 约定的方法名
        """画面板底色与描边。"""
        del event
        painter: QPainter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            # 步骤 0：先把整块窗口刷成全透明。
            # 圆角矩形之外还剩 4 个极小的三角区（圆角与直角之差），不清掉的话会
            # 露出窗口默认的黑色底 —— 2026-11-14 用户实测右下角一直有个深色小尖角。
            # CompositionMode_Source 会直接覆盖而不是混合，透明才能真正写进去。
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_Source
            )
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceOver
            )
            rect: QRectF = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            baseColor: QColor = QColor(self._theme.panel)
            # 金属底：上亮下暗的极浅纵向渐变（明度差约 8%），让面板像一块拉丝金属而不是纯色块。
            # 渐变只改明度、不动色相与透明度，清透的 alpha 依旧保留。
            # 亮暗幅度按当前明度自适应：浅色主题里 +4.5% 会直接顶到纯白（出现白带），
            # 深色主题里 -3.5% 会掉到纯黑（丢失渐变），所以两头都按余量收一下。
            baseLightness: float = baseColor.getHslF()[2]
            upDelta: float = min(0.045, max((1.0 - baseLightness) * 0.55, 0.012))
            downDelta: float = min(0.035, max(baseLightness * 0.55, 0.012))
            sheen: QLinearGradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            sheen.setColorAt(0.0, shiftLightness(baseColor, upDelta))
            sheen.setColorAt(0.45, baseColor)
            sheen.setColorAt(1.0, shiftLightness(baseColor, -downDelta))
            painter.setPen(QColor(self._theme.panelEdge))
            painter.setBrush(sheen)
            panelRadius: float = float(self._panelCorner)
            painter.drawRoundedRect(rect, panelRadius, panelRadius)

            # 上半圈一条 1px 内高光：金属边缘的受光面。只画上半程，下半程留给暗部。
            painter.save()
            painter.setClipRect(
                QRectF(rect.left(), rect.top(), rect.width(), rect.height() * 0.5)
            )
            rimDelta: float = min(0.16, max((1.0 - baseLightness) * 0.9, 0.04))
            painter.setPen(QPen(shiftLightness(baseColor, rimDelta), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(
                rect.adjusted(1.0, 1.0, -1.0, -1.0),
                max(0.0, panelRadius - 1), max(0.0, panelRadius - 1),
            )
            painter.restore()
        finally:
            painter.end()

    # 设置焦点位置（-1 表示不显示焦点环）
    def setFocusIndex(self, index: int) -> None:
        """把键盘焦点环移到第 index 个可聚焦控件。"""
        if not self._focusables:
            return
        if 0 <= self._focusIndex < len(self._focusables):
            self._focusables[self._focusIndex].hasFocusRing = False
            self._focusables[self._focusIndex].update()
        self._focusIndex = index % len(self._focusables)
        self._focusables[self._focusIndex].hasFocusRing = True
        self._focusables[self._focusIndex].update()

    # 清除焦点环但不改变焦点归属（面板仍能收键盘）
    def clearFocusRing(self) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """把所有控件上的焦点环关掉，焦点索引置为 -1。"""
        if 0 <= self._focusIndex < len(self._focusables):
            self._focusables[self._focusIndex].hasFocusRing = False
            self._focusables[self._focusIndex].update()
        self._focusIndex = -1

    # 键盘导航：Esc 关闭、方向键移动、Enter/Space 触发
    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 约定的方法名
        """处理弹层内的键盘操作。"""
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.hide()
            event.accept()
            return
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down):
            step: int = -1 if key in (Qt.Key.Key_Left, Qt.Key.Key_Up) else 1
            # 焦点落在滑杆上时，左右键直接调档（滑杆自身的自然交互）；
            # 上下键仍照常移动焦点，避免键盘用户被困在滑杆里。
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right) and 0 <= self._focusIndex < len(self._focusables):
                focused: QWidget = self._focusables[self._focusIndex]
                if isinstance(focused, TickSlider):
                    focused.step(step)
                    event.accept()
                    return
            if self._focusIndex < 0 and self._focusables:
                # 首次按键：正向落在第一项，反向落在最后一项
                self.setFocusIndex(0 if step > 0 else len(self._focusables) - 1)
            else:
                self.setFocusIndex(self._focusIndex + step)
            event.accept()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activateFocused()
            event.accept()
            return
        super().keyPressEvent(event)

    # 触发当前焦点控件
    def activateFocused(self) -> None:
        """模拟一次点击当前焦点控件。"""
        if not (0 <= self._focusIndex < len(self._focusables)):
            return
        target: QWidget = self._focusables[self._focusIndex]
        if isinstance(target, TickSlider):
            # 滑杆没有「点击」概念：回车/空格推进一档，左右键在 keyPressEvent 里直接调
            target.step(1)
        elif isinstance(target, Pill) and target.isInteractive:
            target.clicked.emit()
        elif isinstance(target, Switch):
            target.setOn(not target.isOn)
            target.toggled.emit()
        elif self.autoStartRow is not None and target is self.autoStartRow.label:
            # 文字区本身不可点，但键盘焦点落在这一行时回车仍应切开关
            self.autoStartRow.switch.setOn(not self.autoStartRow.switch.isOn)
            self.autoStartRow.switch.toggled.emit()
        elif self.freeDragRow is not None and target is self.freeDragRow.label:
            # 同上：焦点落在「自由拖动」这一行时回车也切开关
            self.freeDragRow.switch.setOn(not self.freeDragRow.switch.isOn)
            self.freeDragRow.switch.toggled.emit()

    # 失去焦点即关闭：Qt.Tool 没有 Popup 的自动关闭，点外部 / Alt+Tab 全靠这里
    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """弹层失焦时关闭（延迟一拍判断，避免误收）。"""
        super().focusOutEvent(event)
        # 不能在这里直接 hide()：切主题时 `refreshMenuPanel` 会原地重建面板，
        # 旧焦点控件被销毁，Qt 会先发一次 focusOut、再把焦点交回来。
        # 立刻收起的话，每换一次主题菜单就消失，用户没法连续对比（2026-11-15 实测）。
        QTimer.singleShot(0, self.hideIfFocusLost)

    def hideIfFocusLost(self) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """焦点确实离开了本窗口才收起。"""
        if not self.isVisible():
            return
        newFocus: QWidget | None = QApplication.focusWidget()
        if newFocus is not None and (newFocus is self or self.isAncestorOf(newFocus)):
            return
        self.hide()


# 生成一个已按状态填好的菜单面板
def buildMenuPanel(
    logger: logging.Logger,
    themeName: str,
    switchableModes: list[RingMode],
    currentMode: RingMode | None,
    iconSize: int,
    iconSizes: tuple[int, ...],
    autoStartEnabled: bool,
    freeDragEnabled: bool,
    canSwitchModes: bool,
    isCalibrating: bool,
    showCalibration: bool,
    isPositionDefault: bool = True,
    cycleModes: list[RingMode] | None = None,
    appVersion: str = "",
    appearanceVisible: bool | None = None,
    panelCorner: int = DEFAULT_PANEL_CORNER,
) -> CapsuleMenu:
    """构造面板并完成一次 rebuild，便于调用方直接 popupAt。"""
    panel: CapsuleMenu = CapsuleMenu(logger)
    panel.rebuild(
        themeName=themeName,
        switchableModes=switchableModes,
        currentMode=currentMode,
        iconSize=iconSize,
        iconSizes=iconSizes,
        autoStartEnabled=autoStartEnabled,
        freeDragEnabled=freeDragEnabled,
        canSwitchModes=canSwitchModes,
        isCalibrating=isCalibrating,
        showCalibration=showCalibration,
        isPositionDefault=isPositionDefault,
        cycleModes=cycleModes,
        appVersion=appVersion,
        appearanceVisible=appearanceVisible,
        panelCorner=panelCorner,
    )
    return panel


# 供测试与外部读取：档位文字色（与圆环同源）
def modeTextColor(mode: RingMode) -> str:
    """返回档位的气泡色（模式色）。"""
    return colorForMode(mode)
