"""WMI 工作线程服务：把 COM 调用放到专用线程，并给每次调用加超时保护。

对外只暴露异步接口，回调一律在 Qt 主线程（即 UI 线程）执行，
因此 UI 绝不会因为 WMI 卡住而无响应。
"""

import logging
import queue
import time
from typing import Any, Callable

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from .WmiControl import (
    WmiClient,
    WmiErrorKind,
    WmiReadResult,
    WmiWriteResult,
    initializeCom,
    uninitializeCom,
)

DEFAULT_TIMEOUT_MS: int = 5000
IDLE_QUEUE_TIMEOUT_SECONDS: float = 0.2
MAX_QUEUE_SIZE: int = 16
"""任务队列上限：WMI 持续卡死时不允许无限堆积请求"""


class WmiTask:
    """一次待执行的 WMI 调用。"""

    def __init__(self, requestId: int, action: str, value: int = 0) -> None:
        self.requestId: int = requestId
        """请求序号，用于结果与回调配对"""
        self.action: str = action
        """调用类型：read / write / thermal / version"""
        self.value: int = value
        """写操作的目标值"""
        self.isCancelled: bool = False
        """超时后置位：工作线程取出时直接跳过，不再执行已无意义的 COM 调用"""

    # 标记取消
    def cancel(self) -> None:
        """把任务标为已取消（线程安全：只是一个布尔赋值）。"""
        self.isCancelled = True

    # 在指定客户端上执行本任务
    def execute(self, client: WmiClient) -> WmiReadResult | WmiWriteResult:
        """在工作线程内执行，返回结果对象。"""
        if self.action == "read":
            return client.readSmartFanMode()
        if self.action == "write":
            return client.writeSmartFanMode(self.value)
        if self.action == "thermal":
            return client.readThermalMode()
        if self.action == "version":
            return client.readVersion()
        return WmiReadResult(
            value=None,
            errorKind=WmiErrorKind.ERROR,
            message=f"未知任务类型：{self.action}",
        )


class WmiWorker(QThread):
    """专用 WMI 工作线程：独占 COM 单元，串行执行队列里的任务。"""

    taskFinished = Signal(int, object)

    def __init__(self, logger: logging.Logger, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.logger: logging.Logger = logger
        """日志器"""
        self.taskQueue: queue.Queue[WmiTask | None] = queue.Queue(
            maxsize=MAX_QUEUE_SIZE
        )
        """有界任务队列，放入 None 表示结束；防止 WMI 卡死时请求无限堆积"""
        self._isStopping: bool = False
        """停止标志"""

    # 线程主体：初始化 COM，循环取任务执行，退出时反初始化
    def run(self) -> None:
        """线程入口，串行消费任务队列。"""
        # 步骤 1：在工作线程内初始化 COM，保证 COM 对象不跨线程使用
        initializeCom()
        client: WmiClient = WmiClient(self.logger)
        self.logger.debug("WMI 工作线程已启动")
        try:
            # 步骤 2：循环取任务，空转时用短超时以便响应停止信号
            while not self._isStopping:
                try:
                    task: WmiTask | None = self.taskQueue.get(
                        timeout=IDLE_QUEUE_TIMEOUT_SECONDS
                    )
                except queue.Empty:
                    continue
                if task is None:
                    break
                if task.isCancelled:
                    # 上层已按超时回调过，迟到执行没有任何意义，还白占 COM
                    self.logger.debug(
                        "跳过已取消的 WMI 任务 %s#%d", task.action, task.requestId
                    )
                    continue
                startedAt: float = time.monotonic()
                try:
                    result: WmiReadResult | WmiWriteResult = task.execute(client)
                except Exception as exc:  # noqa: BLE001 - 工作线程绝不能因异常退出
                    self.logger.error("WMI 任务异常：%s", exc)
                    result = WmiReadResult(
                        value=None,
                        errorKind=WmiErrorKind.ERROR,
                        message=f"WMI 任务异常：{exc}",
                    )
                elapsedMs: float = (time.monotonic() - startedAt) * 1000.0
                self.logger.debug(
                    "WMI 任务 %s#%d 完成，耗时 %.0fms", task.action, task.requestId, elapsedMs
                )
                # 步骤 3：把结果发回主线程，由 WmiService 路由到回调
                self.taskFinished.emit(task.requestId, result)
        finally:
            uninitializeCom()
            client.invalidate()
            self.logger.debug("WMI 工作线程已退出")

    # 请求线程退出
    def stop(self) -> None:
        """置停止标志并投递结束哨兵；队列满时先腾一个位置，绝不阻塞调用方。"""
        self._isStopping = True
        try:
            self.taskQueue.put_nowait(None)
        except queue.Full:
            try:
                self.taskQueue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.taskQueue.put_nowait(None)
            except queue.Full:
                pass

    # 投递一个任务
    def enqueue(self, task: WmiTask) -> bool:
        """把任务放进有界队列。

        Returns:
            True 表示入队成功；False 表示队列已满，调用方应立刻按失败回调。
        """
        try:
            self.taskQueue.put_nowait(task)
            return True
        except queue.Full:
            return False


class _PendingRequest:
    """记录一次未完成的请求及其超时定时器。"""

    def __init__(
        self,
        callback: Callable[[Any], None],
        timer: QTimer,
        action: str,
        task: WmiTask,
    ) -> None:
        self.callback: Callable[[Any], None] = callback
        """结果回调（主线程执行）"""
        self.timer: QTimer = timer
        """超时定时器"""
        self.action: str = action
        """调用类型，用于超时时构造对应类型的失败结果"""
        self.task: WmiTask = task
        """已投递的工作任务，超时时给它打取消标志"""


class WmiService(QObject):
    """对外提供非阻塞的 WMI 读写接口。

    属性：
        logger     日志器
        timeoutMs  单次调用超时（毫秒），超时按失败处理且不阻塞 UI
    """

    def __init__(
        self,
        logger: logging.Logger,
        timeoutMs: int = DEFAULT_TIMEOUT_MS,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.logger: logging.Logger = logger
        """日志器"""
        self.timeoutMs: int = timeoutMs
        """单次调用超时（毫秒）"""
        self._worker: WmiWorker | None = None
        """工作线程"""
        self._pending: dict[int, _PendingRequest] = {}
        """未完成的请求"""
        self._nextRequestId: int = 1
        """请求序号自增器"""
        self._activeReadId: int | None = None
        """正在进行的读请求序号，用于避免轮询堆积"""
        self._isShutdown: bool = False
        """是否已关闭"""

    # 启动工作线程
    def start(self) -> None:
        """创建并启动 WMI 工作线程。

        工作线程刻意不挂 parent：它的生命周期只由本对象与 shutdown() 控制，
        避免服务对象被析构时连带销毁仍在运行的 QThread（那会触发 Qt qFatal）。
        """
        if self._worker is not None:
            return
        self._worker = WmiWorker(self.logger)
        self._worker.taskFinished.connect(self._onTaskFinished)
        self._worker.start()
        self.logger.info("WMI 服务已启动（单次超时 %dms）", self.timeoutMs)

    # 是否可以再发起一个读请求
    def isReadIdle(self) -> bool:
        """当前没有进行中的读请求时返回 True。"""
        return self._activeReadId is None

    # 异步读取当前性能模式
    def readSmartFanModeAsync(self, callback: Callable[[WmiReadResult], None]) -> int | None:
        """发起一次非阻塞读取。

        Args:
            callback: 结果回调，在主线程执行；超时也会回调，errorKind=TIMEOUT。

        Returns:
            请求序号；服务未启动或已有读请求在飞时返回 None。
        """
        if self._worker is None or self._isShutdown:
            callback(
                WmiReadResult(
                    value=None,
                    errorKind=WmiErrorKind.UNAVAILABLE,
                    message="WMI 服务未启动",
                )
            )
            return None
        if self._activeReadId is not None:
            return None
        return self._submit("read", 0, callback)

    # 异步读取热管理模式（仅用于日志）
    def readThermalModeAsync(self, callback: Callable[[WmiReadResult], None]) -> int | None:
        """发起一次非阻塞的热模式读取。"""
        if self._worker is None or self._isShutdown:
            return None
        return self._submit("thermal", 0, callback)

    # 异步读取接口版本号（仅用于日志）
    def readVersionAsync(self, callback: Callable[[WmiReadResult], None]) -> int | None:
        """发起一次非阻塞的 GetVersion 读取。"""
        if self._worker is None or self._isShutdown:
            return None
        return self._submit("version", 0, callback)

    # 异步写入性能模式
    def writeSmartFanModeAsync(
        self, value: int, callback: Callable[[WmiWriteResult], None]
    ) -> int | None:
        """发起一次非阻塞写入。

        Args:
            value: 目标整数档位。
            callback: 结果回调，在主线程执行。

        Returns:
            请求序号；服务未启动时返回 None 并立即回调失败。
        """
        if self._worker is None or self._isShutdown:
            callback(
                WmiWriteResult(
                    isOk=False,
                    errorKind=WmiErrorKind.UNAVAILABLE,
                    message="WMI 服务未启动",
                )
            )
            return None
        return self._submit("write", value, callback)

    # 内部提交任务并挂超时定时器
    def _submit(self, action: str, value: int, callback: Callable[[Any], None]) -> int:
        """把任务交给工作线程，并登记超时定时器。"""
        requestId: int = self._nextRequestId
        self._nextRequestId += 1
        isRead: bool = action in ("read", "thermal")
        if isRead:
            self._activeReadId = requestId

        task: WmiTask = WmiTask(requestId, action, value)
        # 步骤 1：登记超时定时器，保证即使 COM 卡死也能在 timeoutMs 后返回
        timer: QTimer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(self.timeoutMs)
        timer.timeout.connect(lambda rid=requestId: self._onTimeout(rid))
        self._pending[requestId] = _PendingRequest(callback, timer, action, task)
        timer.start()

        # 步骤 2：投递到有界队列；满了就立刻按失败回调，不让它无限堆积
        if self._worker is None:
            self._onTimeout(requestId)
            return requestId
        if not self._worker.enqueue(task):
            self._onTimeout(requestId, "WMI 任务队列已满")
        return requestId

    # 处理工作线程回传的结果
    def _onTaskFinished(self, requestId: int, result: Any) -> None:
        """在主线程接收结果并触发回调。"""
        pending: _PendingRequest | None = self._pending.pop(requestId, None)
        if pending is None:
            # 已经因超时被清理，丢弃迟到结果
            self.logger.debug("忽略迟到的 WMI 结果 #%d", requestId)
            return
        pending.timer.stop()
        pending.timer.deleteLater()
        if self._activeReadId == requestId:
            self._activeReadId = None
        try:
            pending.callback(result)
        except Exception as exc:  # noqa: BLE001 - 回调异常不能影响轮询循环
            self.logger.error("WMI 回调异常：%s", exc)

    # 处理超时 / 队列溢出
    def _onTimeout(self, requestId: int, reason: str | None = None) -> None:
        """请求结束后清理 pending、取消底层任务并按失败回调。"""
        pending: _PendingRequest | None = self._pending.pop(requestId, None)
        if pending is None:
            return
        pending.timer.stop()
        pending.timer.deleteLater()
        if self._activeReadId == requestId:
            self._activeReadId = None
        # 关键：告诉工作线程别再执行这次已废弃的 COM 调用
        pending.task.cancel()
        reasonText: str = reason or f"WMI 调用超时（{self.timeoutMs}ms）"
        self.logger.warning("WMI 请求 #%d 结束：%s", requestId, reasonText)
        timeoutMessage: str = reasonText
        # 步骤 1：按请求类型构造对应失败结果，写请求回写结果、读请求回读结果
        timeoutResult: Any
        if pending.action == "write":
            timeoutResult = WmiWriteResult(
                isOk=False,
                errorKind=WmiErrorKind.TIMEOUT,
                message=timeoutMessage,
            )
        else:
            timeoutResult = WmiReadResult(
                value=None,
                errorKind=WmiErrorKind.TIMEOUT,
                message=timeoutMessage,
            )
        try:
            pending.callback(timeoutResult)
        except Exception as exc:  # noqa: BLE001
            self.logger.error("WMI 超时回调异常：%s", exc)

    # 关闭工作线程
    def shutdown(self) -> None:
        """停止工作线程并清理所有未完成请求。

        关键约束：绝不能在线程仍在运行时丢掉最后一个引用。
        QThread 在被析构时若线程还在跑，Qt 会 qFatal 让整个进程 abort（0xC0000409），
        所以这里做无限制 wait，直到工作线程真正结束再释放引用。
        """
        if self._isShutdown:
            return
        self._isShutdown = True
        for requestId, pending in list(self._pending.items()):
            pending.timer.stop()
            pending.timer.deleteLater()
            self._pending.pop(requestId, None)

        worker: WmiWorker | None = self._worker
        if worker is None:
            self.logger.info("WMI 服务已关闭")
            return

        # 步骤 1：置停止标志并投递结束哨兵，线程会在当前任务结束后退出
        worker.stop()
        startedAt: float = time.monotonic()

        # 步骤 2：无限制等待线程结束。正常的 WMI 调用会被 timeoutMs 兜住，
        #         真遇到 COM 内部卡死时宁可让退出慢一点，也不能让进程 abort。
        isFinished: bool = worker.wait()
        elapsedMs: float = (time.monotonic() - startedAt) * 1000.0
        if elapsedMs > float(self.timeoutMs):
            self.logger.warning(
                "WMI 工作线程退出耗时 %.0fms（超过单次超时 %dms），已安全收尾",
                elapsedMs,
                self.timeoutMs,
            )

        # 步骤 3：确认线程已结束才释放引用
        if isFinished and worker.isFinished():
            self._worker = None
        else:
            self.logger.error("WMI 工作线程未能结束，保留引用以避免析构崩溃")
        self.logger.info("WMI 服务已关闭")
