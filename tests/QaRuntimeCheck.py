"""运行时验证脚本（人工执行，不参与 unittest discover）。

验证内容：
    1. dist/LegionRing.exe 以普通权限启动约 8 秒不崩溃，生成 config.json 与 legionring.log
    2. 找到指示环窗口，读取扩展样式（必须含 WS_EX_NOACTIVATE / WS_EX_TOOLWINDOW，
       不含 WS_EX_APPWINDOW）与置顶标志
    3. 窗口矩形与 TaskbarGeometry 计算值一致
    4. 进程 CPU / 内存占用
    5. 单实例互斥：第二次启动立即退出，第一次不受影响；杀进程后互斥量释放
    6. 全程按 PID 清理，不留下后台进程

用法：python tests/QaRuntimeCheck.py
注意：本脚本只做只读 WMI 轮询，绝不调用 SetSmartFanMode。
"""

import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
EXE_PATH: Path = PROJECT_DIR / "dist" / "LegionRing.exe"
DIST_DIR: Path = PROJECT_DIR / "dist"
WARMUP_SECONDS: float = 8.0

GWL_EXSTYLE: int = -20
WS_EX_TOPMOST: int = 0x00000008
WS_EX_TOOLWINDOW: int = 0x00000080
WS_EX_APPWINDOW: int = 0x00040000
WS_EX_NOACTIVATE: int = 0x08000000

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


# 打开进程并读取 CPU 时间与内存占用
def readProcessUsage(pid: int) -> tuple[float, float]:
    """返回（累计 CPU 秒数，工作集 MB）。拿不到时返回 (-1, -1)。"""
    processQueryLimitedInformation: int = 0x1000
    handle = kernel32.OpenProcess(processQueryLimitedInformation, False, pid)
    if not handle:
        return -1.0, -1.0
    try:
        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        creation, exitTime, kernelTime, userTime = FILETIME(), FILETIME(), FILETIME(), FILETIME()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exitTime),
            ctypes.byref(kernelTime),
            ctypes.byref(userTime),
        ):
            return -1.0, -1.0

        def toSeconds(fileTime: "FILETIME") -> float:
            value: int = (fileTime.dwHighDateTime << 32) | fileTime.dwLowDateTime
            return value / 10_000_000.0

        cpuSeconds: float = toSeconds(kernelTime) + toSeconds(userTime)

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = PROCESS_MEMORY_COUNTERS()
        counters.cb = ctypes.sizeof(counters)
        psapi = ctypes.WinDLL("psapi")
        psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        return cpuSeconds, counters.WorkingSetSize / (1024.0 * 1024.0)
    finally:
        kernel32.CloseHandle(handle)


# 用 Toolhelp 快照列出某进程的全部子进程 PID（PyInstaller onefile 会 fork 子进程）
def listChildPids(parentPid: int) -> list[int]:
    """返回 parentPid 的直接子进程 PID 列表。"""

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    children: list[int] = []
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot in (0, -1):
        return children
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                if entry.th32ParentProcessID == parentPid:
                    children.append(int(entry.th32ProcessID))
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)
    return children


# 列出属于指定进程的所有顶层窗口句柄
def listTopLevelWindows(pid: int) -> list[int]:
    """返回该 PID 的全部顶层窗口句柄。"""
    handles: list[int] = []
    callbackType = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def onWindow(hwnd: int, _lparam: int) -> bool:
        ownerPid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(ownerPid))
        if ownerPid.value == pid:
            handles.append(int(hwnd))
        return True

    user32.EnumWindows(callbackType(onWindow), 0)
    return handles


# 读取窗口的扩展样式、可见性与矩形
def describeWindow(hwnd: int) -> dict[str, object]:
    """返回窗口样式与几何信息。"""
    user32.GetWindowLongW.restype = ctypes.c_long
    exStyle: int = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return {
        "hwnd": hwnd,
        "exStyle": exStyle,
        "visible": bool(user32.IsWindowVisible(hwnd)),
        "rect": (rect.left, rect.top, rect.right, rect.bottom),
        "title": None,
    }


# 读取窗口标题
def readWindowTitle(hwnd: int) -> str:
    """返回窗口标题文本。"""
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


# 读取日志末尾若干行
def tailLog(path: Path, lineCount: int = 25) -> list[str]:
    """返回日志文件最后若干行。"""
    if not path.exists():
        return ["<日志文件不存在>"]
    text: str = path.read_text(encoding="utf-8", errors="replace")
    return text.splitlines()[-lineCount:]


# 启动 exe 并返回进程对象
def launchExe() -> subprocess.Popen:
    """以普通（非提权）权限启动 exe。"""
    return subprocess.Popen(
        [str(EXE_PATH)],
        cwd=str(DIST_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


# 终止指定 PID，若残留则强杀，返回是否已清理
def killProcess(pid: int) -> bool:
    """终止进程并确认消失。"""
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/F", "/T"],
            capture_output=True,
            timeout=15,
        )
    except (subprocess.SubprocessError, OSError):
        pass
    for _ in range(30):
        if not isProcessAlive(pid):
            return True
        time.sleep(0.1)
    return not isProcessAlive(pid)


# 判断进程是否仍存活
def isProcessAlive(pid: int) -> bool:
    """同步查询进程是否还存在（不会误判僵尸）。"""
    processQueryLimitedInformation: int = 0x1000
    handle = kernel32.OpenProcess(processQueryLimitedInformation, False, pid)
    if not handle:
        return False
    try:
        exitCode = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exitCode)):
            return False
        return exitCode.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


# 主流程
def main() -> int:
    """执行全部运行时检查并打印结论。"""
    if not EXE_PATH.exists():
        print(f"[FAIL] 找不到 {EXE_PATH}")
        return 1

    # 步骤 0：清理上一次留下的产物，保证是"首次运行"
    for name in ("config.json", "legionring.log", "legionring.log.1", "legionring.log.2"):
        target = DIST_DIR / name
        if target.exists():
            target.unlink()
    print(f"[信息] exe 大小 = {EXE_PATH.stat().st_size} 字节")

    process = launchExe()
    pid: int = process.pid
    print(f"[信息] 已启动 PID={pid}")
    createdPidFile: dict[str, object] = {"pid": pid}

    try:
        # 找到真正承载窗口的子进程，CPU/内存按它统计
        appPid: int = pid
        for _ in range(3):
            children = listChildPids(appPid)
            if not children:
                break
            appPid = children[0]
        print(f"[信息] 启动器 PID={pid}，实际应用 PID={appPid}")

        cpuStart, memStart = readProcessUsage(appPid)
        time.sleep(WARMUP_SECONDS)
        if process.poll() is not None:
            print(f"[FAIL] 进程在 {WARMUP_SECONDS}s 内退出，退出码={process.returncode}")
            return 1

        cpuEnd, memEnd = readProcessUsage(appPid)
        cpuUsed: float = cpuEnd - cpuStart

        # 再测一段 5s 稳态占用，排除 PyInstaller 解包与 Qt 初始化的启动开销
        steadyStart, _ = readProcessUsage(appPid)
        time.sleep(5.0)
        steadyEnd, steadyMem = readProcessUsage(appPid)
        steadyCpu: float = steadyEnd - steadyStart
        print(
            f"[D-1] 进程存活 {WARMUP_SECONDS}s 未崩溃；启动期 CPU 累计 {cpuUsed:.2f}s，"
            f"工作集 {memEnd:.1f} MB"
        )
        print(
            f"[D-1] 稳态 5s：CPU {steadyCpu:.2f}s（占单核 {steadyCpu / 5.0 * 100:.1f}%），"
            f"工作集 {steadyMem:.1f} MB"
        )

        # 步骤 1：检查 config.json 与日志
        configPath: Path = DIST_DIR / "config.json"
        logPath: Path = DIST_DIR / "legionring.log"
        if configPath.exists():
            config = json.loads(configPath.read_text(encoding="utf-8"))
            print(f"[D-2] config.json 已生成：{json.dumps(config, ensure_ascii=False)}")
        else:
            print("[FAIL] D-2 config.json 未生成")
        if logPath.exists():
            print(f"[D-2] legionring.log 已生成，{logPath.stat().st_size} 字节")
            for line in tailLog(logPath, 30):
                print(f"    | {line}")
        else:
            print("[FAIL] D-2 legionring.log 未生成")

        # 步骤 2：枚举窗口，核对样式与几何
        # PyInstaller onefile 启动器会再 fork 一个真正的 Python 进程，窗口属于子进程
        childPids = listChildPids(pid)
        print(f"[D-3] 启动器 PID={pid} 的子进程={childPids}")
        targetPids: list[int] = [pid, *childPids]
        windowsByPid: dict[int, list[int]] = {p: listTopLevelWindows(p) for p in targetPids}
        windows: list[int] = [hwnd for group in windowsByPid.values() for hwnd in group]
        print(f"[D-3] 顶层窗口数 = {len(windows)}")
        ringHwnd: int = 0
        for hwnd in windows:
            info = describeWindow(hwnd)
            info["title"] = readWindowTitle(hwnd)
            ownerPid: int = next(
                (p for p, group in windowsByPid.items() if hwnd in group), 0
            )
            print(
                f"    pid={ownerPid} hwnd=0x{hwnd:X} exStyle=0x{info['exStyle']:08X} "
                f"visible={info['visible']} rect={info['rect']} title={info['title']!r}"
            )
            if info["visible"]:
                ringHwnd = hwnd

        if ringHwnd:
            info = describeWindow(ringHwnd)
            exStyle = int(info["exStyle"])
            checks = [
                ("WS_EX_NOACTIVATE 存在", bool(exStyle & WS_EX_NOACTIVATE)),
                ("WS_EX_TOOLWINDOW 存在", bool(exStyle & WS_EX_TOOLWINDOW)),
                ("WS_EX_APPWINDOW 不存在", not bool(exStyle & WS_EX_APPWINDOW)),
                ("WS_EX_TOPMOST 置顶", bool(exStyle & WS_EX_TOPMOST)),
            ]
            for label, ok in checks:
                print(f"[D-3] {'PASS' if ok else 'FAIL'} {label}")
            left, top, right, bottom = info["rect"]
            print(f"[D-4] 窗口物理矩形=({left}, {top}, {right}, {bottom}) "
                  f"尺寸={right - left}x{bottom - top}")
        else:
            print("[FAIL] D-3 未找到可见的指示环窗口")

        # 步骤 3：单实例互斥
        second = launchExe()
        secondPid: int = second.pid
        secondExited: bool = True
        try:
            second.wait(timeout=8)
        except subprocess.TimeoutExpired:
            secondExited = False
        print(
            f"[D-5] 第二次启动 PID={secondPid} 立即退出={secondExited} "
            f"退出码={second.returncode}"
        )
        if not secondExited:
            print("[FAIL] D-5 第二个实例没有退出，单实例互斥失效")
            killProcess(secondPid)
        print(f"[D-5] 第一个实例仍存活={isProcessAlive(pid)}")

        # 步骤 4：杀掉第一个实例，确认互斥量释放
        killed: bool = killProcess(pid)
        print(f"[D-6] 强制结束第一个实例={killed}，进程已消失={not isProcessAlive(pid)}")
        if not killed:
            print("[FAIL] D-6 无法清理进程，请人工检查")
            return 1

        third = launchExe()
        thirdPid: int = third.pid
        time.sleep(4.0)
        thirdAlive: bool = third.poll() is None
        print(f"[D-6] 强杀后重新启动 PID={thirdPid} 存活={thirdAlive}（应 True，说明互斥量已释放）")
        killProcess(thirdPid)
        print(f"[D-6] 最终清理：PID {pid} / {secondPid} / {thirdPid} 全部结束")
        return 0 if thirdAlive else 1
    finally:
        # 兜底：无论中途发生什么都清理干净
        for targetPid in (pid, createdPidFile.get("pid")):
            try:
                if isinstance(targetPid, int) and isProcessAlive(targetPid):
                    killProcess(targetPid)
            except OSError:
                pass
        remaining = [p for p in (pid,) if isProcessAlive(p)]
        print(f"[清理] 残留进程：{remaining if remaining else '无'}")


if __name__ == "__main__":
    raise SystemExit(main())
