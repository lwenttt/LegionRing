"""构建前的产物归档：把上一次的 dist\\LegionRing 改名挪走，而不是删除它。

为什么不用"删掉再重建"：
    PyInstaller 每次重建都会先递归清空 dist\\LegionRing（约 200 个文件）。
    本机宿主环境对单次 / 每轮的批量删除有硬性上限（每轮约 50 个文件，超出即拒绝执行），
    所以"清空 dist 再打包"这条路走不通。改名归档不产生任何删除操作，必然成功，
    而且旧产物还在磁盘上，出问题时可以立刻回退到上一版。

代价：dist\\archive 会随构建次数增长（每次约 68MB）。
      需要清理时，在资源管理器里直接删掉整个 dist\\archive 文件夹即可——
      构建流程从不依赖这个目录。

同时本脚本也负责报告体积，方便每次构建后确认没有回胖。
"""

import datetime
import pathlib
import sys

PROJECT_DIR: pathlib.Path = pathlib.Path(__file__).resolve().parent
DIST_DIR: pathlib.Path = PROJECT_DIR / "dist"
BUNDLE_DIR: pathlib.Path = DIST_DIR / "LegionRing"
ARCHIVE_DIR: pathlib.Path = DIST_DIR / "archive"


# 统计目录总大小（MB），目录不存在按 0 处理
def dirSizeMb(target: pathlib.Path) -> float:
    """返回目录内文件总大小（MB）。"""
    if not target.is_dir():
        return 0.0
    total: int = sum(f.stat().st_size for f in target.rglob("*") if f.is_file())
    return total / 1048576


# 统计目录内文件数
def countFiles(target: pathlib.Path) -> int:
    """返回目录内文件总数。"""
    if not target.is_dir():
        return 0
    return sum(1 for f in target.rglob("*") if f.is_file())


# 把上一次的产物改名归档（不删除任何文件）
def archivePreviousBundle() -> int:
    """将 dist\\LegionRing 改名为 dist\\archive\\LegionRing-<时间戳>。

    Returns:
        0 表示成功（含"本来就没有旧产物"的情况）。
    """
    if not BUNDLE_DIR.exists():
        print("[archive] no previous bundle, skip")
        return 0

    sizeMb: float = dirSizeMb(BUNDLE_DIR)
    fileCount: int = countFiles(BUNDLE_DIR)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    stamp: str = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    target: pathlib.Path = ARCHIVE_DIR / f"LegionRing-{stamp}"

    # 同一秒内连续构建时加后缀，避免撞名（撞名只能删，这里不删）
    suffix: int = 1
    while target.exists():
        target = ARCHIVE_DIR / f"LegionRing-{stamp}-{suffix}"
        suffix += 1

    BUNDLE_DIR.rename(target)
    print(
        f"[archive] moved previous bundle ({fileCount} files, {sizeMb:.1f} MB) "
        f"-> dist\\archive\\{target.name}"
    )
    return 0


# 报告当前产物体积
def reportBundle() -> int:
    """打印当前 dist\\LegionRing 的大小与文件数。"""
    if not BUNDLE_DIR.is_dir():
        print("[report] dist\\LegionRing not found", file=sys.stderr)
        return 1
    print(f"[report] bundle: {dirSizeMb(BUNDLE_DIR):.1f} MB / {countFiles(BUNDLE_DIR)} files")
    print(f"[report] archive: {dirSizeMb(ARCHIVE_DIR):.1f} MB (safe to delete manually)")
    return 0


def main(argv: list[str]) -> int:
    """按参数执行归档或体积报告。"""
    action: str = argv[1] if len(argv) > 1 else "--archive"
    if action == "--archive":
        return archivePreviousBundle()
    if action == "--report":
        return reportBundle()
    print(f"[fs] unknown action: {action}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
