"""第八轮：开机 warm-up（P0）与事件订阅同步机制（P1）的单元测试。

P0 关注「开机时任务栏/WMI 还没就绪」的自适应等待：
    - 两个条件都就绪立刻结束；上限 15 秒；
    - warm-up 期间不显示圆环、不弹提示、不写 WARNING。
P1 关注「模式不变时进程不醒」的事件订阅，以及不可用时回退轮询：
    - 订阅可用 → 60 秒安全轮询；不可用 → 1 秒轮询 + 一条 WARNING；
    - 事件到达即刷新；线程 2 秒内可停；手动切档仍走 250ms 回读确认。

铁律：全部 mock，不碰真实 WMI 写入，不写 4，不建计划任务，不写注册表。
"""

import logging
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.Config import RingConfig  # noqa: E402
from core.ModeModel import RingMode  # noqa: E402
from core.WmiControl import WmiErrorKind, WmiReadResult, WmiWriteResult  # noqa: E402
from core.WmiWatcher import WmiEventWatcher  # noqa: E402


# 构造一个不输出内容的日志器
def buildQuietLogger(name: str) -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


# 惰性创建 QApplication
def ensureQtApp():
    """返回（必要时创建）唯一的 QApplication。"""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class FakeWmiService:
    """假 WmiService：读请求由测试手动回填结果。"""

    def __init__(self, logger: logging.Logger, timeoutMs: int = 5000, parent=None) -> None:
        del timeoutMs, parent
        self.logger: logging.Logger = logger
        """日志器"""
        self.readCallbacks: list = []
        """待回填的读回调"""
        self.writeCallbacks: list = []
        """待回填的写回调"""
        self.writeCalls: list[int] = []
        """写入值列表"""
        self.shutdownCalls: int = 0
        """shutdown 次数"""

    def start(self) -> None:
        """无需启动。"""

    def isReadIdle(self) -> bool:
        """默认空闲。"""
        return True

    def readSmartFanModeAsync(self, callback):
        """记录读回调，不自动回填。"""
        self.readCallbacks.append(callback)
        return len(self.readCallbacks)

    def readThermalModeAsync(self, callback):
        """空实现。"""
        return 1

    def readVersionAsync(self, callback):
        """空实现。"""
        return 1

    def writeSmartFanModeAsync(self, value, callback):
        """记录写入并保存回调。"""
        self.writeCalls.append(int(value))
        self.writeCallbacks.append(callback)
        return len(self.writeCalls)

    def respondReads(self, result: WmiReadResult) -> None:
        """回填所有待处理的读请求。"""
        callbacks = list(self.readCallbacks)
        self.readCallbacks.clear()
        for callback in callbacks:
            callback(result)

    def respondWrites(self, result: WmiWriteResult) -> None:
        """回填所有待处理的写请求。"""
        callbacks = list(self.writeCallbacks)
        self.writeCallbacks.clear()
        for callback in callbacks:
            callback(result)

    def shutdown(self) -> None:
        """记录关闭次数。"""
        self.shutdownCalls += 1


class FakeWatcher(QObject):
    """假事件订阅器：与真实现暴露同样的两个信号。"""

    modeChanged = Signal(object)
    availabilityChanged = Signal(bool, str)

    def __init__(self, logger: logging.Logger | None = None) -> None:
        super().__init__(None)
        self.logger: logging.Logger | None = logger
        """日志器（与真实构造签名兼容）"""
        self.startCalls: int = 0
        """start 调用次数"""
        self.stopCalls: int = 0
        """stop 调用次数"""

    def start(self) -> bool:
        """记录启动。"""
        self.startCalls += 1
        return True

    def stop(self) -> bool:
        """记录停止。"""
        self.stopCalls += 1
        return True


class TestWarmup(unittest.TestCase):
    """P0：开机自适应等待。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingWarmup")
        self.toasts: list[str] = []
        self.taskbarResults: list = []
        self.app, self.fakeWmi, self.watcher = self.buildApp()

    def tearDown(self) -> None:
        self.app.isQuitting = True
        self.app.warmupTimer.stop()
        self.tempDir.cleanup()

    def buildApp(self):
        """装配控制器，并把窗口操作与任务栏探测都换成可控替身。"""
        import core.LegionRingApp as appModule

        config: RingConfig = RingConfig(Path(self.tempDir.name) / "config.json", self.logger)
        config.load()
        watcher = FakeWatcher(self.logger)
        patches = [
            mock.patch.object(appModule, "WmiService", FakeWmiService),
            mock.patch.object(appModule, "readPrimaryTaskbarRectPhysical", side_effect=self.fakeTaskbar),
            mock.patch.object(appModule.QApplication, "instance", return_value=mock.MagicMock()),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        controller = appModule.LegionRingApp(
            self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py", watcher=watcher
        )
        controller.toastWindow.showMessage = lambda text, *args, **kwargs: self.toasts.append(text)
        # 窗口操作换成替身：既不真的弹窗，也能断言 show 的时机
        controller.ringWidget.show = mock.MagicMock()
        controller.ringWidget.applyNativeStyle = mock.MagicMock()
        controller.reposition = mock.MagicMock()
        return controller, controller.wmiService, watcher

    def fakeTaskbar(self, *args, **kwargs):
        """按预设序列返回任务栏矩形。"""
        if self.taskbarResults:
            return self.taskbarResults.pop(0)
        return self.taskbarResults[-1] if self.taskbarResults else (0, 1080, 1920, 1152)

    def readyRect(self) -> tuple[int, int, int, int]:
        """一个有效的任务栏矩形。"""
        return (0, 1080, 1920, 1152)

    def testWarmupWaitsForTaskbarThenCompletes(self) -> None:
        """任务栏前 3 次未就绪、第 4 次就绪：窗口只在就绪后 show，warm-up 期间零提示。"""
        self.taskbarResults = [None, None, None, self.readyRect()]
        self.app.start()

        # 第一次 tick 已执行（任务栏未就绪），此刻必须还没 show、也没有提示
        self.assertFalse(self.app.ringWidget.show.called, "warm-up 期间不该显示圆环")
        self.assertEqual(self.toasts, [], "warm-up 期间不该弹任何提示")

        # WMI 就绪，但任务栏还没好 → 不应结束
        self.fakeWmi.respondReads(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        self.assertTrue(self.app.isWarmingUp, "任务栏未就绪就提前结束了")
        self.assertFalse(self.app.ringWidget.show.called)

        # 第二、三次 tick：仍未就绪
        self.app.warmupTick()
        self.app.warmupTick()
        self.assertTrue(self.app.isWarmingUp)

        # 第四次 tick：任务栏就绪 → 立刻结束
        self.app.warmupTick()
        self.assertFalse(self.app.isWarmingUp)
        self.assertTrue(self.app.ringWidget.show.called, "就绪后没有显示圆环")
        self.assertEqual(self.app.warmupAttempts, 4, "检查次数不对")
        self.assertEqual(self.toasts, [], "整个 warm-up 不该有任何提示")

    def testWarmupEndsImmediatelyWhenBothReady(self) -> None:
        """首次检查两个条件就绪 → warm-up 只跑一轮。"""
        self.taskbarResults = [self.readyRect()]
        self.app.start()
        self.fakeWmi.respondReads(WmiReadResult(value=3, errorKind=WmiErrorKind.OK))

        self.assertFalse(self.app.isWarmingUp, "两个条件都就绪却没有立刻结束")
        self.assertEqual(self.app.warmupAttempts, 1, "warm-up 不应该跑多轮")
        self.assertTrue(self.app.ringWidget.show.called)
        self.assertIs(self.app.currentMode, RingMode.PERFORMANCE, "首次读到的模式没有落地")
        self.assertEqual(self.app.warmupValue, 3)

    def testWarmupCapsAtFifteenSeconds(self) -> None:
        """任务栏与 WMI 永不就绪 → 到 15 秒上限仍启动，且只弹一次提示。"""
        self.taskbarResults = [None]
        self.app.start()
        self.assertTrue(self.app.isWarmingUp)

        # 把起始时刻往前推 16 秒，模拟到达上限
        self.app.warmupStartedAt -= 16.0
        self.fakeWmi.respondReads(
            WmiReadResult(value=None, errorKind=WmiErrorKind.ERROR, message="LZService 未就绪")
        )
        self.app.warmupTick()

        self.assertFalse(self.app.isWarmingUp, "超过 15 秒仍未结束")
        self.assertTrue(self.app.ringWidget.show.called, "超时后也必须启动（显示灰色圆环）")

        # 超时后按真实状态弹一次提示：第一次读失败 → 1 条
        self.fakeWmi.respondReads(
            WmiReadResult(value=None, errorKind=WmiErrorKind.ERROR, message="LZService 未就绪")
        )
        failureToasts = [text for text in self.toasts if "读取性能模式失败" in text]
        self.assertEqual(len(failureToasts), 1, f"提示条数量不对：{self.toasts}")

    def testNoWarningDuringWarmup(self) -> None:
        """warm-up 期间不得出现 WARNING 级别的日志。"""
        self.taskbarResults = [None, None]
        with self.assertNoLogs(self.logger, level="WARNING"):
            self.app.start()
            self.fakeWmi.respondReads(
                WmiReadResult(value=None, errorKind=WmiErrorKind.ERROR, message="未就绪")
            )
            self.app.warmupTick()
        self.assertTrue(self.app.isWarmingUp)

    def testWarmupEndsEarlyWhenPermissionDenied(self) -> None:
        """权限不足时继续等也不会就绪 → 立刻结束 warm-up，不让用户干等 15 秒。"""
        self.taskbarResults = [self.readyRect()]
        self.app.start()
        self.assertTrue(self.app.isWarmingUp)

        self.fakeWmi.respondReads(
            WmiReadResult(value=None, errorKind=WmiErrorKind.DENIED, message="拒绝访问")
        )

        self.assertFalse(self.app.isWarmingUp, "权限不足却没有提前结束")
        self.assertTrue(self.app.ringWidget.show.called)
        self.assertEqual(self.app.status.value, "denied", "没有进入灰环状态")

    def testWarmupLogsSummaryWithElapsed(self) -> None:
        """warm-up 结束要有一条可复盘的 INFO：耗时 + 任务栏/WMI 状态。"""
        self.taskbarResults = [self.readyRect()]
        with self.assertLogs(self.logger, level="INFO") as captured:
            self.app.start()
            self.fakeWmi.respondReads(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
        joined: str = "\n".join(captured.output)
        self.assertIn("warm-up 结束", joined)
        self.assertIn("任务栏=就绪", joined)
        self.assertIn("WMI=就绪", joined)
        self.assertIn("原始值 1", joined)


class TestSyncMechanism(unittest.TestCase):
    """P1：事件订阅优先，轮询兜底。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingSync")
        self.app, self.fakeWmi, self.watcher = self.buildApp()

    def tearDown(self) -> None:
        self.app.isQuitting = True
        self.app.pollTimer.stop()
        self.tempDir.cleanup()

    def buildApp(self):
        """装配控制器（不起 warm-up，直接测同步机制）。"""
        import core.LegionRingApp as appModule

        config: RingConfig = RingConfig(Path(self.tempDir.name) / "config.json", self.logger)
        config.load()
        watcher = FakeWatcher(self.logger)
        with mock.patch.object(appModule, "WmiService", FakeWmiService):
            controller = appModule.LegionRingApp(
                self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py", watcher=watcher
            )
        controller.toastWindow.showMessage = lambda *args, **kwargs: None
        return controller, controller.wmiService, watcher

    def testEventSubscriptionUsedWhenAvailable(self) -> None:
        """订阅可用 → 同步机制=事件订阅，轮询降到 60 秒兜底。"""
        self.app.startSync()
        self.assertEqual(self.watcher.startCalls, 1, "没有尝试建立事件订阅")
        self.assertEqual(self.app.pollTimer.interval(), 1000, "建立期间应先用 1 秒轮询")

        self.watcher.availabilityChanged.emit(True, "")
        self.assertEqual(self.app.syncMechanism, "事件订阅")
        self.assertEqual(self.app.pollTimer.interval(), 60000, "兜底轮询不是 60 秒")
        self.assertIn("事件订阅", self.app.describeSyncMechanism())
        self.assertIn("60s", self.app.describeSyncMechanism())

    def testFallsBackToPollingWhenEventQueryFails(self) -> None:
        """订阅不可用 → 保持 1 秒轮询，且 WARNING 只记一次。"""
        self.app.startSync()
        with self.assertLogs(self.logger, level="WARNING") as captured:
            self.watcher.availabilityChanged.emit(False, "ExecNotificationQuery 失败")
            self.watcher.availabilityChanged.emit(False, "ExecNotificationQuery 失败")

        self.assertEqual(self.app.syncMechanism, "轮询")
        self.assertEqual(self.app.pollTimer.interval(), 1000)
        warnings = [line for line in captured.output if "事件订阅不可用" in line]
        self.assertEqual(len(warnings), 1, f"降级 WARNING 应只记一次：{captured.output}")
        self.assertIn("轮询（1s）", self.app.describeSyncMechanism())

    def testEventArrivalUpdatesMode(self) -> None:
        """事件到达 → 主线程模式与圆环颜色立刻更新。"""
        self.app.startSync()
        self.watcher.availabilityChanged.emit(True, "")
        self.watcher.modeChanged.emit(3)

        self.assertEqual(self.app.status.value, "ready")
        self.assertIs(self.app.currentMode, RingMode.PERFORMANCE)
        self.assertIs(self.app.ringWidget.currentMode, RingMode.PERFORMANCE, "圆环颜色没跟上")

    def testEventWithoutValueTriggersOneRead(self) -> None:
        """事件解析不出值 → 主动读一次（而不是丢掉这次变化）。"""
        self.app.startSync()
        self.watcher.modeChanged.emit(None)
        self.assertEqual(len(self.fakeWmi.readCallbacks), 1, "没有主动读取")
        self.fakeWmi.respondReads(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
        self.assertIs(self.app.currentMode, RingMode.QUIET)

    def testManualSwitchStillUsesReadBackConfirmation(self) -> None:
        """手动切档仍走「写入 → 250ms 回读确认」，不依赖事件。"""
        import core.LegionRingApp as appModule

        self.app.startSync()
        self.app.onReadResult(WmiReadResult(value=1, errorKind=WmiErrorKind.OK))
        scheduled: list[int] = []
        with mock.patch.object(
            appModule.QTimer, "singleShot", side_effect=lambda ms, fn: scheduled.append(ms)
        ):
            self.app.cycleMode()
            self.assertEqual(self.fakeWmi.writeCalls, [2], "没有下发写入")
            self.fakeWmi.respondWrites(WmiWriteResult(isOk=True, errorKind=WmiErrorKind.OK))

        self.assertIn(250, scheduled, f"没有安排 250ms 回读确认：{scheduled}")
        readCountBefore: int = len(self.fakeWmi.readCallbacks)
        self.app.confirmAfterWrite()
        self.assertEqual(
            len(self.fakeWmi.readCallbacks), readCountBefore + 1, "回读确认没有发起读取"
        )


class TestWatcherThread(unittest.TestCase):
    """真 WmiEventWatcher 的线程生命周期（用假会话，不碰真 WMI）。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingWatcher")

    def testWatcherThreadStopsWithinTwoSeconds(self) -> None:
        """shutdown 后订阅线程必须在 2 秒内退出，不留僵尸线程。"""
        stopEvent = mock.MagicMock()

        class SlowNextEvent:
            """NextEvent 每次阻塞 0.5 秒，模拟真实订阅循环。"""

            def NextEvent(self, timeoutMs):  # noqa: N802 - 模拟 COM 方法名
                time.sleep(0.5)
                return None

        class FakeSession:
            """假 WMI 会话。"""

            def ExecNotificationQuery(self, query):  # noqa: N802
                del query
                return SlowNextEvent()

        watcher = WmiEventWatcher(
            self.logger,
            sessionFactory=lambda: FakeSession(),
            retryDelaySeconds=0.01,
            nextEventTimeoutMs=200,
        )
        watcher.start()
        deadline: float = time.monotonic() + 3.0
        while not watcher.isAvailable and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(watcher.isAvailable, "订阅没有建立成功")

        startedAt: float = time.monotonic()
        isStopped: bool = watcher.stop()
        elapsed: float = time.monotonic() - startedAt

        self.assertTrue(isStopped, "stop() 报告线程未退出")
        self.assertFalse(watcher.isRunning(), "线程仍在跑（僵尸）")
        self.assertLess(elapsed, 2.0, f"停止耗时 {elapsed:.2f}s，超过 2 秒")
        del stopEvent

    def testWatcherReportsUnavailableAfterRetries(self) -> None:
        """订阅连续失败 → 重试耗尽后报告不可用（供上层降级）。"""

        class BrokenSession:
            """ExecNotificationQuery 总是抛异常。"""

            def ExecNotificationQuery(self, query):  # noqa: N802
                raise RuntimeError("拒绝访问")

        watcher = WmiEventWatcher(
            self.logger,
            sessionFactory=lambda: BrokenSession(),
            retryLimit=3,
            retryDelaySeconds=0.01,
        )
        results: list[tuple[bool, str]] = []
        watcher.availabilityChanged.connect(lambda ok, reason: results.append((ok, reason)))
        watcher.start()

        deadline: float = time.monotonic() + 3.0
        while not results and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)

        self.assertTrue(results, "没有报告可用性")
        self.assertFalse(results[-1][0], "失败却报告可用")
        self.assertIn("拒绝访问", results[-1][1])
        watcher.stop()


if __name__ == "__main__":
    unittest.main()
