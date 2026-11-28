"""自绘菜单面板测试：几何、点击、键盘、边缘翻转与像素级描边。

1.1.0 用 CapsuleMenu 取代 QMenu，这里覆盖 QMenu 曾经「免费提供」而现在必须自己保证的东西：
    * 网格几何（2×2 等宽等高）
    * 鼠标点击与置灰拦截
    * 键盘导航 / Enter / Esc
    * 弹层不越出屏幕
    * 描边真的画出来（实现期踩过 QPen 被 NoPen 覆盖导致描边静默消失的坑）
"""

import logging
import sys
import unittest
from pathlib import Path

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.CapsuleMenu import (  # noqa: E402
    COLUMN_GAP,
    CORNER_STEPS,
    PANEL_WIDTH,
    PILL_HEIGHT,
    SEG_GAP,
    SEG_HEIGHT,
    SEG_MIN_WIDTH,
    SEG_MIN_WIDTH_NARROW,
    SLIDER_HEIGHT,
    CapsuleMenu,
    Pill,
    TickSlider,
    buildMenuPanel,
)
from core.MenuTheme import ALL_MENU_THEMES, THEMES  # noqa: E402
from core.ModeModel import MODE_LABELS, RingMode  # noqa: E402

ALL_MODES: list[RingMode] = [
    RingMode.QUIET,
    RingMode.BALANCED,
    RingMode.PERFORMANCE,
    RingMode.CUSTOM,
]


# 构造一个不输出内容的日志器
def buildQuietLogger() -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger("LegionRingCapsuleMenu")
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


class TestCapsuleMenu(unittest.TestCase):
    """面板几何、交互与绘制。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger()
        self.menu: CapsuleMenu | None = None

    def tearDown(self) -> None:
        if self.menu is not None:
            self.menu.hide()
            self.menu.deleteLater()
            self.menu = None

    def buildPanel(
        self,
        themeName: str = "dark",
        currentMode: RingMode | None = RingMode.BALANCED,
        canSwitchModes: bool = True,
        showCalibration: bool = False,
        freeDragEnabled: bool = False,
    ) -> CapsuleMenu:
        """按给定状态构造面板。"""
        panel = buildMenuPanel(
            logger=self.logger,
            themeName=themeName,
            switchableModes=list(ALL_MODES),
            currentMode=currentMode,
            iconSize=32,
            iconSizes=(24, 32, 40, 48),
            autoStartEnabled=False,
            freeDragEnabled=freeDragEnabled,
            canSwitchModes=canSwitchModes,
            isCalibrating=False,
            showCalibration=showCalibration,
        )
        # 离屏布局：不真正显示，但让布局跑起来（否则子控件几何全是 0）
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        panel.show()
        QApplication.processEvents()
        self.menu = panel
        return panel

    # 外观列默认收起，这里显式展开，供分段控件相关用例使用
    def buildAppearancePanel(self, themeName: str = "dark") -> CapsuleMenu:
        """返回展开了外观列的面板。"""
        panel = self.buildPanel(themeName=themeName)
        panel.setAppearanceVisible(True)
        QApplication.processEvents()
        return panel

    # ---------- 几何 ----------

    def testPanelWidthIsFixed(self) -> None:
        """面板宽度固定 272 DIP（第二十七轮从 300 收窄），与指示环尺寸无关。"""
        panel = self.buildPanel()
        self.assertEqual(panel.width(), PANEL_WIDTH, "默认收起时只有一列宽")
        expanded = self.buildAppearancePanel()
        self.assertEqual(
            expanded.width(), PANEL_WIDTH * 2 + COLUMN_GAP, "展开后是两列并排的总宽"
        )

    def testGridIsTwoByTwoWithEqualCells(self) -> None:
        """四档排成 2×2：两列等宽、两行等高、左右/上下对称。"""
        panel = self.buildPanel()
        pills = list(panel.modePills.values())
        self.assertEqual(len(pills), 4)

        sizes = {(pill.width(), pill.height()) for pill in pills}
        self.assertEqual(len(sizes), 1, f"四个胶囊尺寸不一致：{sizes}")
        width, height = sizes.pop()
        self.assertEqual(height, PILL_HEIGHT)
        self.assertGreater(width, 100)

        leftTop = pills[0].mapTo(panel, QPoint(0, 0))
        rightTop = pills[1].mapTo(panel, QPoint(0, 0))
        leftBottom = pills[2].mapTo(panel, QPoint(0, 0))
        self.assertEqual(leftTop.y(), rightTop.y(), "第一行两格没对齐")
        self.assertEqual(leftBottom.x(), leftTop.x(), "第一列两格没对齐")
        self.assertGreater(rightTop.x(), leftTop.x())
        self.assertGreater(leftBottom.y(), leftTop.y())
        # 左右外边距应与上下内边距一致（视觉等厚）
        self.assertEqual(leftTop.x(), rightTop.x() - width - 12)
        self.assertGreater(leftTop.x(), 0)

    def testSegmentedRowsHaveThreeItems(self) -> None:
        """图标大小/圆角都是四档滑杆，主题是 12 套 4×3 网格，主题胶囊高度一致。"""
        panel = self.buildAppearancePanel()
        self.assertEqual(panel.iconSlider.values, [24, 32, 40, 48])
        self.assertEqual(panel.cornerSlider.values, list(CORNER_STEPS))
        self.assertEqual(panel.iconSlider.height(), SLIDER_HEIGHT)
        self.assertEqual(panel.cornerSlider.height(), SLIDER_HEIGHT)
        self.assertEqual(
            panel.themeSegment.values,
            ["dark", "light", "mist", "purple", "gan", "zhe", "brown", "cha", "cyan", "yunlv", "xiang", "yao"],
        )
        self.assertEqual(
            [pill.text for pill in panel.themeSegment.buttons],
            ["曜黑", "叙白", "清透", "黛紫", "绀蓝", "赭红", "茶褐", "暖棕", "冷青", "筠绿", "缃黄", "瑶粉"],
        )
        for pill in panel.themeSegment.buttons:
            self.assertEqual(pill.height(), SEG_HEIGHT)

    def testThemePillsWrapIntoThreeRows(self) -> None:
        """十二套主题按 4 列 × 3 行排，每行 4 颗。"""
        panel = self.buildAppearancePanel()
        themePills = panel.themeSegment.buttons
        self.assertEqual(len(themePills), 12)
        rows: list[int] = sorted({pill.y() for pill in themePills})
        self.assertEqual(len(rows), 3, f"主题按钮没有排成三行：{rows}")
        counts = [len([p for p in themePills if p.y() == y]) for y in rows]
        self.assertEqual(counts, [4, 4, 4], f"每行数量不对：{counts}")
        # 三行起点一致（列对齐）
        rowStarts = {next(p.x() for p in themePills if p.y() == y) for y in rows}
        self.assertEqual(len(rowStarts), 1, f"各行起点没对齐：{rowStarts}")
        for pill in themePills:
            # 4 列时按窄档算最小宽（56），否则 4×72+18 会溢出右列
            self.assertGreaterEqual(pill.width(), SEG_MIN_WIDTH_NARROW, "网格模式下胶囊被压得过窄")

    # ---------- 滑杆与圆角档位（v1.2.3） ----------

    def testAppearancePanelKeepsExistingHeight(self) -> None:
        """展开外观列不得改变面板高度：用户要求保持现有 UI 高度，不变矮也不加高。"""
        collapsed = self.buildPanel()
        baseline: int = collapsed.height()
        expanded = self.buildAppearancePanel()
        self.assertEqual(expanded.height(), baseline, "加了两个滑杆也不许把面板撑高")

    def testAppearanceGroupsAreEvenlySpaced(self) -> None:
        """三组间距均匀、底部不再留 140+ DIP 的大块空洞。"""
        panel = self.buildAppearancePanel()
        labels = {
            pill.text: pill
            for pill in panel.findChildren(Pill)
            if pill.text in ("图标大小", "圆角", "主题")
        }
        iconLabel, cornerLabel, themeLabel = (
            labels["图标大小"], labels["圆角"], labels["主题"]
        )
        self.assertLess(iconLabel.y(), cornerLabel.y())
        self.assertLess(cornerLabel.y(), themeLabel.y())
        gap1: int = cornerLabel.y() - (
            panel.iconSlider.y() + panel.iconSlider.height()
        )
        gap2: int = themeLabel.y() - (
            panel.cornerSlider.y() + panel.cornerSlider.height()
        )
        self.assertLessEqual(abs(gap1 - gap2), 2, "组间空隙应均匀")
        bottom: int = panel.rightLayout.geometry().height() - (
            panel.themeSegment.y() + panel.themeSegment.height()
        )
        self.assertGreater(bottom, 0, "底部仍要保留呼吸空间")
        self.assertLessEqual(bottom, 40, "底部不该留大块空白")

    def testCornerStepsDrivePanelAndPills(self) -> None:
        """四档圆角联动面板与所有胶囊；默认 14 档逐像素等于现状。"""
        from core.CapsuleMenu import cornerFor
        base: float = float(PILL_HEIGHT / 2)
        self.assertEqual(cornerFor(base, 14), base, "默认档必须零回归")
        for corner in CORNER_STEPS:
            with self.subTest(corner=corner):
                panel = self.buildPanel()
                panel.rebuild(**{
                    **panel._lastRebuildArgs,
                    "themeName": "gan",
                    "appearanceVisible": True,
                    "panelCorner": corner,
                })
                self.assertEqual(panel._panelCorner, corner)
                self.assertEqual(
                    panel.modePills[RingMode.QUIET].cornerRadius,
                    cornerFor(base, corner),
                )
                self.assertEqual(
                    panel.autoStartRow.switch.cornerRadius,
                    cornerFor(10, corner),
                )
                self.assertEqual(panel.height(), 356)

    def testCornerChangeIsInPlace(self) -> None:
        """切圆角只原地重绘，不重建面板内容（否则会闪一下）。"""
        panel = self.buildAppearancePanel()
        content = panel._content
        pills = list(panel.modePills.values())
        panel.applyPanelCorner(0)
        self.assertIs(panel._content, content, "不允许重建面板")
        self.assertIs(panel.modePills[RingMode.QUIET], pills[0], "胶囊对象必须复用")
        self.assertEqual(panel.modePills[RingMode.QUIET].cornerRadius, 0.0)

    def testSliderDragEmitsEachStepAndKeepsPanelOpen(self) -> None:
        """拖动滑杆逐档反馈，且不会被 eventFilter 误判成「点外部」收起。"""
        panel = self.buildAppearancePanel()
        slider = panel.iconSlider
        got: list[int] = []
        panel.iconSizeSelected.connect(got.append)
        x = lambda i: slider._tickX(i)
        for eventType, index, buttons in (
            (QEvent.Type.MouseButtonPress, 1, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseMove, 2, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseMove, 3, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseButtonRelease, 3, Qt.MouseButton.NoButton),
        ):
            event = QMouseEvent(
                eventType,
                QPointF(x(index), float(slider.height()) / 2),
                slider.mapToGlobal(QPoint(int(x(index)), slider.height() // 2)),
                Qt.MouseButton.LeftButton,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(slider, event)
        self.assertEqual(got, [40, 48], "每跨一档都要发一次")
        self.assertEqual(slider.currentValue(), 48)
        self.assertTrue(panel.isVisible(), "拖动滑杆不能把菜单收掉")

    def testXiangAndYaoTracksUseOwnAccentColors(self) -> None:
        """缃黄用专属深琥珀、瑶粉用干玫瑰，两档都不再用纯黑按钮。"""
        self.assertEqual(
            THEMES["xiang"].track.upper(), "#A67C1B", "缃黄保持深琥珀"
        )
        self.assertEqual(
            THEMES["yao"].track.upper(), "#9C5A6B", "瑶粉按钮改为干玫瑰"
        )

    def testMistUnselectedPillKeepsAlpha(self) -> None:
        """清透的未选中胶囊必须保持半透明。

        实现期真实 bug：mixColors 只插 RGB 会把它还原成不透明纯白（白板），
        这里从控件实际持有的填充色上守一道。
        """
        # 档位胶囊在主面板
        mainPanel = self.buildPanel(themeName="mist")
        mainPanel.settleAnimations()
        plain = mainPanel.modePills[RingMode.QUIET]
        self.assertLess(plain.fillColor.alpha(), 255, "清透未选中胶囊被画成了不透明色")
        self.assertGreater(plain.fillColor.alpha(), 0, "清透未选中胶囊不该完全透明")
        # 选中态仍是实色（可读性优先）
        selected = mainPanel.modePills[RingMode.BALANCED]
        self.assertEqual(selected.fillColor.alpha(), 255, "选中态不应被稀释")
        # 主题行未选中分段则为全透明（只剩描边）——主题在子页
        themePanel = self.buildAppearancePanel(themeName="mist")
        for value, pill in zip(themePanel.themeSegment.values, themePanel.themeSegment.buttons):
            if value != "mist":
                self.assertEqual(pill.fillColor.alpha(), 0, "清透下未选中分段应为全透明")

    # ---------- 鼠标 ----------

    def sendClick(self, widget) -> None:
        """向控件派发一次左键按下+释放。"""
        center = QPointF(widget.rect().center())
        for eventType, buttons in (
            (QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
        ):
            event = QMouseEvent(
                eventType,
                center,
                widget.mapToGlobal(widget.rect().center()),
                Qt.MouseButton.LeftButton,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(widget, event)

    def sendSliderClick(self, slider: TickSlider, index: int) -> None:
        """向滑杆的指定档位派发一次左键点击（走真实 mousePress/Release 链路）。"""
        x: float = slider._tickX(index)
        local = QPointF(x, float(slider.height()) / 2)
        globalPos = slider.mapToGlobal(QPoint(int(x), slider.height() // 2))
        for eventType, buttons in (
            (QEvent.Type.MouseButtonPress, Qt.MouseButton.LeftButton),
            (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton),
        ):
            event = QMouseEvent(
                eventType,
                local,
                globalPos,
                Qt.MouseButton.LeftButton,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(slider, event)

    def testModeClickEmitsModeAndHides(self) -> None:
        """点档位胶囊发出 modeSelected 并关闭面板。"""
        panel = self.buildPanel()
        received: list[RingMode] = []
        panel.modeSelected.connect(received.append)
        panel.show()
        self.sendClick(panel.modePills[RingMode.PERFORMANCE])
        self.assertEqual(received, [RingMode.PERFORMANCE])
        self.assertFalse(panel.isVisible(), "点完应关闭面板")

    def testDisabledModeIgnoresClicks(self) -> None:
        """模式未知时胶囊置灰，点了不发信号。"""
        panel = self.buildPanel(currentMode=None, canSwitchModes=False)
        received: list[RingMode] = []
        panel.modeSelected.connect(received.append)
        self.sendClick(panel.modePills[RingMode.QUIET])
        self.assertEqual(received, [])
        self.assertFalse(panel.modePills[RingMode.QUIET].isInteractive)

    def testSegmentedClickUpdatesHighlightAndEmits(self) -> None:
        """点滑杆第三档：滑块移到 40 并发出精确值。"""
        panel = self.buildAppearancePanel()
        sizes: list[int] = []
        panel.iconSizeSelected.connect(sizes.append)
        self.sendSliderClick(panel.iconSlider, 2)
        self.assertEqual(sizes, [40])
        self.assertEqual(panel.iconSlider.currentValue(), 40)

    def testSwitchClickTogglesAndEmits(self) -> None:
        """点开关：状态取反并发出 toggled。"""
        panel = self.buildPanel()
        counter: list[int] = []
        panel.autoStartToggled.connect(lambda: counter.append(1))
        switch = panel.autoStartRow.switch
        wasOn = switch.isOn
        self.sendClick(switch)
        self.assertNotEqual(switch.isOn, wasOn)
        self.assertEqual(len(counter), 1)

    def testSwitchLabelIsNotHoverable(self) -> None:
        """「开机自启」文字区点了没反应，所以不能有悬停高亮（用户实测指出）。"""
        panel = self.buildPanel()
        label = panel.autoStartRow.label
        self.assertFalse(label.isInteractive, "文字区不该是可交互控件")
        self.assertIsNone(label.hoverFill, "文字区不该有悬停填充色")
        self.assertIsNone(label.hoverEdge, "文字区不该有悬停描边色")
        self.assertTrue(
            label.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents),
            "文字区应把鼠标事件透传，避免出现可点假象",
        )

    def testSwitchLabelHoverDoesNotChangeColors(self) -> None:
        """即使收到悬停事件，文字区配色也不能变。"""
        panel = self.buildPanel()
        label = panel.autoStartRow.label
        before = label.fillColor.name(), label.edgeColor.name(), label.inkColor.name()
        label.isHovered = True
        label.update()
        after = label.fillColor.name(), label.edgeColor.name(), label.inkColor.name()
        self.assertEqual(before, after, "悬停不该改变文字区配色")

    def testExitRowStillHoverable(self) -> None:
        """退出行是真可点的，必须保留悬停反馈（别把上一条修过头）。"""
        panel = self.buildPanel()
        self.assertTrue(panel.exitRow.isInteractive)
        self.assertIsNotNone(panel.exitRow.hoverFill)

    def testExitClickEmitsQuit(self) -> None:
        """点退出行发出 quitRequested。"""
        panel = self.buildPanel()
        received: list[int] = []
        panel.quitRequested.connect(lambda: received.append(1))
        self.sendClick(panel.exitRow)
        self.assertEqual(received, [1])

    # ---------- 悬停一致性（1.1.4） ----------

    def testSegmentedUnselectedHasHoverFeedback(self) -> None:
        """主题的未选中分段必须有悬停反馈（与档位胶囊对齐）。"""
        panel = self.buildAppearancePanel()
        segment = panel.themeSegment
        activeIndex = 0
        for index, pill in enumerate(segment.buttons):
            with self.subTest(segment=segment.values[index]):
                if index == activeIndex:
                    self.assertIsNone(
                        pill.hoverFill, "已选中的分段悬停不该改色（会与选中混淆）"
                    )
                else:
                    self.assertIsNotNone(
                        pill.hoverFill, "未选中的分段缺少悬停反馈"
                    )

    def testSegmentedHoverUsesSameTokenAsModePill(self) -> None:
        """悬停底色取自同一份主题令牌，保证三种控件的悬停观感一致。"""
        panel = self.buildAppearancePanel()
        hoverFill = QColor(panel._theme.hoverFill)
        for pill in panel.themeSegment.buttons:
            if pill.hoverFill is not None:
                self.assertEqual(pill.hoverFill.name(), hoverFill.name())

    def testSegmentedHoverActuallyChangesPixels(self) -> None:
        """像素级：未选中主题分段悬停前后的底色必须不同。"""
        panel = self.buildAppearancePanel()
        pill = panel.themeSegment.buttons[1]
        image = self.imageOf(panel)
        dpr = image.devicePixelRatio()
        x, y = self.devicePoint(panel, pill, pill.width() // 2, pill.height() // 2, dpr)
        before = image.pixelColor(x, y).name()

        pill.isHovered = True
        pill.update()
        QApplication.processEvents()
        after = self.imageOf(panel).pixelColor(x, y).name()
        self.assertNotEqual(before, after, "悬停没有改变未选中分段的底色")

    def testSegmentedHoverMovesWithSelection(self) -> None:
        """点了另一个主题分段后，悬停反馈要跟着换到新的未选中项上。"""
        panel = self.buildAppearancePanel()
        segment = panel.themeSegment
        segment.onPillClicked("light")
        self.assertIsNone(segment.buttons[1].hoverFill, "新选中项不该再有悬停")
        self.assertIsNotNone(segment.buttons[0].hoverFill, "旧选中项应恢复悬停")

    def testModePillHoverStillWorks(self) -> None:
        """档位胶囊的悬停不要被这次改动带坏。"""
        panel = self.buildPanel()
        unselected = panel.modePills[RingMode.QUIET]
        self.assertIsNotNone(unselected.hoverFill)
        selected = panel.modePills[RingMode.BALANCED]
        self.assertEqual(selected.hoverFill.name(), selected.selectedColors[0].name())

    # ---------- 选中态辨识度（1.1.3） ----------

    def testSelectedIsMutedDeepTone(self) -> None:
        """选中态是「该色相的深阶」：与纯模式色有明显距离，但色相不变。"""
        panel = self.buildPanel(currentMode=RingMode.PERFORMANCE)
        selected = panel.modePills[RingMode.PERFORMANCE]
        unselected = panel.modePills[RingMode.QUIET]
        self.assertTrue(selected.isSelected)
        self.assertFalse(unselected.isSelected)

        def distanceTo(color: QColor, target: QColor) -> int:
            """颜色欧氏距离（三通道绝对差之和）。"""
            return abs(color.red() - target.red()) + abs(color.green() - target.green()) + abs(
                color.blue() - target.blue()
            )

        modeColor = QColor("#EF4444")
        # 选中色是降饱和的深阶：与纯色有距离，但不至于变成另一个色系
        self.assertGreater(
            distanceTo(selected.selectedColors[0], modeColor), 40, "选中色不应还是纯饱和色"
        )
        self.assertLess(
            distanceTo(selected.selectedColors[0], modeColor), 140, "选中色离原色相太远"
        )
        # 未选中是中性底，与纯色距离极大
        self.assertGreater(
            distanceTo(unselected.plainColors[0], QColor("#3B82F6")), 120, "未选中应为中性底"
        )

    def testUnselectedPillsAreIdentical(self) -> None:
        """四档未选中外观完全一致（只有竖条颜色不同）。"""
        panel = self.buildPanel(currentMode=RingMode.BALANCED)
        colors = {
            tuple(color.name() for color in pill.plainColors)
            for mode, pill in panel.modePills.items()
            if not pill.isSelected
        }
        self.assertEqual(len(colors), 1, f"未选中外观不一致：{colors}")

    def testUnselectedHasAccentBarSelectedDoesNot(self) -> None:
        """竖条只属于未选中态：选中后应已淡出。"""
        panel = self.buildPanel(currentMode=RingMode.QUIET)
        self.assertIsNotNone(panel.modePills[RingMode.CUSTOM].barColor, "未选中应有竖条色")
        selected = panel.modePills[RingMode.QUIET]
        panel.settleAnimations()
        self.assertEqual(selected.selectionProgress, 1.0)
        # 进度为 1 时竖条 alpha 归零（绘制时按 1-progress 计算）
        self.assertEqual(int(round(255 * (1.0 - selected.selectionProgress))), 0)

    def testSelectedBorderIsThicker(self) -> None:
        """选中态描边加粗到 2px，是除填充外的第二个信号。"""
        panel = self.buildPanel(currentMode=RingMode.QUIET)
        self.assertEqual(panel.modePills[RingMode.QUIET].edgeWidth, 2.0)
        self.assertEqual(panel.modePills[RingMode.CUSTOM].edgeWidth, 1.0)

    def testSelectionAnimatesOnShow(self) -> None:
        """面板出现时选中态从 0 渐变到 1（平滑过渡）。"""
        panel = self.buildPanel(currentMode=RingMode.QUIET)
        pill = panel.modePills[RingMode.QUIET]
        self.assertLess(pill.selectionProgress, 0.99, "显示瞬间应处于过渡起点")

        # 等动画走完（160ms，留足余量）
        QApplication.processEvents()
        loop = QEventLoop()
        QTimer.singleShot(400, loop.quit)
        loop.exec()
        self.assertGreater(pill.selectionProgress, 0.99, "过渡没有走到终点")

    def testNoLayoutShiftDuringTransition(self) -> None:
        """过渡只改颜色：几何不变，绝不引起布局跳动。"""
        panel = self.buildPanel(currentMode=RingMode.BALANCED)
        before = {mode: pill.geometry() for mode, pill in panel.modePills.items()}
        panel.settleAnimations()
        after = {mode: pill.geometry() for mode, pill in panel.modePills.items()}
        self.assertEqual(before, after, "选中过渡改变了控件几何")

    def testSelectedHoverKeepsSelectedLook(self) -> None:
        """选中态在悬停下保持同一套颜色（不因悬停而"看起来像未选中"）。"""
        panel = self.buildPanel(currentMode=RingMode.PERFORMANCE)
        pill = panel.modePills[RingMode.PERFORMANCE]
        self.assertEqual(pill.hoverFill.name(), pill.selectedColors[0].name())
        self.assertEqual(pill.hoverEdge.name(), pill.selectedColors[1].name())

    def testDisabledSelectedStillReadsAsSelected(self) -> None:
        """禁用 + 选中：仍要能看出这是当前档位（不能和置灰的未选中项一样）。"""
        panel = self.buildPanel(
            currentMode=RingMode.BALANCED, canSwitchModes=False
        )
        selected = panel.modePills[RingMode.BALANCED]
        neutral = panel.modePills[RingMode.QUIET]
        self.assertFalse(selected.isInteractive, "禁用态不该可点")
        self.assertTrue(selected.isSelected)
        self.assertNotEqual(
            selected.fillColor.name(),
            neutral.fillColor.name(),
            "禁用的选中项被一起灰掉了，看不出当前档位",
        )

    # ---------- 键盘 ----------

    def pressKey(self, panel: CapsuleMenu, key: Qt.Key) -> None:
        """向面板派发一个按键。"""
        QApplication.sendEvent(panel, QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier))

    def testNoFocusRingWhenPoppedUp(self) -> None:
        """弹出时不能有焦点环：否则第一项会多出一圈白线，与其余三格不一致。"""
        panel = self.buildPanel(currentMode=RingMode.QUIET)
        try:
            panel.popupAt(QPoint(300, 300))
            self.assertEqual(panel._focusIndex, -1, "弹出时不该预选焦点项")
            self.assertFalse(
                any(pill.hasFocusRing for pill in panel.modePills.values()),
                "弹出时第一项被画上了焦点环",
            )
        finally:
            panel.hide()

    def testFirstArrowKeyLightsUpFocusRing(self) -> None:
        """键盘一按才出现焦点环（可访问性保留）。"""
        panel = self.buildPanel()
        try:
            panel.popupAt(QPoint(300, 300))
            self.pressKey(panel, Qt.Key.Key_Right)
            self.assertEqual(panel._focusIndex, 0)
            self.assertTrue(
                list(panel.modePills.values())[0].hasFocusRing, "方向键后应出现焦点环"
            )
        finally:
            panel.hide()

    def testLeftArrowFromNoFocusStartsAtLast(self) -> None:
        """从"无焦点"状态按左键，落在最后一个可聚焦项而不是越界。"""
        panel = self.buildPanel()
        try:
            panel.popupAt(QPoint(300, 300))
            panel.clearFocusRing()
            self.pressKey(panel, Qt.Key.Key_Left)
            self.assertEqual(panel._focusIndex, len(panel._focusables) - 1)
        finally:
            panel.hide()

    def testEscapeHidesPanel(self) -> None:
        """Esc 关闭面板。"""
        panel = self.buildPanel()
        panel.show()
        self.pressKey(panel, Qt.Key.Key_Escape)
        self.assertFalse(panel.isVisible())

    def testArrowKeysMoveFocusWithinBounds(self) -> None:
        """方向键在可聚焦控件列表里循环移动，不会越界。"""
        panel = self.buildPanel()
        panel.setFocusIndex(0)
        total = len(panel._focusables)
        self.pressKey(panel, Qt.Key.Key_Right)
        self.assertEqual(panel._focusIndex, 1)
        for _ in range(total):
            self.pressKey(panel, Qt.Key.Key_Right)
        self.assertEqual(panel._focusIndex, (1 + total) % total)

    def testEnterActivatesFocusedPill(self) -> None:
        """Enter 触发当前焦点胶囊。"""
        panel = self.buildPanel()
        received: list[RingMode] = []
        panel.modeSelected.connect(received.append)
        panel.setFocusIndex(0)
        self.pressKey(panel, Qt.Key.Key_Return)
        self.assertEqual(received, [ALL_MODES[0]])

    # ---------- 弹层定位 ----------

    def testPopupStaysInsideAvailableScreen(self) -> None:
        """即使请求位置在屏幕外，弹层也要夹回工作区内。"""
        panel = self.buildPanel()
        try:
            panel.popupAt(QPoint(100000, -100000))
            screen = QApplication.primaryScreen().availableGeometry()
            self.assertGreaterEqual(panel.x(), screen.left())
            self.assertGreaterEqual(panel.y(), screen.top())
            self.assertLessEqual(panel.x() + panel.width(), screen.right() + 1)
            self.assertLessEqual(panel.y() + panel.height(), screen.bottom() + 1)
        finally:
            panel.hide()

    # ---------- 绘制 ----------

    def imageOf(self, panel: CapsuleMenu):
        """把面板渲染成图片（设备像素，注意坐标要乘 dpr）。"""
        panel.adjustSize()
        panel.ensurePolished()
        return panel.grab().toImage()

    def devicePoint(self, panel: CapsuleMenu, widget, localX: int, localY: int, dpr: float) -> tuple[int, int]:
        """把子控件内的逻辑坐标换算成图片里的设备像素坐标。"""
        origin = widget.mapTo(panel, QPoint(localX, localY))
        return int(round(origin.x() * dpr)), int(round(origin.y() * dpr))

    def testNumericTextIsDrawn(self) -> None:
        """滑杆下方的 24/32/40/48 都要真的画出来（不能只有轨道没有数值）。"""
        panel = self.buildAppearancePanel()
        slider = panel.iconSlider
        self.assertEqual(slider.tickLabels, ["24", "32", "40", "48"])
        image = self.imageOf(panel)
        dpr = image.devicePixelRatio()
        panelColor = QColor(panel._theme.panel)
        # 逐档扫描标签带（SLIDER_TRACK_H 以下）里是否有非面板底色的像素
        for index in range(len(slider.values)):
            found = False
            for dx in range(-14, 15, 2):
                for dy in range(1, SLIDER_HEIGHT, 2):
                    tickX = slider._tickX(index)
                    x, y = self.devicePoint(
                        panel, slider, int(tickX + dx), dy, dpr
                    )
                    if image.pixelColor(x, y).name() != panelColor.name():
                        found = True
                        break
                if found:
                    break
            self.assertTrue(found, f"滑杆档位 {slider.values[index]} 的数值没画出来")

    def testInactiveSegmentBorderIsActuallyPainted(self) -> None:
        """未选中主题分段的描边必须画出来（实现期踩过 QPen 被 NoPen 覆盖的坑）。"""
        panel = self.buildAppearancePanel()
        image = self.imageOf(panel)
        dpr = image.devicePixelRatio()
        pill = panel.themeSegment.buttons[1]
        panelColor = QColor(panel._theme.panel)

        # 沿胶囊顶部中心向下扫 3 个逻辑像素，取最"不像面板底色"的那个
        centerX, topY = self.devicePoint(panel, pill, pill.width() // 2, 0, dpr)
        candidates = [
            QColor(image.pixelColor(centerX, topY + int(round(offset * dpr))))
            for offset in range(0, 3)
        ]
        best = max(
            candidates,
            key=lambda color: abs(color.red() - panelColor.red())
            + abs(color.green() - panelColor.green())
            + abs(color.blue() - panelColor.blue()),
        )
        self.assertGreater(
            abs(best.red() - panelColor.red())
            + abs(best.green() - panelColor.green())
            + abs(best.blue() - panelColor.blue()),
            12,
            "未选中分段没有描边，只有面板底色",
        )

    def testThemeChangesPanelBackground(self) -> None:
        """换主题后面板底色跟着变（十二套，含半透明的清透）。"""
        self.assertEqual(len(ALL_MENU_THEMES), 12)
        colors: list[str] = []
        for name in ALL_MENU_THEMES:
            panel = self.buildPanel(themeName=name)
            image = self.imageOf(panel)
            dpr = image.devicePixelRatio()
            # 取面板左侧内边距里的一个点（x=8 DIP 在圆角之内、胶囊之外）
            sample = image.pixelColor(int(8 * dpr), image.height() // 2)
            colors.append(sample.name())
            # 清透必须真的画出半透明像素，其余主题必须全不透明
            expectedAlpha: int = QColor(THEMES[name].panel).alpha()
            self.assertEqual(
                sample.alpha(), expectedAlpha, f"{name} 面板 paint 的 alpha 与令牌不一致"
            )
            # RGB 允许 ±2：分层窗口 grab 走预乘 alpha，取整会差 1
            token = QColor(THEMES[name].panel)
            for actual, expected, channel in (
                (sample.red(), token.red(), "R"),
                (sample.green(), token.green(), "G"),
                (sample.blue(), token.blue(), "B"),
            ):
                self.assertLessEqual(
                    abs(actual - expected), 2, f"{name} 面板 {channel} 通道与令牌偏差过大"
                )
            panel.hide()
        self.assertEqual(len(set(colors)), 12, f"十二套主题底色不互异：{colors}")


if __name__ == "__main__":
    unittest.main()
