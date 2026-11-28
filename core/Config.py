"""配置读写：config.json 的加载、校验、落盘与回读验证。

设计原则：配置文件损坏或缺失绝不阻断启动，一律回退默认值并重建文件。
"""

import json
import logging
import os
from pathlib import Path

from .MenuTheme import DEFAULT_MENU_THEME, normalizeThemeName
from .ModeModel import (
    ALLOWED_SET_VALUES,
    CUSTOM_SET_VALUE,
    DEFAULT_CYCLE_ORDER,
    DEFAULT_MODE_VALUE_MAP,
    SET_VALUE_TO_MODE,
    SWITCHABLE_MODES,
    RingMode,
    labelForMode,
    modeFromRegisterValue,
    nextMode,
    normalizeCycleOrder,
    normalizeSwitchableOrder,
    parseModeName,
)

DEFAULT_ICON_SIZE: int = 32
ALLOWED_ICON_SIZES: tuple[int, ...] = (24, 32, 40, 48)
MIN_CYCLE_MODES: int = 2
"""循环档位至少要保留的档位数；想取消到只剩一档时静默忽略，不弹任何提示"""
DEFAULT_PANEL_CORNER: int = 14
"""菜单面板圆角默认档：14 与 1.2.x 的观感一致，升级静默"""
ALLOWED_PANEL_CORNERS: tuple[int, ...] = (0, 6, 14, 22)
"""面板圆角可选档位（DIP）：矩形 / 微圆 / 圆润（默认）/ 更圆润"""
DEFAULT_POLL_INTERVAL_MS: int = 1000
MIN_POLL_INTERVAL_MS: int = 300
MAX_POLL_INTERVAL_MS: int = 5000


# 校验图标尺寸，非法值回退默认 32
def normalizeIconSize(raw: object) -> int:
    """把任意输入规范成合法图标尺寸（24/32/40）。"""
    try:
        value: int = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_ICON_SIZE
    return value if value in ALLOWED_ICON_SIZES else DEFAULT_ICON_SIZE


# 校验面板圆角档位，越界回退默认值
def normalizePanelCorner(raw: object) -> int:
    """把任意输入规范成合法圆角档位（0/6/14/22）。"""
    try:
        value: int = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_PANEL_CORNER
    return value if value in ALLOWED_PANEL_CORNERS else DEFAULT_PANEL_CORNER


# 校验轮询间隔，越界回退默认值
def normalizePollInterval(raw: object) -> int:
    """把任意输入规范成合法轮询间隔（毫秒）。"""
    try:
        value: int = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_POLL_INTERVAL_MS
    if value < MIN_POLL_INTERVAL_MS or value > MAX_POLL_INTERVAL_MS:
        return DEFAULT_POLL_INTERVAL_MS
    return value


MIN_COORDINATE: int = -32768
MAX_COORDINATE: int = 32767


# 校验自由拖动留下的窗口坐标，非法值当作「没拖过」
def normalizeCoordinate(raw: object) -> int | None:
    """把配置里的坐标规范成整数。

    Args:
        raw: 原始值，可能是 int、字符串或 None。

    Returns:
        合法整数；None、布尔值、非数字、超出屏幕合理范围的一律返回 None
        （None 表示「从未拖动过」，定位时回落到任务栏吸附）。
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value: int = int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if value < MIN_COORDINATE or value > MAX_COORDINATE:
        return None
    return value


# 校验「寄存器值 -> 模式名」映射，丢弃非法项，全空时用默认映射
def normalizeValueMap(raw: object) -> dict[str, str]:
    """校验映射表。

    Args:
        raw: 配置中的原始对象，期望是「字符串数字 -> 模式名」。

    Returns:
        合法的映射字典；没有任何合法项时返回默认映射的副本。
    """
    result: dict[str, str] = {}
    if isinstance(raw, dict):
        for rawKey, rawValue in raw.items():
            try:
                key: int = int(str(rawKey).strip())
            except (TypeError, ValueError):
                continue
            mode: RingMode | None = parseModeName(rawValue)
            if mode is None:
                continue
            result[str(key)] = mode.value
    if not result:
        return dict(DEFAULT_MODE_VALUE_MAP)
    return result


# 校验「模式名 -> Set 入参」映射（校准产物），只放行硬件可写白名单里的整数
def normalizeSetValueMap(raw: object) -> dict[str, int]:
    """校验校准得到的写入值表，非法项直接丢弃。

    配置文件是可被本地改写的明文，这里必须收敛到 ALLOWED_SET_VALUES：
    只判「非负」是不够的，任意非负整数都会一路下发到 BIOS 级接口。
    """
    result: dict[str, int] = {}
    if isinstance(raw, dict):
        for rawKey, rawValue in raw.items():
            mode: RingMode | None = parseModeName(rawKey)
            if mode is None:
                continue
            try:
                value: int = int(rawValue)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                continue
            if value not in ALLOWED_SET_VALUES:
                continue
            result[mode.value] = value
    return result


class RingConfig:
    """config.json 的内存视图。

    属性：
        configPath  配置文件绝对路径
        iconSize    指示环尺寸（DIP），24/32/40/48
        panelCorner 菜单面板圆角（DIP），0/6/14/22
        cycleOrder  双击循环顺序
        modeValueMap 「寄存器值 -> 模式名」映射
        modeSetValue 「模式名 -> Set 入参」映射（校准产物，可为空）
        isCalibrated 是否已跑过校准
        pollIntervalMs 轮询间隔
    """

    def __init__(self, configPath: Path, logger: logging.Logger) -> None:
        self.configPath: Path = configPath
        """配置文件绝对路径"""
        self.logger: logging.Logger = logger
        """外部注入的日志器"""
        # type: 运行时状态，由 load() 填充
        self.iconSize: int = DEFAULT_ICON_SIZE
        """指示环尺寸（DIP）"""
        self.cycleOrder: list[RingMode] = list(DEFAULT_CYCLE_ORDER)
        """双击循环顺序"""
        self.isCycleOrderCustomized: bool = False
        """循环档位是否被用户手动改过（决定升级迁移要不要补全缺失档位）"""
        self.modeValueMap: dict[str, str] = dict(DEFAULT_MODE_VALUE_MAP)
        """寄存器值到模式名的映射"""
        self.modeSetValue: dict[str, int] = {}
        """模式名到 Set 入参的映射"""
        self.isCalibrated: bool = False
        """是否已完成模式值校准"""
        self.pollIntervalMs: int = DEFAULT_POLL_INTERVAL_MS
        """WMI 轮询间隔（毫秒）"""
        self.menuTheme: str = DEFAULT_MENU_THEME
        """右键菜单主题（dark/light/mist/purple/brown/cyan），1.1.0 起新增"""
        self.panelCorner: int = DEFAULT_PANEL_CORNER
        """菜单面板圆角（DIP），0/6/14/22，v1.2.3 起新增"""
        self.isFreeDragEnabled: bool = False
        """是否允许自由拖动（v1.0.0 新增，默认关闭＝吸附任务栏）"""
        self.freeDragX: int | None = None
        """自由拖动后的窗口左上角 X（DIP），None 表示从未拖过"""
        self.freeDragY: int | None = None
        """自由拖动后的窗口左上角 Y（DIP），None 表示从未拖过"""

    # 从磁盘加载配置，缺失或损坏时用默认值重建
    def load(self) -> None:
        """读取配置文件。

        任何解析失败都不会抛出异常：回退默认值并立即回写一份干净配置。
        """
        raw: dict[str, object] = {}
        needRewrite: bool = False

        # 步骤 1：读文件并解析 JSON，失败一律当作空配置处理
        try:
            text: str = self.configPath.read_text(encoding="utf-8")
            parsed: object = json.loads(text)
            if isinstance(parsed, dict):
                raw = parsed
            else:
                self.logger.warning("配置文件根节点不是对象，改用默认配置")
                needRewrite = True
        except FileNotFoundError:
            self.logger.info("配置文件不存在，使用默认配置重建：%s", self.configPath)
            needRewrite = True
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            self.logger.warning("配置文件内容损坏，改用默认配置：%s", exc)
            needRewrite = True
        except OSError as exc:
            self.logger.warning("配置文件读取失败，改用默认配置：%s", exc)
            needRewrite = True

        # 步骤 2：逐字段校验，任何非法值都退回默认并标记需要回写
        if not raw:
            needRewrite = True

        rawIconSize: object = raw.get("iconSize", DEFAULT_ICON_SIZE)
        self.iconSize = normalizeIconSize(rawIconSize)
        if self.iconSize != rawIconSize and "iconSize" in raw:
            needRewrite = True

        rawCycleCustomized: object = raw.get("cycleOrderCustomized", False)
        self.isCycleOrderCustomized = rawCycleCustomized is True
        rawOrder: object = raw.get("cycleOrder")
        normalizedOrder: list[RingMode] = normalizeCycleOrder(
            rawOrder if rawOrder is not None else []
        )
        # 步骤 2.1：收敛成只含可切换档位的顺序
        self.cycleOrder = normalizeSwitchableOrder(rawOrder if rawOrder is not None else [])
        if self.cycleOrder != normalizedOrder:
            droppedModes: list[str] = [
                mode.value for mode in normalizedOrder if mode not in SWITCHABLE_MODES
            ]
            self.logger.info(
                "配置迁移：cycleOrder 剔除不可切换的模式 %s，改为 %s",
                droppedModes,
                [mode.value for mode in self.cycleOrder],
            )
            needRewrite = True
        # 步骤 2.2：老配置（1.0.3 及以前）的 cycleOrder 里没有 custom，
        # 而自定义档位从 1.0.4 起已可切换，这里按默认顺序重建并回写，
        # 否则用户升级后双击循环永远进不了自定义。
        # 已经由用户在菜单里调过循环档位时，缺失的档位是他主动移出的，不能补回来
        if isinstance(rawOrder, list) and not self.isCycleOrderCustomized:
            missingModes: list[RingMode] = [
                mode for mode in SWITCHABLE_MODES if mode not in self.cycleOrder
            ]
            if missingModes:
                self.cycleOrder = normalizeSwitchableOrder(
                    [mode.value for mode in DEFAULT_CYCLE_ORDER]
                )
                self.logger.info(
                    "配置升级：cycleOrder 补入可切换档位 %s，改为 %s",
                    [mode.value for mode in missingModes],
                    [mode.value for mode in self.cycleOrder],
                )
                needRewrite = True
        # 步骤 2.2.1：手改 json 把循环砍到一档时自愈回默认，避免双击等于没反应
        if len(self.cycleOrder) < MIN_CYCLE_MODES:
            self.cycleOrder = list(DEFAULT_CYCLE_ORDER)
            self.isCycleOrderCustomized = False
            self.logger.info("配置修复：循环档位不足 %d 档，恢复默认四档", MIN_CYCLE_MODES)
            needRewrite = True
        if not isinstance(rawOrder, list) or len(self.cycleOrder) != len(set(self.cycleOrder)):
            needRewrite = True

        rawMap: object = raw.get("modeValueMap")
        self.modeValueMap = normalizeValueMap(rawMap)
        if not isinstance(rawMap, dict):
            needRewrite = True
        # 步骤 2.3：老配置的 modeValueMap 缺 "224"，会让读到的自定义值被标成"未知"
        # 并反复记 WARNING。补上缺失的默认项（只补不覆盖，保留用户校准结果）。
        if isinstance(rawMap, dict):
            missingKeys: list[str] = [
                key for key in DEFAULT_MODE_VALUE_MAP if key not in self.modeValueMap
            ]
            if missingKeys:
                for key in missingKeys:
                    self.modeValueMap[key] = DEFAULT_MODE_VALUE_MAP[key]
                self.logger.info(
                    "配置升级：modeValueMap 补入 %s -> 自定义（覆盖 224/4/255 别名）",
                    missingKeys,
                )
                needRewrite = True

        rawSetMap: object = raw.get("modeSetValue")
        self.modeSetValue = normalizeSetValueMap(rawSetMap if rawSetMap is not None else {})
        if rawSetMap is not None and not isinstance(rawSetMap, dict):
            needRewrite = True

        rawCalibrated: object = raw.get("isCalibrated", False)
        self.isCalibrated = rawCalibrated is True
        if not isinstance(rawCalibrated, bool) and "isCalibrated" in raw:
            needRewrite = True

        rawInterval: object = raw.get("pollIntervalMs", DEFAULT_POLL_INTERVAL_MS)
        self.pollIntervalMs = normalizePollInterval(rawInterval)
        if self.pollIntervalMs != rawInterval and "pollIntervalMs" in raw:
            needRewrite = True

        # 步骤 2.4：1.1.0 新增菜单主题。老配置没有该字段时补默认值并回写，
        # 默认 dark 与 1.0.6 的观感一致，不会惊动已有用户。
        rawTheme: object = raw.get("menuTheme", DEFAULT_MENU_THEME)
        self.menuTheme = normalizeThemeName(rawTheme)
        if self.menuTheme != rawTheme:
            self.logger.info("配置升级：menuTheme 规范为 %s", self.menuTheme)
            needRewrite = True

        # 步骤 2.45：v1.2.3 新增面板圆角档位。老配置没有该字段时保持默认 14，
        # 与既有观感完全一致；只有字段存在但值非法才回写。
        rawCorner: object = raw.get("panelCorner", DEFAULT_PANEL_CORNER)
        self.panelCorner = normalizePanelCorner(rawCorner)
        if self.panelCorner != rawCorner and "panelCorner" in raw:
            needRewrite = True

        # 步骤 2.5：v1.0.0 新增自由拖动。老配置没有这些字段时直接走默认值
        # （关闭＋无坐标），不强制回写，保证升级静默；只有字段存在但值非法才标记重写。
        rawFreeDrag: object = raw.get("isFreeDragEnabled", False)
        self.isFreeDragEnabled = rawFreeDrag is True
        if "isFreeDragEnabled" in raw and not isinstance(rawFreeDrag, bool):
            needRewrite = True

        rawFreeX: object = raw.get("freeDragX")
        rawFreeY: object = raw.get("freeDragY")
        self.freeDragX = normalizeCoordinate(rawFreeX)
        self.freeDragY = normalizeCoordinate(rawFreeY)
        if rawFreeX is not None and self.freeDragX != rawFreeX:
            needRewrite = True
        if rawFreeY is not None and self.freeDragY != rawFreeY:
            needRewrite = True
        # 坐标必须成对出现，缺一个就整体作废，避免定位到 (x, 0) 这种半截位置
        if (self.freeDragX is None) != (self.freeDragY is None):
            self.freeDragX = None
            self.freeDragY = None
            needRewrite = True

        # 步骤 3：首次运行或配置被修正时回写一次，保证磁盘与内存一致
        if needRewrite:
            self.save()
        self.logger.info(
            "配置就绪：iconSize=%d 顺序=%s 映射=%s 已校准=%s 轮询=%dms",
            self.iconSize,
            [mode.value for mode in self.cycleOrder],
            self.modeValueMap,
            self.isCalibrated,
            self.pollIntervalMs,
        )

    # 组装将要落盘的配置字典
    def toDict(self) -> dict[str, object]:
        """返回当前配置的普通字典表示（用于 JSON 序列化与回读比对）。"""
        return {
            "iconSize": self.iconSize,
            "cycleOrder": [mode.value for mode in self.cycleOrder],
            "cycleOrderCustomized": bool(self.isCycleOrderCustomized),
            "modeValueMap": dict(self.modeValueMap),
            "modeSetValue": dict(self.modeSetValue),
            "isCalibrated": bool(self.isCalibrated),
            "pollIntervalMs": self.pollIntervalMs,
            "menuTheme": self.menuTheme,
            "panelCorner": self.panelCorner,
            "isFreeDragEnabled": bool(self.isFreeDragEnabled),
            "freeDragX": self.freeDragX,
            "freeDragY": self.freeDragY,
        }

    # 原子写入配置并回读校验
    def save(self) -> bool:
        """把当前配置写入磁盘并回读校验。

        Returns:
            True 表示写入且回读一致；False 表示失败（已在日志中记录原因）。
        """
        payload: dict[str, object] = self.toDict()
        tempPath: Path = self.configPath.with_suffix(self.configPath.suffix + ".tmp")

        # 步骤 1：先写临时文件，再原子替换，避免写一半断电留下半截 JSON
        try:
            self.configPath.parent.mkdir(parents=True, exist_ok=True)
            tempPath.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tempPath, self.configPath)
        except OSError as exc:
            self.logger.error("配置写入失败：%s", exc)
            try:
                if tempPath.exists():
                    tempPath.unlink()
            except OSError:
                pass
            return False

        # 步骤 2：回读校验，确认磁盘内容与内存一致
        try:
            reloaded: object = json.loads(self.configPath.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            self.logger.error("配置回读失败：%s", exc)
            return False
        if not isinstance(reloaded, dict):
            self.logger.error("配置回读内容不是对象")
            return False
        for key, expected in payload.items():
            if reloaded.get(key) != expected:
                self.logger.error("配置回读不一致：字段 %s 期望 %s 实际 %s", key, expected, reloaded.get(key))
                return False
        return True

    # 修改图标尺寸并落盘
    def setIconSize(self, size: int) -> bool:
        """更新指示环尺寸并持久化，返回是否保存成功。"""
        normalized: int = normalizeIconSize(size)
        if normalized == self.iconSize:
            return True
        self.iconSize = normalized
        self.logger.info("图标尺寸改为 %d DIP", normalized)
        return self.save()

    # 修改菜单面板圆角并落盘
    def setPanelCorner(self, corner: int) -> bool:
        """更新面板圆角档位并持久化，返回是否保存成功。"""
        normalized: int = normalizePanelCorner(corner)
        if normalized == self.panelCorner:
            return True
        self.panelCorner = normalized
        self.logger.info("面板圆角改为 %d DIP", normalized)
        return self.save()

    # 修改菜单主题并落盘
    def setMenuTheme(self, themeName: str) -> bool:
        """更新右键菜单主题并持久化，返回是否保存成功。"""
        normalized: str = normalizeThemeName(themeName)
        if normalized == self.menuTheme:
            return True
        self.menuTheme = normalized
        self.logger.info("菜单主题改为 %s", normalized)
        return self.save()

    # 开关自由拖动并落盘；关闭时**不清**坐标（语义是锁定当前位置）
    def setFreeDragEnabled(self, isEnabled: bool) -> bool:
        """切换自由拖动。

        关闭的语义是「锁定在当前位置」，所以坐标必须保留、继续参与定位。
        只有显式复位（`clearFreeDragPosition`）才会清空坐标。

        Args:
            isEnabled: True 表示允许 Shift+左键拖动。

        Returns:
            是否保存成功。
        """
        shouldEnable: bool = isEnabled is True
        self.isFreeDragEnabled = shouldEnable
        self.logger.info(
            "自由拖动改为 %s，坐标=%s",
            "开启" if shouldEnable else "关闭（锁定当前位置）",
            (self.freeDragX, self.freeDragY),
        )
        return self.save()

    # 把某个档位加入/移出双击循环并落盘；至少保留两档
    def setCycleMode(self, mode: RingMode, isEnabled: bool) -> bool:
        """切换某档是否参与双击循环。

        保存时按固定枚举顺序（安静→均衡→野兽→自定）排列，避免点几下之后
        循环顺序变成随机；至少保留 `MIN_CYCLE_MODES` 档，只剩两档时再移出会被拒绝。

        Args:
            mode: 目标档位。
            isEnabled: True 表示加入循环，False 表示移出循环。

        Returns:
            True 表示配置已生效（含无需变更）；False 表示被拒绝或写盘失败。
        """
        if mode not in SWITCHABLE_MODES:
            return False
        currentOrder: list[RingMode] = [item for item in self.cycleOrder if item in SWITCHABLE_MODES]
        isInCycle: bool = mode in currentOrder
        if isEnabled is isInCycle:
            return True
        if isEnabled:
            selected: set[RingMode] = set(currentOrder) | {mode}
        else:
            if len(currentOrder) <= MIN_CYCLE_MODES:
                self.logger.info(
                    "循环档位至少保留 %d 档，拒绝移出 %s", MIN_CYCLE_MODES, mode.value
                )
                return False
            selected = set(currentOrder) - {mode}
        # 步骤 1：按固定枚举顺序重建，保证循环顺序稳定可预期
        newOrder: list[RingMode] = [item for item in SWITCHABLE_MODES if item in selected]
        self.cycleOrder = normalizeSwitchableOrder([item.value for item in newOrder])
        self.isCycleOrderCustomized = True
        self.logger.info("循环档位改为 %s", [item.value for item in self.cycleOrder])
        return self.save()

    # 记录拖动后的位置并落盘（只在自由拖动开启时生效）
    def setFreeDragPosition(self, x: int, y: int) -> bool:
        """保存自由拖动后的窗口左上角坐标。

        Args:
            x: 窗口左上角 X（DIP）。
            y: 窗口左上角 Y（DIP）。

        Returns:
            是否保存成功；坐标非法或当前未开启自由拖动时直接返回 True（无需保存）。
        """
        if not self.isFreeDragEnabled:
            return True
        normalizedX: int | None = normalizeCoordinate(x)
        normalizedY: int | None = normalizeCoordinate(y)
        if normalizedX is None or normalizedY is None:
            self.logger.warning("自由拖动坐标非法，忽略：(%s, %s)", x, y)
            return False
        if normalizedX == self.freeDragX and normalizedY == self.freeDragY:
            return True
        self.freeDragX = normalizedX
        self.freeDragY = normalizedY
        self.logger.info("自由拖动位置记录为 (%d, %d)", normalizedX, normalizedY)
        return self.save()

    # 清空自由拖动坐标（启动复位用）
    def clearFreeDragPosition(self) -> bool:
        """把上次会话拖到的位置清掉，让本次定位回到任务栏吸附位。

        只清坐标、不动开关：用户仍可在本次运行里继续拖。
        开关若为关闭状态，坐标本来就该是 None，这里直接跳过不写盘。

        Returns:
            是否保存成功（原本就没有坐标时返回 True）。
        """
        if self.freeDragX is None and self.freeDragY is None:
            return True
        self.freeDragX = None
        self.freeDragY = None
        self.logger.info("已清空自由拖动坐标，本次启动复位到任务栏")
        return self.save()

    # 落盘校准结果
    def applyCalibration(self, valueMap: dict[str, str], setValueMap: dict[str, int]) -> bool:
        """写入校准得到的双向映射，并标记为已校准。"""
        self.modeValueMap = normalizeValueMap(valueMap)
        self.modeSetValue = normalizeSetValueMap(setValueMap)
        self.isCalibrated = True
        self.logger.info("校准结果已写入配置：%s / %s", self.modeValueMap, self.modeSetValue)
        return self.save()

    # 把寄存器原始值解析成模式
    def resolveMode(self, rawValue: int) -> tuple[RingMode, bool]:
        """按当前映射解析原始值，返回（模式, 是否已知）。"""
        return modeFromRegisterValue(rawValue, self.modeValueMap)

    # 反查某模式对应的 Set 入参
    def valueForMode(self, mode: RingMode) -> int | None:
        """返回切换该模式时应写入的整数。

        优先级：
            1. 校准得到的 modeSetValue（用户机器实测过，最可信）；
            2. 自定义档位固定用 CUSTOM_SET_VALUE(224)——不能走「取最小」兜底，
               否则会选到 4（真机实测 4 静默无效）；
            3. 其余档位从 modeValueMap 反查最小合法值。

        Returns:
            可写入的整数；没有任何可用值时返回 None。
        """
        calibratedValue: int | None = self.modeSetValue.get(mode.value)
        if calibratedValue is not None:
            return calibratedValue
        # 自定义档位的兜底必须用实测可写值，不能靠 modeValueMap 里的最小值
        if mode is RingMode.CUSTOM and RingMode.CUSTOM in SWITCHABLE_MODES:
            return CUSTOM_SET_VALUE
        candidates: list[int] = []
        for rawKey, rawModeName in self.modeValueMap.items():
            if rawModeName != mode.value:
                continue
            try:
                candidate: int = int(rawKey)
            except (TypeError, ValueError):
                continue
            # 只接受确实能写进硬件的值，避免把「只读到的别名」当成写入值
            if SET_VALUE_TO_MODE.get(candidate) is not mode:
                continue
            candidates.append(candidate)
        if not candidates:
            return None
        return min(candidates)

    # 计算双击后要切换到的下一档
    def nextMode(self, current: RingMode | None) -> RingMode:
        """按配置顺序推进一档。"""
        return nextMode(current, self.cycleOrder)

    # 生成用于日志的模式描述
    def describeMode(self, mode: RingMode | None) -> str:
        """返回「模式名(中文)」形式的可读描述。"""
        if mode is None:
            return "未知"
        return f"{mode.value}({labelForMode(mode)})"
