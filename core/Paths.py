"""运行时路径与单实例控制：确定程序/配置/日志目录，保证只跑一个实例。

路径策略（分发版关键）：
    程序目录 = exe 所在目录。安装到 Program Files 时该目录默认只读，
               程序运行期不往这里写任何东西。
    数据目录 = ``%LOCALAPPDATA%\\LegionRing``。config.json 与 legionring.log
               都放这里，卸载时不残留、多用户各自独立。
"""

import ctypes
import logging
import os
import shutil
import sys
from ctypes import wintypes
from pathlib import Path

MUTEX_NAME: str = "Local\\LegionRing.SingleInstance.v1"
ERROR_ALREADY_EXISTS: int = 183
CONFIG_FILE_NAME: str = "config.json"
APP_DATA_DIR_NAME: str = "LegionRing"

# 持有互斥量句柄，进程存活期间不释放（模块级变量即"进程级生命周期"）
_mutexHandle: int | None = None


# 判断当前是否是 PyInstaller 打包后的运行环境
def isFrozen() -> bool:
    """打包运行返回 True，源码运行返回 False。"""
    return bool(getattr(sys, "frozen", False))


# 计算程序所在目录：打包后为 exe 同目录，开发时为项目根目录
def resolveProgramDir() -> Path:
    """返回程序自身所在目录（只读区域，不用于写数据）。

    Returns:
        打包运行时返回 exe 所在目录；源码运行时返回项目根目录。
    """
    if isFrozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


# 计算配置与日志目录：打包后放 %LOCALAPPDATA%，开发期就是项目根目录
def resolveDataDir() -> Path:
    """返回配置与日志所在目录（可写区域）。

    Returns:
        打包运行时返回 ``%LOCALAPPDATA%\\LegionRing``（不存在则创建，
        创建失败退回程序目录）；源码运行时返回项目根目录，保持开发习惯不变。
    """
    programDir: Path = resolveProgramDir()
    if not isFrozen():
        return programDir
    localAppData: str = (os.environ.get("LOCALAPPDATA") or "").strip()
    baseDir: Path = Path(localAppData) if localAppData else Path.home() / "AppData" / "Local"
    dataDir: Path = baseDir / APP_DATA_DIR_NAME
    try:
        dataDir.mkdir(parents=True, exist_ok=True)
    except OSError:
        # 极端情况（AppData 不可写）退回程序目录，至少不是直接崩
        return programDir
    return dataDir


# 兼容旧调用点：旧代码把 baseDir 当作「配置与日志目录」
def resolveBaseDir() -> Path:
    """返回配置与日志目录，等价于 :func:`resolveDataDir`。"""
    return resolveDataDir()


# 旧版把 config.json 写在 exe 同目录，升级后复制一份到数据目录
def migrateLegacyConfig() -> bool:
    """把遗留在程序目录的 config.json 迁移到数据目录。

    Returns:
        True 表示发生了一次迁移；目标已存在、源不存在或复制失败都返回 False。
    """
    if not isFrozen():
        return False
    programDir: Path = resolveProgramDir()
    dataDir: Path = resolveDataDir()
    if programDir == dataDir:
        return False
    sourcePath: Path = programDir / CONFIG_FILE_NAME
    targetPath: Path = dataDir / CONFIG_FILE_NAME
    if targetPath.exists() or not sourcePath.exists():
        return False
    try:
        shutil.copy2(sourcePath, targetPath)
    except OSError:
        return False
    return True


# 返回配置文件绝对路径
def resolveConfigPath(baseDir: Path) -> Path:
    """拼接 config.json 路径，不做存在性检查。"""
    return baseDir / CONFIG_FILE_NAME


# 创建命名互斥量判断是否已有实例在运行
def acquireSingleInstance() -> bool:
    """尝试占用单实例互斥量。

    Returns:
        True 表示当前进程是唯一实例；False 表示已有实例在跑，调用方应立即退出。
        任何异常都返回 True（宁可多开一次，也不要因为互斥量问题启动失败）。
    """
    global _mutexHandle
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        # HANDLE 是 8 字节，默认 c_long 会把它截成 32 位
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        lastError: int = ctypes.get_last_error()
        _mutexHandle = handle
        if not handle:
            return True
        if lastError == ERROR_ALREADY_EXISTS:
            # 固定 Local\ 名字理论上可被同会话本地进程抢注。不改语义（改名字会
            # 让升级后的新实例锁不住旧实例），只留一条可排查的诊断日志。
            logging.getLogger("LegionRing").warning(
                "单实例互斥量已存在（%s）；若确认没有其他 LegionRing 在运行，"
                "可能是同名互斥量被本地进程占用",
                MUTEX_NAME,
            )
            return False
        return True
    except OSError:
        return True
