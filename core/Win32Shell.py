"""Win32 环境查询：管理员身份判定、主屏任务栏矩形读取、全屏状态判定、强制置顶。"""

import ctypes
import logging
from ctypes import wintypes

from .TaskbarGeometry import Rect, makeRect

SHELL_TRAY_WINDOW_CLASS: str = "Shell_TrayWnd"

HWND_TOPMOST: int = -1
"""SetWindowPos 的插入位置常量：置顶"""

SWP_NOSIZE: int = 0x0001
SWP_NOMOVE: int = 0x0002
SWP_NOACTIVATE: int = 0x0010
SWP_SHOWWINDOW: int = 0x0040

QUNS_BUSY: int = 2
"""shell32 通知状态：有全屏应用在跑，或演示模式已开启（任务栏此时是隐藏的）"""
QUNS_RUNNING_D3D_FULL_SCREEN: int = 3
"""shell32 通知状态：独占全屏的 D3D 应用在跑"""
FULLSCREEN_NOTIFICATION_STATES: frozenset[int] = frozenset(
    {QUNS_BUSY, QUNS_RUNNING_D3D_FULL_SCREEN}
)
"""判定为"全屏"的通知状态集合——这两个状态正是系统隐藏任务栏、抑制通知的依据"""

SHELL_FOREGROUND_CLASSES: frozenset[str] = frozenset(
    {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
)
"""桌面/任务栏窗口类名：前台是它们时绝不可能处于全屏游戏里"""

FULLSCREEN_EDGE_TOLERANCE: int = 8
"""前台窗口与显示器矩形比对时允许的边缘像素容差（无边框全屏偶尔差 1~2px）"""

MONITOR_DEFAULTTONEAREST: int = 2
"""MonitorFromWindow 的兜底策略：返回离窗口最近的显示器"""

MAX_ZORDER_WALK: int = 4096
"""z 链枚举上限：防极端窗口数量下钩子/定时器路径被拖长"""


# 统一声明 user32 函数签名：Win64 下句柄是 8 字节，默认 c_long 会截断高位
def declareUser32Signatures(dll: ctypes.WinDLL) -> ctypes.WinDLL:
    """给本程序用到的 user32 导出函数声明 64 位安全的 restype/argtypes。

    ``ctypes.WinDLL`` 取到的函数默认 ``restype=ctypes.c_long``——在 Win64 上
    它仍是 32 位，返回 HWND/HHOOK/HMONITOR 时高位会被静默截掉；参数直接传
    Python int 时也会按 C int(32 位) 压栈，同样截断句柄与 LPARAM 指针。
    这里一次性把签名钉死，所有模块共用同一份声明。

    Args:
        dll: 已加载的 user32（也可能是测试注入的替身）。

    Returns:
        同一个 dll，便于链式调用。
    """
    voidPtr = ctypes.c_void_p
    # 步骤 1：返回句柄的函数，restype 必须是 8 字节
    for name in (
        "GetForegroundWindow",
        "FindWindowW",
        "GetTopWindow",
        "GetWindow",
        "WindowFromPoint",
        "MonitorFromWindow",
        "SetWindowsHookExW",
        "SetWinEventHook",
    ):
        getattr(dll, name).restype = voidPtr
    # 步骤 2：参数里带句柄/指针的函数，argtypes 必须显式声明
    dll.GetForegroundWindow.argtypes = []
    dll.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    dll.GetTopWindow.argtypes = [voidPtr]
    dll.GetWindow.argtypes = [voidPtr, wintypes.UINT]
    dll.WindowFromPoint.argtypes = [wintypes.POINT]
    dll.MonitorFromWindow.argtypes = [voidPtr, wintypes.DWORD]
    dll.GetWindowRect.argtypes = [voidPtr, voidPtr]
    dll.GetWindowRect.restype = wintypes.BOOL
    dll.GetMonitorInfoW.argtypes = [voidPtr, voidPtr]
    dll.GetMonitorInfoW.restype = wintypes.BOOL
    dll.GetClassNameW.argtypes = [voidPtr, wintypes.LPWSTR, ctypes.c_int]
    dll.GetClassNameW.restype = ctypes.c_int
    dll.SetWindowPos.argtypes = [
        voidPtr,
        voidPtr,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    dll.SetWindowPos.restype = wintypes.BOOL
    dll.keybd_event.argtypes = [
        wintypes.BYTE,
        wintypes.BYTE,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    # CallNextHookEx 才是 user32 的真实导出名（没有 CallNextHookW 这个 W 后缀版本）
    dll.CallNextHookEx.argtypes = [
        voidPtr,
        ctypes.c_int,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    dll.CallNextHookEx.restype = ctypes.c_ssize_t
    dll.UnhookWindowsHookEx.argtypes = [voidPtr]
    dll.UnhookWindowsHookEx.restype = wintypes.BOOL
    dll.UnhookWinEvent.argtypes = [voidPtr]
    dll.UnhookWinEvent.restype = wintypes.BOOL
    return dll


# 加载 user32 并套用统一签名（每次取句柄，保留测试注入能力）
def getUser32() -> ctypes.WinDLL:
    """返回已声明签名的 user32。

    Windows 对同一 DLL 的重复 LoadLibrary 只增加引用计数，实测开销可忽略；
    刻意不做模块级缓存，这样测试里 patch ``ctypes.WinDLL`` 仍能生效，
    也避免模块导入期加载失败直接拖垮 import。
    """
    return declareUser32Signatures(ctypes.WinDLL("user32", use_last_error=True))


# 加载 shell32 并声明 SHQueryUserNotificationState 签名
def getShell32() -> ctypes.WinDLL:
    """返回已声明签名的 shell32；HRESULT 是 32 位，用 LONG 承接。"""
    dll = ctypes.WinDLL("shell32", use_last_error=True)
    dll.SHQueryUserNotificationState.argtypes = [ctypes.c_void_p]
    dll.SHQueryUserNotificationState.restype = wintypes.LONG
    return dll


# 把窗口强制重申为 topmost 并抬到最前（不动位置与尺寸、不抢焦点）
def enforceTopmost(hwnd: int, logger: logging.Logger) -> bool:
    """用 SetWindowPos(HWND_TOPMOST) 重新声明置顶并抬到同层最前。

    Qt 的 `raise_()` 对 topmost 窗口只是发一次窗口位置变更请求，
    在开始菜单这类系统 UI 抢占临时层级时可能被忽略；SetWindowPos 是
    系统级的直接断言，能把窗口重新插回 topmost 链的最前面。

    Args:
        hwnd: 目标窗口句柄。
        logger: 日志器。

    Returns:
        True 表示调用成功。
    """
    if not hwnd:
        return False
    try:
        user32 = getUser32()
        result: int = int(
            user32.SetWindowPos(
                wintypes.HWND(hwnd),
                wintypes.HWND(HWND_TOPMOST),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
        )
        if not result:
            logger.debug("SetWindowPos 置顶失败：%s", ctypes.get_last_error())
        return bool(result)
    except OSError as exc:
        logger.debug("强制置顶异常：%s", exc)
        return False


# 前台窗口是否铺满它所在的整块显示器
def isForegroundWindowCoveringMonitor(logger: logging.Logger) -> bool | None:
    """取前台窗口矩形与其所在显示器的矩形做覆盖比对。

    用途：否决 QUNS_BUSY 的误报——开始菜单只占屏幕下部（不铺满）、
    开始菜单收起后的状态残留期前台是普通窗口（不铺满），都按"非全屏"处理；
    真全屏游戏（含无边框全屏）一定铺满显示器，不受影响。

    Args:
        logger: 日志器。

    Returns:
        True 表示前台窗口铺满整块显示器；False 表示没有铺满；
        None 表示几何信息拿不到（API 失败），调用方应维持原判定。
    """
    try:
        user32 = getUser32()
        hwnd: int = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return None

        # 步骤 1：窗口所在的显示器
        monitor: int = int(user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST) or 0)
        if not monitor:
            return None

        class MONITORINFO(ctypes.Structure):  # noqa: N801 - Win32 结构体命名
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None

        # 步骤 2：前台窗口矩形
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None

        # 步骤 3：窗口必须把显示器矩形完整罩住（留少量边缘容差）
        tol: int = FULLSCREEN_EDGE_TOLERANCE
        covers: bool = (
            rect.left <= info.rcMonitor.left + tol
            and rect.top <= info.rcMonitor.top + tol
            and rect.right >= info.rcMonitor.right - tol
            and rect.bottom >= info.rcMonitor.bottom - tol
        )
        return covers
    except OSError as exc:
        logger.debug("前台窗口覆盖比对失败：%s", exc)
        return None


# 判断当前进程是否以管理员身份运行
def isUserAdmin() -> bool:
    """通过 shell32.IsUserAnAdmin 判断权限。

    Returns:
        True 表示已提权；任何异常都按"未提权"处理，走优雅降级路径。
    """
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except OSError:
        return False


# 读取主屏任务栏窗口矩形（物理像素）
def readPrimaryTaskbarRectPhysical(logger: logging.Logger) -> Rect | None:
    """读取 Shell_TrayWnd 的窗口矩形。

    Args:
        logger: 日志器。

    Returns:
        (left, top, right, bottom) 物理像素矩形；读不到（explorer 未运行、
        任务栏窗口不存在）时返回 None，由调用方退回工作区推断。
    """
    # 步骤 1：定位任务栏窗口
    try:
        user32 = getUser32()
    except OSError as exc:
        logger.debug("加载 user32 失败：%s", exc)
        return None

    try:
        hwnd: int = int(user32.FindWindowW(SHELL_TRAY_WINDOW_CLASS, None) or 0)
    except OSError as exc:
        logger.debug("FindWindowW 失败：%s", exc)
        return None
    if not hwnd:
        logger.debug("未找到任务栏窗口 %s", SHELL_TRAY_WINDOW_CLASS)
        return None

    # 步骤 2：取窗口矩形
    rect = wintypes.RECT()
    try:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            logger.debug("GetWindowRect 返回失败")
            return None
    except OSError as exc:
        logger.debug("GetWindowRect 异常：%s", exc)
        return None

    return makeRect(rect.left, rect.top, rect.right, rect.bottom)


# 读取系统的"用户通知状态"（任务栏是否被全屏应用顶掉，就靠它）
def readUserNotificationState(logger: logging.Logger) -> int | None:
    """调用 shell32.SHQueryUserNotificationState 取当前通知状态。

    这个接口就是任务栏和系统通知用来判断"该不该出现"的依据，
    比自己比窗口矩形更准，也覆盖无边框全屏（现代游戏的主流模式）。

    Args:
        logger: 日志器。

    Returns:
        QUERY_USER_NOTIFICATION_STATE 数值；调用失败返回 None（调用方按"非全屏"处理）。
    """
    # 步骤 1：加载 shell32
    try:
        shell32 = getShell32()
    except OSError as exc:
        logger.debug("加载 shell32 失败：%s", exc)
        return None

    # 步骤 2：查询状态，HRESULT 非 0 视为失败
    state = ctypes.c_int(0)
    try:
        hresult: int = int(shell32.SHQueryUserNotificationState(ctypes.byref(state)))
    except (OSError, AttributeError) as exc:
        logger.debug("SHQueryUserNotificationState 不可用：%s", exc)
        return None
    if hresult != 0:
        logger.debug("SHQueryUserNotificationState 返回 0x%08X", hresult & 0xFFFFFFFF)
        return None
    return int(state.value)


# 读取前台窗口的类名
def readForegroundWindowClass(logger: logging.Logger) -> str | None:
    """取 GetForegroundWindow 的窗口类名。

    Args:
        logger: 日志器。

    Returns:
        类名字符串；拿不到（前台窗口为空、API 失败）返回 None。
    """
    try:
        user32 = getUser32()
        hwnd: int = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return None
        buffer = ctypes.create_unicode_buffer(256)
        length: int = int(user32.GetClassNameW(hwnd, buffer, 256))
        if length <= 0:
            return None
        return buffer.value
    except OSError as exc:
        logger.debug("读取前台窗口类名失败：%s", exc)
        return None


# 判断当前是否有全屏应用占着屏幕（等价于"任务栏被隐藏"）
def isFullscreenAppActive(logger: logging.Logger) -> bool:
    """判断此刻是否该隐藏指示环——基准是"任务栏当前是否真的看不见"。

    判定链（第二十二轮重构，目标：任务栏出现即在、消失即不在）：
        1. shell32 通知状态 ∉ {忙碌, 独占全屏 D3D} → 任务栏正常 → 不隐藏；
        2. 前台是桌面/任务栏本身 → 不隐藏（防状态位残留导致永久消失）；
        3. 前台窗口几何校验：没铺满显示器 → 不隐藏
           （开始菜单、QUNS 残留期的普通窗口，任务栏当时都可见）；
        4. 任务栏 z 序校验：shell 把 Shell_TrayWnd 抬到前台窗口之上
           （按 Win 呼出任务栏/开始菜单时系统就是这么做的）→ 不隐藏。
           实测：全屏压制时任务栏 z 序在前台窗口**之下**（401 vs 17），
           呼出后被抬到**之上**——这才是"任务栏可见"的权威信号；
        5. 其余情况（QUNS 忙碌 + 前台铺满 + 任务栏被压在前台之下）→ 隐藏。

    Args:
        logger: 日志器。

    Returns:
        True 表示此刻应隐藏指示环（任务栏此刻也是被压住的）。
    """
    state: int | None = readUserNotificationState(logger)
    if state is None or state not in FULLSCREEN_NOTIFICATION_STATES:
        return False

    windowClass: str | None = readForegroundWindowClass(logger)
    if windowClass is not None and windowClass in SHELL_FOREGROUND_CLASSES:
        logger.debug("通知状态=%d 但前台是 shell 窗口(%s)，按非全屏处理", state, windowClass)
        return False

    coversMonitor: bool | None = isForegroundWindowCoveringMonitor(logger)
    if coversMonitor is False:
        logger.debug(
            "通知状态=%d 但前台窗口(%s)未铺满显示器，按非全屏处理",
            state,
            windowClass or "未知",
        )
        return False

    taskbarShown: bool | None = isTaskbarAboveForeground(logger)
    if taskbarShown is True:
        logger.debug(
            "通知状态=%d 但任务栏 z 序在前台(%s)之上（被呼出），按非全屏处理",
            state,
            windowClass or "未知",
        )
        return False
    return True


# 判断是否处于「全屏应用 + 任务栏被 Win 呼出」的临时态（第二十五轮）
def isTaskbarSummonedOverFullscreen(logger: logging.Logger) -> bool:
    """识别"游戏全屏运行中，用户按 Win 把任务栏/开始菜单呼了出来"的临时状态。

    判据：与 isFullscreenAppActive 同一条链的前三步全部成立
    （QUNS 忙碌 + 前台非 shell + 前台铺满显示器），
    但第四步相反——任务栏 z 序在前台窗口**之上**（被系统抬出来了）。

    用途：这个状态下开始菜单也开着，输入压制生效；鼠标守卫吞掉被抢走的
    右键时**不能补发 Esc**——Esc 会把呼出的整套 shell UI（开始菜单+任务栏）
    连带收掉，任务栏一退环就跟着隐藏（第二十五轮用户反馈的根因）。

    Args:
        logger: 日志器。

    Returns:
        True 表示此刻是「全屏 + 呼出」临时态。
    """
    state: int | None = readUserNotificationState(logger)
    if state is None or state not in FULLSCREEN_NOTIFICATION_STATES:
        return False
    windowClass: str | None = readForegroundWindowClass(logger)
    if windowClass is not None and windowClass in SHELL_FOREGROUND_CLASSES:
        return False
    coversMonitor: bool | None = isForegroundWindowCoveringMonitor(logger)
    if coversMonitor is not True:
        return False
    taskbarShown: bool | None = isTaskbarAboveForeground(logger)
    if taskbarShown is True:
        logger.debug("呼出态成立：全屏(%s)但任务栏 z 序在前台之上", windowClass or "未知")
        return True
    return False


# 任务栏的 z 序是否在前台窗口之上（"任务栏被呼出"的权威信号）
def isTaskbarAboveForeground(logger: logging.Logger) -> bool | None:
    """比较 Shell_TrayWnd 与前台窗口在全局 z 链中的先后。

    机制：全屏应用压制任务栏的方式就是把任务栏压到自己 z 序之下；
    按 Win 呼出任务栏/开始菜单时，系统会把任务栏重新抬到前台之上。
    所以「任务栏在前台之上」= 任务栏此刻可见（指示环应显示）。

    Args:
        logger: 日志器。

    Returns:
        True 表示任务栏在前台窗口之上（可见）；False 表示被压在前台之下；
        None 表示判断不了（任务栏/前台窗口不在常规 z 链上，如开始菜单
        打开时的 shell 专属层，或枚举失败），调用方自行兜底。
    """
    try:
        user32 = getUser32()
        trayHwnd: int = int(user32.FindWindowW(SHELL_TRAY_WINDOW_CLASS, None) or 0)
        fgHwnd: int = int(user32.GetForegroundWindow() or 0)
        if not trayHwnd or not fgHwnd:
            return None
        if trayHwnd == fgHwnd:
            return True

        # 沿全局 z 链（GW_HWNDNEXT）从顶往下走，记录两窗口的先后。
        # 两个目标一旦都见到就立刻返回（早停），并用 MAX_ZORDER_WALK 兜住
        # 极端窗口数量，避免这条链被每秒的定时器/钩子判定拖长。
        current: int = int(user32.GetTopWindow(None) or 0)
        seen: set[int] = set()
        walked: int = 0
        sawTray: bool = False
        sawForeground: bool = False
        while current and current not in seen and walked < MAX_ZORDER_WALK:
            seen.add(current)
            walked += 1
            if current == trayHwnd:
                sawTray = True
                if sawForeground:
                    return False  # 先见到前台后见到任务栏 → 任务栏在下面
            if current == fgHwnd:
                sawForeground = True
                if sawTray:
                    return True  # 先见到任务栏后见到前台 → 任务栏在上面
            current = int(
                user32.GetWindow(wintypes.HWND(current), 2) or 0
            )  # GW_HWNDNEXT
        if walked >= MAX_ZORDER_WALK:
            logger.debug("z 链枚举达到上限 %d，放弃本轮比对", MAX_ZORDER_WALK)
        return None
    except OSError as exc:
        logger.debug("任务栏 z 序比对失败：%s", exc)
        return None


# 查询屏幕物理坐标处命中测试归谁
def windowFromPoint(x: int, y: int) -> int:
    """调用 WindowFromPoint 返回该物理坐标命中的顶层窗口句柄。

    Args:
        x: 物理像素 X。
        y: 物理像素 Y。

    Returns:
        命中的窗口句柄；查询失败返回 0。
    """
    try:
        user32 = getUser32()
        pt = wintypes.POINT(x, y)
        return int(user32.WindowFromPoint(pt) or 0)
    except OSError:
        return 0


# 把物理像素矩形换算成 DIP 矩形
def convertRectToDip(rect: Rect, devicePixelRatio: float) -> Rect:
    """按缩放比例把物理像素矩形换成设备无关像素矩形。

    Args:
        rect: 物理像素矩形。
        devicePixelRatio: Qt 报告的缩放比（125% 时为 1.25）。

    Returns:
        四舍五入后的 DIP 矩形。
    """
    ratio: float = devicePixelRatio if devicePixelRatio > 0 else 1.0
    return (
        int(round(rect[0] / ratio)),
        int(round(rect[1] / ratio)),
        int(round(rect[2] / ratio)),
        int(round(rect[3] / ratio)),
    )
