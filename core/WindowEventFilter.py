"""原生窗口消息过滤：监听分辨率与系统设置变化，触发指示环重新定位。"""

import logging
from ctypes import wintypes
from typing import Callable

from PySide6.QtCore import QAbstractNativeEventFilter

WM_DISPLAYCHANGE: int = 0x007E
WM_SETTINGCHANGE: int = 0x001A
WM_DPICHANGED: int = 0x02E0
WM_THEMECHANGED: int = 0x031A


class WindowEventFilter(QAbstractNativeEventFilter):
    """把关心的系统消息翻译成一个"环境变了"的回调。

    属性：
        logger               日志器
        onEnvironmentChanged 环境变化回调（在主线程执行）
    """

    def __init__(
        self,
        logger: logging.Logger,
        onEnvironmentChanged: Callable[[], None],
    ) -> None:
        super().__init__()
        self.logger: logging.Logger = logger
        """日志器"""
        self.onEnvironmentChanged: Callable[[], None] = onEnvironmentChanged
        """环境变化回调"""
        self.watchedMessages: frozenset[int] = frozenset(
            {WM_DISPLAYCHANGE, WM_SETTINGCHANGE, WM_DPICHANGED, WM_THEMECHANGED}
        )
        """需要监听的消息集合"""

    # Qt 原生事件入口
    def nativeEventFilter(self, eventType, message):  # noqa: N802 - Qt 约定的方法名
        """拦截 windows_generic_MSG，命中关注的消息时回调。

        Args:
            eventType: Qt 传入的事件类型（bytes 或 str）。
            message: MSG 结构指针，PySide6 一般以 int 传入。

        Returns:
            (False, 0) 表示不拦截该消息。
        """
        try:
            typeName: str = (
                eventType.decode("ascii", errors="ignore")
                if isinstance(eventType, (bytes, bytearray))
                else str(eventType)
            )
            if typeName != "windows_generic_MSG":
                return False, 0
            # message 可能为空指针/0：from_address(0) 会解引用空地址，先挡掉
            if not message:
                return False, 0
            msg = wintypes.MSG.from_address(int(message))
            if msg.message in self.watchedMessages:
                self.logger.debug("收到系统消息 0x%04X，触发重新定位", msg.message)
                self.onEnvironmentChanged()
        except Exception as exc:  # noqa: BLE001 - 事件过滤器异常绝不能向外抛
            self.logger.debug("原生事件过滤异常：%s", exc)
        return False, 0
