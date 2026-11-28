"""WmiService 生命周期回归测试：线程必须被安全 join，不得在运行中丢引用。

背景（QA 复现）：旧实现在 `wait(3000)` 超时后把 `self._worker = None`，
若 WMI 调用仍卡在工作线程里，Python 侧的 QThread 包装对象会被回收，
Qt 检测到"QThread 在运行中被析构"直接 qFatal，进程以 0xC0000409 退出。
本文件用会长时间阻塞的假客户端把这条路径固化成断言。

铁律：全部使用 mock 客户端，绝不调用真实 WMI，更不会碰 SetSmartFanMode。
"""

import logging
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from core.WmiControl import WmiErrorKind, WmiReadResult, WmiWriteResult  # noqa: E402
from core.WmiService import WmiService  # noqa: E402

# 假客户端每次调用阻塞的秒数：要明显大于超时时间，才能制造"超时已回调但线程还在跑"
FAKE_DELAY_SECONDS: float = 1.5
SERVICE_TIMEOUT_MS: int = 200


# 构造一个不输出内容的测试日志器
def buildQuietLogger(name: str = "LegionRingLifecycleTest") -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


# 惰性创建 QApplication，供 QThread 与信号使用
def ensureQtApp():
    """返回（必要时创建）唯一的 QApplication 实例。"""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


# 在指定毫秒数内驱动 Qt 事件循环
def spinEventLoop(milliseconds: int) -> None:
    """阻塞式跑一段事件循环，用于让超时定时器与跨线程信号落地。"""
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


class BlockingClient:
    """模拟 COM 调用卡死的 WmiClient 替身。"""

    def __init__(self, logger: logging.Logger, delaySeconds: float = FAKE_DELAY_SECONDS) -> None:
        self.logger: logging.Logger = logger
        """日志器（与真实客户端保持同样的构造签名）"""
        self.delaySeconds: float = delaySeconds
        """每次调用阻塞的秒数"""
        self.enteredRead: threading.Event = threading.Event()
        """已进入读调用（用于确认线程确实在工作）"""

    def readSmartFanMode(self) -> WmiReadResult:
        """阻塞一段时间后返回成功结果。"""
        self.enteredRead.set()
        time.sleep(self.delaySeconds)
        return WmiReadResult(value=2, errorKind=WmiErrorKind.OK)

    def readThermalMode(self) -> WmiReadResult:
        """返回固定值。"""
        return WmiReadResult(value=2, errorKind=WmiErrorKind.OK)

    def readVersion(self) -> WmiReadResult:
        """返回固定值。"""
        return WmiReadResult(value=17, errorKind=WmiErrorKind.OK)

    def writeSmartFanMode(self, value: int) -> WmiWriteResult:
        """阻塞一段时间后返回成功结果（不写真实设备）。"""
        del value
        time.sleep(self.delaySeconds)
        return WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK)

    def invalidate(self) -> None:
        """与真实客户端保持同样的接口。"""


class TestWmiServiceShutdown(unittest.TestCase):
    """shutdown() 必须在工作线程真正结束后才释放引用。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.logger: logging.Logger = buildQuietLogger()
        self.services: list[WmiService] = []

    def tearDown(self) -> None:
        for service in self.services:
            service.shutdown()
        self.services = []

    def buildService(self, timeoutMs: int = SERVICE_TIMEOUT_MS) -> WmiService:
        """构造并启动一个服务，登记到 tearDown 清理列表。"""
        service: WmiService = WmiService(self.logger, timeoutMs)
        service.start()
        self.services.append(service)
        return service

    def testShutdownWaitsForInFlightCallInsteadOfDroppingReference(self) -> None:
        """超时已回调但线程仍在 sleep 时，shutdown 要等它结束，不能丢引用。

        这条用例的进程能继续跑到断言之后，本身就证明没有触发 Qt 的
        "QThread destroyed while running" abort。
        """
        with mock.patch("core.WmiService.WmiClient", BlockingClient):
            service: WmiService = self.buildService()
            received: list[WmiReadResult] = []
            service.readSmartFanModeAsync(received.append)

            # 步骤 1：等到超时回调触发（200ms 超时 < 1.5s 阻塞），此时线程还在 sleep
            spinEventLoop(400)
            self.assertEqual(len(received), 1, "超时回调未触发")
            self.assertIs(received[0].errorKind, WmiErrorKind.TIMEOUT)

            worker = service._worker
            self.assertIsNotNone(worker, "start() 后应有工作线程引用")
            self.assertTrue(worker.isRunning(), "此时工作线程应仍在运行（未结束的 COM 调用）")

            # 步骤 2：关闭服务，必须等线程退出
            service.shutdown()
            self.services.remove(service)

            self.assertFalse(worker.isRunning(), "shutdown 返回后工作线程仍在运行")
            self.assertTrue(worker.isFinished(), "shutdown 返回后工作线程未正常结束")
            self.assertIsNone(service._worker, "线程结束后应释放引用")

    def testShutdownIsIdempotent(self) -> None:
        """重复调用 shutdown 不应抛异常，也不影响已释放的状态。"""
        service: WmiService = self.buildService()
        spinEventLoop(100)
        service.shutdown()
        service.shutdown()
        self.assertIsNone(service._worker)

    def testShutdownWithoutStartIsSafe(self) -> None:
        """未 start 就 shutdown 不应抛异常。"""
        service: WmiService = WmiService(self.logger, SERVICE_TIMEOUT_MS)
        service.shutdown()
        self.assertIsNone(service._worker)

    def testReadAfterShutdownReturnsUnavailable(self) -> None:
        """shutdown 之后再读应立即回调 UNAVAILABLE，不再入队。"""
        service: WmiService = self.buildService()
        spinEventLoop(100)
        service.shutdown()
        received: list[WmiReadResult] = []
        requestId = service.readSmartFanModeAsync(received.append)
        self.assertIsNone(requestId)
        self.assertEqual(len(received), 1)
        self.assertIs(received[0].errorKind, WmiErrorKind.UNAVAILABLE)

    def testWorkerHasNoQtParent(self) -> None:
        """工作线程不挂 parent，避免服务析构时连带销毁运行中的线程。"""
        service: WmiService = self.buildService()
        spinEventLoop(100)
        worker = service._worker
        self.assertIsNotNone(worker)
        self.assertIsNone(worker.parent(), "工作线程不应有 Qt 父对象")


class TestWmiQueueBounds(unittest.TestCase):
    """1.3.1 加固：有界队列 + 超时取消底层任务，防止 WMI 卡死时无限堆积。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingQueueBounds")

    def testQueueIsBounded(self) -> None:
        """任务队列必须有上限，不能是默认的无界 Queue。"""
        from core.WmiService import MAX_QUEUE_SIZE, WmiWorker

        worker = WmiWorker(self.logger)
        self.assertGreater(MAX_QUEUE_SIZE, 0)
        self.assertEqual(worker.taskQueue.maxsize, MAX_QUEUE_SIZE)

    def testEnqueueReturnsFalseWhenFull(self) -> None:
        """队列满时 enqueue 返回 False，由调用方立刻按失败回调。"""
        from core.WmiService import MAX_QUEUE_SIZE, WmiTask, WmiWorker

        worker = WmiWorker(self.logger)
        for index in range(MAX_QUEUE_SIZE):
            self.assertTrue(worker.enqueue(WmiTask(index, "read")))
        self.assertFalse(worker.enqueue(WmiTask(999, "read")))

    def testStopDoesNotBlockWhenQueueFull(self) -> None:
        """满队列下 stop() 必须先腾位再投哨兵，绝不阻塞调用方。"""
        import queue

        from core.WmiService import MAX_QUEUE_SIZE, WmiTask, WmiWorker

        worker = WmiWorker(self.logger)
        for index in range(MAX_QUEUE_SIZE):
            worker.enqueue(WmiTask(index, "read"))
        worker.stop()
        self.assertTrue(worker._isStopping)
        # 队列仍是满的（腾出 1 个位置后又放进哨兵），但必须含结束哨兵 None，
        # 否则工作线程永远取不到结束信号、shutdown 会被卡住。
        drained: list = []
        while True:
            try:
                drained.append(worker.taskQueue.get_nowait())
            except queue.Empty:
                break
        self.assertEqual(len(drained), MAX_QUEUE_SIZE)
        self.assertIn(None, drained, "满队列下 stop 没能投递结束哨兵")

    def testCancelMarksTaskSkippable(self) -> None:
        """cancel() 置位后，工作线程取出任务会直接跳过。"""
        from core.WmiService import WmiTask

        task = WmiTask(1, "write", 224)
        self.assertFalse(task.isCancelled)
        task.cancel()
        self.assertTrue(task.isCancelled)

    def testTimeoutCancelsUnderlyingTask(self) -> None:
        """超时回调触发后，底层 WmiTask 必须被打上取消标志，别再白跑一次 COM。"""
        ensureQtApp()
        service = WmiService(self.logger, timeoutMs=50)
        fakeWorker = mock.MagicMock()
        fakeWorker.enqueue.return_value = True
        service._worker = fakeWorker  # 不启动真实线程，只验证超时链路
        received: list[WmiReadResult] = []

        service.readSmartFanModeAsync(received.append)
        task = service._pending[1].task
        self.assertFalse(task.isCancelled)
        spinEventLoop(150)

        self.assertEqual(len(received), 1)
        self.assertIs(received[0].errorKind, WmiErrorKind.TIMEOUT)
        self.assertTrue(task.isCancelled, "超时后底层任务没被取消")
        self.assertEqual(service._pending, {}, "超时后 pending 应被清理")


if __name__ == "__main__":
    unittest.main()
