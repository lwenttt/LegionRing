"""悬停说明气泡：贴在控件正上方的小提示，带一个指向下方的小箭头。

与 ToastWindow 的区别：
    - ToastWindow 是"事件反馈"，2~3 秒自动消失，位置围绕圆环或操作控件算；
    - 本类是"悬停说明"，鼠标在图标上才显示、移开立刻消失，位置固定贴在图标正上方。

气泡不接收鼠标输入（WindowTransparentForInput），所以鼠标从图标移到气泡上时
会立刻触发图标的 leaveEvent、气泡自己隐藏——这正是"移开自动消失"想要的效果。
"""

import logging

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPaintEvent, QPainter, QPainterPath
from PySide6.QtWidgets import QWidget

BUBBLE_GAP: int = 8
"""气泡底部箭头与目标控件顶边之间的间距（DIP）"""
ARROW_HALF_WIDTH: int = 4
"""箭头半宽（DIP）"""
ARROW_HEIGHT: int = 4
"""箭头高度（DIP）"""
BUBBLE_PADDING_X: int = 9
"""气泡左右内边距"""
BUBBLE_PADDING_Y: int = 5
"""气泡上下内边距"""
BUBBLE_RADIUS: int = 6
"""气泡圆角"""
BUBBLE_BG: str = "#C9C9C9"
"""气泡底色（浅灰，深色/浅色主题下都醒目）"""
BUBBLE_INK: str = "#1A1A1A"
"""气泡文字色"""
BUBBLE_FONT_SIZE: int = 12
"""气泡字号（px）"""
LEAVE_HIDE_DELAY_MS: int = 120
"""鼠标离开后延迟隐藏，避免指针抖动导致闪烁"""


class HintBubble(QWidget):
    """一个无边框、不抢焦点、不接收输入的悬停说明气泡。"""

    def __init__(self, logger: logging.Logger, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.logger: logging.Logger = logger
        """日志器"""
        self.text: str = ""
        """当前显示的文案"""
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        font: QFont = QFont()
        font.setPixelSize(BUBBLE_FONT_SIZE)
        self.setFont(font)
        self._hideTimer: QTimer = QTimer(self)
        """延迟隐藏定时器"""
        self._hideTimer.setSingleShot(True)
        self._hideTimer.timeout.connect(self.hide)
        self.hide()

    # 在目标控件正上方显示说明
    def showFor(self, text: str, targetGlobal: QRect) -> None:
        """在目标控件正上方居中弹出说明。

        Args:
            text: 说明文案。
            targetGlobal: 目标控件的全局矩形（一般传图标本身）。
        """
        if not text:
            return
        self.text = text
        metrics = self.fontMetrics()
        width: int = metrics.horizontalAdvance(text) + BUBBLE_PADDING_X * 2
        height: int = metrics.height() + BUBBLE_PADDING_Y * 2 + ARROW_HEIGHT
        self.setFixedSize(width, height)

        x: int = targetGlobal.center().x() - width // 2
        y: int = targetGlobal.top() - height - BUBBLE_GAP
        x, y = self._clamp(x, y, width, height, targetGlobal.center())
        self._hideTimer.stop()
        self.move(x, y)
        self.show()
        self.raise_()

    # 立刻隐藏（鼠标离开时调用，带一点延迟防抖）
    def hideSoon(self) -> None:
        """延迟一点再隐藏，避免鼠标轻微抖动导致气泡闪烁。"""
        if self.isVisible():
            self._hideTimer.start(LEAVE_HIDE_DELAY_MS)

    # 把气泡夹紧到目标点所在屏幕的工作区内
    def _clamp(self, x: int, y: int, width: int, height: int, anchor: QPoint) -> tuple[int, int]:
        """保证气泡完整落在屏幕内；上方放不下时翻到目标下方。"""
        screen = QGuiApplication.screenAt(anchor)
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return x, y
        area: QRect = screen.availableGeometry()
        # 上方放不下：翻到目标下方（箭头朝上也没关系，先保证可见）
        if y < area.top():
            y = area.top()
        x = max(area.left(), min(x, area.right() - width))
        y = max(area.top(), min(y, area.bottom() - height))
        return int(x), int(y)

    # 绘制圆角气泡 + 底部箭头
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt 约定的方法名
        """画圆角矩形与底部三角。"""
        del event
        painter: QPainter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            width: float = float(self.width())
            height: float = float(self.height())
            bodyBottom: float = height - ARROW_HEIGHT
            path: QPainterPath = QPainterPath()
            path.addRoundedRect(QRectF(0.0, 0.0, width, bodyBottom), BUBBLE_RADIUS, BUBBLE_RADIUS)
            # 底部中央的小三角，指向目标控件
            centerX: float = width / 2.0
            arrow: QPainterPath = QPainterPath()
            arrow.moveTo(centerX - ARROW_HALF_WIDTH, bodyBottom - 1.0)
            arrow.lineTo(centerX + ARROW_HALF_WIDTH, bodyBottom - 1.0)
            arrow.lineTo(centerX, height)
            arrow.closeSubpath()
            painter.fillPath(path.united(arrow), QColor(BUBBLE_BG))
            painter.setPen(QColor(BUBBLE_INK))
            painter.drawText(
                QRectF(0.0, 0.0, width, bodyBottom),
                Qt.AlignmentFlag.AlignCenter,
                self.text,
            )
        finally:
            painter.end()
