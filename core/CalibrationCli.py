"""`--calibrate` 校准入口：不创建窗口，直接把三档校准结果写回 config.json。

与右键菜单「更多 → 校准模式值」是同一套时序（写 1/2/3 → 每次等 1.5 秒读回 → 恢复原值），
区别只在入口：菜单项常驻在「更多」子菜单里随时可点，本入口用于不开窗口的命令行/脚本化重跑。

安全约束（与菜单校准一致）：
- 只写 1/2/3，**绝不写 4**（真机 `SetSmartFanMode(4)` 会被硬件拒绝：WBEM_E_INVALID_PARAMETER）
- 读不到当前值、非管理员权限时**零写入**，直接给出非 0 退出码
- 中途失败一律先恢复原值再退出，配置保持不变
"""

import gc
import logging
import time
import traceback
from pathlib import Path
from typing import Callable

from .Config import RingConfig
from .ModeModel import CALIBRATION_SET_VALUES, SET_VALUE_TO_MODE, RingMode, buildCalibrationMaps
from .Paths import resolveBaseDir, resolveConfigPath
from .Probe import ProbeReporter, ensureConsole
from .Win32Shell import isUserAdmin
from .WmiControl import IS_PYWIN32_AVAILABLE, WmiClient, initializeCom, uninitializeCom

CALIBRATE_LOG_NAME: str = "calibrate.log"
CALIBRATION_WAIT_MS: int = 1500

EXIT_OK: int = 0
EXIT_FATAL: int = 1
EXIT_NO_ADMIN: int = 2
EXIT_NO_CURRENT: int = 3
EXIT_MISMATCH: int = 4


# 把模式恢复成校准前的原值并复读确认
def restoreOriginalValue(reporter: ProbeReporter, client: object, originalValue: int) -> bool:
    """写回原值并复读，返回是否确认恢复成功。

    Args:
        reporter: 输出报告器。
        client: 具备 readSmartFanMode / writeSmartFanMode 的客户端（测试可注入假实现）。
        originalValue: 校准开始前读到的原始值。

    Returns:
        True 表示写入成功且复读值与原值一致。
    """
    writeResult = client.writeSmartFanMode(originalValue)
    if not writeResult.isOk:
        reporter.log(f"恢复原值 {originalValue} 失败：{writeResult.message}")
        return False

    readResult = client.readSmartFanMode()
    if not getattr(readResult, "isOk", False):
        reporter.log(f"恢复后复读失败：{getattr(readResult, 'message', '')}")
        return False

    verifiedValue: int = int(readResult.value)
    reporter.log(f"已恢复原值 {originalValue}（复读 {verifiedValue}）")
    if verifiedValue != originalValue:
        reporter.log(f"恢复后复读不一致：期望 {originalValue}，实际 {verifiedValue}")
        return False
    return True


# 校准时序主体：读原值 → 写 1/2/3/224 并读回 → 恢复原值 → 落盘映射
def runCalibrationBody(
    reporter: ProbeReporter,
    client: object,
    config: RingConfig,
    sleepFn: Callable[[float], None],
    waitSeconds: float,
) -> int:
    """执行完整校准时序并返回退出码（不负责 COM 与报告的生命周期）。

    Args:
        reporter: 输出报告器。
        client: WMI 客户端（测试可注入假实现）。
        config: 已加载的配置对象，校准成功后在这里落盘。
        sleepFn: 等待函数，生产用 time.sleep，测试可注入空实现。
        waitSeconds: 每次写入后等待读回的秒数。

    Returns:
        0 全部成功；1 校准映射写入配置失败；3 读不到当前值；
        4 写入失败、回读失败或回读值与写入值不一致。
    """
    # 步骤 1：先读当前值，读不到就绝不写入（绝不盲写）
    currentResult = client.readSmartFanMode()
    if not getattr(currentResult, "isOk", False):
        reporter.log(
            f"失败：读不到当前模式值（{getattr(currentResult, 'message', '')}），未做任何写入"
        )
        return EXIT_NO_CURRENT
    originalValue: int = int(currentResult.value)
    reporter.log(f"校准前当前值 = {originalValue}")

    # 步骤 2：依次写入 1/2/3/224，每次等 1.5 秒读回
    # 自定义档位特殊：不同机型接受的写入值可能是 224 或 255，且写 255 后常被 BIOS
    # 规整成 224。所以对自定义不要求「读回==写入」，只要读回值与写入前不同、
    # 且不是另一个已知档位的值，就认为进入了自定义，并把**读回值**记为实际可写值
    # （下次切换直接写这个值，避免再触发规整）。
    records: dict[int, int] = {}
    for setValue in CALIBRATION_SET_VALUES:
        isCustomSlot: bool = SET_VALUE_TO_MODE.get(setValue) is RingMode.CUSTOM
        writeResult = client.writeSmartFanMode(setValue)
        if not writeResult.isOk:
            reporter.log(f"Set({setValue}) 写入失败：{writeResult.message}")
            restoreOriginalValue(reporter, client, originalValue)
            return EXIT_MISMATCH

        sleepFn(waitSeconds)
        readResult = client.readSmartFanMode()
        if not getattr(readResult, "isOk", False):
            reporter.log(f"Set({setValue}) 后读回失败：{getattr(readResult, 'message', '')}")
            restoreOriginalValue(reporter, client, originalValue)
            return EXIT_MISMATCH

        readbackValue: int = int(readResult.value)
        reporter.log(f"Set({setValue}) → 读回 {readbackValue}")
        if isCustomSlot:
            # 自定义档位：接受任何非三档已知值的读回结果（224 / 255 / 其它别名都算成功）
            knownOtherValues: set[int] = {
                value for value, mode in SET_VALUE_TO_MODE.items() if mode is not RingMode.CUSTOM
            }
            if readbackValue in knownOtherValues:
                reporter.log(
                    f"自定义档位写入未生效：写 {setValue} 后读回 {readbackValue}"
                    f"（仍是 {readbackValue} 档），本机型可能不支持自定义切换"
                )
                restoreOriginalValue(reporter, client, originalValue)
                return EXIT_MISMATCH
            # 用读回值作为该档位的实际写入值（写 255 被规整成 224 时，记 224）
            records[readbackValue] = readbackValue
            if readbackValue != setValue:
                reporter.log(
                    f"自定义档位写入值被规整：写 {setValue} 读回 {readbackValue}，"
                    f"后续切换将直接写 {readbackValue}"
                )
            continue
        records[setValue] = readbackValue
        if readbackValue != setValue:
            reporter.log(f"回读与写入不一致：写入 {setValue}，实际读回 {readbackValue}")
            restoreOriginalValue(reporter, client, originalValue)
            return EXIT_MISMATCH

    # 步骤 3：恢复原值并复读确认；没恢复成功就不落盘任何映射
    # 原值不在 CALIBRATION_SET_VALUES（即机器报了一个连自定义都不认识的怪值）时**绝不回写**，
    # 那种情况下盲写反而可能把设备弄到未知状态，只提示用户去 Legion Zone 切回。
    if originalValue not in CALIBRATION_SET_VALUES:
        reporter.log(
            f"提示：原值 {originalValue} 不是已知可写档位，按安全约束不回写；"
            "校准结束时设备停在最后写入的档位，请在 Legion Zone 里切回"
        )
    elif not restoreOriginalValue(reporter, client, originalValue):
        reporter.log("失败：未能确认恢复原值，配置保持不变")
        return EXIT_MISMATCH

    # 步骤 4：把「写入值 -> 读回值」记录翻译成双向映射并落盘
    newValueMap, newSetValueMap, mismatches, isComplete = buildCalibrationMaps(
        records, config.modeValueMap, config.modeSetValue
    )
    reporter.log(
        f"值映射={newValueMap} 写入映射={newSetValueMap} 差异={mismatches or '无'} 完整={isComplete}"
    )
    if not config.applyCalibration(newValueMap, newSetValueMap):
        reporter.log("失败：校准映射写入 config.json 失败")
        return EXIT_FATAL

    restoreNote: str = (
        f"已恢复原值 {originalValue}"
        if originalValue in CALIBRATION_SET_VALUES
        else f"原值 {originalValue} 不在已知档位，未回写"
    )
    reporter.log(f"校准完成：映射={newValueMap}，{restoreNote}")
    return EXIT_OK


# 跑完整校准入口
def runCalibrationCli(
    baseDir: Path | None = None,
    client: object | None = None,
    isAdmin: bool | None = None,
    configPath: Path | None = None,
    sleepFn: Callable[[float], None] | None = None,
    waitMs: int | None = None,
) -> int:
    """执行 --calibrate 并返回进程退出码。

    Args:
        baseDir: 配置与 calibrate.log 所在目录，默认取 exe（或项目）所在目录。
        client: 注入的 WMI 客户端；为 None 时自行创建（生产路径）。
        isAdmin: 注入的权限判定；为 None 时用 Win32Shell.isUserAdmin 实测。
        configPath: 配置文件路径，默认 baseDir/config.json。
        sleepFn: 注入的等待函数，默认 time.sleep。
        waitMs: 每次写入后等待读回的毫秒数，默认 1500。

    Returns:
        0 全部成功；1 致命错误或配置写入失败；2 无管理员权限（零写入）；
        3 读不到当前值（零写入）；4 写入/回读不一致（已尝试恢复原值）。
    """
    ensureConsole()
    logDir: Path = baseDir if baseDir is not None else resolveBaseDir()
    reporter = ProbeReporter(logDir / CALIBRATE_LOG_NAME)
    logger = logging.getLogger("LegionRingCalibrate")
    logger.setLevel(logging.DEBUG)

    actualSleep: Callable[[float], None] = sleepFn if sleepFn is not None else time.sleep
    waitSeconds: float = (CALIBRATION_WAIT_MS if waitMs is None else waitMs) / 1000.0

    reporter.log("=" * 62)
    reporter.log("LegionRing --calibrate 校准（只写 1/2/3，结束后恢复原值）")
    reporter.log("=" * 62)

    # 步骤 1：权限不足直接退出，且一次都不写
    actualAdmin: bool = bool(isAdmin) if isAdmin is not None else bool(isUserAdmin())
    reporter.log(f"admin = {actualAdmin}")
    if not actualAdmin:
        reporter.log("失败：需要管理员权限才能读写 root\\WMI，未做任何写入")
        reporter.log("请用管理员身份重跑：LegionRing.exe --calibrate")
        reporter.save()
        return EXIT_NO_ADMIN

    # 步骤 2：加载配置（校准结果最终写回这里）
    actualConfigPath: Path = configPath if configPath is not None else resolveConfigPath(logDir)
    config = RingConfig(actualConfigPath, logger)
    config.load()

    # 步骤 3：自建客户端时负责 COM 生命周期；注入客户端时完全不动 COM
    isOwnClient: bool = client is None
    activeClient: object | None = client
    if isOwnClient:
        if not IS_PYWIN32_AVAILABLE:
            reporter.log("失败：pywin32 不可用，无法访问 WMI")
            reporter.save()
            return EXIT_FATAL
        initializeCom()

    try:
        if activeClient is None:
            activeClient = WmiClient(logger=logger)
        return runCalibrationBody(reporter, activeClient, config, actualSleep, waitSeconds)
    except Exception:  # noqa: BLE001 - 命令行入口必须把异常打成可读输出
        reporter.log("致命错误：")
        reporter.log(traceback.format_exc())
        return EXIT_FATAL
    finally:
        # 先把 COM 引用全部释放，再 CoUninitialize，避免 pywin32 在析构时报 IUnknown 异常
        if isOwnClient:
            if isinstance(activeClient, WmiClient):
                activeClient.invalidate()
            activeClient = None
            gc.collect()
            uninitializeCom()
        reporter.save()
