"""失败提示小窗：在圆环旁弹出 2~3 秒的短提示，不抢焦点、不遮挡圆环。"""

import logging

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

TOAST_GAP: int = 12
"""提示条与圆环的最小间距（DIP）"""


class ToastWindow(QWidget):
    """一个无边框、半透明深色底的小提示窗。

    用法：showMessage("切换失败", 全局锚点坐标)，到期自动隐藏。
    """

    def __init__(self, logger: logging.Logger, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.logger: logging.Logger = logger
        """日志器"""
        self._hideTimer: QTimer = QTimer(self)
        """自动隐藏定时器"""
        self._hideTimer.setSingleShot(True)
        self._hideTimer.timeout.connect(self.hide)

        # 步骤 1：窗口标志与样式，与指示环保持一致的非侵入行为
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "ToastWindow {"
            "  background-color: rgba(17, 24, 39, 240);"
            "  border: 1px solid rgba(255, 255, 255, 70);"
            "  border-radius: 8px;"
            "}"
            "QLabel {"
            "  color: #F9FAFB;"
            "  font-size: 12px;"
            "  background: transparent;"
            "}"
        )

        # 步骤 2：单行文字标签
        self.label: QLabel = QLabel("", self)
        """提示文本标签"""
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setContentsMargins(0, 0, 0, 0)
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(0)
        layout.addWidget(self.label)
        self.setLayout(layout)
        self.hide()

    # 弹出提示
    def showMessage(
        self,
        text: str,
        anchorGlobal: QPoint,
        durationMs: int = 2500,
        avoidRects: list[QRect] | None = None,
        anchorRect: QRect | None = None,
    ) -> None:
        """在锚点附近弹出提示，并避开所有不该被遮住的矩形。

        1.1.2 起支持多个避让区：右键菜单打开时它比圆环大得多，
        只避开圆环的话提示会落到菜单底下（用户实测就出现"提示被菜单压住半截"）。

        Args:
            text: 提示文案。
            anchorGlobal: 锚点全局坐标，一般传圆环窗口顶边的中点。
            durationMs: 显示时长（毫秒），到期自动隐藏。
            avoidRects: 不允许被遮挡的全局矩形列表。**第一个必须是圆环矩形** ——
                没传 anchorRect 时候选位置围绕它生成，其余矩形只参与避让判断。
            anchorRect: 优先锚定的控件矩形（如刚被点击的开关行）。传了它就围绕它
                生成候选，提示会贴近操作点而不是飘到圆环那边。
        """
        if not text:
            return
        self.label.setText(text)
        self.adjustSize()
        width: int = self.width()
        height: int = self.height()
        avoid: list[QRect] = [
            rect for rect in (avoidRects or []) if rect is not None and not rect.isEmpty()
        ]

        picked: QPoint = self.pickPosition(anchorGlobal, width, height, avoid, anchorRect)
        self.move(picked)
        self.show()
        self.raise_()
        self._hideTimer.start(max(500, int(durationMs)))
        self.logger.debug("提示已弹出：%s（位置 %d,%d）", text, picked.x(), picked.y())

    # 依次尝试几个候选位置，返回第一个既不越界也不压住避让区的点
    def pickPosition(
        self,
        anchorGlobal: QPoint,
        width: int,
        height: int,
        avoid: list[QRect],
        anchorRect: QRect | None = None,
    ) -> QPoint:
        """按「下 → 上 → 右 → 左 → 抬到避让区之上」的顺序挑一个可用位置。

        候选位置的锚定对象分两种：
            - 传了 anchorRect（被点击的控件）→ 围绕它生成，优先贴近操作点；
            - 否则围绕**圆环矩形**（avoid[0]）生成。

        不能拿所有避让矩形的并集去算：菜单宽 272 DIP、圆环只有 38 DIP，
        按并集算 rightMost/leftMost 会把提示推到菜单外侧、离圆环很远
        （2026-11-13 用户实测「提示跑到老远」）。

        Args:
            anchorGlobal: 锚点全局坐标（圆环顶边中点），没有矩形可锚时用它。
            width: 提示条宽度。
            height: 提示条高度。
            avoid: 避让矩形，第一个约定是圆环，其余（菜单等）只参与避让判断。
            anchorRect: 优先锚定的控件矩形。
        """
        candidates: list[QPoint] = []
        if anchorRect is not None and not anchorRect.isEmpty():
            # 菜单里的开关行：优先贴在它下方，被菜单挡住就依次试上方、右外侧、左外侧。
            # 菜单本身在避让列表里，所以上下两个候选通常会被过滤掉，
            # 最终落到「菜单右外侧 + 与该行垂直居中」，既贴近操作点又不遮挡菜单。
            centerX: int = anchorRect.center().x()
            centerY: int = anchorRect.center().y()
            # 左右候选要用**整个避让区**的外边界，不能用行自身的边界：
            # 行比菜单窄（菜单有内边距），按行的右边界放会压住菜单边框。
            rightEdge: int = max((rect.right() for rect in avoid), default=anchorRect.right())
            leftEdge: int = min((rect.left() for rect in avoid), default=anchorRect.left())
            candidates.extend(
                [
                    QPoint(centerX - width // 2, anchorRect.bottom() + 1 + TOAST_GAP),
                    QPoint(centerX - width // 2, anchorRect.top() - height - TOAST_GAP),
                    QPoint(rightEdge + 1 + TOAST_GAP, centerY - height // 2),
                    QPoint(leftEdge - width - TOAST_GAP, centerY - height // 2),
                ]
            )

        ring: QRect | None = avoid[0] if avoid else None
        if ring is not None and not ring.isEmpty():
            centerX = ring.center().x()
            centerY = ring.center().y()
            candidates.extend(
                [
                    # 步骤 1：紧贴圆环上方（最常用：圆环贴着任务栏，上方空间最大）
                    QPoint(centerX - width // 2, ring.top() - height - TOAST_GAP),
                    # 步骤 2：紧贴圆环右侧，垂直居中对齐（上方被菜单挡住时的首选）
                    QPoint(ring.right() + 1 + TOAST_GAP, centerY - height // 2),
                    # 步骤 3：紧贴圆环左侧
                    QPoint(ring.left() - width - TOAST_GAP, centerY - height // 2),
                    # 步骤 4：紧贴圆环下方（圆环贴屏幕顶部时的退路，放最后：
                    #         任务栏场景下方就是屏幕外，clamp 后容易压到菜单）
                    QPoint(centerX - width // 2, ring.bottom() + 1 + TOAST_GAP),
                ]
            )
        if not candidates:
            candidates = [
                QPoint(anchorGlobal.x() - width // 2, anchorGlobal.y() - height - TOAST_GAP)
            ]

        if avoid:
            # 步骤 5：四个贴边位置都被占（菜单又高又宽时），整体抬到所有避让区之上。
            # 这是兜底，优先级排在"贴着圆环"之后，避免为了躲菜单而跑远。
            topMost: int = min(rect.top() for rect in avoid)
            candidates.append(
                QPoint(anchorGlobal.x() - width // 2, topMost - height - TOAST_GAP)
            )

        for candidate in candidates:
            clamped: QPoint = self.clampToScreen(candidate, width, height)
            rect: QRect = QRect(clamped, QSize(width, height))
            if not any(rect.intersects(area) for area in avoid):
                return clamped
        # 全部冲突时退回第一个候选（贴着圆环上方），至少不会跑到远处
        return self.clampToScreen(candidates[0], width, height)

    # 把坐标夹紧到当前屏幕可用区内
    def clampToScreen(self, point: QPoint, width: int, height: int) -> QPoint:  # noqa: N802 - 与 Qt 风格保持一致
        """保证提示条完整落在**目标点所在屏幕**的工作区内。

        不能只看 self.screen()：提示条还没 show 时它可能返回 None 或主屏，
        多显示器下会把提示夹到另一块屏幕上，表现为「提示跑到很远的地方」。
        """
        screen = QGuiApplication.screenAt(point)
        if screen is None:
            screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return point
        geometry: QRect = screen.availableGeometry()
        x: int = max(geometry.left(), min(point.x(), geometry.right() - width))
        y: int = max(geometry.top(), min(point.y(), geometry.bottom() - height))
        return QPoint(x, y)
