"""回归测试：开机自启状态缓存 + 后台线程投递 Qt Signal 的线程安全（建议 3）。

覆盖点：
    1. 构建右键菜单不再同步调用 schtasks（UI 线程零阻塞）
    2. 后台 threading.Thread 发出的信号，其槽函数必须在主线程执行（队列连接）
    3. 连续快速触发刷新会被去重，不会堆积线程
    4. 连续快速开菜单 10 次不抛异常、缓存不错乱
    5. 切换自启后立即更新缓存，并异步再核对一次

铁律：全部使用假 WmiService 与假 isEnabled，绝不创建计划任务、绝不写注册表、
绝不调用真实 SetSmartFanMode。
"""

import logging
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

import core.LegionRingApp as appModule  # noqa: E402
from core.AutoStart import AutoStartResult  # noqa: E402
from core.Config import RingConfig  # noqa: E402


# 构造一个不输出内容的测试日志器
def buildQuietLogger(name: str = "LegionRingQaAsync") -> logging.Logger:
    """返回带 NullHandler 的独立日志器。"""
    logger: logging.Logger = logging.getLogger(name)
    logger.setLevel(logging.DEBUG)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    return logger


# 惰性创建唯一的 QApplication
def ensureQtApp():
    """返回（必要时创建）唯一的 QApplication 实例。"""
    from PySide6.QtWidgets import QApplication

    application = QApplication.instance()
    if application is None:
        application = QApplication([])
    return application


# 在指定毫秒内驱动 Qt 事件循环
def spinEventLoop(milliseconds: int) -> None:
    """阻塞式跑一段事件循环。"""
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


class FakeWmiService:
    """WmiService 替身：不启动线程、不碰真实 WMI。"""

    def __init__(self, logger: logging.Logger, timeoutMs: int = 5000, parent=None) -> None:
        self.logger: logging.Logger = logger
        self.timeoutMs: int = timeoutMs

    def start(self) -> None:
        """空实现。"""

    def isReadIdle(self) -> bool:
        """始终空闲。"""
        return True

    def readSmartFanModeAsync(self, callback) -> int:
        """返回序号。"""
        return 1

    def readThermalModeAsync(self, callback) -> int:
        """返回序号。"""
        return 1

    def readVersionAsync(self, callback) -> int:
        """返回序号。"""
        return 1

    def writeSmartFanModeAsync(self, value: int, callback) -> int:
        """返回序号。"""
        return 1

    def shutdown(self) -> None:
        """空实现。"""


class TestAutoStartCacheThreadSafety(unittest.TestCase):
    """开机自启状态缓存的异步与线程安全行为。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger()
        config: RingConfig = RingConfig(
            Path(self.tempDir.name) / "config.json", self.logger
        )
        config.load()
        with mock.patch.object(appModule, "WmiService", FakeWmiService):
            self.app = appModule.LegionRingApp(
                self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
            )
        # 屏蔽真实弹窗
        self.app.toastWindow.showMessage = lambda *args, **kwargs: None
        self.queryCount: int = 0
        self.mainThread = self.app.thread()

    def tearDown(self) -> None:
        # 等后台查询线程收尾，避免跨用例串扰
        spinEventLoop(350)
        self.tempDir.cleanup()

    def slowIsEnabled(self, delaySeconds: float = 0.2):
        """返回一个会阻塞 delaySeconds 的 isEnabled 替身，并统计调用次数。"""

        def query() -> bool:
            self.queryCount += 1
            time.sleep(delaySeconds)
            return True

        return query

    def testMenuBuildNeverCallsSchtasks(self) -> None:
        """构建右键菜单必须只读缓存，不得同步跑 schtasks（UI 线程零阻塞）。"""
        self.app.autoStart.isEnabled = self.slowIsEnabled(0.3)
        startedAt: float = time.monotonic()
        menu = self.app.buildContextMenu()
        elapsedMs: float = (time.monotonic() - startedAt) * 1000.0
        try:
            self.assertEqual(self.queryCount, 0, "构建菜单时仍在同步查询自启状态")
            self.assertLess(elapsedMs, 150.0, f"构建菜单耗时 {elapsedMs:.0f}ms，仍被 schtasks 拖慢")
        finally:
            menu.deleteLater()

    def testSignalHandlerRunsOnMainThread(self) -> None:
        """后台线程 emit 的信号，槽函数必须在主线程执行（队列连接），不能跨线程碰 UI。"""
        from PySide6.QtCore import QThread

        records: list[tuple[bool, bool, str]] = []
        original = self.app.onAutoStartStateRefreshed

        def spy(isEnabled: bool) -> None:
            records.append(
                (
                    isEnabled,
                    QThread.currentThread() is self.mainThread,
                    threading.current_thread().name,
                )
            )
            original(isEnabled)

        self.app.autoStartStateRefreshed.disconnect()
        self.app.autoStartStateRefreshed.connect(spy)
        self.app.autoStart.isEnabled = self.slowIsEnabled(0.1)
        self.app.refreshAutoStartStateAsync()
        spinEventLoop(600)

        self.assertEqual(len(records), 1, f"信号回调次数异常：{records}")
        isEnabled, ranOnMainThread, threadName = records[0]
        self.assertTrue(isEnabled)
        self.assertTrue(ranOnMainThread, "槽函数没有在主线程执行，存在跨线程改 UI 的风险")
        self.assertEqual(threadName, "MainThread")
        self.assertTrue(self.app.isAutoStartEnabled, "缓存未写入")

    def testRapidRefreshesAreDeduplicated(self) -> None:
        """连续 10 次刷新只起 1 个后台查询线程，不堆积。"""
        self.app.autoStart.isEnabled = self.slowIsEnabled(0.2)
        baseline: int = threading.active_count()
        for _ in range(10):
            self.app.refreshAutoStartStateAsync()
        self.assertLessEqual(
            threading.active_count(), baseline + 1, "刷新请求堆积出了多个线程"
        )
        spinEventLoop(600)
        self.assertEqual(self.queryCount, 1, f"实际查询了 {self.queryCount} 次，去重失效")
        self.assertFalse(self.app.isAutoStartRefreshing, "刷新标志未复位")
        self.assertTrue(self.app.isAutoStartEnabled)

    def testRapidMenuOpensDoNotRaiseOrCorruptCache(self) -> None:
        """连续快速构建菜单 10 次并触发刷新，不抛异常、缓存保持一致。"""
        self.app.autoStart.isEnabled = self.slowIsEnabled(0.05)
        errors: list[str] = []
        for _ in range(10):
            try:
                menu = self.app.buildContextMenu()
                menu.deleteLater()
                self.app.refreshAutoStartStateAsync()
            except Exception as exc:  # noqa: BLE001 - 测试需要记录所有异常
                errors.append(f"{type(exc).__name__}: {exc}")
        spinEventLoop(800)
        self.assertEqual(errors, [])
        self.assertTrue(self.app.isAutoStartEnabled)
        self.assertFalse(self.app.isAutoStartRefreshing)

    def testToggleUpdatesCacheImmediatelyThenReverifies(self) -> None:
        """切换自启成功后立刻更新缓存，并再异步核对一次。"""
        # 先把 isEnabled 换成不碰 schtasks 的替身：toggleAutoStart 成功后会自动异步核对
        self.app.autoStart.isEnabled = self.slowIsEnabled(0.05)
        with mock.patch.object(
            self.app.autoStart,
            "enable",
            return_value=AutoStartResult(isOk=True, message="已开启"),
        ):
            self.app.toggleAutoStart(True)
        self.assertTrue(self.app.isAutoStartEnabled, "切换成功后缓存未立即更新")
        spinEventLoop(400)
        # 异步核对也返回 True，缓存应保持
        self.assertTrue(self.app.isAutoStartEnabled)
        self.assertGreaterEqual(self.queryCount, 1, "切换后没有触发异步核对")

    def testToggleFailureKeepsCache(self) -> None:
        """切换自启失败时不得把缓存改成目标值。"""
        self.app.isAutoStartEnabled = False
        # 先顶掉 isEnabled，避免失败后的异步核对真的去跑 schtasks
        self.app.autoStart.isEnabled = lambda: False
        with mock.patch.object(
            self.app.autoStart,
            "enable",
            return_value=AutoStartResult(isOk=False, message="拒绝访问"),
        ):
            self.app.toggleAutoStart(True)
        spinEventLoop(300)
        self.assertFalse(self.app.isAutoStartEnabled)


if __name__ == "__main__":
    unittest.main()
