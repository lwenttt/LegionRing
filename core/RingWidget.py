"""指示环窗口：无边框透明、始终置顶、不抢焦点、不占任务栏按钮。"""

import ctypes
import logging

from PySide6.QtCore import QPoint, QPointF, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QPaintEvent, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from .ModeModel import RingMode, colorForMode
from .RingRenderer import (
    calculateHitRect,
    calculateRadius,
    calculateWidgetSide,
    paintHitLayer,
    paintRing,
)

# Win32 扩展样式：不显示在 Alt+Tab / 任务栏，点击时不激活窗口
GWL_EXSTYLE: int = -20
WS_EX_TOOLWINDOW: int = 0x00000080
WS_EX_NOACTIVATE: int = 0x08000000

# Shift+左键拖动：位移超过这个值（DIP）才算拖动，避免手抖被当成拖动
DRAG_THRESHOLD_DIP: int = 4

# 拖动中轮询 Shift 状态的间隔（毫秒）。
# 指示环带 WS_EX_NOACTIVATE 且不接受焦点，**收不到任何键盘事件**，
# 所以「Shift 松开」只能靠主动查询修饰键状态，没有别的信号可用。
SHIFT_POLL_INTERVAL_MS: int = 40

VK_SHIFT: int = 0x10
"""Win32 虚拟键码：Shift"""

_user32: object | None = None
"""懒加载的 user32 句柄；None 表示还没初始化，False 表示不可用"""


def isShiftPressed() -> bool:
    """实时查询 Shift 键是否按下。

    不能只信 QApplication.keyboardModifiers()：它只是「本进程最后收到的那条
    消息」里的修饰键快照，指示环不聚焦时键盘消息全被前台进程拿走，这个值会
    长期停在旧状态（松了 Shift 还以为按着）。GetAsyncKeyState 直接读系统键
    状态，与本进程焦点无关，是这类无焦点窗口唯一可靠的判断方式。

    Returns:
        True 表示当前 Shift 处于按下状态。
    """
    global _user32
    if _user32 is None:
        try:
            _user32 = ctypes.WinDLL("user32", use_last_error=True)
        except (OSError, AttributeError):
            _user32 = False
    if _user32:
        try:
            return bool(_user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
        except OSError:
            pass
    # 兜底（非 Windows 或 user32 不可用）：退回 Qt 的缓存值
    return bool(
        QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier
    )


class RingWidget(QWidget):
    """性能模式指示环窗口。

    只负责展示与交互事件的"收"，业务动作通过信号交给 LegionRingApp。
    """

    modeCycleRequested = Signal()
    """双击：请求循环到下一档模式"""
    menuRequested = Signal(QPoint, bool)
    """右键：请求弹出上下文菜单（全局坐标, 是否按住 Shift 要校准入口）"""
    dragFinished = Signal(QPoint)
    """拖动结束（参数为锁定后的窗口左上角全局坐标，DIP）

    两种结束方式都会发：松开 Shift（用户宣告拖完，位置就地锁定）、
    或者松开左键。位置只在真的移动过时上报。
    """

    def __init__(self, ringSize: int, logger: logging.Logger) -> None:
        super().__init__(None)
        self.logger: logging.Logger = logger
        """日志器"""
        self.ringSize: int = ringSize
        """用户选择的三圆环视觉尺寸（DIP）"""
        self.currentMode: RingMode | None = None
        """当前展示的模式，None 表示不可用/未知"""
        self.isHovered: bool = False
        """鼠标是否悬停（只用于提亮视觉反馈，不显示任何文字）"""
        self._isNativeStyleApplied: bool = False
        """Win32 扩展样式是否已应用"""
        self.isDraggable: bool = False
        """是否允许 Shift+左键拖动（由「自由拖动」开关控制）"""
        self.isDraggingState: bool = False
        """是否正在拖动（右键守卫据此跳过菜单）"""
        self.didDrag: bool = False
        """本次按下是否真的移动过窗口（决定结束时是否上报位置）"""
        self.shiftPollTimer: QTimer = QTimer(self)
        """拖动中轮询 Shift 是否还按着的定时器（窗口收不到键盘事件）"""
        self.dragOrigin: QPoint = QPoint()
        """按下时的鼠标全局坐标（DIP）"""
        self.dragOffset: QPoint = QPoint()
        """按下点相对窗口左上角的偏移（DIP）"""

        # 步骤 1：窗口标志与属性，做到无边框、透明、置顶、不抢焦点
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        # 不设 WA_AlwaysShowToolTips、不 setToolTip：悬停只做提亮，绝不弹文字浮层。
        # 也不开 setMouseTracking：进入/离开事件本来就够用，鼠标移动事件没有消费者。
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setToolTip("")

        # 步骤 2：固定尺寸，保证布局计算稳定
        self.setFixedSize(calculateWidgetSide(self.ringSize), calculateWidgetSide(self.ringSize))

        # 步骤 3：拖动期间轮询 Shift。只在拖动中运行，松手即停，开销可忽略
        self.shiftPollTimer.setInterval(SHIFT_POLL_INTERVAL_MS)
        self.shiftPollTimer.timeout.connect(self.checkShiftStillHeld)

    # 修改环尺寸
    def setRingSize(self, ringSize: int) -> None:
        """更新三圆环尺寸并同步窗口几何。"""
        self.ringSize = int(ringSize)
        side: int = calculateWidgetSide(self.ringSize)
        self.setFixedSize(side, side)
        self.update()

    # 开关「Shift+左键可拖动」，并同步光标提示
    def setDraggable(self, isDraggable: bool) -> None:
        """设置是否允许拖动。

        只改标志与光标，不动窗口位置：位置由 LegionRingApp.reposition 负责。

        Args:
            isDraggable: True 表示按住 Shift 时左键可拖动。
        """
        self.isDraggable = bool(isDraggable)
        if not self.isDraggable and self.isDraggingState:
            # 关开关等于强制收尾：位置照样锁定上报，别把窗口留在「拖动中」状态
            self.endDrag()
        self.updateCursorShape()
        self.logger.debug("拖动开关：%s", "开" if self.isDraggable else "关")

    # 按当前状态切换鼠标指针：箭头 / 开手 / 闭手
    def updateCursorShape(self) -> None:
        """用光标形状表达可拖动状态，不弹任何文字提示。"""
        if not self.isDraggable:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        elif self.isDraggingState:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    # 更新显示状态
    def applyState(self, mode: RingMode | None) -> None:
        """刷新当前模式。

        模式完全靠颜色表达，不携带任何文案——悬停不弹提示是用户的明确要求。
        """
        if mode is self.currentMode:
            return
        self.currentMode = mode
        self.update()

    # 显示窗口后补上 Win32 扩展样式，彻底避免任务栏按钮与焦点抢夺
    def applyNativeStyle(self) -> None:
        """通过 SetWindowLongW 追加 WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE。"""
        if self._isNativeStyleApplied:
            return
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            hwnd: int = int(self.winId())
            currentStyle: int = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            newStyle: int = currentStyle | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, newStyle)
            self._isNativeStyleApplied = True
            self.logger.debug("已应用扩展窗口样式：0x%08X -> 0x%08X", currentStyle, newStyle)
        except OSError as exc:
            self.logger.warning("应用扩展窗口样式失败（不影响功能）：%s", exc)

    # 绘制指示环
    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt 约定的方法名
        """按当前模式绘制三段弧与发光。"""
        del event
        painter: QPainter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            # 步骤 1：铺一层 alpha=1 的命中层，否则分层窗口里圆环内部与缺口都点不到。
            #         1.1.0 起铺满整块窗口（含四周发光留白）：热区贴着圆环边缘时
            #         太容易漏到任务栏上，反而弹出任务栏菜单，所以宁可多给一圈。
            paintHitLayer(painter, calculateHitRect(float(self.width())))
            side: float = float(self.width())
            radius: float = calculateRadius(side)
            color: QColor = QColor(colorForMode(self.currentMode))
            center: QPointF = QPointF(side / 2.0, float(self.height()) / 2.0)
            # 步骤 2：无权限/未知时发光调暗，避免灰环看起来像在正常工作
            glowStrength: float = 1.0 if self.currentMode is not None else 0.55
            paintRing(
                painter,
                center,
                radius,
                color,
                isHovered=self.isHovered,
                glowStrength=glowStrength,
            )
        finally:
            painter.end()

    # 鼠标进入：只提亮，不弹任何文字浮层
    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """悬停时轻微提亮圆环（视觉反馈，不是文字提示）。"""
        self.isHovered = True
        self.update()
        super().enterEvent(event)

    # 鼠标离开：恢复原始亮度
    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """离开时恢复原始亮度。"""
        self.isHovered = False
        self.update()
        super().leaveEvent(event)

    # 单击：可拖动时按 Shift+左键进入拖动，其余左键一律吞掉防误触
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """按下左键。

        只有「自由拖动已开启」且「按住 Shift」时才进入拖动；
        其余左键（含不按 Shift 的拖动）继续吞掉，保持原有防误触行为。
        """
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        # 上一轮拖动若因丢事件没收尾，这里必须强制收尾：
        # 否则「拖动中」状态会一直挂着，右键菜单被挡、双击也永远进不来
        if self.isDraggingState:
            self.endDrag()
        if self.isDraggable and isShiftPressed():
            self.isDraggingState = True
            self.didDrag = False
            self.dragOrigin = event.globalPosition().toPoint()
            self.dragOffset = self.dragOrigin - self.pos()
            self.updateCursorShape()
            self.shiftPollTimer.start()
        event.accept()

    # 移动：拖动中跟随鼠标，位移超过阈值才真正挪窗口
    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """拖动中跟随鼠标移动窗口；Shift 已松开则就地结束拖动。"""
        if not self.isDraggingState:
            super().mouseMoveEvent(event)
            return
        # 先判 Shift：松开 Shift 就是「我拖完了」，这一刻起不再跟随鼠标，
        # 而且是先结束再取坐标，保证锁定的是 Shift 松开前的最后位置
        if not isShiftPressed():
            self.endDrag()
            event.accept()
            return
        current: QPoint = event.globalPosition().toPoint()
        delta: QPoint = current - self.dragOrigin
        if not self.didDrag:
            # 阈值以内视为手抖：不动窗口，否则每次单击都会留下 1~3 DIP 的位移
            if (
                abs(delta.x()) < DRAG_THRESHOLD_DIP
                and abs(delta.y()) < DRAG_THRESHOLD_DIP
            ):
                event.accept()
                return
            self.didDrag = True
            self.updateCursorShape()
        self.move(current - self.dragOffset)
        event.accept()

    # 松开左键：拖动中则正常结束（Shift 仍按着的路径）
    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """左键松开也作为拖动结束的兜底路径。"""
        if event.button() == Qt.MouseButton.LeftButton and self.isDraggingState:
            self.endDrag()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # 结束拖动：状态、光标、定时器、位置上报统一在一处收口
    def endDrag(self) -> None:
        """结束当前拖动并把位置锁定在最后一次有效移动处。

        松开 Shift、松开左键、关掉拖动开关三条路径共用这一个收口点：
        状态、光标、轮询定时器、位置上报只在这里改，避免多处各写一份。
        """
        if not self.isDraggingState:
            return
        self.isDraggingState = False
        self.shiftPollTimer.stop()
        self.updateCursorShape()
        if self.didDrag:
            self.dragFinished.emit(self.pos())

    # 拖动中轮询 Shift：窗口不接收键盘事件，松手只能这样探到
    def checkShiftStillHeld(self) -> None:
        """定时器回调：Shift 已松开就结束拖动。

        窗口带 WS_EX_NOACTIVATE 且不接受焦点，键盘事件全落在别的进程，
        keyReleaseEvent 永远不会被调用，因此这里主动查修饰键状态。
        """
        if not self.isDraggingState:
            self.shiftPollTimer.stop()
            return
        if not isShiftPressed():
            self.endDrag()

    # 双击：请求循环切档（按住 Shift 则不切）
    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """左键双击触发循环切档。

        Shift 已被「拖动」占用，按住 Shift 的双击只消费事件、不切档。
        拖动结束后**不再有任何冷却或闩锁**：Shift 一松开拖动即结束，
        紧接着的双击必须立刻能切档——这是「拖动」与「切档」互不干扰的关键。
        """
        if event.button() == Qt.MouseButton.LeftButton:
            if isShiftPressed():
                event.accept()
                return
            event.accept()
            self.modeCycleRequested.emit()
            return
        super().mouseDoubleClickEvent(event)

    # 右键：请求上下文菜单
    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt 约定的方法名
        """把菜单展示委托给应用层；按住 Shift 时额外要求显示校准入口。"""
        event.accept()
        withCalibration: bool = isShiftPressed()
        self.menuRequested.emit(event.globalPos(), withCalibration)
