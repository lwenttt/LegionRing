"""菜单主题令牌测试：颜色推导与对比度护栏。

1.1.0 换成自绘面板后，所有颜色都由这里的令牌决定，所以这层必须钉死，
尤其是「均衡 = 纯白」在浅色主题下不能当字色用这条硬规则。
"""

import sys
import unittest
from pathlib import Path

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtGui import QColor  # noqa: E402

from core.MenuTheme import (  # noqa: E402
    ALL_MENU_THEMES,
    PLAIN_PALETTES,
    barColorFor,
    contrastInk,
    DEFAULT_MENU_THEME,
    THEMES,
    blend,
    flattenOnto,
    mixColors,
    modePillColors,
    normalizeThemeName,
    themeFor,
)
from core.ModeModel import MODE_COLORS, RingMode  # noqa: E402


# 计算 WCAG 对比度
def contrast(foreground: str, background: str) -> float:
    """返回两色的对比度（1..21）。"""

    def luminance(hexColor: str) -> float:
        """计算相对亮度。"""
        raw: str = hexColor.lstrip("#")
        red, green, blue = (int(raw[index:index + 2], 16) / 255.0 for index in (0, 2, 4))

        def channel(value: float) -> float:
            """单通道线性化。"""
            return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

        return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)

    first, second = luminance(foreground), luminance(background)
    brighter, darker = max(first, second), min(first, second)
    return (brighter + 0.05) / (darker + 0.05)


class TestMenuThemeTokens(unittest.TestCase):
    """主题名、混色与三主题的对比度。"""

    def testNormalizeThemeName(self) -> None:
        """合法值原样返回，非法与脏值回退默认。"""
        for name in ALL_MENU_THEMES:
            self.assertEqual(normalizeThemeName(name), name)
        self.assertEqual(normalizeThemeName(" LIGHT "), "light")
        self.assertEqual(normalizeThemeName("blue"), DEFAULT_MENU_THEME)
        self.assertEqual(normalizeThemeName("gray"), "cyan", "已删的屿灰应迁移到冷青")
        self.assertEqual(normalizeThemeName(None), DEFAULT_MENU_THEME)
        self.assertEqual(normalizeThemeName(3), DEFAULT_MENU_THEME)

    def testThemeForFallsBackToDefault(self) -> None:
        """非法主题名取默认；已删除的 gray 走别名表落到冷青。"""
        self.assertIs(themeFor("nope"), THEMES[DEFAULT_MENU_THEME])
        self.assertIs(themeFor("gray"), THEMES["cyan"])

    def testBlendEndpoints(self) -> None:
        """alpha=0 取背景色，alpha=1 取前景色，中间值落在两者之间。"""
        self.assertEqual(blend("#FFFFFF", "#000000", 0.0).name(), "#000000")
        self.assertEqual(blend("#FFFFFF", "#000000", 1.0).name(), "#ffffff")
        middle = blend("#FFFFFF", "#000000", 0.5)
        self.assertEqual(middle.name(), "#808080")

    def testMixColorsKeepsAlpha(self) -> None:
        """mixColors 必须连 alpha 一起插值。

        第二十六轮实现期真实 bug：只插 RGB 时，清透的「10% 白」未选中胶囊
        被还原成不透明纯白（真机渲染成一块白板），半透明主题直接穿帮。
        """
        plain = QColor("#1AFFFFFF")
        selected = QColor("#4F76B8")
        self.assertEqual(mixColors(plain, selected, 0.0).alpha(), plain.alpha())
        self.assertEqual(mixColors(plain, selected, 1.0).alpha(), 255)
        middle = mixColors(plain, selected, 0.5)
        self.assertTrue(plain.alpha() < middle.alpha() < 255, "中间态 alpha 没有插值")

    def testThemesHaveDistinctPanels(self) -> None:
        """十一套主题的面板色必须两两不同（含 alpha 一起比），否则切了看不出来。"""
        # 清透的面板 RGB 可能与曜黑接近，只有 alpha 不同，所以按 #AARRGGBB 比
        panels: list[str] = [
            QColor(THEMES[name].panel).name(QColor.NameFormat.HexArgb) for name in ALL_MENU_THEMES
        ]
        self.assertEqual(len(set(panels)), len(ALL_MENU_THEMES))
        self.assertEqual(
            [THEMES[name].label for name in ALL_MENU_THEMES],
            ["曜黑", "叙白", "清透", "黛紫", "绀蓝", "赭红", "茶褐", "暖棕", "冷青", "筠绿", "缃黄", "瑶粉"],
        )

    def testOnlyMistIsTranslucent(self) -> None:
        """只有「清透」的面板带 alpha，其余五套保持全不透明。"""
        for name in ALL_MENU_THEMES:
            with self.subTest(theme=name):
                alpha: int = QColor(THEMES[name].panel).alpha()
                if name == "mist":
                    self.assertLess(alpha, 255, "清透面板必须是半透明")
                    self.assertGreaterEqual(alpha, 200, "清透不能透到影响可读性（≥78%）")
                    # 未选中分段在清透下全透明，否则会再压一层实色
                    self.assertEqual(QColor(THEMES[name].segOffFill).alpha(), 0)
                else:
                    self.assertEqual(alpha, 255, f"{name} 面板应为不透明")

    def testUnselectedUsesNeutralPalette(self) -> None:
        """未选中不再是模式色淡染，而是该主题的中性基调（B 语言）。"""
        for name in ALL_MENU_THEMES:
            with self.subTest(theme=name):
                theme = THEMES[name]
                plainFill, plainEdge, plainInk = modePillColors(theme, RingMode.QUIET)
                expectedFill, expectedEdge, expectedInk = PLAIN_PALETTES[name]
                # 清透的中性基调带 alpha，必须按 #AARRGGBB 比，否则透明度被吞掉
                for actual, expected in (
                    (plainFill, expectedFill),
                    (plainEdge, expectedEdge),
                    (plainInk, expectedInk),
                ):
                    self.assertEqual(
                        actual.name(QColor.NameFormat.HexArgb).lower(),
                        QColor(expected).name(QColor.NameFormat.HexArgb).lower(),
                    )

    def testUnselectedIsIdenticalAcrossModes(self) -> None:
        """四档的未选中外观必须完全一致，只有左侧竖条区分（避免一眼看花）。"""
        theme = themeFor("light")
        reference = modePillColors(theme, RingMode.QUIET)
        for mode in RingMode:
            with self.subTest(mode=mode.value):
                self.assertEqual(
                    tuple(color.name() for color in modePillColors(theme, mode)),
                    tuple(color.name() for color in reference),
                )

    def testBarColorPerModeIsDistinct(self) -> None:
        """四档的点缀竖条颜色必须两两不同，且比选中色浅。"""
        theme = themeFor("light")
        bars: list[str] = []
        for mode in RingMode:
            bar = barColorFor(theme, mode)
            bars.append(bar.name())
            selectedFill, _, _ = modePillColors(theme, mode, isSelected=True)
            channelGap: int = max(
                abs(bar.red() - selectedFill.red()),
                abs(bar.green() - selectedFill.green()),
                abs(bar.blue() - selectedFill.blue()),
            )
            self.assertGreaterEqual(
                channelGap,
                16,
                f"{mode.value} 的点缀条与选中底太接近，切换时会糊在一起",
            )
        self.assertEqual(len(set(bars)), 4, f"点缀条颜色有重复：{bars}")

    def testSelectedIsMutedDeepTone(self) -> None:
        """选中态是「该色相的深阶」：色相不变、饱和度压到 55% 以下。"""
        theme = themeFor("light")
        for mode in RingMode:
            with self.subTest(mode=mode.value):
                fill, edge, ink = modePillColors(theme, mode, isSelected=True)
                modeColor = QColor(MODE_COLORS[mode])
                # 均衡本身无彩度，跳过色相断言
                if mode is not RingMode.BALANCED:
                    hueGap = abs(fill.hueF() - modeColor.hueF())
                    hueGap = min(hueGap, 1.0 - hueGap) * 360.0
                    self.assertLess(hueGap, 12.0, "选中底应保持原色相")
                    self.assertLessEqual(
                        fill.hslSaturationF(), 0.55, "选中底饱和度应压到 55% 以下"
                    )
                self.assertGreater(
                    contrast(ink.name(), fill.name()), 4.5, "选中字对比度不足"
                )

    def testSelectedEdgeIsDarkerThanFill(self) -> None:
        """描边比填充深一档，形成一圈实心轮廓。"""
        theme = themeFor("light")
        for mode in RingMode:
            with self.subTest(mode=mode.value):
                fill, edge, _ = modePillColors(theme, mode, isSelected=True)
                self.assertLess(edge.lightness(), fill.lightness() + 0.01)

    def testBalancedAlwaysUsesDarkInk(self) -> None:
        """均衡档在三个主题下都是浅灰底 + 深字（纯白无法承载白字）。"""
        for name in ALL_MENU_THEMES:
            with self.subTest(theme=name):
                fill, edge, ink = modePillColors(themeFor(name), RingMode.BALANCED, isSelected=True)
                self.assertNotEqual(ink.name(), "#ffffff", "均衡档不能用纯白文字")
                self.assertGreater(contrast(ink.name(), fill.name()), 4.5)

    def testHoverOnlyChangesFill(self) -> None:
        """悬停只加深填充，描边颜色不动（避免与「选中」混淆）。"""
        theme = themeFor("dark")
        normalFill, normalEdge, _ = modePillColors(theme, RingMode.QUIET)
        hoverFill, hoverEdge, _ = modePillColors(theme, RingMode.QUIET, isHovered=True)
        self.assertEqual(normalEdge.name(), hoverEdge.name())
        self.assertGreater(hoverFill.lightness(), normalFill.lightness())

    def testSelectedPillIsMoreProminentThanUnselected(self) -> None:
        """选中态靠「更饱和的填充」表达：与面板的对比度必须明显高于未选中。

        注意两点：
            * 方向：深色主题里「更深」在数值上反而更亮，所以不能比 lightness，
              要比「填充与面板底的对比度」；
            * 清透的填充带 alpha，必须先合成到面板（再压到白色极端背景）上再算，
              否则 10% 白会被当成纯白，算出 14:1 的假对比度。
        """
        for name in ALL_MENU_THEMES:
            with self.subTest(theme=name):
                theme = THEMES[name]
                panelOnWhite = flattenOnto(theme.panel, "#FFFFFF")
                for mode in (RingMode.QUIET, RingMode.PERFORMANCE, RingMode.CUSTOM):
                    plainFill, _, _ = modePillColors(theme, mode)
                    selectedFill, _, _ = modePillColors(theme, mode, isSelected=True)
                    effectivePlain = flattenOnto(plainFill, panelOnWhite)
                    plainContrast: float = contrast(effectivePlain.name(), panelOnWhite.name())
                    selectedContrast: float = contrast(selectedFill.name(), panelOnWhite.name())
                    self.assertGreater(
                        selectedContrast,
                        plainContrast * 1.5,
                        f"{name}/{mode.value} 选中态填充不够突出",
                    )

    def testSelectedInkStaysReadableInAllThemes(self) -> None:
        """选中态填充变深后，文字对比度仍要 ≥4.5:1（自动在深/白之间选）。"""
        for name in ALL_MENU_THEMES:
            with self.subTest(theme=name):
                theme = THEMES[name]
                for mode in RingMode:
                    fill, _, ink = modePillColors(theme, mode, isSelected=True)
                    self.assertGreaterEqual(
                        contrast(ink.name(), fill.name()),
                        4.5,
                        f"{name}/{mode.value} 选中态文字不可读",
                    )

    def testBalancedSelectedDiffersFromUnselectedInLightTheme(self) -> None:
        """白主题下「均衡」选中必须换中灰底，否则白底加深看不出来。"""
        theme = THEMES["light"]
        plainFill, _, _ = modePillColors(theme, RingMode.BALANCED)
        selectedFill, _, _ = modePillColors(theme, RingMode.BALANCED, isSelected=True)
        self.assertNotEqual(plainFill.name(), selectedFill.name())
        self.assertGreater(contrast(selectedFill.name(), theme.panel), 1.5)

    def testPanelEdgeIsPerceptible(self) -> None:
        """面板描边是装饰性轮廓（不是交互元素），只要求肉眼可辨。

        3:1 的界限适用于「可交互控件边界」；窗口/面板的轮廓按各系统惯例都在 1.2–1.6:1，
        Windows 自己的窗口边框也只有约 1.3:1。所以这里用通道差而不是对比度：
        每个通道至少差 8，保证缩放后不会糊成一片。
        """
        for name in ALL_MENU_THEMES:
            with self.subTest(theme=name):
                theme = THEMES[name]
                edge, panel = QColor(theme.panelEdge), QColor(theme.panel)
                channelGap: int = max(
                    abs(edge.red() - panel.red()),
                    abs(edge.green() - panel.green()),
                    abs(edge.blue() - panel.blue()),
                )
                self.assertGreaterEqual(channelGap, 8, f"{name} 面板描边太淡")

    def testExitBorderContrastAtLeastThreeInAllThemes(self) -> None:
        """退出行的浅红描边在四个主题上都要 ≥3:1（浅红不是同一个 hex）。"""
        for name in ALL_MENU_THEMES:
            with self.subTest(theme=name):
                theme = THEMES[name]
                worst: float = min(
                    contrast(theme.exitEdge, flattenOnto(theme.panel, backdrop).name())
                    for backdrop in ("#FFFFFF", "#000000")
                )
                self.assertGreaterEqual(worst, 3.0, f"{name} 退出描边太淡，会看不见")

    def testTextContrastPassesAA(self) -> None:
        """主文字与次文字在各自主题上都要 ≥4.5:1（半透明主题按最坏背景算）。"""
        for name in ALL_MENU_THEMES:
            with self.subTest(theme=name):
                theme = THEMES[name]
                for backdrop in ("#FFFFFF", "#000000"):
                    panel: str = flattenOnto(theme.panel, backdrop).name()
                    self.assertGreaterEqual(
                        contrast(theme.text, panel), 4.5, f"{name} 主文字在 {backdrop} 下不可读"
                    )
                    self.assertGreaterEqual(
                        contrast(theme.subText, panel),
                        3.0,
                        f"{name} 次文字（标签）在 {backdrop} 下不足 3:1",
                    )

    def testSegmentedBorderIsVisible(self) -> None:
        """分段控件未选中描边不能和面板同色，否则「24/40」看起来只是纯文字。

        这条是 1.1.0 实现期的真实 bug 护栏：初版深色主题用 #333740，
        截图里未选中项几乎只剩文字，所以要求通道差 ≥18。
        """
        for name in ALL_MENU_THEMES:
            with self.subTest(theme=name):
                theme = THEMES[name]
                edge, panel = QColor(theme.segOffEdge), QColor(theme.panel)
                channelGap: int = max(
                    abs(edge.red() - panel.red()),
                    abs(edge.green() - panel.green()),
                    abs(edge.blue() - panel.blue()),
                )
                self.assertGreaterEqual(channelGap, 18, f"{name} 分段描边与面板太接近")


class TestContrastInkAndTrack(unittest.TestCase):
    """黑白对称：近白底自动转深色前景，其余主题一律保持白色。"""

    def testNearWhiteGivesDarkInk(self) -> None:
        self.assertEqual(contrastInk("#FFFFFF").name(), "#101014")

    def testBlackGivesWhiteInk(self) -> None:
        self.assertEqual(contrastInk("#000000").name(), "#ffffff")

    def testAccentColorsKeepWhiteInk(self) -> None:
        """中等亮度的主题色不能被误判成「近白」，否则后四个主题会被改坏。"""
        for color in ("#4F8DF7", "#7C5CE0", "#C08A4A", "#3FA8B8"):
            with self.subTest(color=color):
                self.assertEqual(contrastInk(color).name(), "#ffffff", color)

    def testDarkAndLightTrackAreMirrored(self) -> None:
        self.assertEqual(THEMES["dark"].track.upper(), "#FFFFFF")
        self.assertEqual(THEMES["light"].track.upper(), "#000000")

    def testMistAndTailThemesUnchanged(self) -> None:
        self.assertEqual(THEMES["mist"].track.upper(), "#4F8DF7")
        self.assertEqual(THEMES["purple"].track.upper(), "#7C5CE0")
        self.assertEqual(THEMES["brown"].track.upper(), "#C08A4A")
        self.assertEqual(THEMES["cyan"].track.upper(), "#3FA8B8")

    def testMirroredThemesStayReadable(self) -> None:
        """黑白对称的两个主题，徽标白/深字必须达到 4.5:1。"""
        for name in ("dark", "light"):
            theme = THEMES[name]
            with self.subTest(theme=name):
                self.assertGreaterEqual(
                    contrast(contrastInk(theme.track).name(), theme.track), 4.5, name
                )

    def testRemainingThemesKeepWhiteInk(self) -> None:
        """清透与后三个主题沿用白字，不受反色规则影响。"""
        for name in ("mist", "purple", "brown", "cyan"):
            with self.subTest(theme=name):
                self.assertEqual(contrastInk(THEMES[name].track).name(), "#ffffff")


if __name__ == "__main__":
    unittest.main()
