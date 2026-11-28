"""低级鼠标守卫：在系统命中测试之前拦截被抢走的右键。

背景（第二十三轮）：
    开始菜单/呼出任务栏期间，Windows 对第三方 topmost 窗口做输入压制——
    实测连发 SetWindowPos(HWND_TOPMOST) 都夺不回命中权，右键落到任务栏上
    弹出任务栏系统菜单。z 序层面无解，唯一的出路是 WH_MOUSE_LL：
    低级鼠标钩子在系统做窗口命中测试**之前**就能看到事件，返回非 0 可以
    把事件整个吞掉，再由我们自己唤出菜单。

设计要点：
    - 钩子回调与 SetWinEventHook 一样投递到安装线程的消息循环（Qt 主线程
      在 pump，能收到），因此回调里可以安全地转调 Qt 侧逻辑；
    - 只过滤 WM_RBUTTONDOWN（0x0204），其它事件一律放行，开销可忽略；
    - 是否吞掉由上层谓词决定（鼠标守卫本身不懂业务）；
    - 钩子注册失败返回 False，上层静默降级（行为回到无守卫状态）。
"""

import ctypes
import logging
import time
from ctypes import wintypes
from typing import Callable

from .Win32Shell import declareUser32Signatures

WH_MOUSE_LL: int = 14
"""低级鼠标钩子类型：系统级、无需注入目标进程"""

WM_RBUTTONDOWN: int = 0x0204
"""右键按下——唯一需要过滤的事件"""

HOOK_IDLE_REINSTALL_SECONDS: float = 300.0
"""判活阈值：5 分钟没收到任何鼠标回调就认为钩子被系统摘掉了，重装一次"""

LRESULT = ctypes.c_ssize_t


class MOUSEHOOKSTRUCT(ctypes.Structure):  # noqa: N801 - Win32 结构体命名
    """WH_MOUSE_LL 回调的 lParam 结构（与 MSLLHOOKSTRUCT 布局一致）。"""

    _fields_ = [
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]



class MouseGuard:
    """全局右键守卫：命中指示环区域但会被系统抢走的右键，吞掉并转交上层。

    属性：
        logger        日志器
        shouldSwallow 谓词：参数为屏幕物理坐标 (x, y)，返回 True 表示吞掉该事件
    """

    def __init__(
        self,
        logger: logging.Logger,
        shouldSwallow: Callable[[int, int], bool],
    ) -> None:
        self.logger: logging.Logger = logger
        """日志器"""
        self.shouldSwallow: Callable[[int, int], bool] = shouldSwallow
        """吞事件谓词"""
        self.hookHandle: int = 0
        """钩子句柄，0 表示未安装"""
        self._callbackRef = None
        """持有回调引用防止被 GC"""
        self.isInstalled: bool = False
        """钩子是否已成功安装"""
        self._user32 = None
        """懒加载的 user32 句柄"""
        self.lastCallbackAt: float = time.monotonic()
        """最近一次收到钩子回调的时刻（钩子线程只做一次赋值，开销可忽略）"""
        self.reinstallCount: int = 0
        """判活重装次数，仅用于日志与排查"""

    # 安装钩子
    def install(self) -> bool:
        """注册 WH_MOUSE_LL。

        Returns:
            True 表示成功；False 表示失败（行为退回无守卫状态，不报错）。
        """
        if self.isInstalled:
            return True
        try:
            user32 = declareUser32Signatures(
                ctypes.WinDLL("user32", use_last_error=True)
            )
            hookProc = ctypes.WINFUNCTYPE(
                LRESULT,
                ctypes.c_int,
                wintypes.WPARAM,
                wintypes.LPARAM,
            )(self._onLowLevelMouse)

            handle: int = int(
                user32.SetWindowsHookExW(
                    WH_MOUSE_LL,
                    hookProc,
                    None,
                    0,
                )
                or 0
            )
            if not handle:
                self.logger.debug("SetWindowsHookExW 返回空句柄，鼠标守卫不可用")
                return False
            self._user32 = user32
            self._callbackRef = hookProc
            self.hookHandle = handle
            self.isInstalled = True
            self.lastCallbackAt = time.monotonic()
            self.logger.debug("鼠标守卫钩子已安装（handle=0x%X）", handle)
            return True
        except (OSError, AttributeError) as exc:
            self.logger.debug("安装鼠标守卫失败（降级为无守卫）：%s", exc)
            return False

    # 低级鼠标回调：在系统命中测试之前执行
    def _onLowLevelMouse(self, nCode: int, wParam: int, lParam: int):
        """只盯 WM_RBUTTONDOWN；吞掉时返回 1，其余放行返回 CallNextHookEx。"""
        try:
            # 判活：任何鼠标消息都刷新一次时间戳（纯赋值，不碰 Qt / 不做枚举）
            if nCode == 0:
                self.lastCallbackAt = time.monotonic()
            if nCode == 0 and wParam == WM_RBUTTONDOWN:
                info = MOUSEHOOKSTRUCT.from_address(lParam)
                if self.shouldSwallow(int(info.pt.x), int(info.pt.y)):
                    return 1  # 吞掉：系统不会把它投递给任何窗口
            return self._callNext(nCode, wParam, lParam)
        except Exception:  # noqa: BLE001 - 钩子回调绝不能向外抛
            try:
                return self._callNext(nCode, wParam, lParam)
            except Exception:
                return 0

    # 把事件交给下一个钩子（CallNextHookEx 的签名已在 Win32Shell 统一声明）
    def _callNext(self, nCode: int, wParam: int, lParam: int) -> int:
        """放行事件；未安装钩子时返回 0（对低级钩子等价放行）。"""
        if self._user32 is None:
            return 0
        return int(
            self._user32.CallNextHookEx(
                wintypes.HHOOK(self.hookHandle), nCode, wParam, lParam
            )
            or 0
        )

    # 判活并自愈：钩子被系统静默摘掉时重装
    def ensureAlive(self) -> bool:
        """由 UI 定时器周期性调用：长时间收不到回调就重装一次钩子。

        WH_MOUSE_LL 回调受 LowLevelHooksTimeout 约束，超时会被系统静默摘除，
        且没有任何通知。这里用「距最后一次回调的时间」近似判活：用户长时间
        不动鼠标时重装也是无害的，反而能覆盖摘钩的窗口期。

        Returns:
            True 表示钩子当前可用（含刚重装成功）；False 表示重装失败。
        """
        if not self.isInstalled:
            return False
        idleSeconds: float = time.monotonic() - self.lastCallbackAt
        if idleSeconds < HOOK_IDLE_REINSTALL_SECONDS:
            return True
        self.logger.warning(
            "鼠标守卫 %.0f 秒没收到回调，可能被系统摘除，正在重装", idleSeconds
        )
        self.uninstall()
        if self.install():
            self.reinstallCount += 1
            self.logger.info("鼠标守卫已重装（第 %d 次）", self.reinstallCount)
            return True
        self.logger.warning("鼠标守卫重装失败，本轮退回无守卫状态")
        return False

    # 卸载钩子
    def uninstall(self) -> None:
        """注销钩子；未安装时是空操作。"""
        if not self.isInstalled or not self.hookHandle:
            return
        try:
            self._user32.UnhookWindowsHookEx(wintypes.HHOOK(self.hookHandle))
            self.logger.debug("鼠标守卫钩子已卸载")
        except OSError as exc:
            self.logger.debug("卸载鼠标守卫失败：%s", exc)
        finally:
            self.isInstalled = False
            self.hookHandle = 0
            self._callbackRef = None
            self._user32 = None
