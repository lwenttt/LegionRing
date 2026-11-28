"""右键菜单的四套主题令牌与配色推导。

设计约束（都来自实测对比度，不是审美偏好）：
    1. 主题只换面板明度，**不灰化模式色**——菜单一旦失去颜色，就和指示环脱钩；
    2. 「均衡」是纯白，深色主题用白字白框，浅色主题必须换成白底 + 灰框 + 深灰字，
       否则纯白文字在白底上直接消失；
    3. 所有描边都要 ≥3:1（非文字 UI 边界基准），所以同一个「浅红」在四个主题下是四个色值；
    4. 第二十六轮新增「清透」：面板走半透明，**8 位色值统一按 #AARRGGBB 写**
       （Qt 的 8 位十六进制是 ARGB，不是 RGBA），alpha 只影响合成，不影响对比度计算。

本模块不依赖 QtWidgets，只依赖 QtGui.QColor，便于纯数据单测。
"""

from dataclasses import dataclass

from PySide6.QtGui import QColor

from .ModeModel import MODE_COLORS, RingMode

# 主题名（同时也是 config.json 里的持久化值）
THEME_DARK: str = "dark"
THEME_LIGHT: str = "light"
THEME_MIST: str = "mist"
THEME_PURPLE: str = "purple"
THEME_BROWN: str = "brown"
THEME_CYAN: str = "cyan"
THEME_ZHED: str = "zhe"      # 赭红
THEME_YUNLV: str = "yunlv"   # 筠绿
THEME_XIANG: str = "xiang"   # 缃黄
THEME_CHA: str = "cha"       # 茶褐
THEME_GAN: str = "gan"       # 绀蓝
THEME_YAO: str = "yao"       # 瑶粉
DEFAULT_MENU_THEME: str = THEME_DARK
# 顺序即主题网格的填充顺序（4 列 × 3 行），分组固定：
#   第 1 行 基础常用色（优先展示）：曜黑 / 叙白 / 清透 / 黛紫
#   第 2 行 浓彩深色组：绀蓝 / 赭红 / 茶褐 / 暖棕
#   第 3 行 清浅冷调与柔色收尾：冷青 / 筠绿 / 缃黄 / 瑶粉
ALL_MENU_THEMES: tuple[str, ...] = (
    THEME_DARK,
    THEME_LIGHT,
    THEME_MIST,
    THEME_PURPLE,
    THEME_GAN,
    THEME_ZHED,
    THEME_BROWN,
    THEME_CHA,
    THEME_CYAN,
    THEME_YUNLV,
    THEME_XIANG,
    THEME_YAO,
)
# 删掉的主题名 → 接替者：老配置不重置回默认，而是落到最接近的冷色档
LEGACY_THEME_ALIASES: dict[str, str] = {"gray": THEME_CYAN, "shuang": THEME_LIGHT}


# 把任意输入规范成合法主题名，非法值回退默认
def normalizeThemeName(raw: object) -> str:
    """校验主题名，已删除的老名字走别名表，其余非法值一律回退 dark。"""
    if isinstance(raw, str):
        normalized: str = raw.strip().lower()
        if normalized in ALL_MENU_THEMES:
            return normalized
        if normalized in LEGACY_THEME_ALIASES:
            return LEGACY_THEME_ALIASES[normalized]
    return DEFAULT_MENU_THEME


# 把前景色按比例混到背景色上，得到实色（避免半透明叠加带来额外合成开销）
def blend(foreground: str, background: str, alpha: float) -> QColor:
    """按 alpha 混色。

    Args:
        foreground: 前景色（十六进制）。
        background: 背景色（十六进制）。
        alpha: 前景占比 0..1。

    Returns:
        混好的不透明 QColor。
    """
    ratio: float = max(0.0, min(1.0, float(alpha)))
    front: QColor = QColor(foreground)
    back: QColor = QColor(background)
    return QColor(
        int(round(front.red() * ratio + back.red() * (1.0 - ratio))),
        int(round(front.green() * ratio + back.green() * (1.0 - ratio))),
        int(round(front.blue() * ratio + back.blue() * (1.0 - ratio))),
    )


# 反色前景：亮底用近黑，暗底用纯白
INK_ON_LIGHT: str = "#101014"
INK_ON_DARK: str = "#FFFFFF"
# 判定"近白底"的亮度阈值。卡在 0.75 而不是 0.5，是为了不误伤暖棕 #C08A4A
# （亮度 0.570）这类中等亮度的主题——它们一直用白字白点，改了就是回归。
CONTRAST_INK_THRESHOLD: float = 0.75


# 按底色亮度挑一个能看清的前景色
def contrastInk(background: "str | QColor") -> QColor:  # noqa: N802 - 与 Qt 风格保持一致
    """返回在给定底色上可读的前景色。

    曜黑的开关轨道改成了纯白、叙白改成纯黑，白色轨道上的白圆点和白字会消失，
    所以按下述规则自动反色：

        - 底色亮度 > 0.75（近白）→ 返回 #101014
        - 其余 → 返回 #FFFFFF

    Args:
        background: 底色，十六进制字符串或 QColor。

    Returns:
        可直接用作文字色/圆点色的 QColor。
    """
    color: QColor = QColor(background)
    # 用 sRGB 加权近似即可：这里只需要区分「近白」和「其它」两类
    brightness: float = (
        0.2126 * color.red() + 0.7152 * color.green() + 0.0722 * color.blue()
    ) / 255.0
    return QColor(INK_ON_LIGHT if brightness > CONTRAST_INK_THRESHOLD else INK_ON_DARK)


@dataclass(frozen=True)
class MenuTheme:
    """一套菜单主题的全部色值。"""

    name: str
    """持久化名（dark/light/mist/purple/brown/cyan）"""
    label: str
    """分段控件上显示的字（曜黑/叙白/清透/黛紫/暖棕/冷青）"""
    isDark: bool
    """深色系（决定文字用提亮还是压深）"""
    liftedBars: bool
    """点缀竖条是否走「深色提亮」色板（近黑底才需要）"""
    panel: str
    """面板底色（清透带 alpha，按 #AARRGGBB 写）"""
    panelEdge: str
    """面板描边"""
    text: str
    """主文字"""
    subText: str
    """次文字（分段未选中、标签、退出常态）"""
    hoverFill: str
    """普通行动作的悬停底色"""
    segOnFill: str
    """分段选中底色"""
    segOnEdge: str
    """分段选中描边"""
    segOnText: str
    """分段选中文字"""
    segOffFill: str
    """分段未选中底色（不透明主题=面板色；清透=全透明，让面板透上来）"""
    segOffEdge: str
    """分段未选中描边"""
    track: str
    """开关开启时的轨道色"""
    exitEdge: str
    """退出行常态描边（浅红，四个主题不同值）"""
    exitText: str
    """退出行常态文字"""
    exitHoverFill: str
    """退出行悬停底色"""
    exitHoverEdge: str
    """退出行悬停描边"""
    exitHoverText: str
    """退出行悬停文字"""


# 六套主题令牌（第三十轮）。曜黑是默认（原「暮黑」改真黑），
# 叙白是浅色档，清透是半透明档（面板 alpha 0xD3，约 83%），
# 黛紫/暖棕/冷青是三组不同色相的纯换色档；屿灰已删除，老配置自动落到冷青
THEMES: dict[str, MenuTheme] = {
    THEME_DARK: MenuTheme(
        name=THEME_DARK,
        label="曜黑",
        isDark=True,
        liftedBars=True,
        # 真黑 #08080A：不再是带紫的暮色，夜间/OLED 场景不刺眼
        panel="#08080A",
        panelEdge="#2A2A32",
        text="#F2F2F6",
        subText="#A2A2AE",
        hoverFill="#262632",
        segOnFill="#2C2C38",
        segOnEdge="#6C6C7E",
        segOnText="#FFFFFF",
        segOffFill="#08080A",
        segOffEdge="#4C4C5A",
        # 纯白：黑底上的黑白对称，圆点/徽标文字由 contrastInk 自动转深色
        track="#FFFFFF",
        exitEdge="#C4746B",
        exitText="#EDB6B0",
        exitHoverFill="#2E1D1C",
        exitHoverEdge="#D0847C",
        exitHoverText="#FF968D",
    ),
    THEME_LIGHT: MenuTheme(
        name=THEME_LIGHT,
        label="叙白",
        isDark=False,
        liftedBars=False,
        panel="#F8F6F1",
        panelEdge="#DCD6C9",
        text="#2E2A24",
        subText="#6E665A",
        hoverFill="#EFEBE2",
        segOnFill="#ECE7DC",
        segOnEdge="#C6BFB0",
        segOnText="#171310",
        segOffFill="#F8F6F1",
        segOffEdge="#D8D2C4",
        # 纯黑：米白面板上的黑白对称，圆点/徽标文字仍是白色
        track="#000000",
        exitEdge="#B8423A",
        exitText="#A32018",
        exitHoverFill="#FBECEA",
        exitHoverEdge="#CE5B51",
        exitHoverText="#8E1A13",
    ),
    THEME_MIST: MenuTheme(
        name=THEME_MIST,
        label="清透",
        isDark=True,
        liftedBars=True,
        # 面板 83% 不透明（0xD3）：比 84% 再透一点，且退出描边仍守住 3:1；8 位色值是 #AARRGGBB
        panel="#D31B1822",
        panelEdge="#B86A6278",
        text="#F3F0F8",
        subText="#B3ADBF",
        hoverFill="#26FFFFFF",
        segOnFill="#484152",
        segOnEdge="#6E667E",
        segOnText="#FFFFFF",
        # 未选中分段完全透明：只剩描边，"透"的感觉才不被一层实色块打断
        segOffFill="#00000000",
        segOffEdge="#5F586C",
        track="#4F8DF7",
        exitEdge="#C9746B",
        exitText="#F2C0BA",
        exitHoverFill="#4A2E2C",
        exitHoverEdge="#E08A81",
        exitHoverText="#FFA199",
    ),
    THEME_PURPLE: MenuTheme(
        name=THEME_PURPLE,
        label="黛紫",
        isDark=True,
        liftedBars=True,
        panel="#241A32",
        panelEdge="#4C3A68",
        text="#F2ECFA",
        subText="#B3A5CA",
        hoverFill="#342448",
        segOnFill="#43315E",
        segOnEdge="#8A72B4",
        segOnText="#FFFFFF",
        segOffFill="#241A32",
        segOffEdge="#634E86",
        track="#7C5CE0",
        exitEdge="#D08A82",
        exitText="#F7CFC9",
        exitHoverFill="#3A273C",
        exitHoverEdge="#E3A299",
        exitHoverText="#FFB8B0",
    ),
    THEME_BROWN: MenuTheme(
        name=THEME_BROWN,
        label="茶褐",
        isDark=True,
        liftedBars=True,
        panel="#2A1E18",
        panelEdge="#5A4638",
        text="#F7EEE5",
        subText="#C0AC98",
        hoverFill="#3A2A20",
        segOnFill="#4A362A",
        segOnEdge="#967254",
        segOnText="#FFFFFF",
        segOffFill="#2A1E18",
        segOffEdge="#715740",
        track="#C08A4A",
        exitEdge="#D08A7C",
        exitText="#F7CFC8",
        exitHoverFill="#44302A",
        exitHoverEdge="#E3A299",
        exitHoverText="#FFB8B0",
    ),
    THEME_CYAN: MenuTheme(
        name=THEME_CYAN,
        label="冷青",
        isDark=True,
        liftedBars=True,
        panel="#12262B",
        panelEdge="#3A656C",
        text="#E9F5F6",
        subText="#9DC0C6",
        hoverFill="#1C3A40",
        segOnFill="#23464F",
        segOnEdge="#669AA3",
        segOnText="#FFFFFF",
        segOffFill="#12262B",
        segOffEdge="#4E838C",
        track="#3FA8B8",
        exitEdge="#D08A7C",
        exitText="#F7CFC8",
        exitHoverFill="#254042",
        exitHoverEdge="#E3A299",
        exitHoverText="#FFB8B0",
    ),
    THEME_ZHED: MenuTheme(
        name=THEME_ZHED,
        label="赭红",
        isDark=True,
        liftedBars=True,
        # 低饱和矿红：比正红暗、比棕红冷，像夯土墙而不是警示色
        panel="#2E1917",
        panelEdge="#5C3A35",
        text="#F7EAE6",
        subText="#C4A49C",
        hoverFill="#3D221F",
        segOnFill="#4E2E28",
        segOnEdge="#9C6A5E",
        segOnText="#FFFFFF",
        segOffFill="#2E1917",
        segOffEdge="#75504A",
        track="#C2544A",
        exitEdge="#D08A7C",
        exitText="#F7CFC8",
        exitHoverFill="#46292A",
        exitHoverEdge="#E3A299",
        exitHoverText="#FFB8B0",
    ),
    THEME_YUNLV: MenuTheme(
        name=THEME_YUNLV,
        label="筠绿",
        isDark=True,
        liftedBars=True,
        # 竹色偏黄绿（色相约 125 度），与冷青（约 186 度）拉出 60 度色相差，不会看混
        panel="#17251A",
        panelEdge="#33543A",
        text="#EAF5EA",
        subText="#A3C2A8",
        hoverFill="#203322",
        segOnFill="#27402B",
        segOnEdge="#5F8C66",
        segOnText="#FFFFFF",
        segOffFill="#17251A",
        segOffEdge="#456B4B",
        track="#4FA35C",
        exitEdge="#D08A7C",
        exitText="#F7CFC8",
        exitHoverFill="#2A3B2C",
        exitHoverEdge="#E3A299",
        exitHoverText="#FFB8B0",
    ),
    THEME_XIANG: MenuTheme(
        name=THEME_XIANG,
        label="缃黄",
        isDark=False,
        liftedBars=False,
        # 柔淡浅黄：米黄面板 + 暖深字，亮度接近叙白但色温明显偏暖
        panel="#FAF4DA",
        panelEdge="#D9CBA2",
        text="#3B3218",
        subText="#6B5F3C",
        hoverFill="#F3EBCB",
        segOnFill="#F0E5C0",
        segOnEdge="#C0B083",
        segOnText="#2A2311",
        segOffFill="#FAF4DA",
        segOffEdge="#D2C59A",
        # 专属深琥珀：原来与瑶粉共用 #000000，缃黄主题的开关轨道 / Shift+Click
        # 徽标会变成和粉色主题一样的黑按钮，辨识度丢失。深琥珀与米黄面板同色系、
        # 明度够低能托住白色圆点；瑶粉后来也换成干玫瑰，两档各有专属按钮色。
        track="#A67C1B",
        exitEdge="#B8423A",
        exitText="#A32018",
        exitHoverFill="#FBEFD6",
        exitHoverEdge="#CE5B51",
        exitHoverText="#8E1A13",
    ),
    THEME_CHA: MenuTheme(
        name=THEME_CHA,
        label="暖棕",
        isDark=True,
        liftedBars=True,
        # 浅润茶棕（现名「暖棕」）：明度比茶褐 #2A1E18 高约 10%，且更偏灰，两者放一起不会混。
        # 注意：持久化键 cha / brown 未动，只换显示名——用户已选的配色不会变。
        panel="#3A2F26",
        panelEdge="#6B5646",
        text="#F5EDE4",
        subText="#C3B0A0",
        hoverFill="#4A3B30",
        segOnFill="#57453A",
        segOnEdge="#A08265",
        segOnText="#FFFFFF",
        segOffFill="#3A2F26",
        segOffEdge="#7F6551",
        track="#B98D5C",
        exitEdge="#D08A7C",
        exitText="#F7CFC8",
        exitHoverFill="#4A3830",
        exitHoverEdge="#E3A299",
        exitHoverText="#FFB8B0",
    ),
    THEME_GAN: MenuTheme(
        name=THEME_GAN,
        label="绀蓝",
        isDark=True,
        liftedBars=True,
        # 藏蓝主推：蓝相压到 225 度、明度压到 #131B30，比冷青更沉、比曜黑有色彩
        panel="#131B30",
        panelEdge="#33456B",
        text="#E8EEFA",
        subText="#9FB0CE",
        hoverFill="#1C2742",
        segOnFill="#223052",
        segOnEdge="#5A76A8",
        segOnText="#FFFFFF",
        segOffFill="#131B30",
        segOffEdge="#3F5580",
        track="#4E7BD6",
        exitEdge="#D08A7C",
        exitText="#F7CFC8",
        exitHoverFill="#26324A",
        exitHoverEdge="#E3A299",
        exitHoverText="#FFB8B0",
    ),
    THEME_YAO: MenuTheme(
        name=THEME_YAO,
        label="瑶粉",
        isDark=False,
        liftedBars=False,
        # 瑶为美玉、粉为玉上淡晕：极浅的粉灰面板 + 暖灰字，饱和度压在 8% 以内，
        # 不甜不亮，属于「看不出来是粉，但比纯白暖」的一档
        panel="#F8EFF1",
        panelEdge="#D8C3C9",
        text="#3A2E31",
        subText="#705F65",
        hoverFill="#F2E4E8",
        segOnFill="#EEDDE3",
        segOnEdge="#C2A6B0",
        segOnText="#2B2124",
        segOffFill="#F8EFF1",
        segOffEdge="#DCC7CD",
        # 干玫瑰：替代原先的纯黑按钮（BLACKPINK 风与极浅粉面板违和）。
        # 与面板同色系、明度够低托得住白色圆点，白字对比度 5.14:1。
        track="#9C5A6B",
        exitEdge="#B8423A",
        exitText="#A32018",
        exitHoverFill="#FBEAEC",
        exitHoverEdge="#CE5B51",
        exitHoverText="#8E1A13",
    ),
}


# 把带 alpha 的颜色压到给定底色上，得到实际看到的实色（对比度计算用）
def flattenOnto(foreground: str | QColor, backdrop: str | QColor) -> QColor:
    """把前景（可带 alpha）合成到不透明底色上，返回不透明结果。

    用途：清透主题的面板/胶囊都带 alpha，直接拿 RGB 算对比度会高估可读性，
    必须先合成。backdrop 本身若也带 alpha，请调用方先把它压到某个极端底色上。

    Args:
        foreground: 前景色（十六进制字符串或 QColor）。
        backdrop: 不透明底色。

    Returns:
        合成后的不透明 QColor。
    """
    front: QColor = foreground if isinstance(foreground, QColor) else QColor(foreground)
    back: QColor = backdrop if isinstance(backdrop, QColor) else QColor(backdrop)
    ratio: float = front.alphaF()
    return QColor(
        int(round(front.red() * ratio + back.red() * (1.0 - ratio))),
        int(round(front.green() * ratio + back.green() * (1.0 - ratio))),
        int(round(front.blue() * ratio + back.blue() * (1.0 - ratio))),
    )


# 取主题对象，非法名回退默认主题
def themeFor(raw: object) -> MenuTheme:
    """按名称取主题，非法输入返回默认主题。"""
    return THEMES[normalizeThemeName(raw)]


# 在两个颜色之间线性插值（平滑过渡用）
def mixColors(first: QColor, second: QColor, ratio: float) -> QColor:
    """按 t=0..1 在两色之间插值，**alpha 一起插值**。

    第二十六轮补的 alpha：原来只插 RGB，清透的「10% 白」未选中胶囊
    会被还原成不透明纯白（实测渲染成一块白板），半透明主题因此穿帮。

    Args:
        first: 起点色。
        second: 终点色。
        ratio: 0..1。

    Returns:
        插值后的颜色（含 alpha）。
    """
    t: float = max(0.0, min(1.0, float(ratio)))
    return QColor(
        int(round(first.red() + (second.red() - first.red()) * t)),
        int(round(first.green() + (second.green() - first.green()) * t)),
        int(round(first.blue() + (second.blue() - first.blue()) * t)),
        int(round(first.alpha() + (second.alpha() - first.alpha()) * t)),
    )


# 计算某色在给定底色上的对比度（用于自动挑文字色）
def contrastRatio(foreground: QColor, background: QColor) -> float:
    """返回两色 WCAG 对比度（忽略 alpha，取 RGB）。"""
    def channel(value: float) -> float:
        """单通道线性化。"""
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    def luminance(color: QColor) -> float:
        """相对亮度。"""
        return (
            0.2126 * channel(color.redF())
            + 0.7152 * channel(color.greenF())
            + 0.0722 * channel(color.blueF())
        )

    first, second = luminance(foreground), luminance(background)
    brighter, darker = max(first, second), min(first, second)
    return (brighter + 0.05) / (darker + 0.05)


@dataclass(frozen=True)
class ModePalette:
    """单个档位在一套主题下的固定配色（1.1.5 起由查表得到，不再混色推导）。"""

    bar: str
    """未选中时左侧点缀竖条的颜色"""
    fill: str
    """选中态填充"""
    edge: str
    """选中态描边（比填充深一档）"""
    ink: str
    """选中态文字"""


# 四档的固定色值（三个主题共用选中色，未选中用各主题的中性基调）
MODE_PALETTES: dict[str, dict[RingMode, ModePalette]] = {
    RingMode.QUIET: ModePalette(bar="#6E96DA", fill="#4F76B8", edge="#46689F", ink="#FFFFFF"),
    RingMode.BALANCED: ModePalette(bar="#9AA3AF", fill="#B7BCC5", edge="#A9AFB9", ink="#14181F"),
    RingMode.PERFORMANCE: ModePalette(bar="#D16161", fill="#B44E4E", edge="#A34646", ink="#FFFFFF"),
    RingMode.CUSTOM: ModePalette(bar="#B77FE0", fill="#9A59C5", edge="#8E4EB8", ink="#FFFFFF"),
}

# 深色主题下点缀竖条提亮一档，避免在近黑底上发闷
MODE_BARS_DARK: dict[RingMode, str] = {
    RingMode.QUIET: "#7BA2E2",
    RingMode.BALANCED: "#A6ADB8",
    RingMode.PERFORMANCE: "#D76E6E",
    RingMode.CUSTOM: "#C08CE8",
}

# 未选中态的中性基调（每主题一套：填充 / 描边 / 文字）。
# 清透走半透明白：填充 10% 白、描边 24% 白，在深色半透明面板上像一层薄雾
PLAIN_PALETTES: dict[str, tuple[str, str, str]] = {
    "light": ("#F5F6F8", "#E2E4E8", "#4A5460"),
    "dark": ("#1C1C24", "#2C2C38", "#B0B0BC"),
    "mist": ("#14FFFFFF", "#3DFFFFFF", "#C9C4D2"),
    "purple": ("#2C2140", "#46355E", "#C3B5D8"),
    "brown": ("#33261E", "#4C3A2C", "#CFBCAA"),
    "cyan": ("#1A333A", "#2C505A", "#B6D2D7"),
    # 第五轮新增五套：中性基调一律取「面板抬一档」的填充 + 次文字色作字色
    "zhe": ("#3A211E", "#563B34", "#C4A49C"),
    "yunlv": ("#1F3222", "#34543B", "#A3C2A8"),
    "xiang": ("#F5EDD2", "#DCCFA8", "#6B5F3C"),
    "cha": ("#463930", "#6B5646", "#C3B0A0"),
    "gan": ("#1B2540", "#33456B", "#9FB0CE"),
    "yao": ("#F4E6EA", "#D8C3C9", "#705F65"),
}


# 取某档位在某主题下的点缀条颜色
def barColorFor(theme: MenuTheme, mode: RingMode) -> QColor:  # noqa: N802 - 与 Qt 风格保持一致
    """返回未选中态左侧点缀竖条的颜色。"""
    palette: ModePalette = MODE_PALETTES[mode]
    if theme.liftedBars:
        return QColor(MODE_BARS_DARK[mode])
    return QColor(palette.bar)


# 在浅色/深色两种文字里挑对比度更高的那个
def readableInk(fill: QColor) -> QColor:
    """选中态填充变深后，自动在深字与白字之间选更清楚的一个。"""
    darkInk: QColor = QColor("#0B0D11")
    lightInk: QColor = QColor("#FFFFFF")
    return darkInk if contrastRatio(darkInk, fill) >= contrastRatio(lightInk, fill) else lightInk


# 计算某个档位在指定主题下的胶囊三色（底 / 边 / 字）
def modePillColors(
    theme: MenuTheme,
    mode: RingMode,
    isHovered: bool = False,
    isSelected: bool = False,
) -> tuple[QColor, QColor, QColor]:
    """返回胶囊的（填充、描边、文字）。

    1.1.5 起不再用混合比例推导，改为查固定色板：
        * 未选中 = 该主题的中性基调（悬停时把填充抬到 theme.hoverFill）；
        * 选中 = 该档位的深阶实色（色相不变、饱和度压到 30–48%）。

    Args:
        theme: 当前主题。
        mode: 档位。
        isHovered: 是否悬停（只影响未选中态）。
        isSelected: 是否当前档位。

    Returns:
        (填充色, 描边色, 文字色)。
    """
    palette: ModePalette = MODE_PALETTES[mode]
    if isSelected:
        return QColor(palette.fill), QColor(palette.edge), QColor(palette.ink)

    plainFill, plainEdge, plainInk = PLAIN_PALETTES.get(
        theme.name, PLAIN_PALETTES["light"]
    )
    fill: QColor = QColor(theme.hoverFill) if isHovered else QColor(plainFill)
    return fill, QColor(plainEdge), QColor(plainInk)
