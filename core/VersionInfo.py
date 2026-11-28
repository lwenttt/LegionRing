"""程序版本号：打包运行时读 exe 的文件版本资源，源码运行返回开发标识。

只用一个 Win32 接口族（version.dll 的 GetFileVersionInfo*），不引入新依赖。
读不到任何东西时一律返回 "dev"，绝不让版本号读取影响启动。
"""

import ctypes
import logging
import sys
from ctypes import wintypes

VS_FFI_SIGNATURE: int = 0xFEEF04BD
"""VS_FIXEDFILEINFO 的固定签名；取到的值不等于它说明结构体解析错了"""

DEV_VERSION: str = "dev"
"""源码运行时的版本标识"""


class VS_FIXEDFILEINFO(ctypes.Structure):  # noqa: N801 - Win32 结构体命名
    """version.dll 返回的固定版本信息结构（字段顺序按 Windows SDK）。"""

    _fields_ = [
        ("dwSignature", wintypes.DWORD),
        ("dwStrucVersion", wintypes.DWORD),
        ("dwFileVersionMS", wintypes.DWORD),
        ("dwFileVersionLS", wintypes.DWORD),
        ("dwProductVersionMS", wintypes.DWORD),
        ("dwProductVersionLS", wintypes.DWORD),
        ("dwFileFlagsMask", wintypes.DWORD),
        ("dwFileFlags", wintypes.DWORD),
        ("dwFileOS", wintypes.DWORD),
        ("dwFileType", wintypes.DWORD),
        ("dwFileSubtype", wintypes.DWORD),
        ("dwFileDateMS", wintypes.DWORD),
        ("dwFileDateLS", wintypes.DWORD),
    ]


# 从 exe 的文件版本资源里取前三段版本号
def readAppVersion(logger: logging.Logger | None = None) -> str:
    """读取当前程序版本，形如 ``V1.2.0``（版本前缀统一用大写 V）。

    打包运行时取 ``sys.executable`` 的文件版本（Inno Setup 与 PyInstaller 都写在这里），
    源码运行没有版本资源，直接返回 ``dev``。

    Args:
        logger: 可选日志器，用于记录读取失败的原因。

    Returns:
        版本字符串；任何异常都返回 ``dev``。
    """
    if not getattr(sys, "frozen", False):
        return DEV_VERSION
    try:
        versionDll = ctypes.WinDLL("version", use_last_error=True)
        executablePath: str = sys.executable
        infoSize: int = int(versionDll.GetFileVersionInfoSizeW(executablePath, None) or 0)
        if infoSize <= 0:
            return DEV_VERSION
        buffer = ctypes.create_string_buffer(infoSize)
        if not versionDll.GetFileVersionInfoW(executablePath, 0, infoSize, buffer):
            return DEV_VERSION
        pointer = ctypes.c_void_p()
        dataLength = wintypes.UINT()
        if not versionDll.VerQueryValueW(
            buffer, "\\", ctypes.byref(pointer), ctypes.byref(dataLength)
        ):
            return DEV_VERSION
        info = ctypes.cast(pointer, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        if info.dwSignature != VS_FFI_SIGNATURE:
            return DEV_VERSION
        # 步骤 1：MS 的高 16 位是主版本、低 16 位是次版本；LS 的高 16 位是补丁号
        major: int = info.dwFileVersionMS >> 16
        minor: int = info.dwFileVersionMS & 0xFFFF
        patch: int = info.dwFileVersionLS >> 16
        # 版本前缀统一用大写 V（2026-11-28 用户确认；历史版本是小写 v）
        return f"V{major}.{minor}.{patch}"
    except (OSError, ValueError) as exc:
        if logger is not None:
            logger.warning("读取文件版本失败（显示为 dev）：%s", exc)
        return DEV_VERSION
