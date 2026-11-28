"""前台窗口变化监听：用 SetWinEventHook 事件驱动，替代 1 秒轮询。

背景（1.2.0 未修好，真机反馈）：
    按 Win 键打开开始菜单后，指示环像素仍在绘制，但点击落到任务栏上、
    弹出任务栏系统菜单；开始菜单收起后还有一段"它还是任务栏 UI"的时间。
    根因不是隐藏误判（1.2.0 已修的），而是 z-order：Win11 开始菜单打开时
    会把任务栏一起抬到高于普通 topmost 的临时层，指示环被压在其下，
    点击自然穿透到任务栏。收起后系统有层级回收延迟，所以还会持续一段。

    只靠 1 秒的位置校准定时器去 raise_()，最快也要等一个周期，
    而且 Qt 的 raise_() 对 topmost 窗口可能被系统忽略。这里改成：
    shell 层的前台窗口一变（EVENT_SYSTEM_FOREGROUND，全球范围、
    含开始菜单/桌面切换），立刻回调让上层用 SetWindowPos 重新断言置顶。

设计要点：
    - 钩子是 WINEVENT_OUTOFCONTEXT，回调在系统线程上执行，
      因此**只发信号**，绝不直接碰 Qt 窗口（跨线程操作 GUI 会崩）；
    - 钩子注册失败（权限/平台不支持）返回 False，上层退回轮询，不报错；
    - 卸载时 UnhookWinEvent，进程退出不留句柄。
"""

import ctypes
import logging
from ctypes import wintypes
from typing import Callable

from .Win32Shell import declareUser32Signatures

EVENT_SYSTEM_FOREGROUND: int = 0x0003
"""前台窗口发生变化（开始菜单、任务切换、桌面切换都会触发）"""

WINEVENT_OUTOFCONTEXT: int = 0x0000
"""回调放到消息循环上下文执行，不需要注入目标进程"""

WINEVENT_SKIPOWNPROCESS: int = 0x0002
"""跳过本进程自己的窗口，避免自我回调"""


class ForegroundWatcher:
    """监听系统前台窗口变化，变化时调用回调。

    属性：
        logger    日志器
        onChanged 前台变化回调（在系统线程上执行，上层必须自行转到 UI 线程）
    """

    def __init__(self, logger: logging.Logger, onChanged: Callable[[], None]) -> None:
        self.logger: logging.Logger = logger
        """日志器"""
        self.onChanged: Callable[[], None] = onChanged
        """前台变化回调"""
        self.hookHandle: int = 0
        """钩子句柄，0 表示未安装"""
        self._callbackRef = None
        """持有回调引用，防止被 GC 回收后系统回调野指针"""
        self.isInstalled: bool = False
        """钩子是否已成功安装"""

    # 安装钩子
    def install(self) -> bool:
        """注册 EVENT_SYSTEM_FOREGROUND 钩子。

        Returns:
            True 表示成功；False 表示失败（上层退回轮询，不影响功能）。
        """
        if self.isInstalled:
            return True
        try:
            user32 = declareUser32Signatures(
                ctypes.WinDLL("user32", use_last_error=True)
            )
            hookProc = ctypes.WINFUNCTYPE(
                None,
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.HWND,
                wintypes.LONG,
                wintypes.LONG,
                wintypes.DWORD,
                wintypes.DWORD,
            )(self._onWinEvent)

            handle: int = int(
                user32.SetWinEventHook(
                    wintypes.DWORD(EVENT_SYSTEM_FOREGROUND),
                    wintypes.DWORD(EVENT_SYSTEM_FOREGROUND),
                    None,
                    hookProc,
                    0,
                    0,
                    WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS,
                )
                or 0
            )
            if not handle:
                self.logger.debug("SetWinEventHook 返回空句柄，退回轮询")
                return False
            self._callbackRef = hookProc
            self.hookHandle = handle
            self.isInstalled = True
            self.logger.debug("前台窗口变化钩子已安装（handle=0x%X）", handle)
            return True
        except (OSError, AttributeError) as exc:
            self.logger.debug("安装前台窗口钩子失败（退回轮询）：%s", exc)
            return False

    # 回调：只转发，不碰 GUI
    def _onWinEvent(self, hook, event, hwnd, idObject, idChild, thread, time) -> None:  # noqa: N802
        """系统线程回调。异常一律吞掉，绝不让它冒到系统调用栈里。"""
        del hook, event, hwnd, idObject, idChild, thread, time
        try:
            self.onChanged()
        except Exception as exc:  # noqa: BLE001 - 跨线程回调必须兜底
            self.logger.debug("前台变化回调异常：%s", exc)

    # 卸载钩子
    def uninstall(self) -> None:
        """注销钩子；未安装时是空操作。"""
        if not self.isInstalled or not self.hookHandle:
            return
        try:
            user32 = declareUser32Signatures(
                ctypes.WinDLL("user32", use_last_error=True)
            )
            user32.UnhookWinEvent(wintypes.HANDLE(self.hookHandle))
            self.logger.debug("前台窗口变化钩子已卸载")
        except OSError as exc:
            self.logger.debug("卸载前台窗口钩子失败：%s", exc)
        finally:
            self.isInstalled = False
            self.hookHandle = 0
            self._callbackRef = None
