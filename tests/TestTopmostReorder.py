"""第二十轮：开始菜单抢占层级导致指示环点击穿透。

背景（真机反馈，1.2.0 仍未修好）：
    按 Win 打开开始菜单后，指示环像素仍在绘制，但右击弹出的是任务栏的
    系统菜单（任务管理器 / 任务栏设置）；开始菜单收起后还有一段"它还是
    任务栏 UI"的时间。

根因：
    不是隐藏误判（1.2.0 已修的），而是 z-order——Win11 开始菜单打开时会把
    自己和任务栏一起抬到高于普通 topmost 的临时层，指示环被压在其下，
    点击自然穿透到任务栏。只靠 1 秒的位置校准定时器去 raise_() 太慢，
    且 Qt 的 raise_() 对 topmost 窗口可能被系统忽略。

修法：
    1. SetWinEventHook 监听 EVENT_SYSTEM_FOREGROUND，前台一变就回调；
    2. 回调只自增计数（系统线程，绝不碰 GUI）；
    3. UI 线程 40ms 轮询消费计数，用 SetWindowPos(HWND_TOPMOST) 重新断言置顶。

铁律：全部 mock 系统调用，不真的注册钩子、不动真实窗口的 z-order。
"""

import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from core.Config import RingConfig  # noqa: E402
from core.ForegroundWatcher import ForegroundWatcher  # noqa: E402
from core.WmiControl import WmiErrorKind, WmiReadResult  # noqa: E402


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
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class FakeScreen:
    """主屏替身：1920x1080，底部 48px 被任务栏占掉。"""

    def __init__(self) -> None:
        from PySide6.QtCore import QRect

        self.geometryRect: QRect = QRect(0, 0, 1920, 1080)
        """屏幕矩形"""
        self.availableRect: QRect = QRect(0, 0, 1920, 1032)
        """工作区矩形"""

    def geometry(self):
        """返回屏幕矩形。"""
        from PySide6.QtCore import QRect

        return QRect(self.geometryRect)

    def availableGeometry(self):
        """返回工作区矩形。"""
        from PySide6.QtCore import QRect

        return QRect(self.availableRect)

    def devicePixelRatio(self) -> float:  # noqa: N802 - 对齐 Qt 命名
        """固定 100% 缩放。"""
        return 1.0


class FakeWmiService:
    """假 WmiService。"""

    def __init__(self, logger: logging.Logger, timeoutMs: int = 5000, parent=None) -> None:
        del timeoutMs, parent
        self.logger: logging.Logger = logger
        """日志器"""
        self.readCallbacks: list = []
        """待回填的读回调"""

    def start(self) -> None:
        """无需启动。"""

    def isReadIdle(self) -> bool:
        """默认空闲。"""
        return True

    def readSmartFanModeAsync(self, callback):
        """记录读回调。"""
        self.readCallbacks.append(callback)
        return len(self.readCallbacks)

    def readThermalModeAsync(self, callback):
        """空实现。"""
        return 1

    def readVersionAsync(self, callback):
        """空实现。"""
        return 1

    def writeSmartFanModeAsync(self, value, callback):
        """空实现。"""
        del value, callback
        return 1

    def respondReads(self, result: WmiReadResult) -> None:
        """回填所有待处理的读请求。"""
        callbacks = list(self.readCallbacks)
        self.readCallbacks.clear()
        for callback in callbacks:
            callback(result)

    def shutdown(self) -> None:
        """空实现。"""


class TestForegroundWatcher(unittest.TestCase):
    """钩子封装层：安装失败要优雅降级，回调异常不能外泄。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingForegroundWatcher")

    def testReportsFailureWhenHookReturnsNull(self) -> None:
        """SetWinEventHook 返回空句柄 → install() 返回 False，不抛异常。"""
        watcher = ForegroundWatcher(self.logger, lambda: None)
        fakeUser32 = mock.MagicMock()
        fakeUser32.SetWinEventHook.return_value = 0
        with mock.patch("core.ForegroundWatcher.ctypes.WinDLL", return_value=fakeUser32):
            self.assertFalse(watcher.install(), "钩子失败时不该谎报成功")
        self.assertFalse(watcher.isInstalled)

    def testCallbackSwallowsExceptions(self) -> None:
        """回调抛异常必须被吞掉，不能冒到系统调用栈。"""
        watcher = ForegroundWatcher(self.logger, mock.Mock(side_effect=RuntimeError("boom")))
        watcher._onWinEvent(0, 0, 0, 0, 0, 0, 0)  # 不抛即通过

    def testCallbackInvokesHandler(self) -> None:
        """正常路径：回调被调用一次。"""
        handler = mock.Mock()
        watcher = ForegroundWatcher(self.logger, handler)
        watcher._onWinEvent(0, 0, 0, 0, 0, 0, 0)
        self.assertEqual(handler.call_count, 1)

    def testUninstallIsIdempotent(self) -> None:
        """未安装时卸载是空操作；重复卸载不抛。"""
        watcher = ForegroundWatcher(self.logger, lambda: None)
        watcher.uninstall()
        watcher.uninstall()
        self.assertFalse(watcher.isInstalled)


class TestTopmostReassert(unittest.TestCase):
    """控制器层：前台变化 → 重新断言置顶；限流与抑制条件。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingTopmostReassert")
        self.enforceCalls: list = []
        self.app = self.buildApp()

    def tearDown(self) -> None:
        self.app.isQuitting = True
        self.app.positionTimer.stop()
        self.app.foregroundPoll.stop()
        self.tempDir.cleanup()

    def buildApp(self):
        """装配控制器，系统侧全部换成替身。"""
        import core.LegionRingApp as appModule

        config: RingConfig = RingConfig(Path(self.tempDir.name) / "config.json", self.logger)
        config.load()
        fakeScreen = FakeScreen()

        patches = [
            mock.patch.object(appModule, "WmiService", FakeWmiService),
            mock.patch.object(appModule, "isFullscreenAppActive", return_value=False),
            mock.patch.object(
                appModule, "readPrimaryTaskbarRectPhysical", return_value=(0, 1080, 1920, 1112)
            ),
            mock.patch.object(
                appModule,
                "QGuiApplication",
                mock.MagicMock(primaryScreen=mock.MagicMock(return_value=fakeScreen)),
            ),
            # 真实 SetWindowPos 不去碰：换成记录器
            mock.patch.object(
                appModule, "enforceTopmost", side_effect=self.fakeEnforceTopmost
            ),
            # 钩子也不真注册
            mock.patch.object(
                appModule.ForegroundWatcher, "install", return_value=True
            ),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

        controller = appModule.LegionRingApp(
            self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
        )
        controller.toastWindow.showMessage = mock.MagicMock()
        controller.ringWidget.show = mock.MagicMock()
        controller.ringWidget.hide = mock.MagicMock()
        controller.ringWidget.applyNativeStyle = mock.MagicMock()
        controller.ringWidget.raise_ = mock.MagicMock()
        controller.ringWidget.move = mock.MagicMock()
        controller.ringWidget.winId = mock.MagicMock(return_value=0x1234)
        return controller

    def fakeEnforceTopmost(self, hwnd, logger) -> bool:
        """记录强制置顶调用。"""
        del logger
        self.enforceCalls.append(hwnd)
        return True

    def testHookCallbackOnlyBumpsCounter(self) -> None:
        """钩子回调（系统线程）只自增计数，不直接操作窗口。"""
        self.app.ringWidget.raise_.reset_mock()
        self.app._onForegroundChangedFromHook()
        self.assertEqual(self.app.foregroundVersion, 1)
        self.assertFalse(self.app.ringWidget.raise_.called, "钩子线程里碰了 GUI")

    def testConsumeRearmsTopmost(self) -> None:
        """计数被消费 → 用 SetWindowPos 重新断言置顶。"""
        self.app._onForegroundChangedFromHook()
        self.app.consumeForegroundChanges()

        self.assertEqual(self.app.foregroundVersion, 0, "计数没有清零")
        self.assertEqual(len(self.enforceCalls), 1, "没有重新断言置顶")
        self.assertEqual(self.enforceCalls[0], 0x1234)

    def testNoTopmostWhenNothingChanged(self) -> None:
        """计数为 0 时不白调 SetWindowPos。"""
        self.app.consumeForegroundChanges()
        self.assertEqual(len(self.enforceCalls), 0)

    def testSuppressedWhileQuitting(self) -> None:
        """退出过程中不再置顶。"""
        self.app.isQuitting = True
        self.app._onForegroundChangedFromHook()
        self.app.consumeForegroundChanges()
        self.assertEqual(len(self.enforceCalls), 0, "退出过程中仍在动窗口")

    def testSuppressedWhileFullscreenHidden(self) -> None:
        """全屏隐藏期间不该把环重新置顶（否则会盖在游戏上）。

        第二十二轮起 consume 在隐藏态也会跑 reposition（同步任务栏可见性，
        任务栏被呼出时立即恢复显示），但**不置顶**；这里把全屏判定固定为
        True，reposition 后应保持隐藏、零置顶调用。
        """
        import core.LegionRingApp as appModule

        self.app.isFullscreenHidden = True
        with mock.patch.object(appModule, "isFullscreenAppActive", return_value=True):
            self.app._onForegroundChangedFromHook()
            self.app.consumeForegroundChanges()
        self.assertTrue(self.app.isFullscreenHidden, "全屏态被误清了")
        self.assertEqual(len(self.enforceCalls), 0, "全屏隐藏期间把环重新置顶了")

    def testConsumeWhileHiddenRestoresWhenTaskbarReturns(self) -> None:
        """第二十二轮主场景：隐藏期间任务栏被呼出（判定翻转为非全屏）→ 立刻恢复显示。"""
        self.app.isFullscreenHidden = True
        self.app._onForegroundChangedFromHook()
        # 判定已变为"任务栏可见"（isFullscreenAppActive 默认 mock 返回 False）
        self.app.consumeForegroundChanges()

        self.assertFalse(self.app.isFullscreenHidden, "任务栏回来了但没有恢复显示")
        self.assertTrue(self.app.ringWidget.show.called, "恢复显示时没有 show")

    def testConsumeSchedulesBurstReasserts(self) -> None:
        """前台变化后除立即置顶外，还要安排 150/400/900ms 的连发补强。"""
        import core.LegionRingApp as appModule

        delays = []
        with mock.patch.object(
            appModule.QTimer, "singleShot", side_effect=lambda ms, fn: delays.append(ms)
        ):
            self.app._onForegroundChangedFromHook()
            self.app.consumeForegroundChanges()

        self.assertEqual(
            sorted(delays), list(appModule.TOPMOST_BURST_DELAYS_MS),
            "没有安排连发补强时刻",
        )

    def testThrottlesRapidChanges(self) -> None:
        """连发多次前台变化只产生一次实际置顶调用。"""
        for _ in range(5):
            self.app._onForegroundChangedFromHook()
            self.app.consumeForegroundChanges()
        self.assertEqual(len(self.enforceCalls), 1, "限流失效，高频前台切换会狂调 SetWindowPos")

    def testStartInstallsHookAndStartsPoll(self) -> None:
        """正常启动：钩子装上，消费定时器开跑。"""
        self.app.start()
        self.app.wmiService.respondReads(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        self.assertTrue(self.app.foregroundPoll.isActive(), "消费定时器没启动")

    def testStartWithoutHookStillWorks(self) -> None:
        """钩子不可用 → 不启动消费定时器，但其它流程照常（退回 1 秒校准）。"""
        import core.LegionRingApp as appModule

        with mock.patch.object(appModule.ForegroundWatcher, "install", return_value=False):
            self.app.foregroundWatcher.isInstalled = False
            self.app.start()
            self.app.wmiService.respondReads(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))
        self.assertFalse(self.app.foregroundPoll.isActive(), "钩子没装上却在跑消费定时器")

    def testQuitUninstallsHook(self) -> None:
        """退出时卸载钩子并停掉消费定时器。

        安全措施（第二十五轮修正）：真实 quit() 的兜底会 os._exit(0) 杀掉
        测试进程，导致本用例之后（字母序）的用例从未真正执行——
        这里按 TestAppInteraction 的做法 mock 掉进程退出相关路径。
        """
        import core.LegionRingApp as appModule

        self.app.foregroundWatcher.isInstalled = True
        self.app.foregroundWatcher.hookHandle = 1
        self.app.foregroundPoll.start()
        with mock.patch.object(self.app.foregroundWatcher, "uninstall") as uninstallMock:
            with mock.patch.object(appModule.threading, "Thread"), mock.patch.object(
                appModule.threading, "Timer"
            ), mock.patch.object(
                appModule.QApplication, "quit"
            ), mock.patch.object(appModule.os, "_exit"):
                self.app.quit()
        self.assertTrue(uninstallMock.called, "退出时没卸载钩子")
        self.assertFalse(self.app.foregroundPoll.isActive(), "退出后消费定时器还在跑")


if __name__ == "__main__":
    unittest.main()
