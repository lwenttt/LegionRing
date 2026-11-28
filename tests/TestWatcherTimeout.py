"""事件订阅的超时判定与可用性回调回归测试。

覆盖 1.0.3 修掉的两个问题：
1. `com_error` 的真实错误码在 `excepinfo[5]`，只看 `args[0]` 会把每次正常超时判成中断；
2. 订阅线程退出时必须回报「不可用」，否则轮询会永久停在兜底间隔上。
"""

import logging
import time
import unittest
from typing import Any

import pythoncom
from PySide6.QtWidgets import QApplication

from core.WmiWatcher import (
    SAFETY_POLL_INTERVAL_MS,
    TIMEOUT_HRESULTS,
    WmiEventWatcher,
)

DISP_E_EXCEPTION: int = -2147352567
"""pywin32 把 WMI 错误统一包成这个通用 hr（0x80020009）"""

WBEM_E_TIMED_OUT: int = -2147209215
"""真正的超时码 0x80043001，藏在 excepinfo[5] 里"""


# 把无符号 32 位错误码转成 pywin32 实际返回的有符号整数
def toSigned(code: int) -> int:
    """0x80043001 → -2147209215 这类转换，避免手写十进制出错。"""
    return code - 0x100000000 if code > 0x7FFFFFFF else code


# 构造与 pywin32 完全同构的 com_error
def makeComError(scode: int, description: str = "已超时") -> Exception:
    """按实际观测到的结构构造 com_error：args[0] 是通用包装，scode 在 excepinfo[5]。"""
    return pythoncom.com_error(
        DISP_E_EXCEPTION,
        "发生意外。",
        (0, "SWbemEventSource", description, None, 0, scode),
        None,
    )


class FakeEvent:
    """带模式值的事件对象。"""

    def __init__(self, value: int) -> None:
        self.Data = value


class ScriptedSource:
    """按脚本产出 NextEvent 结果的假事件源。

    script 里放异常（抛出）或事件对象（返回）。脚本用完后一直返回超时，
    模拟「订阅建立但长期没有事件」的真实情况。
    """

    def __init__(self, script: list[Any]) -> None:
        self.script: list[Any] = list(script)
        """尚未消费的脚本项"""
        self.calls: int = 0
        """NextEvent 被调用次数"""

    def NextEvent(self, timeoutMs: int) -> Any:  # noqa: N802 - 保持 pywin32 命名
        """消费一项脚本；用完后按超时处理。"""
        del timeoutMs
        self.calls += 1
        if not self.script:
            # 让出 CPU，避免测试里空转打满
            time.sleep(0.01)
            raise makeComError(WBEM_E_TIMED_OUT)
        item: Any = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class FakeSession:
    """只提供 ExecNotificationQuery 的假会话。"""

    def __init__(self, source: ScriptedSource) -> None:
        self.source: ScriptedSource = source
        """事件源"""

    def ExecNotificationQuery(self, query: str) -> ScriptedSource:  # noqa: N802
        """返回事件源。"""
        del query
        return self.source


# 惰性创建 QApplication（跨线程信号需要事件循环派发）
def ensureQtApp() -> QApplication:
    """返回（必要时创建）唯一的 QApplication。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# 把待派发的 Qt 信号处理掉，直到条件满足或超时
def pumpUntil(predicate: Any, timeout: float = 3.0) -> bool:
    """在超时时间内反复 processEvents，等待条件成立。"""
    deadline: float = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    QApplication.processEvents()
    return bool(predicate())


def buildLogger() -> logging.Logger:
    """不向 stderr 输出的日志器。"""
    logger: logging.Logger = logging.getLogger("LegionRingWatcherTimeout")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    return logger


class TestTimeoutDetection(unittest.TestCase):
    """超时判定本身（纯函数，不需要事件循环）。"""

    def setUp(self) -> None:
        self.watcher: WmiEventWatcher = WmiEventWatcher(buildLogger(), sessionFactory=lambda: None)

    def testTimeoutCodeInExcepInfo(self) -> None:
        """excepinfo[5]=0x80043001 必须判为超时（这是 1.0.3 之前的漏判点）。"""
        self.assertTrue(self.watcher.isTimeoutError(makeComError(WBEM_E_TIMED_OUT)))

    def testSecondKnownTimeoutCode(self) -> None:
        """0x80041009 也是已知超时码。"""
        self.assertTrue(self.watcher.isTimeoutError(makeComError(toSigned(0x80041009))))

    def testGenericExceptionIsNotTimeout(self) -> None:
        """真正的失败码（拒绝访问）不能被当成超时。"""
        self.assertFalse(self.watcher.isTimeoutError(makeComError(toSigned(0x80041005), "拒绝访问")))

    def testPlainRuntimeErrorIsNotTimeout(self) -> None:
        """普通异常不是超时。"""
        self.assertFalse(self.watcher.isTimeoutError(RuntimeError("拒绝访问")))

    def testHresultFallback(self) -> None:
        """没有 excepinfo 时退回读 hresult。"""
        error: Exception = RuntimeError("timeout")
        error.hresult = TIMEOUT_HRESULTS[0]  # type: ignore[attr-defined]
        self.assertTrue(self.watcher.isTimeoutError(error))

    def testArgsFallback(self) -> None:
        """只有 args 里的整数时也能识别。"""
        error: Exception = RuntimeError("timeout")
        error.args = (TIMEOUT_HRESULTS[0],)  # type: ignore[assignment]
        self.assertTrue(self.watcher.isTimeoutError(error))

    def testCollectErrorCodesPrefersExcepInfo(self) -> None:
        """错误码收集顺序：excepinfo 的真实码排在最前。"""
        codes: list[int] = self.watcher.collectErrorCodes(makeComError(WBEM_E_TIMED_OUT))
        self.assertEqual(codes[0], WBEM_E_TIMED_OUT)


class TestSubscriptionLifecycle(unittest.TestCase):
    """订阅线程的可用性回调语义。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildLogger()
        self.events: list[tuple[bool, str]] = []
        """收到的 availabilityChanged 记录"""
        self.modes: list[Any] = []
        """收到的 modeChanged 记录"""

    def buildWatcher(self, script: list[Any]) -> tuple[WmiEventWatcher, ScriptedSource]:
        """装配一个使用脚本化事件源的订阅器。"""
        source: ScriptedSource = ScriptedSource(script)
        watcher: WmiEventWatcher = WmiEventWatcher(
            self.logger,
            sessionFactory=lambda: FakeSession(source),
            retryLimit=1,
            retryDelaySeconds=0.0,
        )
        watcher.availabilityChanged.connect(lambda ok, reason: self.events.append((ok, reason)))
        watcher.modeChanged.connect(self.modes.append)
        return watcher, source

    def testAvailableReportedImmediately(self) -> None:
        """订阅建好后立刻报可用，不等到中断才报。"""
        watcher, source = self.buildWatcher([])
        watcher.start()
        try:
            self.assertTrue(pumpUntil(lambda: bool(self.events)), "没有报可用性")
            self.assertTrue(self.events[0][0], f"建立成功却报了不可用：{self.events}")
            self.assertEqual(self.events[0][1], "", "可用时原因应为空")
            self.assertGreater(source.calls, 0, "订阅建立后没有开始消费事件")
        finally:
            watcher.stop()

    def testTimeoutsDoNotKillSubscription(self) -> None:
        """连续超时属于正常等待，不能判成中断、不能报不可用。"""
        watcher, source = self.buildWatcher([makeComError(WBEM_E_TIMED_OUT)] * 5)
        watcher.start()
        try:
            self.assertTrue(pumpUntil(lambda: source.calls >= 6), "超时后没有继续等待")
            # 信号是队列投递，满负载时可能比第 6 次 NextEvent 晚到秒级
            # （2026-11-10 实测插桩确认：先到 calls>=6、后到信号是正常时序），
            # 必须先把信号泵到手再数条数——本用例考察的是"没有误报不可用"
            self.assertTrue(
                pumpUntil(lambda: bool(self.events), timeout=5.0), "可用性上报迟迟未送达"
            )
            self.assertEqual(len(self.events), 1, f"超时被误判成中断：{self.events}")
            self.assertTrue(self.events[0][0], "误报了不可用")
            self.assertTrue(watcher.isRunning(), "超时后订阅线程不应退出")
        finally:
            watcher.stop()

    def testRealFailureReportsUnavailable(self) -> None:
        """真中断后必须报不可用，让上层回落到 1 秒轮询。"""
        watcher, _ = self.buildWatcher([makeComError(-2147217405, "拒绝访问")])
        watcher.start()
        try:
            self.assertTrue(pumpUntil(lambda: len(self.events) >= 2), f"只收到 {self.events}")
            self.assertTrue(self.events[0][0], "第一条应是可用")
            self.assertFalse(self.events[-1][0], "中断后没有报不可用")
            self.assertIn("拒绝访问", self.events[-1][1])
        finally:
            watcher.stop()

    def testEventValueForwarded(self) -> None:
        """事件带值时要原样转发给上层。"""
        watcher, _ = self.buildWatcher([FakeEvent(3)])
        watcher.start()
        try:
            self.assertTrue(pumpUntil(lambda: bool(self.modes)), "没有转发事件值")
            self.assertEqual(self.modes[0], 3)
        finally:
            watcher.stop()

    def testStopExitsThread(self) -> None:
        """stop() 后线程必须退出，且不再报不可用。"""
        watcher, _ = self.buildWatcher([])
        watcher.start()
        self.assertTrue(pumpUntil(lambda: bool(self.events)))
        self.assertTrue(watcher.stop(), "stop 超时")
        self.assertFalse(watcher.isRunning(), "线程仍在跑")
        self.assertEqual(len(self.events), 1, "正常停止不应报不可用")

    def testSafetyPollIntervalIsSixtySeconds(self) -> None:
        """兜底轮询取 60 秒：手动切档不走轮询，轮询只兜外部改模式，轻量优先。"""
        self.assertEqual(SAFETY_POLL_INTERVAL_MS, 60000)


if __name__ == "__main__":
    unittest.main()
