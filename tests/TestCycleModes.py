"""循环档位（哪几档参与双击循环）+ 退出行版本号的测试。

覆盖三块：
    * Config.setCycleMode：加入 / 移出 / 至少保留两档 / 顺序规范化 / 落盘重读
    * ModeModel.nextMode：当前档被移出循环时按固定枚举顺序找下一档
    * CapsuleMenu：循环档位行四颗胶囊的状态、退出行右对齐版本号、点击派发
"""

import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtCore import QEvent, QPoint, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.CapsuleMenu import (  # noqa: E402
    COLUMN_GAP,
    GROUP_GAP,
    PANEL_WIDTH,
    SUB_GAP,
    CapsuleMenu,
    Pill,
    buildMenuPanel,
)
from core.Config import MIN_CYCLE_MODES, RingConfig  # noqa: E402
from core.ModeModel import MODE_LABELS  # noqa: E402
from core.ModeModel import (  # noqa: E402
    MODE_SHORT_LABELS,
    SWITCHABLE_MODES,
    RingMode,
    nextMode,
)
from core.VersionInfo import DEV_VERSION, readAppVersion  # noqa: E402
from core.WmiControl import WmiErrorKind, WmiReadResult  # noqa: E402

ALL_MODES: list[RingMode] = list(SWITCHABLE_MODES)


# 不输出内容的日志器
def buildQuietLogger(name: str) -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger(name)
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


class TestConfigCycleModes(unittest.TestCase):
    """配置层：哪些档位参与循环。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("CycleModesConfig")
        self.tempDir = tempfile.TemporaryDirectory()
        self.configPath: Path = Path(self.tempDir.name) / "config.json"
        self.config: RingConfig = RingConfig(self.configPath, self.logger)
        self.config.load()

    def tearDown(self) -> None:
        self.tempDir.cleanup()

    def testDefaultOrderIsFourModes(self) -> None:
        self.assertEqual(self.config.cycleOrder, ALL_MODES)

    def testDisableRemovesModeAndPersists(self) -> None:
        self.assertTrue(self.config.setCycleMode(RingMode.BALANCED, False))
        self.assertNotIn(RingMode.BALANCED, self.config.cycleOrder)

        reloaded: RingConfig = RingConfig(self.configPath, self.logger)
        reloaded.load()
        self.assertNotIn(RingMode.BALANCED, reloaded.cycleOrder)
        self.assertEqual(len(reloaded.cycleOrder), 3)

    def testEnableAppendsInEnumOrder(self) -> None:
        self.config.setCycleMode(RingMode.BALANCED, False)
        self.assertTrue(self.config.setCycleMode(RingMode.BALANCED, True))
        self.assertEqual(self.config.cycleOrder, ALL_MODES, "重新加入后应回到固定枚举顺序")

    def testRefuseToDropBelowTwo(self) -> None:
        """两档是下限：再想取消就静默忽略（不弹提示、不抖动、不写盘）。"""
        self.config.setCycleMode(RingMode.CUSTOM, False)
        self.config.setCycleMode(RingMode.QUIET, False)
        self.assertEqual(len(self.config.cycleOrder), MIN_CYCLE_MODES)

        self.assertFalse(
            self.config.setCycleMode(self.config.cycleOrder[0], False),
            "只剩两档时再移出必须被拒绝",
        )
        self.assertEqual(len(self.config.cycleOrder), 2)

    def testSameStateIsNoop(self) -> None:
        self.assertTrue(self.config.setCycleMode(RingMode.QUIET, True))
        self.assertEqual(self.config.cycleOrder, ALL_MODES)


class TestNextModeWithPartialCycle(unittest.TestCase):
    """循环规则：当前档在循环里就顺着走，不在循环里就按固定顺序找下一档。"""

    def testCurrentInCycleGoesToNext(self) -> None:
        order: list[RingMode] = [RingMode.QUIET, RingMode.PERFORMANCE]
        self.assertEqual(nextMode(RingMode.QUIET, order), RingMode.PERFORMANCE)
        self.assertEqual(nextMode(RingMode.PERFORMANCE, order), RingMode.QUIET)

    def testCurrentOutsideCyclePicksNextInEnumOrder(self) -> None:
        order: list[RingMode] = [RingMode.QUIET, RingMode.PERFORMANCE]
        self.assertEqual(
            nextMode(RingMode.BALANCED, order),
            RingMode.PERFORMANCE,
            "均衡被移出循环后，双击应落到它后面的野兽，而不是回到循环首位",
        )

    def testUnknownCurrentFallsBackToFirst(self) -> None:
        order: list[RingMode] = [RingMode.PERFORMANCE, RingMode.QUIET]
        self.assertEqual(nextMode(None, order), RingMode.PERFORMANCE)

    def testEmptyOrderFallsBackToAllModes(self) -> None:
        self.assertEqual(nextMode(RingMode.CUSTOM, []), RingMode.QUIET)


class TestMenuCycleRow(unittest.TestCase):
    """菜单层：循环档位行与退出行版本号。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger("CycleModesMenu")

    def buildPanel(
        self, cycleModes: list[RingMode], appVersion: str = "v1.2.0"
    ) -> CapsuleMenu:
        panel: CapsuleMenu = buildMenuPanel(
            logger=self.logger,
            themeName="purple",
            switchableModes=list(ALL_MODES),
            currentMode=RingMode.BALANCED,
            iconSize=32,
            iconSizes=(24, 32, 40, 48),
            autoStartEnabled=False,
            freeDragEnabled=False,
            canSwitchModes=True,
            isCalibrating=False,
            showCalibration=False,
            cycleModes=cycleModes,
            appVersion=appVersion,
        )
        panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        panel.show()
        QApplication.processEvents()
        return panel

    def tearDown(self) -> None:
        QApplication.processEvents()

    def testChipsCoverAllSwitchableModes(self) -> None:
        panel = self.buildPanel(list(ALL_MODES))
        self.assertEqual(set(panel.cyclePills.keys()), set(ALL_MODES))
        for mode, chip in panel.cyclePills.items():
            self.assertEqual(chip.text, MODE_SHORT_LABELS[mode])

    def testChipDotFollowsCycleState(self) -> None:
        panel = self.buildPanel([RingMode.QUIET, RingMode.PERFORMANCE])
        self.assertIsNotNone(panel.cyclePills[RingMode.QUIET].barColor)
        self.assertIsNotNone(panel.cyclePills[RingMode.PERFORMANCE].barColor)
        self.assertIsNone(panel.cyclePills[RingMode.BALANCED].barColor, "移出循环的档不画圆点")
        self.assertIsNone(panel.cyclePills[RingMode.CUSTOM].barColor)

    def testClickTogglesBothWays(self) -> None:
        """连点同一颗胶囊，第二次必须请求「移出」——构建时捕获状态的老 bug。"""
        panel = self.buildPanel([RingMode.QUIET, RingMode.PERFORMANCE])
        received: list[tuple[RingMode, bool]] = []
        panel.cycleModeToggled.connect(lambda mode, enabled: received.append((mode, enabled)))

        panel.cyclePills[RingMode.BALANCED].clicked.emit()
        # 应用层落盘后会原地刷新一次
        panel.applyCycleState([RingMode.QUIET, RingMode.PERFORMANCE, RingMode.BALANCED])
        panel.cyclePills[RingMode.BALANCED].clicked.emit()
        panel.cyclePills[RingMode.QUIET].clicked.emit()

        self.assertEqual(
            received,
            [
                (RingMode.BALANCED, True),
                (RingMode.BALANCED, False),
                (RingMode.QUIET, False),
            ],
            "同一颗胶囊要能加进来再移出去",
        )

    def testGroupLabelsAreCentered(self) -> None:
        """「循环档位」「图标大小」「主题」三个分组标签都居中（前一个在左列，后两个在右列）。"""
        panel = self.buildPanel(list(ALL_MODES))
        panel.setAppearanceVisible(True)
        labels: dict[str, Pill] = {
            pill.text: pill
            for pill in panel.findChildren(Pill)
            if pill.text in ("循环档位", "图标大小", "主题")
        }
        self.assertEqual(set(labels.keys()), {"循环档位", "图标大小", "主题"})
        for text, label in labels.items():
            self.assertEqual(
                label.alignment, Qt.AlignmentFlag.AlignCenter, f"「{text}」应居中"
            )


class TestVersionInfo(unittest.TestCase):
    """版本号读取：源码运行返回 dev。"""

    def testSourceRunReturnsDev(self) -> None:
        self.assertEqual(readAppVersion(), DEV_VERSION)


if __name__ == "__main__":
    unittest.main()

class TestModeGridStaysComplete(unittest.TestCase):
    """回归：上方四个切档按钮必须常驻，不能随循环范围收缩。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger("CycleModesGrid")
        self.tempDir = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.tempDir.cleanup()

    def buildApp(self):
        """装配一个使用假 WMI 服务的 LegionRingApp（不碰真机 WMI）。"""
        import core.LegionRingApp as appModule
        from tests.TestAppInteraction import FakeWmiService

        config: RingConfig = RingConfig(Path(self.tempDir.name) / "config.json", self.logger)
        config.load()
        with mock.patch.object(appModule, "WmiService", FakeWmiService):
            controller = appModule.LegionRingApp(
                self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
            )
        controller.toastWindow.showMessage = lambda text, *args, **kwargs: None
        return controller, config

    def testSingleModeDoubleClickKeepsCurrentMode(self) -> None:
        """只选一档时，双击不写盘、保持当前档位。"""
        controller, config = self.buildApp()
        try:
            config.cycleOrder = [RingMode.QUIET]
            config.isCycleOrderCustomized = True
            controller.onReadResult(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
            controller.cycleMode()
            self.assertEqual(controller.wmiService.writeCalls, [], "单档循环时双击不得写入")
        finally:
            controller.isQuitting = True

    def testTwoModesStillCycle(self) -> None:
        """只选两档时双击仍能正常切到另一档。"""
        controller, config = self.buildApp()
        try:
            config.cycleOrder = [RingMode.QUIET, RingMode.PERFORMANCE]
            config.isCycleOrderCustomized = True
            controller.onReadResult(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
            controller.cycleMode()
            self.assertEqual(controller.wmiService.writeCalls, [3], "安静应切到野兽（写入值 3）")
        finally:
            controller.isQuitting = True

    def testThemeChangeKeepsPanelOpen(self) -> None:
        """换主题后面板必须继续开着，否则用户没法连续对比六套配色。"""
        controller, _config = self.buildApp()
        try:
            panel = controller.buildContextMenu()
            panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            panel.show()
            QApplication.processEvents()

            controller.setMenuTheme("light")
            QApplication.processEvents()
            QApplication.processEvents()

            self.assertTrue(panel.isVisible(), "换主题后菜单不能自动收起")
            focusWidget = QApplication.focusWidget()
            self.assertTrue(
                focusWidget is panel or (focusWidget is not None and panel.isAncestorOf(focusWidget)),
                "焦点必须交回面板，否则 hideIfFocusLost 会把菜单收起",
            )
        finally:
            controller.isQuitting = True

    def testThemeChangeKeepsPanelGeometry(self) -> None:
        """换主题后面板位置与尺寸必须原地不动（重建期间不重绘、不挪窗）。"""
        controller, _config = self.buildApp()
        try:
            panel = controller.buildContextMenu()
            panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            panel.show()
            QApplication.processEvents()
            posBefore = panel.pos()
            sizeBefore = panel.size()

            controller.setMenuTheme("light")
            QApplication.processEvents()
            QApplication.processEvents()

            self.assertEqual(panel.pos(), posBefore, "换主题不应挪动面板")
            self.assertEqual(panel.size(), sizeBefore, "换主题不应改变面板尺寸")
        finally:
            controller.isQuitting = True

    def testIconSizeChangeDoesNotRebuildPanel(self) -> None:
        """切图标大小只换滑杆选中态，不重建面板（否则会闪一下）。"""
        controller, config = self.buildApp()
        try:
            panel = controller.buildContextMenu()
            contentBefore = panel._content
            controller.setIconSize(40)
            self.assertEqual(config.iconSize, 40)
            self.assertIs(panel._content, contentBefore, "不允许重建面板内容")
            panel.setAppearanceVisible(True)
            sliderBefore = panel.iconSlider
            controller.setIconSize(48)
            self.assertIs(panel.iconSlider, sliderBefore, "滑杆控件必须复用")
            self.assertEqual(panel.iconSlider.currentValue(), 48)
        finally:
            controller.isQuitting = True

    def testGridShowsFourPillsWhenCycleHasTwoModes(self) -> None:
        controller, config = self.buildApp()
        try:
            config.cycleOrder = [RingMode.QUIET, RingMode.PERFORMANCE]
            config.isCycleOrderCustomized = True
            panel = controller.buildContextMenu()

            self.assertEqual(len(panel.modePills), 4, "循环只留两档时，切档按钮仍必须是四个")
            self.assertEqual(
                [pill.text for pill in panel.modePills.values()],
                [MODE_LABELS[mode] for mode in ALL_MODES],
                "四个按钮顺序应为固定枚举顺序",
            )
            # 循环范围只体现在下方胶囊上
            self.assertIsNone(panel.cyclePills[RingMode.BALANCED].barColor)
            self.assertIsNotNone(panel.cyclePills[RingMode.QUIET].barColor)
        finally:
            controller.isQuitting = True

    def testTogglingUpdatesChipsWithoutRebuildingPanel(self) -> None:
        """点循环档位只改颜色，不重建面板（重建会空一帧，用户看到菜单「闪一下」）。"""
        controller, config = self.buildApp()
        try:
            config.setCycleMode(RingMode.BALANCED, False)
            panel = controller.buildContextMenu()
            contentBefore = panel._content
            chipBefore = panel.cyclePills[RingMode.BALANCED]
            self.assertIsNone(chipBefore.barColor, "移出循环后应无圆点")

            controller.onCycleModeToggled(RingMode.BALANCED, True)

            self.assertIs(panel._content, contentBefore, "不允许重建面板内容")
            self.assertIs(panel.cyclePills[RingMode.BALANCED], chipBefore, "胶囊控件必须复用")
            self.assertIsNotNone(panel.cyclePills[RingMode.BALANCED].barColor, "圆点应立刻点亮")
            self.assertIn(RingMode.BALANCED, config.cycleOrder)
        finally:
            controller.isQuitting = True

    def testRefusedToggleKeepsPanelAndOrder(self) -> None:
        """只剩一档时移出被拒绝：面板不重建、循环顺序不变、不触发任何动画。"""
        controller, config = self.buildApp()
        try:
            config.cycleOrder = [RingMode.QUIET]
            config.isCycleOrderCustomized = True
            panel = controller.buildContextMenu()
            contentBefore = panel._content
            chipBefore = panel.cyclePills[RingMode.QUIET]

            controller.onCycleModeToggled(RingMode.QUIET, False)
            QApplication.processEvents()

            self.assertIs(panel._content, contentBefore)
            self.assertEqual(config.cycleOrder, [RingMode.QUIET])
            self.assertEqual(chipBefore.pos(), panel.cyclePills[RingMode.QUIET].pos(), "不应有抖动位移")
        finally:
            controller.isQuitting = True

    def testGridShowsFourPillsWithDefaultCycle(self) -> None:
        controller, _config = self.buildApp()
        try:
            panel = controller.buildContextMenu()
            self.assertEqual(len(panel.modePills), 4)
        finally:
            controller.isQuitting = True

class TestAppearanceColumn(unittest.TestCase):
    """主面板与外观面板左右并排同时显示，外观行控制右列展开/收起。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger("AppearanceColumn")
        self.tempDir = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.tempDir.cleanup()

    def buildApp(self):
        """装配使用假 WMI 服务的控制器。"""
        import core.LegionRingApp as appModule
        from tests.TestAppInteraction import FakeWmiService

        config: RingConfig = RingConfig(Path(self.tempDir.name) / "config.json", self.logger)
        config.load()
        with mock.patch.object(appModule, "WmiService", FakeWmiService):
            controller = appModule.LegionRingApp(
                self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
            )
        controller.toastWindow.showMessage = lambda text, *args, **kwargs: None
        return controller, config

    def testAppearanceColumnCollapsedByDefault(self) -> None:
        """默认只显示左列：右列（图标大小 / 主题）收起，需点「外观」展开。"""
        controller, _config = self.buildApp()
        try:
            panel = controller.buildContextMenu()
            self.assertEqual(len(panel.modePills), 4)
            self.assertEqual(len(panel.cyclePills), 4)
            self.assertIsNotNone(panel.appearanceRow)
            self.assertIsNotNone(panel.freeDragRow)
            self.assertIsNotNone(panel.autoStartRow)
            self.assertEqual(panel.exitRow.text, "退出")
            self.assertFalse(panel.isAppearanceVisible, "默认应收起右列")
            self.assertIsNone(panel.iconSlider, "收起时不该有图标大小滑杆")
            self.assertIsNone(panel.cornerSlider, "收起时不该有圆角滑杆")
            self.assertIsNone(panel.themeSegment, "收起时不该有主题")
            self.assertEqual(panel.width(), PANEL_WIDTH, "收起时只有一列宽")
        finally:
            controller.isQuitting = True

    def testEntrySitsBetweenCycleAndFreeDrag(self) -> None:
        """「外观」行位于循环档位与自由拖动之间。"""
        controller, _config = self.buildApp()
        try:
            panel = controller.buildContextMenu()
            panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            panel.show()
            QApplication.processEvents()
            cycleRow = panel.cyclePills[RingMode.QUIET].parentWidget()
            self.assertGreater(panel.appearanceRow.y(), cycleRow.y())
            self.assertLess(panel.appearanceRow.y(), panel.freeDragRow.y())
            panel.hide()
        finally:
            controller.isQuitting = True

    def testToggleCollapsesAndRestoresColumn(self) -> None:
        """点「外观」收起右列（窗口变窄），再点恢复。"""
        controller, _config = self.buildApp()
        try:
            panel = controller.buildContextMenu()
            panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            panel.show()
            QApplication.processEvents()

            panel.appearanceRow.clicked.emit()
            QApplication.processEvents()
            QApplication.processEvents()
            self.assertTrue(panel.isAppearanceVisible, "点击后应展开右列")
            self.assertIsNotNone(panel.iconSlider)
            self.assertIsNotNone(panel.cornerSlider)
            self.assertEqual(panel.width(), PANEL_WIDTH * 2 + COLUMN_GAP, "展开后两列宽")
            self.assertTrue(panel.isVisible(), "切换列不能把面板关掉")

            panel.appearanceRow.clicked.emit()
            QApplication.processEvents()
            QApplication.processEvents()
            self.assertFalse(panel.isAppearanceVisible, "再点应重新收起")
            self.assertIsNone(panel.iconSlider)
            self.assertEqual(panel.width(), PANEL_WIDTH)
            panel.hide()
        finally:
            controller.isQuitting = True

    def testEveryOpenStartsCollapsed(self) -> None:
        """即使上次展开着，重新右键打开也必须回到收起状态。"""
        controller, _config = self.buildApp()
        try:
            panel = controller.buildContextMenu()
            panel.setAppearanceVisible(True)
            self.assertTrue(panel.isAppearanceVisible)

            controller.showContextMenu(QPoint(200, 200))
            QApplication.processEvents()
            self.assertFalse(panel.isAppearanceVisible, "重新打开必须收起右列")
            self.assertIsNone(panel.iconSlider)
            panel.hide()
        finally:
            controller.isQuitting = True

    def testAppearanceColumnGapsAreExactAndCentered(self) -> None:
        """外观列三组（图标大小 / 圆角 / 主题）均匀分布，面板高度保持既有 356。

        用户 2026-11-28 要求：既不能整体变矮，也不能明显加高；把原先堆在
        底部的 140+ DIP 空白摊成组间正常空隙，控件尺寸与固定间距都不变。
        """
        controller, _config = self.buildApp()
        try:
            collapsed = controller.buildContextMenu()
            collapsedHeight: int = collapsed.height()

            panel = controller.buildContextMenu()
            panel.setAppearanceVisible(True)
            panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            panel.show()
            QApplication.processEvents()

            self.assertEqual(
                panel.height(), collapsedHeight,
                "展开外观列不得改变面板高度（保持现有 UI 高度）",
            )

            labels = {
                pill.text: pill
                for pill in panel.findChildren(Pill)
                if pill.text in ("图标大小", "圆角", "主题")
            }
            iconLabel, cornerLabel, themeLabel = (
                labels["图标大小"], labels["圆角"], labels["主题"]
            )
            iconSlider, cornerSlider, themeSegment = (
                panel.iconSlider, panel.cornerSlider, panel.themeSegment
            )

            # 标签到控件的间距仍是固定的 SUB_GAP，不受弹性空白影响
            for label, control in (
                (iconLabel, iconSlider),
                (cornerLabel, cornerSlider),
                (themeLabel, themeSegment),
            ):
                gap: int = control.y() - (label.y() + label.height())
                self.assertLessEqual(abs(gap - SUB_GAP), 1, f"标签与控件间距 {gap}")

            # 顺序：图标大小 → 圆角 → 主题，且无重叠
            self.assertLess(iconLabel.y(), cornerLabel.y())
            self.assertLess(cornerLabel.y(), themeLabel.y())

            # 组间空隙必须均匀（等权 stretch），且底部空白不再是 140+ 的大空洞
            groupGap1: int = cornerLabel.y() - (iconSlider.y() + iconSlider.height())
            groupGap2: int = themeLabel.y() - (cornerSlider.y() + cornerSlider.height())
            bottomSpace: int = panel.rightLayout.geometry().height() - (
                themeSegment.y() + themeSegment.height()
            )
            self.assertLessEqual(abs(groupGap1 - groupGap2), 2, "两组间距应均匀")
            self.assertGreater(bottomSpace, 0, "底部仍要保留正常呼吸空间")
            self.assertLessEqual(bottomSpace, 40, f"底部不该留大块空白：{bottomSpace}")
            panel.hide()
        finally:
            controller.isQuitting = True

    def testEscapeClosesPanel(self) -> None:
        """Esc 直接关菜单（两列在同一窗口，没有层级要退）。"""
        controller, _config = self.buildApp()
        try:
            panel = controller.buildContextMenu()
            panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            panel.show()
            QApplication.processEvents()
            panel.keyPressEvent(
                QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            )
            self.assertFalse(panel.isVisible())
        finally:
            controller.isQuitting = True
