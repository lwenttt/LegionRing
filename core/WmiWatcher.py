"""WMI 事件订阅：用 `ExecNotificationQuery` 监听性能模式变化（P1）。

为什么要它：轮询是「每秒醒一次」，模式不变也照醒；事件订阅则是「模式不变时进程完全不醒」，
模式一变立刻收到通知，空闲 CPU 可以压到接近 0。

设计要点：
    1. 订阅在**独立线程**里跑，`NextEvent(1000)` 短超时循环 + 停止标志，
       所以 `stop()` 能在 2 秒内退出；
    2. COM 必须在该线程内 `CoInitialize` / `CoUninitialize`（COM 是按线程初始化的）；
    3. 订阅失败（不可用 / 抛异常）最多重试 `retryLimit` 次，随后通过信号报告"不可用"，
       由上层降级回轮询；
    4. 事件体只做「尽量解析出模式值」，解析不出来就发 None，上层收到 None 时自己调一次
       GetSmartFanMode（一次 COM 调用，代价可忽略）——不在这里多开一条 COM 会话。

本模块不依赖 Qt 之外的第三方库，可在没有 QApplication 的情况下单独测试 run() 循环。
"""

import logging
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from .WmiControl import IS_PYWIN32_AVAILABLE, WMI_NAMESPACE, initializeCom, uninitializeCom

SMART_FAN_MODE_EVENT_CLASS: str = "LENOVO_GAMEZONE_SMART_FAN_MODE_EVENT"
"""性能模式变化事件类（探测确认可访问）"""

THERMAL_MODE_EVENT_CLASS: str = "LENOVO_GAMEZONE_THERMAL_MODE_EVENT"
"""热管理模式变化事件类（本项目暂不订阅，仅记录）"""

NEXT_EVENT_TIMEOUT_MS: int = 1000
"""NextEvent 的短超时：保证停止标志能在 1 秒内被检查到"""

RETRY_LIMIT: int = 3
"""订阅失败后的最大重试次数"""

RETRY_DELAY_SECONDS: float = 1.0
"""重试之间的退避（秒）"""

STOP_JOIN_TIMEOUT_SECONDS: float = 2.0
"""stop() 等待线程退出Join的上限"""

SAFETY_POLL_INTERVAL_MS: int = 60000
"""事件订阅存活时的兜底轮询间隔（毫秒）。

订阅正常时靠事件推送即时刷新，这个轮询只防「事件静默失效」。
取 60 秒是「轻量优先」的取舍：用户在指示环上点档位是「立刻写入 + 250ms 回读」，
根本不走轮询；轮询只影响「在 LegionZone / Fn+Q 里改模式后多久跟上」，
用户实测 60 秒不会造成明显体感延迟。反过来 5 秒会把唤醒次数抬到 12 倍
（每天 17280 次 vs 1440 次），电池场景下没必要付这个代价。

注意：只有当订阅线程**活着**时才会用这个间隔。一旦订阅退出或建立失败，
上层 onWatcherAvailability 会立刻降回 1 秒轮询 —— 不会再像旧版那样卡在低频上。
"""

TIMEOUT_HRESULTS: tuple[int, ...] = (0x80043001, 0x80041009)
"""NextEvent 超时的 hresult：0x80043001=WBEM_E_TIMED_OUT，0x80041009=部分驱动的超时码"""

# 可能承载模式值的属性名（不同机型字段名不一致，逐个试）
VALUE_PROPERTY_NAMES: tuple[str, ...] = ("Data", "SmartFanMode", "Mode", "Value")

_EVENT_PROPERTIES_LOGGED: bool = False
"""全属性诊断日志只打一次：dir(event) + 逐属性读取在事件频繁时是纯浪费"""


# 重置一次性诊断日志开关（诊断/测试用）
def resetEventPropertyLogging() -> None:
    """让下一个事件重新打印一次全属性，便于确认真实字段名。"""
    global _EVENT_PROPERTIES_LOGGED
    _EVENT_PROPERTIES_LOGGED = False


# 从事件对象里尽量解析出模式值
def extractEventValue(event: Any, logger: logging.Logger) -> int | None:
    """尝试从 WMI 事件对象里取出模式整数值。

    Args:
        event: NextEvent 返回的事件对象。
        logger: 日志器（仅首次事件会打印全部属性名与值，便于确认真实字段名）。

    Returns:
        解析出的整数；解析不出返回 None（上层会退回主动读一次）。
    """
    global _EVENT_PROPERTIES_LOGGED
    if not _EVENT_PROPERTIES_LOGGED:
        _EVENT_PROPERTIES_LOGGED = True
        properties: list[str] = []
        # 步骤 1：全属性诊断只做一次且降到 DEBUG，避免事件频繁时
        # 反复 dir(event) / 读全部 COM 属性 / 写 INFO 日志
        try:
            for name in dir(event):
                if name.startswith("_") or name in ("Properties_", "SetDefaults_"):
                    continue
                try:
                    value = getattr(event, name)
                except Exception:  # noqa: BLE001 - 单个属性读取失败不影响其它
                    continue
                if callable(value):
                    continue
                properties.append(f"{name}={value!r}")
            if properties:
                logger.debug("事件属性（仅首次）：%s", "；".join(properties[:12]))
        except Exception as exc:  # noqa: BLE001
            logger.debug("枚举事件属性失败：%s", exc)

    # 步骤 2：按候选字段名取值
    for name in VALUE_PROPERTY_NAMES:
        try:
            rawValue: Any = getattr(event, name, None)
        except Exception:  # noqa: BLE001
            continue
        if rawValue is None:
            continue
        try:
            return int(rawValue)
        except (TypeError, ValueError):
            continue
    return None


class WmiEventWatcher(QObject):
    """性能模式变化的事件订阅器（独立线程 + Qt 信号回主线程）。"""

    modeChanged = Signal(object)
    """收到事件：参数为解析出的模式值（int），解析不出时为 None"""

    availabilityChanged = Signal(bool, str)
    """订阅是否可用：(True, "") 或 (False, 失败原因)"""

    def __init__(
        self,
        logger: logging.Logger,
        sessionFactory: Callable[[], Any] | None = None,
        eventClassName: str = SMART_FAN_MODE_EVENT_CLASS,
        retryLimit: int = RETRY_LIMIT,
        retryDelaySeconds: float = RETRY_DELAY_SECONDS,
        nextEventTimeoutMs: int = NEXT_EVENT_TIMEOUT_MS,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.logger: logging.Logger = logger
        """日志器"""
        self.eventClassName: str = eventClassName
        """订阅的事件类名"""
        self.retryLimit: int = max(1, int(retryLimit))
        """最大重试次数"""
        self.retryDelaySeconds: float = max(0.0, float(retryDelaySeconds))
        """重试退避（秒）"""
        self.nextEventTimeoutMs: int = max(100, int(nextEventTimeoutMs))
        """NextEvent 短超时（毫秒）"""
        self.sessionFactory: Callable[[], Any] = sessionFactory or self.createDefaultSession
        """会话工厂，测试可注入"""
        self.isAvailable: bool = False
        """订阅当前是否可用"""
        self.failureReason: str = ""
        """不可用的原因（用于日志与降级说明）"""
        self._isStopping: bool = False
        """停止标志"""
        self._thread: threading.Thread | None = None
        """订阅线程"""

    # 默认会话工厂
    def createDefaultSession(self) -> Any:
        """用 pywin32 连到 root\\WMI。"""
        import win32com.client  # noqa: PLC0415 - 仅在真正订阅时才需要

        return win32com.client.GetObject(WMI_NAMESPACE)

    # 启动订阅线程
    def start(self) -> bool:
        """启动订阅线程；pywin32 不可用时直接返回 False（上层走轮询）。"""
        if not IS_PYWIN32_AVAILABLE:
            self.failureReason = "pywin32 不可用"
            self.logger.warning("事件订阅不可用（%s），改用轮询", self.failureReason)
            self.availabilityChanged.emit(False, self.failureReason)
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._isStopping = False
        self._thread = threading.Thread(target=self.runLoop, name="WmiEventWatcher", daemon=True)
        self._thread.start()
        return True

    # 订阅主循环（在工作线程里执行）
    def runLoop(self) -> None:
        """在工作线程里建立订阅并循环 NextEvent，直到被停止或重试耗尽。"""
        initializeCom()
        try:
            for attempt in range(1, self.retryLimit + 1):
                if self._isStopping:
                    return
                try:
                    session: Any = self.sessionFactory()
                    query: str = f"SELECT * FROM {self.eventClassName}"
                    watcher: Any = session.ExecNotificationQuery(query)
                except Exception as exc:  # noqa: BLE001 - 任何建链失败都按可重试处理
                    self.failureReason = f"{type(exc).__name__}: {exc}"
                    self.logger.warning(
                        "事件订阅第 %d/%d 次建立失败：%s",
                        attempt,
                        self.retryLimit,
                        self.failureReason,
                    )
                    if attempt >= self.retryLimit:
                        break
                    self.sleepWhileStopping(self.retryDelaySeconds)
                    continue

                self.isAvailable = True
                self.failureReason = ""
                self.logger.info("事件订阅已建立：%s", query)
                # 步骤 1：先报可用（此时订阅确实在跑），上层才能降到兜底轮询
                self.availabilityChanged.emit(True, "")
                # 步骤 2：阻塞消费事件，直到被停止或真中断
                stopReason: str = self.consumeEvents(watcher)
                if self._isStopping:
                    return
                # 步骤 3：线程要退出了就必须报不可用，否则上层永远停在低频兜底轮询上
                self.isAvailable = False
                if not stopReason:
                    stopReason = "订阅循环结束"
                self.failureReason = stopReason
                self.logger.warning("事件订阅退出：%s，降级回轮询", stopReason)
                self.availabilityChanged.emit(False, stopReason)
                return

            # 到这里说明重试耗尽
            self.isAvailable = False
            if not self.failureReason:
                self.failureReason = "重试耗尽"
            self.logger.warning("事件订阅最终不可用：%s，降级为轮询", self.failureReason)
            self.availabilityChanged.emit(False, self.failureReason)
        finally:
            uninitializeCom()

    # 消费事件直到停止
    def consumeEvents(self, watcher: Any) -> str:
        """循环 NextEvent；返回结束原因（正常停止返回空串）。"""
        while not self._isStopping:
            try:
                event: Any = watcher.NextEvent(self.nextEventTimeoutMs)
            except Exception as exc:  # noqa: BLE001
                if self._isStopping:
                    return ""
                if self.isTimeoutError(exc):
                    continue
                self.failureReason = f"{type(exc).__name__}: {exc}"
                self.logger.warning("事件订阅中断：%s", self.failureReason)
                return self.failureReason
            if event is None:
                continue
            value: int | None = extractEventValue(event, self.logger)
            self.logger.info("收到性能模式变化事件：解析值=%s", value)
            self.modeChanged.emit(value)
        return ""

    # 判断异常是否为 NextEvent 超时
    def isTimeoutError(self, error: BaseException) -> bool:
        """NextEvent 超时会抛 com_error，按真实错误码判断。

        pywin32 把一个 WMI 超时包了三层：
            args[0] / .hresult  → 0x80020009（DISP_E_EXCEPTION，通用包装，永远是它）
            .excepinfo[5]       → 0x80043001（WBEM_E_TIMED_OUT，真正的原因）
        只看 args[0] 会把每一次正常超时都判成「订阅中断」，进而把订阅线程弄死、
        轮询被顶到兜底间隔且再不恢复 —— 这正是 1.0.3 之前 60 秒才刷新一次的原因。
        """
        for code in self.collectErrorCodes(error):
            if code & 0xFFFFFFFF in TIMEOUT_HRESULTS:
                return True
        return False

    # 收集异常里所有可能的错误码（excepinfo 优先，其次是 hresult 与 args）
    def collectErrorCodes(self, error: BaseException) -> list[int]:
        """按可信度从高到低收集错误码，供 isTimeoutError 逐个比对。"""
        codes: list[int] = []
        # 步骤 1：excepinfo 的最后一个 int 是真实 scode，最可信
        excepinfo: Any = getattr(error, "excepinfo", None)
        if isinstance(excepinfo, tuple):
            for item in reversed(excepinfo):
                if isinstance(item, int) and item != 0:
                    codes.append(item)
                    break
        # 步骤 2：hresult（对非 COM 异常同样适用）
        hresult: Any = getattr(error, "hresult", None)
        if isinstance(hresult, int):
            codes.append(hresult)
        # 步骤 3：args 里的整数（兜底，仅用于构造出来的异常）
        for item in getattr(error, "args", ()) or ():
            if isinstance(item, int):
                codes.append(item)
        return codes

    # 可被停止打断的 sleep
    def sleepWhileStopping(self, seconds: float) -> None:
        """分段睡眠，期间持续检查停止标志。"""
        deadline: float = time.monotonic() + seconds
        while not self._isStopping and time.monotonic() < deadline:
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    # 停止订阅线程
    def stop(self) -> bool:
        """置停止标志并等待线程退出（最多 2 秒）。

        Returns:
            True 表示线程已退出；False 表示超时仍在跑（由上层 3 秒兜底强杀兜住）。
        """
        self._isStopping = True
        thread: threading.Thread | None = self._thread
        if thread is None:
            return True
        thread.join(STOP_JOIN_TIMEOUT_SECONDS)
        if thread.is_alive():
            self.logger.error("事件订阅线程未在 %.0f 秒内退出", STOP_JOIN_TIMEOUT_SECONDS)
            return False
        self._thread = None
        return True

    # 线程是否还在跑（测试与日志用）
    def isRunning(self) -> bool:
        """订阅线程是否存活。"""
        return self._thread is not None and self._thread.is_alive()
