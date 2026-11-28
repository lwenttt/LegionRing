"""应用装配与业务编排：把窗口、配置、WMI、自启、日志串起来。

职责边界：
    本模块只做"编排"（定时器、状态机、菜单、提示），
    绘制在 RingWidget/RingRenderer，COM 在 WmiControl，线程与超时在 WmiService。
"""

# 右键菜单结构约定：主菜单从上到下是「四档 → 分界线 → 图标大小 / 校准模式值 / 开机自启 → 分界线 → 退出」。
# 档位项带模式色圆点与同色文字（见 core.MenuStyle），低频功能不再收进子菜单，直接平铺在主菜单里。

import ctypes
import logging
import os
import sys
import threading
import time
from enum import Enum
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from . import APP_NAME, APP_TITLE
from .AutoStart import AutoStartManager, AutoStartResult
from .Config import ALLOWED_ICON_SIZES, MIN_CYCLE_MODES, RingConfig
from .VersionInfo import readAppVersion
from .CapsuleMenu import CapsuleMenu
from .Logger import setupLogger
from .ModeModel import (
    ALLOWED_SET_VALUES,
    CALIBRATION_SET_VALUES,
    RingMode,
    buildCalibrationMaps,
    SWITCHABLE_MODES,
    isSwitchable,
    labelForMode,
)
from .Paths import (
    acquireSingleInstance,
    migrateLegacyConfig,
    resolveBaseDir,
    resolveConfigPath,
    resolveProgramDir,
)
from .ForegroundWatcher import ForegroundWatcher
from .MouseGuard import MouseGuard
from .RingWidget import RingWidget
from .TaskbarGeometry import (
    calculateClickHotRect,
    calculateRingRect,
    clampRect,
    isRectInside,
)
from .Toast import ToastWindow
from .Win32Shell import (
    convertRectToDip,
    enforceTopmost,
    getUser32,
    isFullscreenAppActive,
    isTaskbarSummonedOverFullscreen,
    isUserAdmin,
    readForegroundWindowClass,
    readPrimaryTaskbarRectPhysical,
    windowFromPoint,
)
from .WindowEventFilter import WindowEventFilter
from .WmiControl import WmiErrorKind, WmiReadResult, WmiWriteResult
from .WmiService import WmiService
from .WmiWatcher import SAFETY_POLL_INTERVAL_MS, WmiEventWatcher

POLL_INTERVAL_FALLBACK_MS: int = 1000
POSITION_CHECK_INTERVAL_MS: int = 1000
FOREGROUND_POLL_MS: int = 40
"""消费前台变化计数的间隔。只读一个整数，开销可忽略；40ms 让"被压住→重新置顶"几乎无感"""
TOPMOST_MIN_INTERVAL_SECONDS: float = 0.12
"""两次强制置顶的最小间隔（秒）。前台切换常连发多次事件，靠它合并成一次 SetWindowPos"""
TOPMOST_BURST_DELAYS_MS: tuple[int, ...] = (150, 400, 900)
"""前台变化后的连发补强时刻（毫秒）：对抗开始菜单开/关时 shell 重排任务栏的赛跑"""
RIGHTCLICK_MENU_DELAY_MS: int = 150
"""守卫吞掉右键后弹菜单的延迟（毫秒）：给 shell 解除输入压制留一点时间"""

ESC_SAFE_FOREGROUND_CLASSES: frozenset[str] = frozenset(
    {
        "Windows.UI.Core.CoreWindow",  # Win11 开始菜单 / 搜索 / 快速设置等 XAML 岛
        "Shell_TrayWnd",
        "Shell_SecondaryTrayWnd",
        "XamlExplorerHostIslandWindow",
        "ApplicationFrameWindow",
    }
)
"""只有前台是这些 shell UI 才允许补发 Esc；普通应用/游戏/未知窗口一律不注入"""


# Esc 白名单判定：误判时绝不能替用户关掉前台应用
def shouldInjectEscape(foregroundClass: str | None, logger: logging.Logger) -> bool:
    """判断这次补发 Esc 是否安全。

    全局 keybd_event(VK_ESCAPE) 会落到当前前台窗口上。守卫一旦误判，
    未加约束的 Esc 可能关掉游戏、对话框或开始菜单之外的东西，所以只在
    前台类名明确属于 shell UI 时才放行；拿不到类名（None）也一律不注入。

    Args:
        foregroundClass: 前台窗口类名。
        logger: 日志器。

    Returns:
        True 表示允许补发 Esc。
    """
    if foregroundClass not in ESC_SAFE_FOREGROUND_CLASSES:
        logger.debug(
            "跳过补发 Esc：前台窗口类名 %s 不在 shell UI 白名单里",
            foregroundClass or "未知",
        )
        return False
    return True


# 补发一次 Esc（down + up）
def injectEscapeKey(logger: logging.Logger) -> None:
    """用已声明 64 位签名的 user32 补发一次 VK_ESCAPE。"""
    try:
        user32 = getUser32()
        user32.keybd_event(0x1B, 0, 0, 0)  # VK_ESCAPE down
        user32.keybd_event(0x1B, 0, 2, 0)  # VK_ESCAPE up
    except OSError as exc:
        logger.debug("补发 Esc 失败：%s", exc)


CLICK_PAD_ALONG: int = 28
"""右键热区沿任务栏长度方向的扩展量（DIP）：环两侧各 28，约等于两个环宽"""
CLICK_PAD_CROSS: int = 12
"""无任务栏矩形时（自动隐藏）右键热区的四边扩展量（DIP）"""



ENV_CHANGE_DEBOUNCE_MS: int = 300
CALIBRATION_WAIT_MS: int = 1500
CALIBRATION_START_DELAY_MS: int = 400
WRITE_CONFIRM_DELAY_MS: int = 250
TOAST_DURATION_MS: int = 2500
AUTOSTART_REFRESH_DELAY_MS: int = 1500
MAX_POLL_INTERVAL_MS: int = 10000
"""失败退避的轮询间隔上限（毫秒）"""
FAILURE_SUMMARY_INTERVAL_SECONDS: float = 30.0
"""连续失败时，日志汇总的最小间隔（秒）"""
TOAST_COOLDOWN_MS: int = 60000
"""同一类提示条的最小间隔（毫秒），避免每秒重弹遮住圆环"""
TOAST_MESSAGE_MAX_CHARS: int = 60
"""提示条文案最大长度，超长截断，避免弹窗过宽压住圆环"""

# ---------------- P0：开机 warm-up（自适应等待） ----------------
WARMUP_INTERVAL_MS: int = 300
"""warm-up 阶段的检查间隔（毫秒）"""
WARMUP_TIMEOUT_MS: int = 15000
"""warm-up 上限（毫秒），超时按当前真实状态启动"""
# ---------------- P1：同步机制 ----------------
MECHANISM_EVENT: str = "事件订阅"
MECHANISM_POLL: str = "轮询"
QUIT_FORCE_EXIT_SECONDS: float = 3.0
"""退出时等待 WMI 线程收尾的兜底时间，超时直接 os._exit"""


# 截断过长文案，保留可读开头
def trimText(text: str, maxChars: int) -> str:
    """把过长的错误文案截断并加省略号。

    Args:
        text: 原始文案。
        maxChars: 允许的最大字符数。

    Returns:
        截断后的文案；未超长时原样返回。
    """
    if len(text) <= maxChars:
        return text
    return text[: max(0, maxChars - 1)] + "…"


class RingStatus(str, Enum):
    """指示环数据的整体状态，决定是否显示灰环。"""

    INITIALIZING = "initializing"
    READY = "ready"
    DENIED = "denied"
    FAILED = "failed"


class LegionRingApp(QObject):
    """LegionRing 主控制器。"""

    autoStartStateRefreshed = Signal(bool)
    """后台查询到的开机自启状态"""

    autoStartStateVerified = Signal(bool, bool)
    """(期望, 实际)：操作后复核结果"""

    autoStartToggled = Signal(bool, bool, object)
    """(目标状态, 操作前缓存, AutoStartResult)：后台切换完成，回主线程落地"""

    def __init__(
        self,
        logger: logging.Logger,
        config: RingConfig,
        baseDir: Path,
        executablePath: Path,
        watcher: WmiEventWatcher | None = None,
    ) -> None:
        """装配控制器。

        Args:
            logger: 日志器。
            config: 配置对象。
            baseDir: 运行目录。
            executablePath: exe（或 app.py）路径，用于自启。
            watcher: 事件订阅器，None 时自行创建（测试可注入假实现）。
        """
        super().__init__(None)
        self.logger: logging.Logger = logger
        """日志器"""
        self.config: RingConfig = config
        """配置"""
        self.baseDir: Path = baseDir
        """运行目录（配置与日志所在目录）"""
        self.executablePath: Path = executablePath
        """当前可执行文件（打包后为 exe，开发期为 app.py）"""
        self.hasPermission: bool = isUserAdmin()
        """是否以管理员身份运行"""

        self.status: RingStatus = RingStatus.INITIALIZING
        """当前数据状态"""
        self.currentMode: RingMode | None = None
        """当前模式"""
        self.currentRawValue: int | None = None
        """当前模式的寄存器原始值"""
        self.lastErrorMessage: str = ""
        """最近一次失败原因（只写日志与 toast，不再用于任何悬停提示）"""
        self.unknownValueReported: int | None = None
        """已记录过日志的未知原始值，避免每秒刷屏"""
        self.isDeniedReported: bool = False
        """是否已记录过权限不足日志"""
        self.isWriteInFlight: bool = False
        """是否有写请求在进行"""
        self.pendingMode: RingMode | None = None
        """等待确认的目标模式"""
        self.pendingWriteValue: int | None = None
        """本次写入下发的档位值，失败时用于提示文案"""
        self.modeBeforeWrite: RingMode | None = None
        """写入前的模式，用于回读不一致时回退"""
        self.isCalibrating: bool = False
        """是否正在校准"""
        self.calibrationIndex: int = 0
        """校准进度索引"""
        self.calibrationRecords: dict[int, int] = {}
        """校准结果：Set 入参 -> 读回值"""
        self.calibrationOriginalValue: int | None = None
        """校准前的原始值，用于恢复"""
        self.isAutoStartEnabled: bool = False
        """开机自启状态的缓存值（菜单只读这个，避免同步跑 schtasks 卡住 UI）"""
        self.isAutoStartRefreshing: bool = False
        """是否正在后台刷新自启状态，防止重复起线程"""
        self.isAutoStartBusy: bool = False
        """是否正在后台执行自启开关，防止连点起一堆 schtasks 子进程"""
        self.isFreeDragEnabled: bool = bool(config.isFreeDragEnabled)
        """自由拖动开关的内存态（菜单渲染与拖动判定都只读这个）"""
        self.appVersion: str = readAppVersion(self.logger)
        """程序版本号（退出行右侧显示）；源码运行为 dev"""
        self.menuPanel: CapsuleMenu | None = None
        """常驻的右键菜单面板（懒创建，避免每次右键都重建控件树）"""
        self.menuWithCalibration: bool = False
        """上一次弹出时是否带了校准行（原地刷新时复用）"""
        self.basePollIntervalMs: int = config.pollIntervalMs or POLL_INTERVAL_FALLBACK_MS
        """配置里的基础轮询间隔，退避时以它为基数"""
        self.consecutiveFailures: int = 0
        """连续读取失败次数，用于指数退避与日志限流"""
        self.lastFailureSummaryAt: float = 0.0
        """上次写失败汇总日志的时刻（monotonic 秒）"""
        self.lastFailureSince: float = time.monotonic()
        """本轮连续失败的起始时刻（monotonic 秒）"""
        self.toastCooldownUntil: dict[str, float] = {}
        """各提示类别的冷却截止时刻，避免每秒重弹"""
        self.isQuitting: bool = False
        """是否正在退出，防止重复触发收尾"""
        self.isExiting: bool = False
        """forceExit 一次性标志：看门狗与收尾线程只会有一个真正强杀"""
        self.exitLock: threading.Lock = threading.Lock()
        """保护 isExiting，避免两个线程同时进入 os._exit"""
        self.isFullscreenHidden: bool = False
        """是否因检测到全屏应用而临时隐藏指示环（True 时跳过定位、不弹提示）"""
        self.isWarmingUp: bool = False
        """是否处于开机 warm-up 阶段（期间不显示圆环、不弹提示、不写 WARNING）"""
        self.warmupStartedAt: float = 0.0
        """warm-up 起始时刻（monotonic 秒）"""
        self.warmupAttempts: int = 0
        """warm-up 已检查次数"""
        self.isTaskbarReady: bool = False
        """任务栏是否已就绪（Shell_TrayWnd 存在且矩形有效）"""
        self.isWmiReady: bool = False
        """WMI 是否已就绪（首次 GetSmartFanMode 读取成功）"""
        self.warmupValue: int | None = None
        """warm-up 期间首次读到的模式值"""
        self.warmupFailure: WmiReadResult | None = None
        """warm-up 期间"不必再等"的失败结果（如权限不足），结束时直接落地这个状态"""
        self.isWarmupReadPending: bool = False
        """warm-up 期间是否已有一次读请求在飞"""
        self.syncMechanism: str = MECHANISM_POLL
        """当前实际使用的同步机制（事件订阅 / 轮询）"""
        self.isWatcherFallbackLogged: bool = False
        """是否已经为"事件订阅不可用"写过一次 WARNING（只写一次）"""
        self.foregroundVersion: int = 0
        """前台变化计数（钩子线程自增，UI 线程消费）；用于把跨线程回调转成主线程动作"""
        self.foregroundLock: threading.Lock = threading.Lock()
        """保护 foregroundVersion 的跨线程自增/清零，避免丢一次前台变化"""
        self.lastTopmostAt: float = 0.0
        """上次强制置顶的时刻（monotonic 秒），用于限流"""
        self.foregroundWatcher: ForegroundWatcher = ForegroundWatcher(
            logger, self._onForegroundChangedFromHook
        )
        """前台窗口变化监听器（事件驱动，替代 1 秒轮询发现环被压住）"""
        self.foregroundPoll: QTimer = QTimer(self)
        """消费前台变化计数的轻量定时器（不用跨线程信号，避免额外线程亲和性问题）"""
        self.foregroundPoll.setInterval(FOREGROUND_POLL_MS)
        self.foregroundPoll.timeout.connect(self.consumeForegroundChanges)
        self.mouseGuard: MouseGuard = MouseGuard(logger, self._shouldSwallowRightClick)
        """低级鼠标守卫：吞掉会被系统抢走的环区域右键（开始菜单/呼出任务栏期间）"""

        # 步骤 1：组件装配
        self.wmiService: WmiService = WmiService(logger)
        """异步 WMI 服务"""
        self.ringWidget: RingWidget = RingWidget(config.iconSize, logger)
        """指示环窗口"""
        # Shift+左键拖动结束：落点交给控制器存盘（未开启自由拖动时该信号不会触发）
        self.ringWidget.dragFinished.connect(self.onRingDragFinished)
        self.ringWidget.setDraggable(self.isFreeDragEnabled)
        self.toastWindow: ToastWindow = ToastWindow(logger)
        """提示小窗"""
        self.autoStart: AutoStartManager = AutoStartManager(logger, executablePath)
        """开机自启管理器"""
        self.windowEventFilter: WindowEventFilter = WindowEventFilter(
            logger, self._onEnvironmentChanged
        )
        """原生消息过滤器"""

        # 步骤 2：定时器装配
        self.pollTimer: QTimer = QTimer(self)
        """WMI 轮询定时器"""
        self.pollTimer.setInterval(self.basePollIntervalMs)
        self.pollTimer.timeout.connect(self.pollOnce)

        self.positionTimer: QTimer = QTimer(self)
        """位置校准定时器"""
        self.positionTimer.setInterval(POSITION_CHECK_INTERVAL_MS)
        self.positionTimer.timeout.connect(self.reposition)

        self.envChangeTimer: QTimer = QTimer(self)
        """环境变化去抖定时器"""
        self.envChangeTimer.setSingleShot(True)
        self.envChangeTimer.setInterval(ENV_CHANGE_DEBOUNCE_MS)
        self.envChangeTimer.timeout.connect(self.reposition)

        self.warmupTimer: QTimer = QTimer(self)
        """开机 warm-up 检查定时器"""
        self.warmupTimer.setInterval(WARMUP_INTERVAL_MS)
        self.warmupTimer.timeout.connect(self.warmupTick)

        # 步骤 3：同步机制（事件订阅优先，轮询兜底）
        self.watcher: WmiEventWatcher = watcher if watcher is not None else WmiEventWatcher(logger)
        """性能模式变化的事件订阅器"""

        # 步骤 4：信号接线
        self.ringWidget.modeCycleRequested.connect(self.cycleMode)
        self.ringWidget.menuRequested.connect(self.showContextMenu)
        self.autoStartStateRefreshed.connect(self.onAutoStartStateRefreshed)
        self.autoStartStateVerified.connect(self.onAutoStartStateVerified)
        self.autoStartToggled.connect(self.onAutoStartToggled)
        # 步骤 4.1：预热自绘菜单面板，把首次构建的字体/绘制开销提前到启动阶段，
        #           用户第一次右键不必等（懒创建时首次约 1.3 秒）
        if QApplication.instance() is not None:
            self.ensureMenuPanel()
        self.watcher.modeChanged.connect(self.onWmiEvent)
        self.watcher.availabilityChanged.connect(self.onWatcherAvailability)

    # 启动应用：warm-up 等待环境就绪，再定位显示并开始同步
    def start(self) -> None:
        """进入 warm-up（等任务栏与 WMI 就绪），就绪后再显示圆环并启动定时器。

        warm-up 期间刻意不显示圆环、不弹提示、不写 WARNING：
        开机时任务栏还没建好，过早 show 会出现位置错误的"幽灵环"，
        过早读 WMI 会失败并弹一条没必要的失败提示。
        """
        self.logger.info(
            "%s 启动：管理员=%s 配置尺寸=%d 轮询=%dms",
            APP_TITLE,
            self.hasPermission,
            self.config.iconSize,
            self.pollTimer.interval(),
        )

        # 步骤 1：安装原生消息过滤器 + 起 WMI 服务（warm-up 要用它探活）
        QApplication.instance().installNativeEventFilter(self.windowEventFilter)
        self.wmiService.start()

        # 步骤 2：进入 warm-up，先不 show
        self.isWarmingUp = True
        self.warmupStartedAt = time.monotonic()
        self.warmupAttempts = 0
        self.isTaskbarReady = False
        self.isWmiReady = False
        self.isWarmupReadPending = False
        self.warmupValue = None
        self.warmupFailure = None
        self.logger.info(
            "进入 warm-up：每 %dms 检查一次（任务栏就绪 + WMI 可读），上限 %.0f 秒",
            WARMUP_INTERVAL_MS,
            WARMUP_TIMEOUT_MS / 1000.0,
        )
        self.warmupTick()
        if self.isWarmingUp:
            self.warmupTimer.start()

    # warm-up 的一次检查
    def warmupTick(self) -> None:
        """检查任务栏与 WMI 是否就绪；两个都就绪或超时就结束 warm-up。"""
        if not self.isWarmingUp:
            return
        self.warmupAttempts += 1

        # 步骤 1：任务栏就绪判定（窗口存在且矩形宽高 > 0）
        self.isTaskbarReady = self.probeTaskbarReady()

        # 步骤 2：WMI 就绪判定（发起一次异步读，成功即就绪）
        if not self.isWmiReady and not self.isWarmupReadPending:
            self.isWarmupReadPending = True
            if self.wmiService.readSmartFanModeAsync(self.onWarmupRead) is None:
                self.isWarmupReadPending = False

        self.logger.info(
            "warm-up 第 %d 次检查：任务栏=%s WMI=%s",
            self.warmupAttempts,
            "就绪" if self.isTaskbarReady else "未就绪",
            "就绪" if self.isWmiReady else "未就绪",
        )

        # 步骤 3：两个条件都满足 → 立刻结束；否则等下一次或超时
        elapsedMs: float = (time.monotonic() - self.warmupStartedAt) * 1000.0
        if self.isTaskbarReady and self.isWmiReady:
            self.finishWarmup(isTimeout=False)
            return
        if elapsedMs >= WARMUP_TIMEOUT_MS:
            self.finishWarmup(isTimeout=True)

    # 任务栏是否已就绪
    def probeTaskbarReady(self) -> bool:
        """Shell_TrayWnd 存在且矩形有效时返回 True。"""
        try:
            taskbarRect = readPrimaryTaskbarRectPhysical(self.logger)
        except Exception as exc:  # noqa: BLE001 - 探测失败按未就绪处理
            self.logger.debug("warm-up 任务栏探测异常：%s", exc)
            return False
        if taskbarRect is None:
            return False
        width: int = int(taskbarRect[2]) - int(taskbarRect[0])
        height: int = int(taskbarRect[3]) - int(taskbarRect[1])
        return width > 0 and height > 0

    # warm-up 期间的读回调：只记录就绪状态，不改界面、不弹提示
    def onWarmupRead(self, result: WmiReadResult) -> None:
        """记录 warm-up 的首次读取结果。"""
        self.isWarmupReadPending = False
        if result.isOk:
            self.isWmiReady = True
            self.warmupValue = int(result.value)  # 上面已保证非 None
            # 两个条件都满足就立刻收工，不必等下一个 300ms tick
            if self.isTaskbarReady and self.isWarmingUp:
                self.finishWarmup(isTimeout=False)
            return
        # 权限不足：再等 15 秒也不会变好，直接结束 warm-up（灰环 + 提示一次）
        if result.errorKind is WmiErrorKind.DENIED:
            self.logger.info("warm-up 提前结束：WMI 权限不足，继续等待不会就绪")
            self.warmupFailure = result
            self.finishWarmup(isTimeout=False)
            return
        # 其它失败（LZService 还没起来等）：不写 WARNING、不弹提示，等下一次检查
        self.logger.debug("warm-up 读取未就绪：%s %s", result.errorKind.value, result.message)

    # 结束 warm-up：定位、显示、启动同步机制
    def finishWarmup(self, isTimeout: bool) -> None:
        """结束 warm-up，按真实状态启动。

        Args:
            isTimeout: 是否因超时结束。
        """
        self.warmupTimer.stop()
        self.isWarmingUp = False
        elapsedSeconds: float = time.monotonic() - self.warmupStartedAt
        self.logger.info(
            "warm-up 结束：耗时 %.1fs，任务栏=%s，WMI=%s%s%s",
            elapsedSeconds,
            "就绪" if self.isTaskbarReady else "未就绪",
            "就绪" if self.isWmiReady else "未就绪",
            f"（原始值 {self.warmupValue}）" if self.isWmiReady else "",
            "，已到 15 秒上限" if isTimeout else "",
        )

        # 步骤 1：定位后显示（任务栏没就绪时 reposition 会用屏幕几何兜底）
        # 位置沿用上次会话保存的坐标（有坐标就用），只有从没拖过时才落到任务栏位。
        # reposition 内部会同步全屏状态：开机时若已在全屏游戏里，就把 show 让给它决定
        self.reposition()
        if not self.isFullscreenHidden:
            self.ringWidget.show()
            self.ringWidget.applyNativeStyle()
        self.positionTimer.start()
        # 步骤 1.1：前台变化监听（事件驱动置顶），钩子装不上就只靠 1 秒校准兜底
        if self.foregroundWatcher.install():
            self.foregroundPoll.start()
        else:
            self.logger.info("前台窗口钩子不可用，仅靠位置校准定时器维持置顶")
        # 步骤 1.2：鼠标守卫（拦截被系统输入压制抢走的环区域右键），装不上静默降级
        if not self.mouseGuard.install():
            self.logger.info("鼠标守卫钩子不可用，开始菜单期间的右键将落到任务栏")

        # 步骤 2：同步机制上线（先按轮询启动，事件订阅可用时再降频）
        self.startSync()

        # 步骤 3：按真实状态落地首次显示（warm-up 里已有结果就直接用，省一次调用）
        if self.isWmiReady and self.warmupValue is not None:
            self.onReadResult(
                WmiReadResult(value=self.warmupValue, errorKind=WmiErrorKind.OK, callPath="warm-up")
            )
        elif self.warmupFailure is not None:
            self.onReadResult(self.warmupFailure)
        else:
            self.pollOnce()

        # 步骤 4：权限说明延后到这里，避免污染 warm-up 的日志（warm-up 期间不许有 WARNING）
        if not self.hasPermission:
            self.logger.warning("当前非管理员权限，WMI 读取预计会被拒绝，指示环将显示灰色")

        QTimer.singleShot(1200, self.logDiagnostics)
        QTimer.singleShot(AUTOSTART_REFRESH_DELAY_MS, self.refreshAutoStartStateAsync)
        # 步骤 5：管理员权限下顺手自愈一次计划任务设置（电池限制/执行时限）
        self.scheduleAutoStartSelfHeal()

    # 自愈计划任务设置：仅管理员、后台线程、幂等
    def scheduleAutoStartSelfHeal(self) -> None:
        """管理员权限下在后台检查并修复计划任务设置。"""
        if not self.hasPermission:
            self.logger.debug("非管理员权限，跳过计划任务自愈")
            return
        threading.Thread(
            target=self.selfHealTaskSettings, name="AutoStartSelfHeal", daemon=True
        ).start()

    # 自愈主体（后台线程执行）
    def selfHealTaskSettings(self) -> None:
        """检查计划任务设置，不符合要求时静默重建；失败只记一条 WARNING。"""
        try:
            result: AutoStartResult = self.autoStart.repairTaskSettings()
            if not result.isOk:
                self.logger.warning("计划任务设置自愈失败：%s", result.message)
        except Exception as exc:  # noqa: BLE001 - 自愈失败绝不影响正常使用
            self.logger.warning("计划任务设置自愈异常：%s", exc)

    # 启动同步机制：先按轮询跑，事件订阅可用后降为低频安全轮询
    def startSync(self) -> None:
        """启动同步机制（事件订阅优先，轮询兜底）。"""
        self.syncMechanism = MECHANISM_POLL
        self.pollTimer.setInterval(self.basePollIntervalMs)
        self.pollTimer.start()
        self.logger.info("同步机制=%s（%dms），正在尝试建立事件订阅", MECHANISM_POLL, self.basePollIntervalMs)
        self.watcher.start()

    # 事件订阅可用性变化
    def onWatcherAvailability(self, isAvailable: bool, reason: str) -> None:
        """可用则降到兜底轮询；不可用则回到 1 秒轮询并只记一次 WARNING。"""
        if isAvailable:
            self.syncMechanism = MECHANISM_EVENT
            self.pollTimer.setInterval(SAFETY_POLL_INTERVAL_MS)
            self.logger.info(
                "同步机制=%s（安全轮询 %ds），事件到达即时刷新",
                MECHANISM_EVENT,
                SAFETY_POLL_INTERVAL_MS // 1000,
            )
            return

        self.syncMechanism = MECHANISM_POLL
        self.pollTimer.setInterval(self.basePollIntervalMs)
        if not self.isWatcherFallbackLogged:
            self.isWatcherFallbackLogged = True
            # 只记一次：订阅链路不可用时不要每次重试都刷日志
            self.logger.warning(
                "事件订阅不可用（%s），同步机制=%s（%dms）",
                reason or "未知原因",
                MECHANISM_POLL,
                self.basePollIntervalMs,
            )

    # 收到 WMI 事件
    def onWmiEvent(self, value: object) -> None:
        """事件到达：能解析出值就直接更新显示，解析不出就主动读一次。"""
        if self.isQuitting or self.isCalibrating:
            return
        if isinstance(value, int):
            self.onReadResult(
                WmiReadResult(value=int(value), errorKind=WmiErrorKind.OK, callPath="事件订阅")
            )
            return
        self.logger.info("事件未携带可解析的模式值，主动读取一次")
        self.pollOnce()

    # 当前同步机制的描述（日志与 --probe 用）
    def describeSyncMechanism(self) -> str:
        """返回可读的同步机制描述（轮询用基准间隔，退避是另一个维度）。"""
        if self.syncMechanism == MECHANISM_EVENT:
            return f"{MECHANISM_EVENT}（安全轮询 {SAFETY_POLL_INTERVAL_MS // 1000}s）"
        return f"{MECHANISM_POLL}（{self.basePollIntervalMs // 1000}s）"

    # 记录热模式与接口版本（只读，不影响任何设置）
    def logDiagnostics(self) -> None:
        """读取 GetThermalMode 与 GetVersion 写入日志，便于以后排查。"""

        def onThermal(result: WmiReadResult) -> None:
            if result.isOk:
                self.logger.info("GetThermalMode = %s", result.value)
            else:
                self.logger.info("GetThermalMode 读取失败：%s", result.message)

        def onVersion(result: WmiReadResult) -> None:
            if result.isOk:
                self.logger.info("GetVersion = %s", result.value)
            else:
                self.logger.info("GetVersion 读取失败：%s", result.message)

        self.wmiService.readThermalModeAsync(onThermal)
        self.wmiService.readVersionAsync(onVersion)

    # 轮询一次当前模式
    def pollOnce(self) -> None:
        """向 WMI 服务发起一次非阻塞读取。"""
        if self.isWarmingUp or self.isQuitting or self.isCalibrating or self.isWriteInFlight:
            return
        if not self.wmiService.isReadIdle():
            return
        if self.wmiService.readSmartFanModeAsync(self.onReadResult) is None:
            self.logger.debug("轮询跳过：已有读请求在处理")

    # 处理读取结果
    def onReadResult(self, result: WmiReadResult) -> None:
        """把读取结果翻译成界面状态。

        Args:
            result: WMI 服务返回的结果，可能成功、超时、拒绝访问或其它错误。
        """
        # 步骤 1：权限不足，灰环 + 一次日志 + 一次提示条（文字只走 toast，悬停不再弹任何提示）
        if result.errorKind is WmiErrorKind.DENIED:
            if not self.isDeniedReported:
                self.logger.warning("WMI 访问被拒绝（需要管理员权限）：%s", result.message)
                self.isDeniedReported = True
            self.recordFailure(result)
            self.applyStatus(RingStatus.DENIED, result.message)
            return

        # 步骤 2：超时或其它错误，灰环 + 限流日志 + 指数退避
        if not result.isOk:
            self.recordFailure(result)
            self.applyStatus(RingStatus.FAILED, result.message)
            return

        # 步骤 3：成功，恢复轮询节奏，解析映射，未知值按自定义显示并记录一次原始值
        self.resetFailureBackoff()
        rawValue: int = int(result.value)  # 上面已保证非 None
        mode, isKnown = self.config.resolveMode(rawValue)
        if not isKnown and self.unknownValueReported != rawValue:
            self.logger.warning("未知的模式原始值 %d，按「自定义」显示", rawValue)
            self.unknownValueReported = rawValue
        if isKnown:
            self.unknownValueReported = None

        isChanged: bool = rawValue != self.currentRawValue or mode is not self.currentMode
        self.currentRawValue = rawValue
        self.currentMode = mode
        if isChanged:
            self.logger.info(
                "当前模式更新为 %s（原始值 %d，已知=%s，路径=%s）",
                self.config.describeMode(mode),
                rawValue,
                isKnown,
                result.callPath or "未知",
            )
        self.applyStatus(RingStatus.READY, "")

    # 记录一次读取失败：日志限流 + 提示条冷却 + 轮询退避
    def recordFailure(self, result: WmiReadResult) -> None:
        """统一处理失败：限流日志、最多一次提示、指数退避。

        Args:
            result: 失败的读取结果。
        """
        self.consecutiveFailures += 1
        now: float = time.monotonic()
        message: str = result.message or "未知原因"

        # 步骤 1：日志限流——首次立刻记，之后每 30 秒汇总一条，避免刷爆日志
        # 拒绝访问的首次提示由 onReadResult 的 DENIED 分支负责，这里不重复记
        isDenied: bool = result.errorKind is WmiErrorKind.DENIED
        if self.consecutiveFailures == 1:
            if not isDenied:
                self.logger.warning("读取模式失败（%s）：%s", result.errorKind.value, message)
            self.lastFailureSummaryAt = now
        elif now - self.lastFailureSummaryAt >= FAILURE_SUMMARY_INTERVAL_SECONDS:
            self.logger.warning(
                "已连续失败 %d 次（约 %.0f 秒），最近错误（%s）：%s",
                self.consecutiveFailures,
                now - self.lastFailureSince,
                result.errorKind.value,
                message,
            )
            self.lastFailureSummaryAt = now

        # 步骤 2：提示条——文字提示是唯一通道（悬停已不再弹任何文字），统一 60 秒冷却
        if result.errorKind is WmiErrorKind.DENIED:
            self.showToast(
                "需要管理员权限，无法读取或切换性能模式",
                cooldownKey="permissionDenied",
                cooldownMs=TOAST_COOLDOWN_MS,
            )
        else:
            self.showToast(
                f"读取性能模式失败：{trimText(message, TOAST_MESSAGE_MAX_CHARS)}",
                cooldownKey="readFailed",
                cooldownMs=TOAST_COOLDOWN_MS,
            )

        # 步骤 3：按连续失败次数做指数退避，1s → 2s → 4s → 上限 10s
        self.applyPollBackoff()

    # 复位失败计数与轮询间隔
    def resetFailureBackoff(self) -> None:
        """读取成功后清空失败计数并把轮询间隔恢复成配置值。"""
        if self.consecutiveFailures > 0:
            self.logger.info("读取恢复正常，结束连续失败（上次共 %d 次）", self.consecutiveFailures)
        self.consecutiveFailures = 0
        self.lastFailureSummaryAt = 0.0
        self.lastFailureSince = time.monotonic()
        isChanged: bool = self.pollTimer.interval() != self.basePollIntervalMs
        self.pollTimer.setInterval(self.basePollIntervalMs)
        if isChanged:
            self.logger.info("轮询间隔恢复为 %dms", self.basePollIntervalMs)

    # 按连续失败次数计算并应用退避间隔
    def applyPollBackoff(self) -> None:
        """指数退避：基准 1s，之后 2s → 4s → 8s → 上限 10s。"""
        exponent: int = min(max(self.consecutiveFailures, 1), 5)
        nextInterval: int = min(
            self.basePollIntervalMs * (2 ** exponent), MAX_POLL_INTERVAL_MS
        )
        if nextInterval != self.pollTimer.interval():
            self.pollTimer.setInterval(nextInterval)
            self.logger.info(
                "连续失败 %d 次，轮询间隔调整为 %dms", self.consecutiveFailures, nextInterval
            )

    # 应用状态并刷新窗口
    def applyStatus(self, status: RingStatus, message: str) -> None:
        """更新状态并刷新圆环颜色（不带任何文字，模式只靠颜色表达）。"""
        isChanged: bool = status is not self.status
        self.status = status
        self.lastErrorMessage = message
        if status is RingStatus.DENIED:
            self.currentMode = None
            self.currentRawValue = None
        elif status is RingStatus.FAILED:
            self.currentMode = None
            self.currentRawValue = None
        if isChanged:
            self.logger.debug("状态切换为 %s", status.value)
        self.refreshWindowState()

    # 推送状态到窗口
    def refreshWindowState(self) -> None:
        """把当前模式推给指示环窗口（窗口不再持有任何文案）。"""
        displayMode: RingMode | None = None
        if self.status is RingStatus.READY:
            displayMode = self.currentMode
        self.ringWidget.applyState(displayMode)

    # 按"是否全屏应用"同步指示环的显示状态
    def syncFullscreenVisibility(self) -> bool:
        """跟任务栏对齐：全屏应用在跑就隐藏指示环，退出全屏就恢复。

        判定复用 1 秒的位置校准定时器，不新增线程、不新增定时器，
        开销只是每次一次 shell32 状态查询（warm-up 期间不动，窗口本来就还没显示）。

        Returns:
            True 表示当前应保持隐藏（调用方跳过定位）。
        """
        # 步骤 1：warm-up 与退出过程中不碰可见性（warm-up 结束后统一处理）
        if self.isWarmingUp or self.isQuitting:
            return self.isFullscreenHidden

        # 步骤 2：状态没变就什么都不做，避免每秒重复 hide/show
        isFullscreen: bool = isFullscreenAppActive(self.logger)
        if isFullscreen == self.isFullscreenHidden:
            return self.isFullscreenHidden

        # 步骤 3：状态翻转——隐藏时顺手收掉提示条，避免提示残留在游戏画面上
        self.isFullscreenHidden = isFullscreen
        if isFullscreen:
            self.logger.info("检测到全屏应用（任务栏已隐藏），隐藏指示环")
            self.toastWindow.hide()
            self.ringWidget.hide()
            return True

        self.logger.info("全屏应用已退出，恢复显示指示环")
        self.ringWidget.show()
        self.ringWidget.applyNativeStyle()
        return False

    # 鼠标守卫谓词：这个右键是否落在本该由指示环接收的区域内却被系统抢走
    def _shouldSwallowRightClick(self, x: int, y: int) -> bool:
        """判断低级钩子看到的右键是否需要拦截。

        拦截条件（全部满足）：
            1. 指示环当前可见（隐藏/校准/退出/菜单已开时都不管）；
            2. 坐标落在指示环的**屏幕物理**矩形内；
            3. 系统命中测试判给了别的窗口（说明被输入压制抢走）。

        拦截后在主线程唤出自己的菜单。物理坐标与 DIP 的换算按环所在屏的 dpr。

        本函数运行在 WH_MOUSE_LL 回调里，刻意只做状态检查 + 几何读取 +
        一次 WindowFromPoint：QUNS 查询、z 链枚举、Esc 注入、弹菜单这些
        重逻辑全部由 ``_processSwallowedRightClick`` 在 UI 线程完成，
        避免回调超时被系统静默摘钩。
        """
        if self.isQuitting or self.isWarmingUp or self.isFullscreenHidden:
            return False
        if self.isCalibrating:
            return False
        if self.menuPanel is not None and self.menuPanel.isVisible():
            return False
        try:
            if not self.ringWidget.isVisible():
                return False
            hwnd: int = int(self.ringWidget.winId())
        except (RuntimeError, AttributeError):
            return False
        if not hwnd:
            return False

        # 物理坐标：热区 = 环自身矩形 + 周围任务栏条带（第二十四轮按用户要求扩大）
        dpr: float = float(self.ringWidget.devicePixelRatioF()) or 1.0
        ringDip: tuple[int, int, int, int] = (
            int(self.ringWidget.x()),
            int(self.ringWidget.y()),
            int(self.ringWidget.x()) + int(self.ringWidget.width()),
            int(self.ringWidget.y()) + int(self.ringWidget.height()),
        )
        screenDip: tuple[int, int, int, int] | None = None
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            geo = screen.geometry()
            screenDip = (
                geo.left(),
                geo.top(),
                geo.right() + 1,
                geo.bottom() + 1,
            )
        taskbarDip: tuple[int, int, int, int] | None = None
        physicalTaskbar = readPrimaryTaskbarRectPhysical(self.logger)
        if physicalTaskbar is not None and screenDip is not None:
            dipTaskbar = convertRectToDip(physicalTaskbar, dpr)
            if isRectInside(dipTaskbar, screenDip):
                taskbarDip = dipTaskbar
        screenDip = screenDip or ringDip
        hotDip = calculateClickHotRect(
            ringDip,
            taskbarDip,
            screenDip,
            CLICK_PAD_ALONG,
            CLICK_PAD_CROSS,
        )
        physX: int = int(round(hotDip[0] * dpr))
        physY: int = int(round(hotDip[1] * dpr))
        physR: int = int(round(hotDip[2] * dpr))
        physB: int = int(round(hotDip[3] * dpr))
        if not (physX <= x < physR and physY <= y < physB):
            return False

        # 环自己能收到就放行（常态路径，走 Qt 事件）
        if windowFromPoint(x, y) == hwnd:
            return False

        # 被抢走：立刻返回 True 吞掉事件，重逻辑全部投递回 UI 线程。
        # WH_MOUSE_LL 回调受 LowLevelHooksTimeout 约束，QUNS 查询、z 链枚举、
        # 全局输入注入都可能超时，而超时会被系统静默摘钩且没有任何通知。
        # 回调里到此为止只做过几次属性读取 + 一次 WindowFromPoint，是微秒级。
        hitX: int = int(round(x / dpr))
        hitY: int = int(round(y / dpr))
        QTimer.singleShot(
            0, partial(self._processSwallowedRightClick, hitX, hitY)
        )
        self.logger.debug("鼠标守卫：吞下被抢走的右键 (%d, %d)，转到 UI 线程处理", x, y)
        return True

    # 被吞右键的 UI 线程后续处理（重逻辑绝不留在钩子回调里）
    def _processSwallowedRightClick(self, hitX: int, hitY: int) -> None:
        """主线程里做呼出态判定、按白名单补发 Esc、再延迟弹菜单。

        分两种情况发不发 Esc（第二十五轮）：
          - 常态且前台是 shell UI：补一个 Esc 收掉开始菜单，解除输入压制；
          - 呼出态（全屏游戏按 Win 呼出任务栏）：**不发 Esc**，Esc 会把
            整套 shell UI 连带收掉，任务栏一退环跟着隐藏（"右击后全消失"）。
        另外无论哪种情况，Esc 都必须先过 ESC_SAFE_FOREGROUND_CLASSES 白名单，
        避免误判时把前台的普通应用/游戏/对话框关掉。
        """
        if self.isQuitting or self.isWarmingUp or self.isFullscreenHidden:
            return
        # 拖动中不弹菜单：拖到一半若右键被守卫吞掉，会在拖动过程中弹出面板
        if self.ringWidget.isDraggingState:
            return
        summoned: bool = isTaskbarSummonedOverFullscreen(self.logger)
        if not summoned and shouldInjectEscape(
            readForegroundWindowClass(self.logger), self.logger
        ):
            injectEscapeKey(self.logger)
        QTimer.singleShot(
            RIGHTCLICK_MENU_DELAY_MS,
            lambda: self.showContextMenu(QPoint(hitX, hitY)),
        )

    # 前台窗口变化的钩子回调（系统线程，只自增计数）
    def _onForegroundChangedFromHook(self) -> None:
        """钩子线程里调用：只在锁内自增计数，绝不碰 Qt 对象。"""
        with self.foregroundLock:
            self.foregroundVersion += 1

    # 消费前台变化：把环重新抬到 topmost 最前，并同步一次任务栏可见性
    def consumeForegroundChanges(self) -> None:
        """前台一变就做两件事：重新断言置顶 + 立刻同步任务栏可见性。

        置顶部分（第二十/二十一轮）：立即置顶一次，再在 150/400/900ms 连发补强，
        对抗开始菜单开/关时 shell 重排任务栏的赛跑。

        可见性部分（第二十二轮）：任务栏被呼出/收回总是伴随前台变化
        （Win 键、开始菜单、游戏失焦），原来只靠 1 秒位置校准定时器，
        用户在游戏里按 Win 呼出任务栏后指示环最长要等 1 秒才出现；
        改为前台变化即刻 reposition（内部先跑 syncFullscreenVisibility）。
        """
        with self.foregroundLock:
            if self.isQuitting or self.isWarmingUp or self.foregroundVersion == 0:
                self.foregroundVersion = 0
                return
            self.foregroundVersion = 0
        if not self.isFullscreenHidden:
            self.enforceRingTopmost()
            for delay in TOPMOST_BURST_DELAYS_MS:
                QTimer.singleShot(delay, self.enforceRingTopmost)
        # 无论当前是否隐藏，都要立刻同步一次任务栏可见性：
        # 隐藏态正是靠这里在"任务栏被呼出"的瞬间恢复显示
        self.reposition()

    # 强制把指示环置顶（限流，避免高频前台切换时狂调 SetWindowPos）
    def enforceRingTopmost(self) -> bool:
        """用 SetWindowPos(HWND_TOPMOST) 重新断言置顶。

        Returns:
            True 表示成功。
        """
        if self.isQuitting or self.isFullscreenHidden:
            return False
        now: float = time.monotonic()
        if now - self.lastTopmostAt < TOPMOST_MIN_INTERVAL_SECONDS:
            return False
        self.lastTopmostAt = now
        try:
            hwnd: int = int(self.ringWidget.winId())
        except (RuntimeError, AttributeError) as exc:
            self.logger.debug("取窗口句柄失败，跳过置顶：%s", exc)
            return False
        isOk: bool = enforceTopmost(hwnd, self.logger)
        if isOk:
            self.logger.debug("前台变化：已重新断言指示环置顶")
        return isOk

    # 计算指示环应处的左上角坐标：自由拖动开＝用户位置，关＝任务栏吸附位
    def resolveRingPosition(self) -> tuple[int, int] | None:
        """按当前状态算出指示环左上角坐标（DIP）。

        两条路径：
            - 自由拖动关闭（默认）→ 按任务栏实际位置吸附，行为与旧版完全一致；
            - 自由拖动开启 → 用用户拖到的坐标，并夹紧到**工作区**内，
              避免环压住任务栏图标（整窗命中层会吃掉点击）。

        Returns:
            (x, y)；拿不到主屏时返回 None。
        """
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.logger.warning("拿不到主屏信息，跳过定位")
            return None

        # 步骤 1：取屏幕/工作区矩形（Qt 已给出 DIP），并把任务栏矩形换算成 DIP
        geometry = screen.geometry()
        available = screen.availableGeometry()
        screenRect: tuple[int, int, int, int] = (
            geometry.left(),
            geometry.top(),
            geometry.right() + 1,
            geometry.bottom() + 1,
        )
        workRect: tuple[int, int, int, int] = (
            available.left(),
            available.top(),
            available.right() + 1,
            available.bottom() + 1,
        )
        dpr: float = float(screen.devicePixelRatio()) or 1.0
        taskbarRect: tuple[int, int, int, int] | None = None
        physicalTaskbar = readPrimaryTaskbarRectPhysical(self.logger)
        if physicalTaskbar is not None:
            dipTaskbar = convertRectToDip(physicalTaskbar, dpr)
            # 自动隐藏的任务栏会被挪到屏幕外，此时当作"没有任务栏"处理
            if isRectInside(dipTaskbar, screenRect):
                taskbarRect = dipTaskbar
            else:
                self.logger.debug("任务栏在屏幕外（可能自动隐藏），按无任务栏处理")

        side: int = self.ringWidget.width()
        # 步骤 2：有落点就用用户坐标（与开关状态无关——关闭＝锁定，位置照样生效），
        #         夹紧到工作区防越界、防压住任务栏图标
        if self.config.freeDragX is not None:
            freeX: int = int(self.config.freeDragX)
            freeY: int = int(self.config.freeDragY or 0)
            x, y, _, _ = clampRect(freeX, freeY, side, side, workRect)
            return int(x), int(y)
        # 步骤 3：默认路径——按任务栏吸附
        x, y, _, _ = calculateRingRect(screenRect, workRect, taskbarRect, side)
        return int(x), int(y)

    # 计算并应用窗口位置
    def reposition(self, keepMenu: bool = False) -> None:
        """按任务栏实际位置与屏幕几何重新摆放指示环。

        每次定位前先同步一次"是否全屏"：全屏游戏里任务栏是隐藏的，
        指示环也必须一起隐藏，否则会直接盖在游戏画面上。
        """
        # 步骤 0.0：顺带做一次钩子判活（1 秒定时器已有，不新增定时器）。
        # 已安装且近期有回调时只是一次浮点比较，开销可忽略。
        self.mouseGuard.ensureAlive()
        # 步骤 0：全屏优先——已隐藏时连任务栏都不用读，直接返回
        if self.syncFullscreenVisibility():
            return
        # 步骤 0.5：正在拖动时绝不抢位置。
        # 这个定时器每秒跑一次，拖动过程中若照常 move()，窗口会被从鼠标下面拽回原位，
        # 松手时 pos() 记录到的就是"被拽回后"的坐标 —— 表现为「松手跳回原位」。
        if self.ringWidget.isDraggingState:
            return
        # 步骤 1：算出目标位置（自由拖动 / 任务栏吸附），全屏判定与置顶共用同一出口
        position: tuple[int, int] | None = self.resolveRingPosition()
        if position is None:
            return
        x, y = position
        moved: bool = False
        if self.ringWidget.x() != x or self.ringWidget.y() != y:
            self.ringWidget.move(x, y)
            moved = True
            self.logger.debug(
                "指示环定位到 (%d, %d)，自由拖动=%s", x, y, self.isFreeDragEnabled
            )
        # 环被挪走时，贴在它旁边弹出的菜单就失去了依附：
        # 关闭自由拖动跳回任务栏、分辨率变化重排都走这条路径，留着菜单会残留在屏幕另一头。
        # 例外 keepMenu：切图标大小时环会重排、位置会变，但用户正要在菜单里连续对比尺寸，
        # 这时不能把菜单收掉（2026-11-15 用户要求）。
        if moved and not keepMenu:
            self.hideMenuPanel()
        # 步骤 2：置顶。Qt 的 raise_() 对 topmost 窗口可能被系统忽略，
        #         这里再用 SetWindowPos 断言一次；限流由 enforceRingTopmost 内部处理
        self.ringWidget.raise_()
        self.enforceRingTopmost()

    # 环境变化回调（分辨率/缩放/任务栏变化）
    def onEnvironmentChanged(self) -> None:
        """去抖后重新定位。"""
        self.envChangeTimer.start()

    # 内部别名，供信号连接使用
    def _onEnvironmentChanged(self) -> None:
        """原生消息过滤器调用的入口。"""
        self.onEnvironmentChanged()

    # 双击：循环到下一档
    def cycleMode(self) -> None:
        """按配置顺序循环切换模式。

        当前模式未知时**不下发任何写入**：盲猜档位可能把用户的机器切到不想去的模式。
        """
        if self.isCalibrating:
            self.showToast("正在校准模式值，请稍候")
            return
        if self.status is RingStatus.DENIED:
            self.showToast("需要管理员权限，无法切换模式")
            self.logger.warning("双击切模式被拒绝：权限不足")
            return
        if self.currentMode is None:
            self.reportUnknownMode()
            return
        # 循环里只有一档时双击等于「原地不动」：不写盘、不提示，保持当前档位
        if len(self.config.cycleOrder) <= 1:
            self.logger.info(
                "循环档位只有一个（%s），双击保持当前档位不切换", self.config.cycleOrder[0].value
            )
            return
        targetMode: RingMode = self.config.nextMode(self.currentMode)
        self.logger.info("双击切档：%s -> %s", self.config.describeMode(self.currentMode), self.config.describeMode(targetMode))
        self.requestMode(targetMode)

    # 当前模式未知时的统一处理：提示一次，绝不写入
    def reportUnknownMode(self) -> None:
        """提示「当前模式未知」并记录日志，不做任何写入。"""
        self.logger.warning(
            "当前模式未知（状态=%s），拒绝切换档位；如需诊断请运行 LegionRing.exe --probe",
            self.status.value,
        )
        self.showToast(
            "当前模式未知，无法切换（请查看日志或运行 --probe 诊断）",
            cooldownKey="unknownMode",
            cooldownMs=TOAST_COOLDOWN_MS,
        )

    # 请求切换到指定模式
    def requestMode(self, targetMode: RingMode) -> None:
        """下发一次模式切换请求。

        Args:
            targetMode: 目标模式。
        """
        if self.isCalibrating:
            self.showToast("正在校准模式值，请稍候")
            return
        if self.status is RingStatus.DENIED:
            self.showToast("需要管理员权限，无法切换模式")
            return
        if self.currentMode is None:
            self.reportUnknownMode()
            return
        if self.isWriteInFlight:
            self.showToast("上一次切换尚未完成")
            return
        # 步骤 1：目标档位必须在 SWITCHABLE_MODES 里（四档都已在，这里是防御性检查，
        # 防止以后新增模式枚举却忘了开放切换时被盲写）
        if not isSwitchable(targetMode):
            self.logger.warning(
                "拒绝切换到 %s：该档位未开放切换",
                self.config.describeMode(targetMode),
            )
            self.showToast(
                f"「{labelForMode(targetMode)}」不支持切换",
                cooldownKey="unswitchable",
                cooldownMs=TOAST_COOLDOWN_MS,
            )
            return
        value: int | None = self.config.valueForMode(targetMode)
        if value is None:
            self.showToast(f"配置缺少「{labelForMode(targetMode)}」的档位值，请先校准")
            self.logger.error("模式 %s 没有可用写入值，映射=%s", targetMode.value, self.config.modeValueMap)
            return
        # 步骤 1.1：下发前再过一次白名单，避免配置里被塞进任意整数
        # （WmiControl 还有最后一道关口，这里先给出更友好的提示）
        if value not in ALLOWED_SET_VALUES:
            self.logger.warning(
                "拒绝切换到 %s：写入值 %s 不在白名单 %s 里",
                targetMode.value,
                value,
                sorted(ALLOWED_SET_VALUES),
            )
            self.showToast("档位值非法，请重新校准模式值")
            return
        if targetMode is self.currentMode and self.currentRawValue == value:
            self.logger.info("已经是「%s」，忽略切换", labelForMode(targetMode))
            return

        # 步骤 1：登记写入状态，避免并发写
        self.isWriteInFlight = True
        self.modeBeforeWrite = self.currentMode
        self.pendingMode = targetMode
        self.pendingWriteValue = value
        self.logger.info("请求切换到 %s，写入值 %d", self.config.describeMode(targetMode), value)
        requestId: int | None = self.wmiService.writeSmartFanModeAsync(value, self.onWriteResult)
        if requestId is None:
            self.isWriteInFlight = False
            self.pendingMode = None
            self.showToast("WMI 服务不可用，切换失败")
            self.logger.error("写入请求未能下发")

    # 处理写入结果
    def onWriteResult(self, result: WmiWriteResult) -> None:
        """写入成功后立即回读确认，失败则保留原状态。"""
        self.isWriteInFlight = False
        if not result.isOk:
            failedMode: RingMode | None = self.pendingMode
            failedValue: int | None = self.pendingWriteValue
            self.pendingMode = None
            self.pendingWriteValue = None
            self.modeBeforeWrite = None
            # 提示里带上目标档位与写入值，方便下次排查到底是哪一档写不进去
            if failedMode is None:
                self.showToast("切换失败")
            else:
                self.showToast(
                    f"切换失败：无法切换到 {labelForMode(failedMode)}({failedValue})"
                )
            self.logger.warning(
                "模式切换失败（目标 %s，写入值 %s，%s）：%s",
                failedMode.value if failedMode is not None else "未知",
                failedValue,
                result.errorKind.value,
                result.message,
            )
            return
        self.logger.info("写入已下发，%dms 后回读确认", WRITE_CONFIRM_DELAY_MS)
        QTimer.singleShot(WRITE_CONFIRM_DELAY_MS, self.confirmAfterWrite)

    # 回读确认写入结果
    def confirmAfterWrite(self) -> None:
        """回读一次，验证模式确实变成了目标值。"""
        pendingMode: RingMode | None = self.pendingMode
        modeBefore: RingMode | None = self.modeBeforeWrite
        if pendingMode is None:
            return

        def onResult(result: WmiReadResult) -> None:
            self.onReadResult(result)
            if not result.isOk:
                self.pendingMode = None
                self.pendingWriteValue = None
                self.modeBeforeWrite = None
                return
            actualMode, _ = self.config.resolveMode(int(result.value))  # 上面已保证非 None
            if actualMode is not pendingMode:
                self.logger.warning(
                    "回读不一致：期望 %s，实际 %s（原始值 %s），保留原显示",
                    pendingMode.value,
                    actualMode.value,
                    result.value,
                )
                self.currentMode = modeBefore
                self.refreshWindowState()
                self.showToast(f"切换失败：无法切换到 {labelForMode(pendingMode)}({self.pendingWriteValue})")
            else:
                self.logger.info("模式切换确认成功：%s", self.config.describeMode(actualMode))
            self.pendingMode = None
            self.pendingWriteValue = None
            self.modeBeforeWrite = None

        if self.wmiService.readSmartFanModeAsync(onResult) is None:
            self.logger.debug("回读请求未发起（服务忙），交由常规轮询确认")
            self.pendingMode = None
            self.pendingWriteValue = None
            self.modeBeforeWrite = None

    # 构建右键菜单面板（按当前状态填充，不显示）
    def buildContextMenu(
        self,
        withCalibration: bool = False,
        resize: bool = True,
        resetAppearance: bool = False,
    ) -> CapsuleMenu:
        """构建自绘右键菜单面板（未显示），便于自测脚本检查控件。

        面板自上而下：2×2 档位胶囊 → 循环档位 → 图标大小分段 → 主题分段 →
        自由拖动 → 开机自启 → 退出（行尾右侧显示版本号）。
        「校准模式值」只在 Shift + 右键时出现（withCalibration=True），常规右键看不到。

        Args:
            withCalibration: 是否插入校准行。

        Returns:
            已接好信号的面板；调用方负责 popupAt（面板常驻，不需要销毁）。
        """
        # 步骤 1：模式未知、未就绪或正在校准时，四格全部置灰，禁止盲切
        isModeSelectable: bool = (
            self.status is RingStatus.READY
            and self.currentMode is not None
            and not self.isCalibrating
        )
        # 上方 2×2 网格**固定展示全部可切换档位**：循环档位只决定双击轮转范围，
        # 不能因为某档被移出循环就把它的按钮从菜单里拿掉（用户要求切档按钮常驻）。
        switchableOrder: list[RingMode] = [
            mode for mode in SWITCHABLE_MODES if isSwitchable(mode)
        ]
        self.menuWithCalibration = withCalibration
        panel: CapsuleMenu = self.ensureMenuPanel()
        if resetAppearance:
            # 每次右键打开都从「外观收起」开始；刷新（换主题等）时保持展开状态
            panel.resetAppearanceVisible()
        panel.rebuild(
            themeName=self.config.menuTheme,
            switchableModes=switchableOrder,
            currentMode=self.currentMode,
            iconSize=self.config.iconSize,
            iconSizes=ALLOWED_ICON_SIZES,
            autoStartEnabled=self.isAutoStartEnabled,
            freeDragEnabled=self.isFreeDragEnabled,
            canSwitchModes=isModeSelectable,
            isCalibrating=self.isCalibrating,
            showCalibration=withCalibration,
            # 复位开关的 OFF 表示环不在初始位置（有自定义坐标）
            isPositionDefault=self.config.freeDragX is None,
            cycleModes=list(self.config.cycleOrder),
            appVersion=self.appVersion,
            panelCorner=self.config.panelCorner,
            resize=resize,
        )
        return panel

    # 取（必要时创建）常驻的菜单面板
    def ensureMenuPanel(self) -> CapsuleMenu:
        """返回常驻菜单面板，首次调用时创建并接线。"""
        if self.menuPanel is None:
            self.menuPanel = CapsuleMenu(self.logger)
            self.menuPanel.modeSelected.connect(
                lambda mode: self.runMenuAction(lambda: self.requestMode(mode))
            )
            # 主题、图标大小都是「原地刷新继续用」，不收菜单
            self.menuPanel.iconSizeSelected.connect(
                lambda size: self.setIconSize(size)
            )
            self.menuPanel.themeSelected.connect(lambda name: self.setMenuTheme(name))
            # 圆角档位原地重绘，不重建面板（避免切档时整块闪一下）
            self.menuPanel.cornerSelected.connect(
                lambda corner: self.setPanelCorner(corner)
            )
            self.menuPanel.calibrationRequested.connect(
                lambda: self.runMenuAction(self.startCalibration)
            )
            self.menuPanel.autoStartToggled.connect(
                lambda: self.runMenuAction(self.onAutoStartTriggered)
            )
            self.menuPanel.freeDragToggled.connect(
                lambda: self.runMenuAction(self.onFreeDragToggled)
            )
            # 循环档位是「原地刷新继续用」，与主题/图标大小同类别，不收菜单
            self.menuPanel.cycleModeToggled.connect(
                lambda mode, enabled: self.onCycleModeToggled(mode, enabled)
            )
            self.menuPanel.positionResetRequested.connect(
                lambda: self.runMenuAction(self.onResetPosition)
            )
            self.menuPanel.quitRequested.connect(lambda: self.quit())
        return self.menuPanel

    # 切换菜单主题并立即重绘面板
    def setMenuTheme(self, themeName: str) -> None:
        """持久化菜单主题，并让已打开的面板立即刷新。

        刷新不能同步做：本方法是在主题分段的点击处理里被调到的，
        同步重建会把正在派发事件的控件自己删掉。所以延到下一轮事件循环。
        """
        if not self.config.setMenuTheme(themeName):
            self.showToast("主题未能保存到配置文件")
            self.logger.warning("菜单主题保存失败")
            return
        self.logger.info("菜单主题切换为 %s", self.config.menuTheme)
        QTimer.singleShot(0, self.refreshMenuPanel)

    # 菜单「循环档位」的显式槽：落盘并原地刷新面板
    def onCycleModeToggled(self, mode: RingMode, shouldEnable: bool) -> None:
        """处理循环档位的加入 / 移出。

        至少保留 `MIN_CYCLE_MODES` 档；被拒绝时让那颗胶囊抖一下，
        不弹文字、不关面板，方便用户连续点几档。

        Args:
            mode: 被点击的档位。
            shouldEnable: True 表示点击后应参与循环。
        """
        orderLength: int = len([item for item in self.config.cycleOrder])
        if shouldEnable is False and orderLength <= MIN_CYCLE_MODES:
            # 最后一档不允许取消（否则没有可循环的对象），静默忽略、不做任何动画
            self.logger.info(
                "循环档位至少保留 %d 档，忽略移出 %s", MIN_CYCLE_MODES, mode.value
            )
            return
        if not self.config.setCycleMode(mode, shouldEnable):
            self.showToast("循环档位未能保存到配置文件")
            self.logger.warning("循环档位保存失败")
            return
        self.logger.info(
            "循环档位更新：%s %s，当前顺序=%s",
            mode.value,
            "参与循环" if shouldEnable else "移出循环",
            [item.value for item in self.config.cycleOrder],
        )
        # 原地只改四颗胶囊的颜色：不重建面板，否则会空一帧（用户看到菜单「闪一下」）
        if self.menuPanel is not None:
            self.menuPanel.applyCycleState(list(self.config.cycleOrder))

    # 按当前状态原地重建已打开的面板（保持弹出状态与位置）
    def refreshMenuPanel(self) -> None:
        """立即把面板重建成最新主题/状态，不关闭弹层，也不闪。"""
        panel: CapsuleMenu | None = self.menuPanel
        if panel is None or not panel.isVisible():
            return
        anchor: QPoint = panel.pos()
        sizeBefore: QSize = panel.size()
        hadFocus: bool = panel.hasFocus()
        # 换主题要重建控件：重建期间关掉重绘，避免中间态被画出来。
        # 高度塌陷已在 CapsuleMenu.rebuild 里从源头解决（先挂新内容再摘旧内容）。
        panel.setUpdatesEnabled(False)
        try:
            # 换主题不改布局尺寸，重建后不重算窗口大小，避免高度塌陷造成闪烁
            self.buildContextMenu(self.menuWithCalibration, resize=False)
        finally:
            panel.setUpdatesEnabled(True)
        if panel.size() != sizeBefore:
            panel.move(anchor)
        panel.update()
        # 必须把焦点交回面板：重建销毁了原来的焦点控件，Qt 会先发 focusOut，
        # 若焦点不回来，hideIfFocusLost 就会把面板收起 —— 换主题时菜单消失，
        # 用户没法连续对比（2026-11-15 与 2026-11-28 各踩过一次）。
        # 面板本来就是活动窗口，activateWindow 对已激活窗口是空操作，不会引入闪烁。
        if hadFocus or panel.isVisible():
            panel.raise_()
            panel.activateWindow()
            panel.setFocus(Qt.FocusReason.OtherFocusReason)

    # 收起右键菜单（环挪走时用，避免菜单残留在旧位置）
    def hideMenuPanel(self) -> None:
        """把右键菜单收起来；没打开时什么也不做。"""
        panel: CapsuleMenu | None = self.menuPanel
        if panel is None or not panel.isVisible():
            return
        panel.hide()
        self.logger.debug("指示环位置变化，已收起右键菜单")

    # 执行菜单动作并立即收起菜单（切换主题除外）
    def runMenuAction(self, action) -> None:  # noqa: N802 - 与 Qt 风格保持一致
        """先收起菜单，再执行动作。

        菜单是 Popup，动作跑完还留着一个状态已变的旧面板很别扭（用户要求
        「除切换主题外，所有操作点完菜单立即消失」）。先收再执行，也顺便保证
        「重置位置」这类会挪动环的动作不会触发二次收起。
        """
        self.hideMenuPanel()
        action()

    # 菜单「开机自启」的显式槽：按当前缓存取反得到目标状态
    def onAutoStartTriggered(self) -> None:
        """处理「开机自启」菜单点击：目标 = 当前缓存取反。

        QAction 触发时点击已经先把 checked 翻转成 True，若直接依赖 checked，
        「点开启」会变成「关闭」——这正是用户遇到的 bug。所以这里只信缓存。
        """
        targetState: bool = not self.isAutoStartEnabled
        self.logger.info(
            "菜单触发开机自启：缓存=%s → 目标=%s", self.isAutoStartEnabled, targetState
        )
        self.toggleAutoStart(targetState)

    # 弹出上下文菜单
    def showContextMenu(self, globalPos: QPoint, withCalibration: bool = False) -> None:
        """显示右键菜单。

        Args:
            globalPos: 弹出位置（全局坐标）。
            withCalibration: True 时多出「校准模式值」一行（Shift + 右键）。
        """
        panel: CapsuleMenu = self.buildContextMenu(withCalibration, resetAppearance=True)
        self.logger.debug(
            "弹出右键菜单于 (%d, %d)，校准入口=%s", globalPos.x(), globalPos.y(), withCalibration
        )
        # 每次打开菜单顺手在后台刷新一次自启状态，下次打开即为最新
        self.refreshAutoStartStateAsync()
        try:
            panel.popupAt(globalPos)
        except Exception as exc:  # noqa: BLE001 - 菜单异常不能拖垮主循环
            self.logger.error("右键菜单异常：%s", exc)

    # 调整图标尺寸
    def setIconSize(self, size: int) -> None:
        """切换指示环尺寸并持久化。

        菜单保持打开：尺寸变化会让环重排、位置跟着变，但用户正在菜单里连续对比
        三个尺寸，收起来就没法比了（2026-11-15 用户要求）。
        """
        if not self.config.setIconSize(size):
            self.showToast("尺寸未能保存到配置文件")
            self.logger.warning("图标尺寸保存失败")
        self.ringWidget.setRingSize(self.config.iconSize)
        self.reposition(keepMenu=True)
        self.logger.info("图标尺寸切换为 %d DIP", self.config.iconSize)
        # 滑杆控件自己就能原地换选中态：不重建面板，避免整块闪一下
        if self.menuPanel is not None and self.menuPanel.iconSlider is not None:
            self.menuPanel.iconSlider.setActiveValue(self.config.iconSize)

    # 调整菜单面板圆角并持久化（原地重绘，不重建、不改变面板尺寸）
    def setPanelCorner(self, corner: int) -> None:
        """切换圆角档位：只改绘制圆角，面板高度与布局完全不变。"""
        if not self.config.setPanelCorner(corner):
            self.showToast("圆角未能保存到配置文件")
            self.logger.warning("面板圆角保存失败")
            return
        self.logger.info("面板圆角切换为 %d DIP", self.config.panelCorner)
        if self.menuPanel is not None:
            self.menuPanel.applyPanelCorner(self.config.panelCorner)

    # 后台刷新开机自启状态（schtasks 查询可能要上百毫秒，不能放 UI 线程）
    def refreshAutoStartStateAsync(self, expected: bool | None = None) -> None:
        """在守护线程里查询一次自启状态，结果通过信号回主线程更新缓存。

        Args:
            expected: 期望状态；不为 None 时额外发一条复核信号，
                用于「操作后自证」——日志里能看到期望与实际的对比。
        """
        if self.isAutoStartRefreshing:
            return
        self.isAutoStartRefreshing = True

        def runQuery() -> None:
            """在工作线程里跑查询，异常一律当作未开启。"""
            try:
                isEnabled: bool = self.autoStart.isEnabled()
            except Exception as exc:  # noqa: BLE001 - 查询失败不能影响界面
                self.logger.warning("查询开机自启状态失败：%s", exc)
                isEnabled = False
            finally:
                self.isAutoStartRefreshing = False
            self.autoStartStateRefreshed.emit(bool(isEnabled))
            if expected is not None:
                self.autoStartStateVerified.emit(bool(expected), bool(isEnabled))

        threading.Thread(target=runQuery, name="AutoStartQuery", daemon=True).start()

    # 接收后台线程的自启状态
    def onAutoStartStateRefreshed(self, isEnabled: bool) -> None:
        """把查询结果写进缓存，供下次打开菜单使用。"""
        if isEnabled != self.isAutoStartEnabled:
            self.logger.info("开机自启状态刷新为 %s", isEnabled)
        self.isAutoStartEnabled = isEnabled

    # 接收「操作后复核」结果
    def onAutoStartStateVerified(self, expected: bool, actual: bool) -> None:
        """打印期望与真实的对比；不一致时补一条 warning。"""
        expectedText: str = "开启" if expected else "关闭"
        actualText: str = "开启" if actual else "关闭"
        if expected == actual:
            self.logger.info("复核开机自启：期望=%s，实际=%s", expectedText, actualText)
            return
        self.logger.warning(
            "复核开机自启不一致：期望=%s，实际=%s（可能被组策略/权限拦截，详见上文 schtasks 输出）",
            expectedText,
            actualText,
        )
        self.showToast(
            f"开机自启复核不一致：期望{expectedText}，实际{actualText}",
            cooldownKey="autostartMismatch",
            cooldownMs=TOAST_COOLDOWN_MS,
        )

    # 切换开机自启（schtasks 放后台，UI 线程绝不阻塞）
    def toggleAutoStart(self, shouldEnable: bool) -> None:
        """开启或关闭开机自启，操作放后台线程并在完成后复核。

        schtasks 单次最长 12 秒，同步调用会把 UI 卡住。这里先乐观更新缓存
        让菜单立刻反映用户意图，真正的 enable/disable 交给守护线程，结果
        通过信号回主线程再落 toast 与复核；连点由 isAutoStartBusy 去抖。

        Args:
            shouldEnable: 目标状态（True=开启，False=关闭）。
        """
        if self.isAutoStartBusy:
            self.showToast("开机自启设置正在处理，请稍候")
            return
        previous: bool = self.isAutoStartEnabled
        self.isAutoStartBusy = True
        # 乐观更新：菜单下次打开立刻反映目标状态，不必等后台跑完
        self.isAutoStartEnabled = shouldEnable
        self.logger.info(
            "开机自启操作：目标状态=%s（操作前缓存=%s）", shouldEnable, previous
        )
        # 在发起线程就捕获可调用对象：后台线程不再查 self.autoStart，
        # 避免运行期/测试里对象被替换后行为漂移
        operation = self.autoStart.enable if shouldEnable else self.autoStart.disable

        def runToggle() -> None:
            """工作线程里跑 schtasks，异常也要回传一个结果对象。"""
            try:
                result: AutoStartResult = operation()
            except Exception as exc:  # noqa: BLE001 - 后台线程绝不能静默死掉
                self.logger.error("自启操作异常：%s", exc)
                result = AutoStartResult(isOk=False, message=f"自启设置异常：{exc}")
            self.autoStartToggled.emit(shouldEnable, previous, result)

        threading.Thread(
            target=runToggle, name="AutoStartToggle", daemon=True
        ).start()

    # 取「开机自启」行的全局矩形，把提示锚定到刚点的那个开关旁
    def autoStartRowRect(self) -> QRect | None:
        """返回菜单里「开机自启」行的全局矩形；菜单没打开时返回 None。

        菜单很大（272×570），按圆环算位置会把提示挤到屏幕角落（用户实测
        「提示跑到菜单左上角外面」），所以点开关后的反馈直接锚在这一行上。
        """
        panel: CapsuleMenu | None = self.menuPanel
        if panel is None or not panel.isVisible() or panel.autoStartRow is None:
            return None
        row = panel.autoStartRow
        return QRect(row.mapToGlobal(QPoint(0, 0)), row.size())

    # 接收后台切换结果（主线程）
    def onAutoStartToggled(
        self, shouldEnable: bool, previous: bool, result: AutoStartResult
    ) -> None:
        """落 toast / 失败回滚缓存 / 触发一次异步复核。"""
        self.isAutoStartBusy = False
        if result.isOk:
            self.isAutoStartEnabled = shouldEnable
            self.showToast(result.message, anchorRect=self.autoStartRowRect())
            self.logger.info("自启操作成功：%s", result.message)
        else:
            # 失败时回滚到操作前的缓存值，避免乐观更新留下错误状态
            self.isAutoStartEnabled = previous
            self.showToast(
                trimText(f"自启设置失败：{result.message}", TOAST_MESSAGE_MAX_CHARS),
                anchorRect=self.autoStartRowRect(),
            )
            self.logger.error("自启操作失败：%s", result.message)
        # 复核一次真实状态，日志里打印「期望 vs 实际」，不一致会告警
        self.refreshAutoStartStateAsync(expected=shouldEnable if result.isOk else None)

    # 菜单里切换「自由拖动」
    def onFreeDragToggled(self) -> None:
        """切换自由拖动开关。

        关闭 = **锁定在当前位置**：不清坐标、不吸附回任务栏，环原地不动，
        菜单也不需要收起（位置没变）。想回左下角走「重置位置」。
        """
        target: bool = not self.isFreeDragEnabled
        self.isFreeDragEnabled = target
        if not self.config.setFreeDragEnabled(target):
            self.showToast("拖动设置未能保存到配置文件")
            self.logger.warning("自由拖动设置保存失败")
        self.ringWidget.setDraggable(target)
        self.logger.info("自由拖动：%s", "开启" if target else "关闭（锁定当前位置）")
        # 操作提示不再走 toast：菜单里「自由拖动」后面常驻「Shift+Click」徽标，
        # 静态说明不会飘走，也不用担心弹出的提示条离圆环太远。

    # 点「复位」开关：把环送回任务栏初始位置（开了自由拖动才会出现这一格）
    def onResetPosition(self) -> None:
        """清空保存的坐标并立即重排，把指示环送回左下角。

        菜单是 Popup、位置不跟随环；`reposition()` 检测到实际移动后会顺手收起菜单，
        所以这里不用单独处理。
        """
        self.config.clearFreeDragPosition()
        self.reposition()
        self.logger.info("点击锁：位置已重置到任务栏初始位置")

    # 拖动结束：记录落点（只在自由拖动开启时生效）
    def onRingDragFinished(self, position: QPoint) -> None:
        """保存 Shift+左键拖动后的位置。

        Args:
            position: 窗口左上角全局坐标（DIP）。
        """
        if not self.isFreeDragEnabled:
            return
        if not self.config.setFreeDragPosition(position.x(), position.y()):
            self.showToast("位置未能保存到配置文件")
            self.logger.warning("自由拖动位置保存失败")
            return
        self.logger.info("指示环拖到 (%d, %d)", position.x(), position.y())

    # 开始校准模式值
    def startCalibration(self) -> None:
        """依次写入 1/2/3 并读回，最后恢复原值。"""
        if self.isCalibrating:
            self.showToast("校准已在进行中")
            return
        if self.status is RingStatus.DENIED:
            self.showToast("需要管理员权限，无法校准")
            return
        if not self.hasPermission:
            self.showToast("需要管理员权限，无法校准")
            return

        # 步骤 1：记录进入前的原值，失败也要能恢复
        self.isCalibrating = True
        self.calibrationIndex = 0
        self.calibrationRecords = {}
        self.calibrationOriginalValue = self.currentRawValue
        if self.calibrationOriginalValue is None and self.currentMode is not None:
            self.calibrationOriginalValue = self.config.valueForMode(self.currentMode)
        self.logger.info(
            "开始校准模式值，进入前原始值=%s", self.calibrationOriginalValue
        )
        self.showToast("开始校准：将依次切换三档，约 6 秒", 2200)
        self.refreshWindowState()
        QTimer.singleShot(CALIBRATION_START_DELAY_MS, self.calibrationSetNext)

    # 校准时序：写入下一档
    def calibrationSetNext(self) -> None:
        """写入下一个候选值，1.5 秒后读回。"""
        if not self.isCalibrating:
            return
        if self.calibrationIndex >= len(CALIBRATION_SET_VALUES):
            self.calibrationRestore()
            return

        setValue: int = CALIBRATION_SET_VALUES[self.calibrationIndex]
        self.logger.info("校准写入档位 %d", setValue)

        def onWrite(result: WmiWriteResult) -> None:
            if not result.isOk:
                self.logger.error("校准写入 %d 失败：%s", setValue, result.message)
                self.showToast("校准失败，正在恢复原值")
                self.calibrationRestore()
                return
            QTimer.singleShot(CALIBRATION_WAIT_MS, partial(self.calibrationReadBack, setValue))

        if self.wmiService.writeSmartFanModeAsync(setValue, onWrite) is None:
            self.logger.error("校准写入请求未能下发，终止校准")
            self.showToast("校准失败，WMI 不可用")
            self.isCalibrating = False
            self.refreshWindowState()

    # 校准时序：读回上一个档位的实际值
    def calibrationReadBack(self, setValue: int) -> None:
        """读回本次写入后设备报告的原始值。"""
        if not self.isCalibrating:
            return

        def onRead(result: WmiReadResult) -> None:
            if result.isOk:
                self.calibrationRecords[setValue] = int(result.value)  # 上面已保证非 None
                self.logger.info("校准结果：写入 %d 读回 %d", setValue, result.value)
            else:
                self.logger.warning("校准读回 %d 失败：%s", setValue, result.message)
            self.calibrationIndex += 1
            self.calibrationSetNext()

        if self.wmiService.readSmartFanModeAsync(onRead) is None:
            self.logger.warning("校准读回请求未发起，跳过该档位")
            self.calibrationIndex += 1
            QTimer.singleShot(200, self.calibrationSetNext)

    # 校准时序：恢复进入前的原值
    def calibrationRestore(self) -> None:
        """把模式恢复到校准前，然后落盘结果。"""
        originalValue: int | None = self.calibrationOriginalValue
        if originalValue is None:
            self.logger.warning("校准前未能读到原值，跳过恢复步骤")
            self.finishCalibration()
            return

        self.logger.info("校准完成，恢复原值 %d", originalValue)

        def onWrite(result: WmiWriteResult) -> None:
            if result.isOk:
                self.logger.info("已恢复原值 %d", originalValue)
            else:
                self.logger.error("恢复原值 %d 失败：%s", originalValue, result.message)
                self.showToast("恢复原模式失败，请手动切回")
            self.finishCalibration()

        if self.wmiService.writeSmartFanModeAsync(originalValue, onWrite) is None:
            self.logger.error("恢复原值的请求未能下发")
            self.showToast("恢复原模式失败，请手动切回")
            self.finishCalibration()

    # 收尾：把校准结果写进配置
    def finishCalibration(self) -> None:
        """根据校准记录更新映射表并持久化。"""
        self.isCalibrating = False
        records: dict[int, int] = dict(self.calibrationRecords)
        self.calibrationRecords = {}
        self.calibrationIndex = 0

        # 步骤 1：一条记录都没有，视为校准失败，配置保持原样
        if not records:
            self.logger.error("校准未获得任何有效结果，配置保持不变")
            self.showToast("校准失败，配置未修改")
            self.pollOnce()
            self.refreshWindowState()
            return

        # 步骤 2：构建新的双向映射，读回值与写入值不一致时记录差异
        newValueMap, newSetValueMap, mismatches, isComplete = buildCalibrationMaps(
            records, self.config.modeValueMap, self.config.modeSetValue
        )

        # 步骤 3：四个档位都拿到结果才算完整校准
        if self.config.applyCalibration(newValueMap, newSetValueMap):
            self.logger.info(
                "校准映射已保存：值映射=%s 写入映射=%s 差异=%s 完整=%s",
                newValueMap,
                newSetValueMap,
                mismatches or "无",
                isComplete,
            )
            if isComplete and not mismatches:
                self.showToast("校准完成，三档读写一致")
            elif isComplete:
                self.showToast("校准完成，部分档位读回值不同（见日志）")
            else:
                self.showToast("校准部分失败，已保存可用结果")
        else:
            self.logger.error("校准映射写入配置失败")
            self.showToast("校准结果保存失败")

        self.pollOnce()
        self.refreshWindowState()

    # 显示提示
    def showToast(
        self,
        text: str,
        durationMs: int = TOAST_DURATION_MS,
        cooldownKey: str | None = None,
        cooldownMs: int = 0,
        anchorRect: QRect | None = None,
    ) -> None:
        """在圆环上方弹出短提示。

        Args:
            text: 提示文案。
            durationMs: 显示时长（毫秒）。
            cooldownKey: 冷却键；同一键在冷却期内重复调用会被丢弃。
            cooldownMs: 冷却时长（毫秒），<=0 表示不冷却。
            anchorRect: 优先锚定的控件矩形（如刚被点击的菜单行）。传了它提示就贴在
                该控件旁边，而不是按圆环算位置——菜单很大时后者会被挤到屏幕角落。
        """
        if not text:
            return

        # 步骤 0：全屏游戏期间不弹任何提示（和任务栏隐藏时系统抑制通知一致），
        # 也不占用冷却配额——退出全屏后该提示仍能正常弹一次
        if self.isFullscreenHidden:
            self.logger.debug("全屏应用运行中，跳过提示：%s", text)
            return

        # 步骤 1：冷却判断，避免同一类错误每秒重弹遮住圆环
        if cooldownKey:
            now: float = time.monotonic()
            cooldownUntil: float = self.toastCooldownUntil.get(cooldownKey, 0.0)
            if now < cooldownUntil:
                self.logger.debug("提示条冷却中，跳过：%s", text)
                return
            self.toastCooldownUntil[cooldownKey] = now + max(0, cooldownMs) / 1000.0

        # 步骤 2：把圆环矩形一起传下去，让提示条避开鼠标命中区域
        centerGlobal: QPoint = self.ringWidget.mapToGlobal(
            QPoint(self.ringWidget.width() // 2, 0)
        )
        ringRect: QRect = QRect(
            self.ringWidget.mapToGlobal(QPoint(0, 0)), self.ringWidget.size()
        )
        # 步骤 3：菜单还开着时也要避开它——菜单比圆环高得多，
        #         只避圆环的话提示会落到菜单底下被压住半截（用户实测）
        avoidRects: list[QRect] = [ringRect]
        if self.menuPanel is not None and self.menuPanel.isVisible():
            avoidRects.append(
                QRect(self.menuPanel.mapToGlobal(QPoint(0, 0)), self.menuPanel.size())
            )
        self.toastWindow.showMessage(text, centerGlobal, durationMs, avoidRects, anchorRect)

    # 退出程序：先让界面立刻消失，再后台收尾，最后兜底强杀
    def quit(self) -> None:
        """立即隐藏窗口并请求退出；WMI 线程收尾放后台，3 秒兜底强制退出。"""
        if self.isQuitting:
            self.logger.info("退出流程已在进行，忽略重复触发")
            return
        self.isQuitting = True

        # 步骤 1：停定时器、摘事件过滤器，保证不再有新的 WMI 请求
        self.logger.info("用户请求退出：停止定时器")
        self.pollTimer.stop()
        self.positionTimer.stop()
        self.envChangeTimer.stop()
        self.warmupTimer.stop()
        self.foregroundPoll.stop()
        self.foregroundWatcher.uninstall()
        self.mouseGuard.uninstall()
        try:
            QApplication.instance().removeNativeEventFilter(self.windowEventFilter)
        except Exception as exc:  # noqa: BLE001
            self.logger.debug("移除事件过滤器失败：%s", exc)

        # 步骤 2：立刻隐藏窗口并请求退出事件循环，让用户马上看到反应
        self.ringWidget.hide()
        self.toastWindow.hide()
        self.logger.info("用户请求退出：窗口已隐藏")
        QApplication.quit()
        self.logger.info("用户请求退出：已请求退出事件循环，开始后台收尾 WMI 线程")

        # 步骤 3：看门狗——3 秒还没退出就强制结束进程（配置早已落盘，无数据风险）
        watchdog: threading.Timer = threading.Timer(
            QUIT_FORCE_EXIT_SECONDS, self.forceExit, args=("WMI 线程收尾超过 3 秒",)
        )
        watchdog.daemon = True
        watchdog.start()

        # 步骤 4：后台线程收尾，完成后正常退出进程
        finisher: threading.Thread = threading.Thread(
            target=self.finalizeAndExit, name="LegionRingShutdown", daemon=True
        )
        finisher.start()

    # 后台收尾 WMI 线程后退出
    def finalizeAndExit(self) -> None:
        """在工作线程里关闭事件订阅与 WMI 服务，然后结束进程。"""
        try:
            # 先停事件订阅（自己 2 秒内退出），再关 WMI 工作线程
            if not self.watcher.stop():
                self.logger.error("事件订阅线程未按时退出，交由兜底强杀")
            else:
                self.logger.info("用户请求退出：事件订阅已停止")
            self.wmiService.shutdown()
            self.logger.info("用户请求退出：WMI 线程收尾完成")
        except Exception as exc:  # noqa: BLE001 - 收尾失败也必须退出
            self.logger.error("收尾异常：%s", exc)
        self.forceExit("收尾完成")

    # 强制结束进程
    def forceExit(self, reason: str) -> None:
        """记录原因后用 os._exit 立刻结束进程，绕过可能卡住的 Python 清理。

        Args:
            reason: 退出原因，写进日志便于下次排查。
        """
        # 看门狗与后台收尾线程可能同时走到这里，只允许一个真正强杀
        with self.exitLock:
            if self.isExiting:
                return
            self.isExiting = True
        try:
            self.logger.info("进程退出：%s", reason)
            # flush 全部 handler（根 logger 也一起），别只顾 LegionRing 这一个
            for handler in logging.getLogger().handlers:
                handler.flush()
            for handler in logging.getLogger("LegionRing").handlers:
                handler.flush()
        finally:
            os._exit(0)


# 配置 DPI 策略，必须在创建 QApplication 之前调用
def configureDpiPolicy() -> None:
    """让 Qt 不做缩放的整数取整，避免 125% 下模糊。"""
    try:
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[{APP_NAME}] 设置 DPI 策略失败：{exc}", file=sys.stderr)


# 程序入口：单实例、日志、配置、应用装配
# 命令行开关开机自启：供安装器/卸载器调用，不启动图形界面
def runAutoStartCli(shouldEnable: bool) -> int:
    """按命令行参数开启或关闭开机自启。

    Args:
        shouldEnable: True 开启，False 关闭。

    Returns:
        0 表示成功，2 表示失败（安装器据此决定是否提示用户手动处理）。
    """
    baseDir: Path = resolveBaseDir()
    logger: logging.Logger = setupLogger(baseDir)
    executablePath: Path = (
        Path(sys.executable)
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent.parent / "app.py"
    )
    manager: AutoStartManager = AutoStartManager(logger, executablePath)
    result: AutoStartResult = manager.enable() if shouldEnable else manager.disable()
    logger.info("命令行自启操作（%s）：%s", "开启" if shouldEnable else "关闭", result.message)
    return 0 if result.isOk else 2


def runApplication() -> int:
    """启动 LegionRing。

    Returns:
        进程退出码。0 表示正常运行结束；1 表示已有实例或初始化失败。
        `--probe` 模式下返回诊断结果（见 core.Probe.runProbe）。
        `--calibrate` 模式下返回校准结果（见 core.CalibrationCli.runCalibrationCli）。
    """
    # 步骤 0：安装/卸载器调用的自启开关，不需要图形界面与单实例互斥
    if "--enable-autostart" in sys.argv:
        return runAutoStartCli(True)
    if "--disable-autostart" in sys.argv:
        return runAutoStartCli(False)

    # 步骤 1：诊断/校准模式优先，且不受单实例互斥限制（主程序在跑时也能用）
    if "--probe" in sys.argv:
        from .Probe import runProbe

        return runProbe()

    # 步骤 2：命令行校准入口——不受「已校准就从菜单隐藏」的限制，随时可用
    if "--calibrate" in sys.argv:
        from .CalibrationCli import runCalibrationCli

        return runCalibrationCli()

    if not acquireSingleInstance():
        return 1

    # 步骤 3：确定数据目录——安装在 Program Files 时程序目录只读，配置与日志统一
    # 放 %LOCALAPPDATA%\LegionRing；同时把旧版遗留在程序目录的 config.json 迁过来
    didMigrate: bool = migrateLegacyConfig()
    baseDir: Path = resolveBaseDir()
    logger: logging.Logger = setupLogger(baseDir, isDebug="--debug" in sys.argv)
    logger.info("程序目录：%s；数据目录：%s", resolveProgramDir(), baseDir)
    if didMigrate:
        logger.info("已把旧配置从程序目录迁移到数据目录")

    configureDpiPolicy()
    app: QApplication = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_TITLE)
    app.setQuitOnLastWindowClosed(False)

    try:
        # 步骤 1：加载配置（内部已处理损坏与缺失）
        config: RingConfig = RingConfig(resolveConfigPath(baseDir), logger)
        config.load()

        # 步骤 2：装配控制器并启动
        controller: LegionRingApp = LegionRingApp(
            logger,
            config,
            baseDir,
            Path(sys.executable) if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent / "app.py",
        )
        app.aboutToQuit.connect(controller.quit)
        controller.start()
    except Exception as exc:  # noqa: BLE001 - 启动期异常必须写进日志而不是静默退出
        logger.exception("启动失败：%s", exc)
        return 1

    logger.info("进入事件循环")
    exitCode: int = app.exec()
    logger.info("事件循环结束，退出码 %d", exitCode)
    return exitCode
