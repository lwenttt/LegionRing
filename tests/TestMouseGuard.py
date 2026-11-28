"""第二十三轮：鼠标守卫——吞掉被系统输入压制抢走的环区域右键。

背景：
    开始菜单/呼出任务栏期间，Windows 对第三方 topmost 窗口做输入压制，
    实测 SetWindowPos 连发都夺不回命中权，右键落到任务栏弹出系统菜单。
    z 序无解 → WH_MOUSE_LL 在系统命中测试之前拦截：落点在环矩形内、
    但 WindowFromPoint 判给了别的窗口 → 吞掉事件并唤出自己的菜单。

铁律：全部 mock 系统调用，不真的注册钩子。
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

from core.Config import RingConfig  # noqa: E402
from core.MouseGuard import MOUSEHOOKSTRUCT, MouseGuard  # noqa: E402
from core.WmiControl import WmiErrorKind, WmiReadResult  # noqa: E402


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


def ensureQtApp():
    """返回（必要时创建）唯一的 QApplication。"""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class FakeScreen:
    """主屏替身：1920x1152，底部 48px 任务栏，100% 缩放。

    几何必须自洽（第二十五轮修正）：任务栏 (0,1104,1920,1152) 要能容纳
    环 (4,1109)-(42,1147)，否则热区计算会把测试点击点拒之门外。
    """

    def __init__(self) -> None:
        from PySide6.QtCore import QRect

        self.geometryRect: QRect = QRect(0, 0, 1920, 1152)
        self.availableRect: QRect = QRect(0, 0, 1920, 1104)

    def geometry(self):
        from PySide6.QtCore import QRect

        return QRect(self.geometryRect)

    def availableGeometry(self):
        from PySide6.QtCore import QRect

        return QRect(self.availableRect)

    def devicePixelRatio(self) -> float:  # noqa: N802
        return 1.0


class FakeWmiService:
    """假 WmiService。"""

    def __init__(self, logger, timeoutMs=5000, parent=None) -> None:
        del timeoutMs, parent
        self.logger = logger
        self.readCallbacks: list = []

    def start(self) -> None:
        pass

    def isReadIdle(self) -> bool:
        return True

    def readSmartFanModeAsync(self, callback):
        self.readCallbacks.append(callback)
        return len(self.readCallbacks)

    def readThermalModeAsync(self, callback):
        return 1

    def readVersionAsync(self, callback):
        return 1

    def writeSmartFanModeAsync(self, value, callback):
        del value, callback
        return 1

    def respondReads(self, result) -> None:
        callbacks = list(self.readCallbacks)
        self.readCallbacks.clear()
        for callback in callbacks:
            callback(result)

    def shutdown(self) -> None:
        pass


class TestMouseGuardModule(unittest.TestCase):
    """钩子封装层：安装失败降级、谓词返回 True 时吞掉。"""

    def setUp(self) -> None:
        self.logger = buildQuietLogger("LegionRingMouseGuardModule")

    def testInstallFailsGracefully(self) -> None:
        """SetWindowsHookExW 返回空句柄 → install() 返回 False 不抛。"""
        guard = MouseGuard(self.logger, lambda x, y: False)
        fake = mock.MagicMock()
        fake.SetWindowsHookExW.return_value = 0
        with mock.patch("core.MouseGuard.ctypes.WinDLL", return_value=fake):
            self.assertFalse(guard.install())
        self.assertFalse(guard.isInstalled)

    def testSwallowWhenPredicateTrue(self) -> None:
        """谓词 True → 回调返回 1（事件被吞）。"""
        guard = MouseGuard(self.logger, lambda x, y: True)
        guard._user32 = mock.MagicMock()
        struct = MOUSEHOOKSTRUCT()
        struct.pt.x, struct.pt.y = 10, 20
        addr = id(struct)
        with mock.patch(
            "core.MouseGuard.MOUSEHOOKSTRUCT.from_address",
            return_value=struct,
        ):
            result = guard._onLowLevelMouse(0, 0x0204, addr)
        self.assertEqual(result, 1)

    def testPassThroughWhenPredicateFalse(self) -> None:
        """谓词 False → 放行（转给下一个钩子）。"""
        guard = MouseGuard(self.logger, lambda x, y: False)
        guard._user32 = mock.MagicMock()
        guard._user32.CallNextHookEx.return_value = 0
        struct = MOUSEHOOKSTRUCT()
        with mock.patch(
            "core.MouseGuard.MOUSEHOOKSTRUCT.from_address",
            return_value=struct,
        ):
            result = guard._onLowLevelMouse(0, 0x0204, 12345)
        self.assertEqual(result, 0)

    def testOnlyRightButtonFiltered(self) -> None:
        """非 WM_RBUTTONDOWN（如左键、移动）不进谓词直接放行。"""
        calls = []

        def predicate(x, y):
            calls.append((x, y))
            return True

        guard = MouseGuard(self.logger, predicate)
        guard._user32 = mock.MagicMock()
        guard._user32.CallNextHookEx.return_value = 0
        guard._onLowLevelMouse(0, 0x0200, 999)  # WM_MOUSEMOVE
        self.assertEqual(calls, [], "非右键事件也进了谓词")

    def testUninstallIdempotent(self) -> None:
        """未安装时卸载是空操作。"""
        guard = MouseGuard(self.logger, lambda x, y: False)
        guard.uninstall()
        guard.uninstall()


class TestRightClickInterception(unittest.TestCase):
    """控制器层：被抢走的右键 → 吞掉并唤出自己的菜单。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger = buildQuietLogger("LegionRingRightClickInterception")
        self.app = self.buildApp()

    def tearDown(self) -> None:
        self.app.isQuitting = True
        self.app.positionTimer.stop()
        self.app.foregroundPoll.stop()
        self.tempDir.cleanup()

    def buildApp(self):
        """装配控制器，系统侧全部换成替身；环几何固定在 (4,1109) 38x38 DIP。"""
        import core.LegionRingApp as appModule

        config = RingConfig(Path(self.tempDir.name) / "config.json", self.logger)
        config.load()

        patches = [
            mock.patch.object(appModule, "WmiService", FakeWmiService),
            mock.patch.object(appModule, "isFullscreenAppActive", return_value=False),
            mock.patch.object(
                appModule, "isTaskbarSummonedOverFullscreen", return_value=False
            ),
            mock.patch.object(
                appModule, "readPrimaryTaskbarRectPhysical", return_value=(0, 1104, 1920, 1152)
            ),
            mock.patch.object(
                appModule,
                "QGuiApplication",
                mock.MagicMock(primaryScreen=mock.MagicMock(return_value=FakeScreen())),
            ),
            mock.patch.object(appModule, "enforceTopmost", return_value=True),
            mock.patch.object(appModule.ForegroundWatcher, "install", return_value=True),
            mock.patch.object(appModule.MouseGuard, "install", return_value=True),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

        controller = appModule.LegionRingApp(
            self.logger, config, PROJECT_DIR, PROJECT_DIR / "app.py"
        )
        controller.ringWidget.show = mock.MagicMock()
        controller.ringWidget.hide = mock.MagicMock()
        controller.ringWidget.applyNativeStyle = mock.MagicMock()
        controller.ringWidget.raise_ = mock.MagicMock()
        controller.ringWidget.move = mock.MagicMock()
        controller.ringWidget.winId = mock.MagicMock(return_value=0x1234)
        controller.ringWidget.isVisible = mock.MagicMock(return_value=True)
        controller.ringWidget.devicePixelRatioF = mock.MagicMock(return_value=1.0)
        # 把环固定在屏幕 (4,1109)，宽高 38
        controller.ringWidget.x = mock.MagicMock(return_value=4)
        controller.ringWidget.y = mock.MagicMock(return_value=1109)
        controller.ringWidget.width = mock.MagicMock(return_value=38)
        controller.ringWidget.height = mock.MagicMock(return_value=38)
        controller.showContextMenu = mock.MagicMock()
        return controller

    def testStolenRightClickIsSwallowedAndMenuShown(self) -> None:
        """主场景：落点在环内但命中测试给了别的窗口 → 吞掉 + singleShot 唤菜单。"""
        import core.LegionRingApp as appModule

        with mock.patch.object(appModule.ctypes, "WinDLL", return_value=mock.MagicMock()):
            with mock.patch(
                "core.LegionRingApp.windowFromPoint", return_value=99999
            ):
                decided = self.app._shouldSwallowRightClick(23, 1128)  # 环中心
                self.assertTrue(decided, "被抢走的右键没有判定为拦截")

                # singleShot 已排队：直接验证它调度的目标（showContextMenu）
                with mock.patch.object(
                    appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()
                ):
                    self.app._shouldSwallowRightClick(23, 1128)
        self.assertTrue(self.app.showContextMenu.called, "拦截后没有唤出自己的菜单")

    def testNormalRightClickPassesThrough(self) -> None:
        """命中测试判给环自己（常态）→ 放行，不拦。"""
        with mock.patch(
            "core.LegionRingApp.windowFromPoint", return_value=0x1234
        ):
            decided = self.app._shouldSwallowRightClick(23, 1128)
        self.assertFalse(decided)

    def testStolenClickSendsEscapeWhenNotSummoned(self) -> None:
        """常态（非呼出态）且前台是 shell UI：吞掉被抢右键时补发 Esc 收掉开始菜单。

        1.3.1 起 Esc 不再无条件全局注入：只有前台窗口类名落在
        ESC_SAFE_FOREGROUND_CLASSES 里才放行，所以这里要把类名 patch 成开始菜单。
        """
        import core.LegionRingApp as appModule

        fakeUser32 = mock.MagicMock()
        with mock.patch.object(appModule.ctypes, "WinDLL", return_value=fakeUser32):
            with mock.patch(
                "core.LegionRingApp.windowFromPoint", return_value=99999
            ), mock.patch.object(
                appModule,
                "readForegroundWindowClass",
                return_value="Windows.UI.Core.CoreWindow",
            ):
                with mock.patch.object(
                    appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()
                ):
                    decided = self.app._shouldSwallowRightClick(23, 1128)
        self.assertTrue(decided)
        self.assertEqual(
            fakeUser32.keybd_event.call_count, 2, "没有按 Esc(down+up) 各一次"
        )
        fakeUser32.keybd_event.assert_any_call(0x1B, 0, 0, 0)
        fakeUser32.keybd_event.assert_any_call(0x1B, 0, 2, 0)

    def testStolenClickSkipsEscapeForNormalForegroundApp(self) -> None:
        """前台是普通应用/游戏时绝不补发 Esc（白名单保护），但仍照常弹菜单。"""
        import core.LegionRingApp as appModule

        fakeUser32 = mock.MagicMock()
        with mock.patch.object(appModule.ctypes, "WinDLL", return_value=fakeUser32):
            with mock.patch(
                "core.LegionRingApp.windowFromPoint", return_value=99999
            ), mock.patch.object(
                appModule,
                "readForegroundWindowClass",
                return_value="UnityWndClass",  # 典型全屏游戏窗口类名
            ):
                with mock.patch.object(
                    appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()
                ):
                    decided = self.app._shouldSwallowRightClick(23, 1128)
        self.assertTrue(decided)
        self.assertEqual(
            fakeUser32.keybd_event.call_count, 0, "普通应用前台不该被注入 Esc"
        )
        self.assertTrue(self.app.showContextMenu.called, "仍应唤出自己的菜单")

    def testStolenClickSkipsEscapeWhenClassNameUnknown(self) -> None:
        """前台类名拿不到（None）时一律不注入 Esc，避免误伤。"""
        import core.LegionRingApp as appModule

        fakeUser32 = mock.MagicMock()
        with mock.patch.object(appModule.ctypes, "WinDLL", return_value=fakeUser32):
            with mock.patch(
                "core.LegionRingApp.windowFromPoint", return_value=99999
            ), mock.patch.object(
                appModule, "readForegroundWindowClass", return_value=None
            ):
                with mock.patch.object(
                    appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()
                ):
                    self.app._shouldSwallowRightClick(23, 1128)
        self.assertEqual(fakeUser32.keybd_event.call_count, 0)

    def testSummonedStateSkipsEscapeButStillShowsMenu(self) -> None:
        """呼出态（游戏全屏+Win 呼出任务栏）：吞掉但不发 Esc，直接弹菜单。

        Esc 会把呼出的任务栏连带收掉，任务栏一退、环跟着隐藏
        （第二十五轮用户反馈"右击后任务栏和环都消失"的根因）。
        """
        import core.LegionRingApp as appModule

        fakeUser32 = mock.MagicMock()
        with mock.patch.object(
            appModule, "isTaskbarSummonedOverFullscreen", return_value=True
        ):
            with mock.patch.object(
                appModule.ctypes, "WinDLL", return_value=fakeUser32
            ):
                with mock.patch(
                    "core.LegionRingApp.windowFromPoint", return_value=99999
                ):
                    with mock.patch.object(
                        appModule.QTimer, "singleShot", side_effect=lambda ms, fn: fn()
                    ):
                        decided = self.app._shouldSwallowRightClick(23, 1128)
        self.assertTrue(decided, "呼出态下被抢的右键仍应吞掉")
        self.assertEqual(
            fakeUser32.keybd_event.call_count, 0, "呼出态不该发 Esc"
        )
        self.assertTrue(self.app.showContextMenu.called, "呼出态仍应唤出自己的菜单")

    def testOutsideRingPassesThrough(self) -> None:
        """落点在环外 → 放行。"""
        with mock.patch(
            "core.LegionRingApp.windowFromPoint", return_value=99999
        ):
            self.assertFalse(self.app._shouldSwallowRightClick(500, 500))

    def testSuppressedStatesNeverIntercept(self) -> None:
        """隐藏/退出/校准/菜单已开 → 一律放行。"""
        with mock.patch(
            "core.LegionRingApp.windowFromPoint", return_value=99999
        ):
            self.app.isFullscreenHidden = True
            self.assertFalse(self.app._shouldSwallowRightClick(23, 1128))
            self.app.isFullscreenHidden = False

            self.app.isQuitting = True
            self.assertFalse(self.app._shouldSwallowRightClick(23, 1128))
            self.app.isQuitting = False

            self.app.isCalibrating = True
            self.assertFalse(self.app._shouldSwallowRightClick(23, 1128))
            self.app.isCalibrating = False

    def testHiddenRingNeverIntercepts(self) -> None:
        """环不可见（如全屏隐藏后）→ 放行。"""
        self.app.ringWidget.isVisible = mock.MagicMock(return_value=False)
        with mock.patch(
            "core.LegionRingApp.windowFromPoint", return_value=99999
        ):
            self.assertFalse(self.app._shouldSwallowRightClick(23, 1128))

    def testQuitUninstallsMouseGuard(self) -> None:
        """退出时卸载鼠标守卫。

        安全措施（第二十五轮修正）：真实 quit() 的兜底会 os._exit(0) 杀掉
        测试进程，导致字母序排在本用例之后的用例从未真正执行——
        这里按 TestAppInteraction 的做法 mock 掉进程退出相关路径。
        """
        import core.LegionRingApp as appModule

        self.app.mouseGuard.isInstalled = True
        self.app.mouseGuard.hookHandle = 1
        with mock.patch.object(self.app.mouseGuard, "uninstall") as uninstallMock:
            with mock.patch.object(appModule.threading, "Thread"), mock.patch.object(
                appModule.threading, "Timer"
            ), mock.patch.object(
                appModule.QApplication, "quit"
            ), mock.patch.object(appModule.os, "_exit"):
                self.app.quit()
        self.assertTrue(uninstallMock.called, "退出时没卸载鼠标守卫")


class TestEscapeWhitelist(unittest.TestCase):
    """Esc 补发白名单（1.3.1 安全加固）：只对 shell UI 放行。"""

    def testShellUiClassesAreAllowed(self) -> None:
        """开始菜单/任务栏等 shell UI 类名全部放行。"""
        import core.LegionRingApp as appModule

        logger = buildQuietLogger("LegionRingEscapeWhitelist")
        for className in sorted(appModule.ESC_SAFE_FOREGROUND_CLASSES):
            with self.subTest(className=className):
                self.assertTrue(appModule.shouldInjectEscape(className, logger))

    def testNormalAppsAndUnknownAreRejected(self) -> None:
        """普通应用、未知类名、None 一律拒绝，绝不替用户按 Esc。"""
        import core.LegionRingApp as appModule

        logger = buildQuietLogger("LegionRingEscapeWhitelist")
        for className in (None, "", "UnityWndClass", "Chrome_WidgetWin_1", "Notepad"):
            with self.subTest(className=className):
                self.assertFalse(appModule.shouldInjectEscape(className, logger))


class TestMouseGuardLiveness(unittest.TestCase):
    """钩子判活自愈：WH_MOUSE_LL 超时会被系统静默摘除，这里验证重装逻辑。"""

    def setUp(self) -> None:
        self.logger = buildQuietLogger("LegionRingMouseGuardLiveness")

    def testEnsureAliveReinstallsWhenIdleTooLong(self) -> None:
        """超过 5 分钟无回调 → 卸载并重装一次，计数 +1。"""
        from core.MouseGuard import HOOK_IDLE_REINSTALL_SECONDS

        guard = MouseGuard(self.logger, lambda x, y: False)
        guard.isInstalled = True
        guard.hookHandle = 0x1234
        guard.lastCallbackAt = time.monotonic() - HOOK_IDLE_REINSTALL_SECONDS - 1
        with mock.patch.object(guard, "uninstall") as uninstallMock, mock.patch.object(
            guard, "install", return_value=True
        ) as installMock:
            self.assertTrue(guard.ensureAlive())
        self.assertTrue(uninstallMock.called)
        self.assertTrue(installMock.called)
        self.assertEqual(guard.reinstallCount, 1)

    def testEnsureAliveNoopWhenRecentlyActive(self) -> None:
        """近期有回调时只做一次浮点比较，不重装。"""
        guard = MouseGuard(self.logger, lambda x, y: False)
        guard.isInstalled = True
        guard.lastCallbackAt = time.monotonic()
        with mock.patch.object(guard, "install") as installMock:
            self.assertTrue(guard.ensureAlive())
        self.assertFalse(installMock.called)

    def testEnsureAliveReturnsFalseWhenNotInstalled(self) -> None:
        """未安装时不做任何重装尝试。"""
        guard = MouseGuard(self.logger, lambda x, y: False)
        with mock.patch.object(guard, "install") as installMock:
            self.assertFalse(guard.ensureAlive())
        self.assertFalse(installMock.called)


if __name__ == "__main__":
    unittest.main()
