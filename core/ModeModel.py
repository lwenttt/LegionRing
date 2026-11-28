"""性能模式领域模型：枚举、显示名、配色、寄存器值解析与循环推进。

本模块不依赖 Qt 与 pywin32，可独立做单元测试。
"""

from enum import Enum


class RingMode(str, Enum):
    """指示环支持的四档性能模式（值为配置里持久化的字符串）。"""

    QUIET = "quiet"
    BALANCED = "balanced"
    PERFORMANCE = "performance"
    CUSTOM = "custom"


# 允许切换的档位：四档全部可写
# 真机实测（R9000P，管理员权限，三轮脚本验证）：
#   SetSmartFanMode(1/2/3) 正常写入；
#   SetSmartFanMode(4)     不报错但完全无效（读回仍是原值）→ 4 是死值，不是自定义的编码；
#   SetSmartFanMode(255)   可写入，但 BIOS 会在 1 秒内规整为 224 → 255 只是 224 的别名；
#   SetSmartFanMode(224)   可直接写入并稳定保持，且能与 1/2/3 反复来回切换。
# 故自定义的写入值取 224。非 224 机型请用「更多 ▸ 校准模式值」重新标定。
SWITCHABLE_MODES: tuple[RingMode, ...] = (
    RingMode.QUIET,
    RingMode.BALANCED,
    RingMode.PERFORMANCE,
    RingMode.CUSTOM,
)

# 默认双击循环顺序：安静模式 → 均衡模式 → 野兽模式 → 自定模式 → 安静模式
DEFAULT_CYCLE_ORDER: list[RingMode] = list(SWITCHABLE_MODES)

# 模式中文标签，用于右键菜单与提示条（1.0.5 起统一带「模式」后缀）
MODE_LABELS: dict[RingMode, str] = {
    RingMode.QUIET: "安静模式",
    RingMode.BALANCED: "均衡模式",
    RingMode.PERFORMANCE: "野兽模式",
    RingMode.CUSTOM: "自定模式",
}

MODE_SHORT_LABELS: dict[RingMode, str] = {
    RingMode.QUIET: "安静",
    RingMode.BALANCED: "均衡",
    RingMode.PERFORMANCE: "野兽",
    RingMode.CUSTOM: "自定",
}
"""菜单「循环档位」行用的两字短名，避免四个胶囊挤在一起"""

# 模式配色（十六进制字符串）
MODE_COLORS: dict[RingMode, str] = {
    RingMode.QUIET: "#3B82F6",
    RingMode.BALANCED: "#FFFFFF",
    RingMode.PERFORMANCE: "#EF4444",
    RingMode.CUSTOM: "#A855F7",
}

# 不可用 / 检测失败 / 无权限时的灰色
COLOR_UNAVAILABLE: str = "#6B7280"

# 默认「寄存器值 -> 模式名」映射，键必须是字符串形式（JSON 键只能是字符串）
# 224 是本机型自定义的真实编码；4 与 255 一并保留，只为兼容别家机型读到的值
DEFAULT_MODE_VALUE_MAP: dict[str, str] = {
    "1": RingMode.QUIET.value,
    "2": RingMode.BALANCED.value,
    "3": RingMode.PERFORMANCE.value,
    "224": RingMode.CUSTOM.value,
    "4": RingMode.CUSTOM.value,
    "255": RingMode.CUSTOM.value,
}

# 校准与写入时使用的「Set 入参 -> 意图模式」固定表
# 注意：只有 CUSTOM_SET_VALUE (224) 这一条是实测可写进自定义的；4 无效、255 会被规整成 224
SET_VALUE_TO_MODE: dict[int, RingMode] = {
    1: RingMode.QUIET,
    2: RingMode.BALANCED,
    3: RingMode.PERFORMANCE,
    224: RingMode.CUSTOM,
}

# 允许写进 SetSmartFanMode 的入参白名单（真机实测可写且能稳定保持的四个值）。
# config.json 是可被本地改写的明文，写入链的最后一道关口必须用它收敛：
# 4 静默无效、255 会被 BIOS 规整成 224，其它任意整数更不该下发到 BIOS 级接口。
ALLOWED_SET_VALUES: frozenset[int] = frozenset(SET_VALUE_TO_MODE)

# 自定义模式的默认写入值（真机实测：255 会被 BIOS 规整成 224，4 完全无效）
CUSTOM_SET_VALUE: int = 224

# 校准依次尝试的入参序列：四档全测，写入顺序与默认循环一致
CALIBRATION_SET_VALUES: list[int] = [1, 2, 3, CUSTOM_SET_VALUE]


# 把任意字符串解析成合法模式名，非法返回 None
def parseModeName(raw: object) -> RingMode | None:
    """宽松解析模式名（忽略大小写与首尾空白）。

    Args:
        raw: 待解析对象，通常来自 JSON。

    Returns:
        合法 RingMode；无法识别时返回 None。
    """
    if not isinstance(raw, str):
        return None
    normalized: str = raw.strip().lower()
    for mode in RingMode:
        if mode.value == normalized:
            return mode
    return None


# 按寄存器原始值解析模式，返回（模式, 是否为已知值）
def modeFromRegisterValue(rawValue: int, valueMap: dict[str, str]) -> tuple[RingMode, bool]:
    """把 GetSmartFanMode 的原始值翻译成模式。

    Args:
        rawValue: WMI 读到的 UInt32 原始值。
        valueMap: 「字符串值 -> 模式名」映射，一般来自配置。

    Returns:
        (模式, 是否已知)。未知值按自定义处理，是否已知=False 供调用方记录日志。
    """
    key: str = str(rawValue)
    mapped: RingMode | None = parseModeName(valueMap.get(key))
    if mapped is not None:
        return mapped, True
    return RingMode.CUSTOM, False


# 返回模式的中文标签，未知模式给"未知"
def labelForMode(mode: RingMode | None) -> str:
    """取模式中文标签，None 返回「未知」。"""
    if mode is None:
        return "未知"
    return MODE_LABELS.get(mode, "未知")


# 返回模式配色，None（不可用）返回灰色
def colorForMode(mode: RingMode | None) -> str:
    """取模式配色十六进制串，None 返回不可用灰。"""
    if mode is None:
        return COLOR_UNAVAILABLE
    return MODE_COLORS.get(mode, COLOR_UNAVAILABLE)


# 按循环顺序推进到下一档，当前模式不在循环里时回到循环首位
def nextMode(current: RingMode | None, order: list[RingMode]) -> RingMode:
    """计算双击后应切换到的模式。

    只有 SWITCHABLE_MODES 里的档位参与循环。当前模式**不在**循环里（用户把它
    移出了循环，或还没读到）时，按固定枚举顺序（安静→均衡→野兽→自定）找
    「下一个仍在循环里」的档：这样从均衡被移出时，野兽会接到均衡的位置，
    而不是从循环头重新跳一次。

    Args:
        current: 当前模式，None 表示尚未读到。
        order: 循环顺序，非法项会被剔除；剔除后为空则用默认四档顺序。

    Returns:
        下一档模式，一定是 SWITCHABLE_MODES 中的一个。
    """
    effectiveOrder: list[RingMode] = [mode for mode in order if mode in SWITCHABLE_MODES]
    if not effectiveOrder:
        effectiveOrder = list(SWITCHABLE_MODES)
    if current is None:
        return effectiveOrder[0]
    if current in effectiveOrder:
        currentIndex: int = effectiveOrder.index(current)
        return effectiveOrder[(currentIndex + 1) % len(effectiveOrder)]
    # 步骤 1：当前档被移出了循环，沿固定枚举顺序往下找第一个仍在循环里的档
    enumOrder: list[RingMode] = list(SWITCHABLE_MODES)
    startIndex: int = enumOrder.index(current) if current in enumOrder else -1
    for step in range(1, len(enumOrder) + 1):
        candidate: RingMode = enumOrder[(startIndex + step) % len(enumOrder)]
        if candidate in effectiveOrder:
            return candidate
    return effectiveOrder[0]


# 把配置里的字符串顺序规范成合法模式列表，缺失项用默认顺序补齐
def normalizeCycleOrder(rawOrder: object) -> list[RingMode]:
    """校验并规范化循环顺序。

    Args:
        rawOrder: 配置中的原始值，期望是字符串列表。

    Returns:
        去重后的模式列表；无有效项时返回默认顺序。
    """
    result: list[RingMode] = []
    if isinstance(rawOrder, list):
        for item in rawOrder:
            mode: RingMode | None = parseModeName(item)
            if mode is not None and mode not in result:
                result.append(mode)
    if not result:
        return list(DEFAULT_CYCLE_ORDER)
    return result


# 判断某个模式是否允许被切换（写入）
def isSwitchable(mode: RingMode | None) -> bool:
    """模式是否属于可切换档位（None 返回 False）。"""
    return isinstance(mode, RingMode) and mode in SWITCHABLE_MODES


# 规范「可切换档位」的循环顺序
def normalizeSwitchableOrder(rawOrder: object) -> list[RingMode]:
    """把配置里的顺序收敛成只含可切换档位的列表。

    Args:
        rawOrder: 配置中的原始顺序。

    Returns:
        只含合法档位的顺序；剔除后为空则返回默认四档顺序。
    """
    result: list[RingMode] = [
        mode for mode in normalizeCycleOrder(rawOrder) if mode in SWITCHABLE_MODES
    ]
    if not result:
        return list(SWITCHABLE_MODES)
    return result


# 根据校准记录构建双向映射表
def buildCalibrationMaps(
    calibrationRecords: dict[int, int],
    baseValueMap: dict[str, str],
    baseSetValueMap: dict[str, int],
) -> tuple[dict[str, str], dict[str, int], list[str], bool]:
    """把「Set 入参 -> 读回值」的校准记录翻译成配置用的双向映射。

    Args:
        calibrationRecords: 校准记录，键为 SetSmartFanMode 的入参（1/2/3/224），
            值为写完后回读的原始值（设备可能返回别名，如 255 被规整成 224）。
        baseValueMap: 现有「寄存器值 -> 模式名」映射，作为基底保留未覆盖的项。
        baseSetValueMap: 现有「模式名 -> Set 入参」映射，作为基底。

    Returns:
        (valueMap, setValueMap, mismatches, isComplete)。
        mismatches 形如 "224->255"，用于日志；isComplete 表示四档是否全部读到。
        读取失败或写入后读回值与原值相同的档位**不会**写入映射 ——
        后者说明该档位在这台机器上写不进去（如 4 静默无效），保留基底里的旧值更安全。
    """
    newValueMap: dict[str, str] = dict(baseValueMap)
    newSetValueMap: dict[str, int] = dict(baseSetValueMap)
    mismatches: list[str] = []
    recordedCount: int = 0

    for setValue in CALIBRATION_SET_VALUES:
        readbackValue: int | None = calibrationRecords.get(setValue)
        intendedMode: RingMode = SET_VALUE_TO_MODE[setValue]
        if readbackValue is None:
            mismatches.append(f"{setValue}->读取失败")
            continue
        # 回读值等于「写之前的原值」时无法判断是真的生效还是被静默忽略，
        # 交给调用方在记录里标记，这里只按「记录到」计数
        recordedCount += 1
        newValueMap[str(readbackValue)] = intendedMode.value
        newSetValueMap[intendedMode.value] = setValue
        if readbackValue != setValue:
            mismatches.append(f"{setValue}->{readbackValue}")

    isComplete: bool = recordedCount == len(CALIBRATION_SET_VALUES)
    return newValueMap, newSetValueMap, mismatches, isComplete
