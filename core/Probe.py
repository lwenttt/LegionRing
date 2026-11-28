"""`--probe` 诊断模式：不创建窗口，直接把 WMI 调用路径与读写结果打到控制台。

设计目标：和用户手写的 `probe_Wmi.py` 口径一致（同样打印 [A] 动态调用、[B] ExecMethod_、
[C] 实例查询、[W] 写入），方便逐行对比哪条路径在本机可用。

安全约束：写入测试只用「当前值回写」（写入值 == 读到的当前值），不改变任何风扇档位；
读不到当前值时直接跳过写入，绝不盲写。
"""

import ctypes
import gc
import logging
import sys
import traceback
from pathlib import Path
from typing import Any

from .Paths import resolveBaseDir
from .WmiControl import (
    GAMEZONE_CLASS_NAME,
    IS_PYWIN32_AVAILABLE,
    WMI_NAMESPACE,
    WmiClient,
    initializeCom,
    uninitializeCom,
)
from .WmiWatcher import SAFETY_POLL_INTERVAL_MS, SMART_FAN_MODE_EVENT_CLASS

PROBE_LOG_NAME: str = "probe.log"
ATTACH_PARENT_PROCESS: int = -1
PROBE_METHODS: tuple[str, ...] = ("GetVersion", "GetSmartFanMode", "GetThermalMode")

EXIT_OK: int = 0
EXIT_FATAL: int = 1
EXIT_NO_INSTANCE: int = 2
EXIT_NO_CURRENT_VALUE: int = 3


class ProbeReporter:
    """同时输出到控制台与日志文件的报告器。"""

    def __init__(self, logPath: Path | None) -> None:
        self.lines: list[str] = []
        """已输出的所有行"""
        self.logPath: Path | None = logPath
        """落盘路径，None 表示只打印"""

    # 输出一行
    def log(self, text: str = "") -> None:
        """打印一行并缓存，便于最后落盘。"""
        self.lines.append(text)
        try:
            print(text, flush=True)
        except (OSError, ValueError):
            # 没有可用控制台时（极少见）静默忽略，日志文件仍会写入
            pass

    # 把缓存的行写入日志文件
    def save(self) -> None:
        """把整份报告写到 probe.log，失败只提示不抛。"""
        if self.logPath is None:
            return
        try:
            self.logPath.parent.mkdir(parents=True, exist_ok=True)
            self.logPath.write_text("\n".join(self.lines) + "\n", encoding="utf-8")
            self.log("")
            self.log(f"结果已写入 {self.logPath}")
        except OSError as exc:
            self.log(f"写日志失败：{exc}")


# 给窗口程序接上控制台
def ensureConsole() -> None:
    """让 --noconsole 打包的 exe 也能把输出显示到调用它的控制台。

    优先 AttachConsole 到父进程（在 cmd 里运行）；父进程没有控制台时
    自己 AllocConsole 开一个。两条路都失败就只依赖 probe.log。
    """
    try:
        if sys.stdout is not None and getattr(sys.stdout, "isatty", lambda: False)():
            return
    except (OSError, ValueError):
        pass

    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        isAttached: bool = bool(kernel32.AttachConsole(ATTACH_PARENT_PROCESS))
        if not isAttached:
            isAttached = bool(kernel32.AllocConsole())
        if not isAttached:
            return
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)  # noqa: SIM115
    except (OSError, ValueError):
        return


# 描述任意对象类型与取值
def describeValue(value: object) -> str:
    """返回「类型 = 取值」形式的一行描述。"""
    return f"{type(value).__name__} = {value!r}"


# 方式 A：动态属性调用探测
def probeDynamicRead(reporter: ProbeReporter, instance: object, methodName: str) -> None:
    """打印动态属性调用这条路的结果（不做任何写入）。"""
    try:
        member = getattr(instance, methodName, None)
        reporter.log(f"[A] getattr({methodName}) -> {type(member).__name__}")
        if member is None:
            reporter.log(f"[A] {methodName} FAIL: 属性为 None（早绑定对象不暴露动态方法）")
            return
        result = member() if callable(member) else member
        reporter.log(f"[A] {methodName} OK: {describeValue(result)}")
    except Exception as exc:  # noqa: BLE001 - 诊断模式必须把异常打出来而不是崩掉
        reporter.log(f"[A] {methodName} FAIL: {type(exc).__name__}: {exc}")


# 方式 B：ExecMethod_ 探测
def probeExecMethodRead(
    reporter: ProbeReporter, client: WmiClient, instance: object, methodName: str
) -> None:
    """打印 ExecMethod_ 这条路的结果。"""
    try:
        value = client.execMethodRead(instance, methodName)
        reporter.log(f"[B] {methodName} OK: Data = {value!r} ({type(value).__name__})")
    except Exception as exc:  # noqa: BLE001
        reporter.log(f"[B] {methodName} FAIL: {type(exc).__name__}: {exc}")


# 方式 C：确认实例可枚举
def probeInstanceQuery(reporter: ProbeReporter, session: object) -> tuple[object | None, int]:
    """打印实例查询结果，返回（首个实例, 实例数）。"""
    try:
        rows: list[Any] = list(session.ExecQuery(f"SELECT * FROM {GAMEZONE_CLASS_NAME}"))
    except Exception as exc:  # noqa: BLE001
        reporter.log(f"[C] 查询失败: {type(exc).__name__}: {exc}")
        return None, 0
    reporter.log(f"[C] {GAMEZONE_CLASS_NAME} 实例可取，实例数 = {len(rows)}")
    if not rows:
        return None, 0
    return rows[0], len(rows)


# 诊断主体：所有 COM 对象都活在这个函数里，返回后自然释放
def runProbeBody(reporter: ProbeReporter, client: WmiClient) -> int:
    """执行诊断步骤并返回退出码（不负责 COM 初始化/反初始化）。"""
    # 步骤 1：连通性与实例枚举
    try:
        session: Any = client.createDefaultSession()
    except Exception as exc:  # noqa: BLE001
        reporter.log(f"FAIL: GetObject({WMI_NAMESPACE}) 失败：{type(exc).__name__}: {exc}")
        return EXIT_FATAL
    reporter.log(f"service = {type(session).__name__}")

    # 步骤 1.5：探测事件订阅是否可用（不需要实例，只建立通知查询；不消费事件、不写任何东西）
    isEventOk: bool = False
    try:
        notification: Any = session.ExecNotificationQuery(
            f"SELECT * FROM {SMART_FAN_MODE_EVENT_CLASS}"
        )
        isEventOk = notification is not None
        reporter.log(f"[E] ExecNotificationQuery({SMART_FAN_MODE_EVENT_CLASS}) OK，事件订阅可用")
    except Exception as exc:  # noqa: BLE001 - 探测失败只是降级，不是错误
        reporter.log(f"[E] ExecNotificationQuery FAIL: {type(exc).__name__}: {exc}")
    reporter.log(
        "同步机制="
        + (
            f"事件订阅（安全轮询 {SAFETY_POLL_INTERVAL_MS // 1000}s）"
            if isEventOk
            else "轮询（1s）"
        )
    )

    instance: object | None
    instance, instanceCount = probeInstanceQuery(reporter, session)
    if instance is None:
        reporter.log("FAIL: 拿不到 LENOVO_GAMEZONE_DATA 实例，无法继续")
        return EXIT_NO_INSTANCE
    reporter.log(f"instance = {type(instance).__name__}（共 {instanceCount} 个）")

    # 步骤 2：三个 Get 方法分别验证两条路径
    client.adoptInstance(instance, session)
    readResults: dict[str, Any] = {}
    for methodName in PROBE_METHODS:
        reporter.log(f"--- {methodName} ---")
        probeDynamicRead(reporter, instance, methodName)
        probeExecMethodRead(reporter, client, instance, methodName)
        if methodName == "GetVersion":
            result = client.readVersion()
        elif methodName == "GetThermalMode":
            result = client.readThermalMode()
        else:
            result = client.readSmartFanMode()
        readResults[methodName] = result
        if getattr(result, "isOk", False):
            reporter.log(
                f"实际采用: {getattr(result, 'callPath', '') or '未知'}，"
                f"读到 {getattr(result, 'value', None)}"
            )
        else:
            reporter.log(
                f"两条路径都失败（{getattr(result, 'errorKind', '')}）："
                f"{getattr(result, 'message', '')}"
            )

    mainResult = readResults.get("GetSmartFanMode")
    if not getattr(mainResult, "isOk", False):
        reporter.log("")
        reporter.log("结论: 读不到当前性能模式，跳过写入测试（绝不盲写）")
        return EXIT_NO_CURRENT_VALUE
    currentValue: int = int(getattr(mainResult, "value"))

    # 步骤 3：原值回写（写入值 == 当前值，不改变任何档位）
    reporter.log("")
    reporter.log(f"--- 原值回写测试：SetSmartFanMode({currentValue}) ---")
    writeResult = client.writeSmartFanMode(currentValue)
    if writeResult.isOk:
        reporter.log(
            f"[W] SetSmartFanMode({currentValue}) OK，采用路径 = {writeResult.callPath or '未知'}"
        )
    else:
        reporter.log(
            f"[W] SetSmartFanMode({currentValue}) FAIL（{writeResult.errorKind.value}）："
            f"{writeResult.message}"
        )

    # 步骤 4：回写后复读确认
    reporter.log("")
    reporter.log("--- 回写后复读 ---")
    verifyResult = client.readSmartFanMode()
    if getattr(verifyResult, "isOk", False):
        isSame: bool = int(getattr(verifyResult, "value")) == currentValue
        reporter.log(
            f"复读 GetSmartFanMode = {getattr(verifyResult, 'value')}（原值 {currentValue}，"
            f"{'一致' if isSame else '不一致'}），路径 = {verifyResult.callPath}"
        )
    else:
        reporter.log(f"复读失败：{getattr(verifyResult, 'message', '')}")

    # 步骤 6：汇总结论
    reporter.log("")
    allReadOk: bool = all(getattr(item, "isOk", False) for item in readResults.values())
    reporter.log(
        f"结论: 读取全部成功={allReadOk}，写入成功={writeResult.isOk}，"
        f"读写路径={getattr(mainResult, 'callPath', '') or '无'}/{writeResult.callPath or '无'}"
    )
    return EXIT_OK if allReadOk else EXIT_FATAL


# 跑完整诊断
def runProbe(baseDir: Path | None = None) -> int:
    """执行 --probe 诊断并返回进程退出码。

    Args:
        baseDir: probe.log 的所在目录，默认取 exe（或项目）所在目录。

    Returns:
        0 全部成功；1 致命错误；2 拿不到实例；3 拿不到当前值（跳过写入测试）。
    """
    ensureConsole()
    logDir: Path = baseDir if baseDir is not None else resolveBaseDir()
    reporter = ProbeReporter(logDir / PROBE_LOG_NAME)
    logger = logging.getLogger("LegionRingProbe")
    logger.setLevel(logging.DEBUG)

    reporter.log("=" * 62)
    reporter.log("LegionRing --probe 诊断（不会改变任何风扇档位）")
    reporter.log("=" * 62)
    reporter.log(f"python = {sys.executable}")
    reporter.log(f"frozen = {bool(getattr(sys, 'frozen', False))}")
    reporter.log(f"namespace = {WMI_NAMESPACE}")
    reporter.log(f"class = {GAMEZONE_CLASS_NAME}")
    reporter.log(f"pywin32 = {IS_PYWIN32_AVAILABLE}")

    if not IS_PYWIN32_AVAILABLE:
        reporter.log("FAIL: pywin32 不可用，无法诊断")
        reporter.save()
        return EXIT_FATAL

    from .Win32Shell import isUserAdmin

    isAdmin: bool = isUserAdmin()
    reporter.log(f"admin = {isAdmin}")
    if not isAdmin:
        reporter.log("提示: 非管理员权限下 root\\WMI 通常会被拒绝，请用管理员身份重跑")

    initializeCom()
    client: WmiClient | None = None
    try:
        client = WmiClient(logger=logger)
        exitCode: int = runProbeBody(reporter, client)
        return exitCode
    except Exception:  # noqa: BLE001 - 诊断模式必须给出可比对的输出
        reporter.log("致命错误：")
        reporter.log(traceback.format_exc())
        return EXIT_FATAL
    finally:
        # 先把 COM 引用全部释放，再 CoUninitialize，避免 pywin32 在析构时报 IUnknown 异常
        if client is not None:
            client.invalidate()
        client = None
        gc.collect()
        uninitializeCom()
        reporter.save()
