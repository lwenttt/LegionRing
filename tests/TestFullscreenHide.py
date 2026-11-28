"""第十轮：全屏应用时自动隐藏指示环。

背景（真机反馈）：
    进入全屏游戏后，指示环仍然浮在游戏画面上。期望行为与任务栏一致——
    任务栏被全屏应用顶掉就一起隐藏，任务栏回来就重新出现。

设计要点：
    - 判定走 shell32.SHQueryUserNotificationState（正是系统隐藏任务栏、抑制通知的依据），
      不做窗口矩形比对，无边框全屏的游戏同样能判出来；
    - 复用 1 秒的位置校准定时器，不新增线程/定时器，全屏期间反而省掉任务栏读取与 move；
    - 全屏期间不弹任何提示，避免提示条盖在游戏上；
    - 前台是桌面/任务栏本身时按非全屏处理，防止状态位残留导致圆环永久消失。

铁律：全部 mock 系统调用，不碰真实 WMI、不真的显示窗口。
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

from PySide6.QtCore import QRect  # noqa: E402

from core.Config import RingConfig  # noqa: E402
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
        self.geometryRect: QRect = QRect(0, 0, 1920, 1080)
        """屏幕矩形"""
        self.availableRect: QRect = QRect(0, 0, 1920, 1032)
        """工作区矩形"""

    def geometry(self) -> QRect:
        """返回屏幕矩形。"""
        return QRect(self.geometryRect)

    def availableGeometry(self) -> QRect:
        """返回工作区矩形。"""
        return QRect(self.availableRect)

    def devicePixelRatio(self) -> float:  # noqa: N802 - 对齐 Qt 命名
        """固定 100% 缩放。"""
        return 1.0


class FakeWmiService:
    """假 WmiService：读请求由测试手动回填。"""

    def __init__(self, logger: logging.Logger, timeoutMs: int = 5000, parent=None) -> None:
        del timeoutMs, parent
        self.logger: logging.Logger = logger
        """日志器"""
        self.readCallbacks: list = []
        """待回填的读回调"""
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
        """空实现（本文件不测写入）。"""
        del value, callback
        return 1

    def respondReads(self, result: WmiReadResult) -> None:
        """回填所有待处理的读请求。"""
        callbacks = list(self.readCallbacks)
        self.readCallbacks.clear()
        for callback in callbacks:
            callback(result)

    def shutdown(self) -> None:
        """记录关闭次数。"""
        self.shutdownCalls += 1


class TestFullscreenDecision(unittest.TestCase):
    """纯判定层：通知状态 + 前台窗口类名 → 是否该隐藏。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingFullscreenDecision")

    def build(
        self,
        state: int | None,
        windowClass: str | None,
        coversMonitor: bool | None = None,
        taskbarAbove: bool | None = None,
    ) -> bool:
        """按给定的状态、前台类名、覆盖比对与任务栏 z 序跑一次判定。

        coversMonitor / taskbarAbove 默认 None（模拟对应校验失败/拿不到），
        保持旧语义：以通知状态为准——已有用例全部走这条路径。
        """
        import core.Win32Shell as shellModule

        with mock.patch.object(shellModule, "readUserNotificationState", return_value=state):
            with mock.patch.object(
                shellModule, "readForegroundWindowClass", return_value=windowClass
            ):
                with mock.patch.object(
                    shellModule,
                    "isForegroundWindowCoveringMonitor",
                    return_value=coversMonitor,
                ):
                    with mock.patch.object(
                        shellModule,
                        "isTaskbarAboveForeground",
                        return_value=taskbarAbove,
                    ):
                        return shellModule.isFullscreenAppActive(self.logger)

    def testBusyStateIsFullscreen(self) -> None:
        """QUNS_BUSY（有全屏应用在跑）→ 全屏。"""
        self.assertTrue(self.build(2, "UnityWndClass"))

    def testD3DFullscreenStateIsFullscreen(self) -> None:
        """QUNS_RUNNING_D3D_FULL_SCREEN（独占全屏）→ 全屏。"""
        self.assertTrue(self.build(3, "UE4Window"))

    def testTrueFullscreenStillDetectedWithCoverage(self) -> None:
        """几何校验确认前台铺满显示器 → 全屏（校验通过不改变判定）。"""
        self.assertTrue(self.build(2, "UnityWndClass", coversMonitor=True))
        self.assertTrue(self.build(3, "UE4Window", coversMonitor=True))

    def testTaskbarSummonedOverGameShowsRing(self) -> None:
        """第二十二轮主场景：全屏游戏在跑（QUNS 忙 + 前台铺满），
        但用户按 Win 呼出了任务栏——shell 把任务栏抬到前台之上 → 不隐藏。

        这正是"任务栏出现即在"的联动要求：任务栏被呼出，指示环必须跟着出现。
        """
        self.assertFalse(
            self.build(2, "UnityWndClass", coversMonitor=True, taskbarAbove=True)
        )
        self.assertFalse(
            self.build(3, "UE4Window", coversMonitor=True, taskbarAbove=True)
        )

    def testTaskbarSuppressedBelowGameHidesRing(self) -> None:
        """全屏游戏压制任务栏（z 序在前台之下）→ 隐藏。"""
        self.assertTrue(
            self.build(2, "UnityWndClass", coversMonitor=True, taskbarAbove=False)
        )

    def testTaskbarZOrderUnknownKeepsStateVerdict(self) -> None:
        """z 序比对拿不到（开始菜单 shell 层/枚举失败）→ 维持原判定。"""
        self.assertTrue(
            self.build(2, "UnityWndClass", coversMonitor=True, taskbarAbove=None)
        )

    def testStartMenuIsNotFullscreen(self) -> None:
        """开始菜单：QUNS_BUSY 但只占屏幕下部（未铺满）→ 不隐藏。

        这是 1.2.0 修复的主场景——开始菜单打开时任务栏是可见的，
        指示环跟着任务栏一起消失属于误判。
        """
        self.assertFalse(self.build(2, "Windows.UI.Core.CoreWindow", coversMonitor=False))

    def testStaleBusyStateAfterStartMenuCloses(self) -> None:
        """开始菜单收起后 QUNS 残留 BUSY、前台回到普通窗口 → 不隐藏。

        状态位没及时回落是 SHQueryUserNotificationState 的已知行为；
        残留期前台窗口不铺满显示器，被几何校验否决。
        """
        self.assertFalse(self.build(2, "Chrome_WidgetWin_1", coversMonitor=False))

    def testCoverageFailureKeepsStateVerdict(self) -> None:
        """几何校验拿不到（API 失败）→ 维持通知状态的判定，行为与旧版一致。"""
        self.assertTrue(self.build(2, "UnityWndClass", coversMonitor=None))

    def testAcceptsNotificationsIsNotFullscreen(self) -> None:
        """QUNS_ACCEPTS_NOTIFICATIONS（普通桌面）→ 非全屏。"""
        self.assertFalse(self.build(5, "Chrome_WidgetWin_1"))

    def testQueryFailureIsNotFullscreen(self) -> None:
        """查询失败 → 按非全屏处理，宁可多显示也不要让圆环永久消失。"""
        self.assertFalse(self.build(None, None))

    def testShellForegroundOverridesStaleState(self) -> None:
        """状态位说全屏、但前台其实是桌面 → 按非全屏处理（防状态残留）。"""
        self.assertFalse(self.build(2, "Progman"))
        self.assertFalse(self.build(2, "WorkerW"))
        self.assertFalse(self.build(2, "Shell_TrayWnd"))

    def testUnknownForegroundStillCountsAsFullscreen(self) -> None:
        """读不到前台窗口类名时，以通知状态为准（游戏窗口常读不到类名）。"""
        self.assertTrue(self.build(2, None))


class TestSummonedStateDecision(unittest.TestCase):
    """第二十五轮：纯判定层——「游戏全屏 + 任务栏被 Win 呼出」临时态。"""

    def setUp(self) -> None:
        self.logger: logging.Logger = buildQuietLogger("LegionRingSummonedDecision")

    def buildSummoned(
        self,
        state: int | None,
        windowClass: str | None,
        coversMonitor: bool | None,
        taskbarAbove: bool | None,
    ) -> bool:
        """按给定信号跑一次呼出态判定。"""
        import core.Win32Shell as shellModule

        with mock.patch.object(shellModule, "readUserNotificationState", return_value=state):
            with mock.patch.object(
                shellModule, "readForegroundWindowClass", return_value=windowClass
            ):
                with mock.patch.object(
                    shellModule,
                    "isForegroundWindowCoveringMonitor",
                    return_value=coversMonitor,
                ):
                    with mock.patch.object(
                        shellModule,
                        "isTaskbarAboveForeground",
                        return_value=taskbarAbove,
                    ):
                        return shellModule.isTaskbarSummonedOverFullscreen(self.logger)

    def testSummonedOverFullscreenIsTrue(self) -> None:
        """主场景：QUNS 忙 + 前台铺满 + 任务栏 z 序在前台之上 → 呼出态。"""
        self.assertTrue(self.buildSummoned(2, "UnityWndClass", True, True))
        self.assertTrue(self.buildSummoned(3, "UE4Window", True, True))

    def testSuppressedFullscreenIsNotSummoned(self) -> None:
        """全屏压制（任务栏在前台之下）→ 不是呼出态。"""
        self.assertFalse(self.buildSummoned(2, "UnityWndClass", True, False))

    def testNormalDesktopIsNotSummoned(self) -> None:
        """正常桌面（QUNS 不忙）→ 不是呼出态。"""
        self.assertFalse(self.buildSummoned(5, "Chrome_WidgetWin_1", True, True))

    def testStartMenuForegroundIsNotSummoned(self) -> None:
        """前台是 shell（开始菜单/桌面）→ 不是呼出态。"""
        self.assertFalse(self.buildSummoned(2, "Progman", True, True))

    def testUncoveredForegroundIsNotSummoned(self) -> None:
        """前台没铺满（普通窗口最大化前后）→ 不是呼出态。"""
        self.assertFalse(self.buildSummoned(2, "Chrome_WidgetWin_1", False, True))

    def testUnknownSignalsAreNotSummoned(self) -> None:
        """校验拿不到（None）→ 保守判非呼出态（宁可发 Esc 也别误跳过）。"""
        self.assertFalse(self.buildSummoned(2, "UnityWndClass", None, True))
        self.assertFalse(self.buildSummoned(2, "UnityWndClass", True, None))


class TestFullscreenVisibility(unittest.TestCase):
    """控制器层：隐藏 / 恢复 / 提示抑制 / warm-up 不干预。"""

    def setUp(self) -> None:
        ensureQtApp()
        self.tempDir = tempfile.TemporaryDirectory()
        self.logger: logging.Logger = buildQuietLogger("LegionRingFullscreenVisibility")
        self.isFullscreen: bool = False
        self.taskbarReads: int = 0
        self.app = self.buildApp()

    def tearDown(self) -> None:
        self.app.isQuitting = True
        self.app.positionTimer.stop()
        self.tempDir.cleanup()

    def buildApp(self):
        """装配控制器，系统侧全部换成替身。"""
        import core.LegionRingApp as appModule

        config: RingConfig = RingConfig(Path(self.tempDir.name) / "config.json", self.logger)
        config.load()
        fakeScreen = FakeScreen()

        patches = [
            mock.patch.object(appModule, "WmiService", FakeWmiService),
            mock.patch.object(appModule, "isFullscreenAppActive", side_effect=self.fakeFullscreen),
            mock.patch.object(
                appModule, "readPrimaryTaskbarRectPhysical", side_effect=self.fakeTaskbar
            ),
            mock.patch.object(appModule, "QGuiApplication", mock.MagicMock(
                primaryScreen=mock.MagicMock(return_value=fakeScreen)
            )),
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
        return controller

    def fakeFullscreen(self, *args, **kwargs) -> bool:
        """返回预设的全屏状态。"""
        del args, kwargs
        return self.isFullscreen

    def fakeTaskbar(self, *args, **kwargs):
        """返回一个有效任务栏矩形，并记录读取次数。"""
        del args, kwargs
        self.taskbarReads += 1
        return (0, 1080, 1920, 1112)

    def testHidesRingWhenFullscreenStarts(self) -> None:
        """进入全屏 → 隐藏圆环并置位。"""
        self.isFullscreen = True
        self.app.reposition()

        self.assertTrue(self.app.isFullscreenHidden, "没有进入隐藏状态")
        self.assertTrue(self.app.ringWidget.hide.called, "全屏时没有隐藏圆环")
        self.assertFalse(self.app.ringWidget.show.called, "全屏时反而显示了圆环")

    def testSkipsPositioningWhileHidden(self) -> None:
        """隐藏期间不该再去读任务栏、也不该 move 窗口。"""
        self.isFullscreen = True
        self.app.reposition()
        self.app.ringWidget.move.reset_mock()

        self.app.reposition()
        self.assertEqual(self.taskbarReads, 0, "隐藏期间仍在读任务栏（白耗 CPU）")
        self.assertFalse(self.app.ringWidget.move.called, "隐藏期间仍在移动窗口")
        self.assertEqual(self.app.ringWidget.hide.call_count, 1, "不该每秒重复 hide")

    def testRestoresRingWhenFullscreenEnds(self) -> None:
        """退出全屏 → 重新显示并立刻定位。"""
        self.isFullscreen = True
        self.app.reposition()
        self.app.ringWidget.move.reset_mock()

        self.isFullscreen = False
        self.app.reposition()

        self.assertFalse(self.app.isFullscreenHidden, "状态没有复位")
        self.assertTrue(self.app.ringWidget.show.called, "退出全屏后没有恢复显示")
        self.assertTrue(self.app.ringWidget.move.called, "恢复显示后没有重新定位")
        self.assertGreater(self.taskbarReads, 0, "恢复后应该重新读任务栏定位")

    def testNoFlappingWhenStateUnchanged(self) -> None:
        """状态一直是非全屏 → 一次都不该碰 hide。"""
        self.app.reposition()
        self.app.reposition()
        self.assertFalse(self.app.ringWidget.hide.called)
        self.assertFalse(self.app.isFullscreenHidden)

    def testToastSuppressedWhileHidden(self) -> None:
        """全屏期间不弹提示，避免提示条盖在游戏画面上。"""
        self.isFullscreen = True
        self.app.reposition()
        self.app.toastWindow.showMessage.reset_mock()

        self.app.showToast("切换失败")
        self.assertFalse(self.app.toastWindow.showMessage.called, "全屏期间仍弹了提示")

        # 退出全屏后同样的提示应能正常弹出（冷却配额没被吃掉）
        self.isFullscreen = False
        self.app.reposition()
        self.app.showToast("切换失败")
        self.assertTrue(self.app.toastWindow.showMessage.called, "退出全屏后提示没恢复")

    def testHidingAlsoDropsVisibleToast(self) -> None:
        """隐藏瞬间要把正在显示的提示一起收掉。"""
        self.isFullscreen = True
        self.app.toastWindow.hide = mock.MagicMock()
        self.app.reposition()
        self.assertTrue(self.app.toastWindow.hide.called, "提示条残留在游戏画面上")

    def testWarmupDoesNotTouchVisibility(self) -> None:
        """warm-up 期间不查询全屏状态（窗口本来就还没显示）。"""
        import core.LegionRingApp as appModule

        self.app.isWarmingUp = True
        with mock.patch.object(
            appModule, "isFullscreenAppActive", side_effect=AssertionError("不该被调用")
        ):
            self.assertFalse(self.app.syncFullscreenVisibility())

    def testStartInsideFullscreenDoesNotShowRing(self) -> None:
        """开机时就已经在全屏游戏里 → warm-up 结束后也不该把圆环显示出来。"""
        self.isFullscreen = True
        self.app.start()
        self.app.wmiService.respondReads(WmiReadResult(value=2, errorKind=WmiErrorKind.OK))

        self.assertFalse(self.app.isWarmingUp, "warm-up 没有结束，测试前提不成立")
        self.assertTrue(self.app.isFullscreenHidden, "没有识别到全屏状态")
        self.assertFalse(self.app.ringWidget.show.called, "全屏游戏里仍然显示了圆环")


if __name__ == "__main__":
    unittest.main()
