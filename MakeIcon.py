"""图标生成器：用程序自己的三圆弧绘制代码生成多尺寸 .ico，供 exe 使用。

用法：python MakeIcon.py
产出：build/LegionRing.ico（含 16/24/32/48/64/128/256 多个尺寸）
"""

import os
import sys
from pathlib import Path

# 必须在导入 QtGui 前把平台插件切到离屏，避免弹窗
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, QRectF, Qt  # noqa: E402 - 需在设置环境变量之后导入
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter  # noqa: E402

from core.RingRenderer import calculateRadius, paintRing  # noqa: E402

ICON_PIXEL_SIZE: int = 256
ICO_SIZES: list[tuple[int, int]] = [
    (16, 16),
    (24, 24),
    (32, 32),
    (48, 48),
    (64, 64),
    (128, 128),
    (256, 256),
]
BACKGROUND_COLOR: str = "#111827"
RING_COLOR: str = "#FFFFFF"


# 绘制带圆角深色底的三圆环图标
def buildIconImage(pixelSize: int) -> QImage:
    """生成一枚带深色圆角底的圆环图标。

    Args:
        pixelSize: 图片边长（像素）。

    Returns:
        透明底的 ARGB32 图片。
    """
    side: int = max(16, int(pixelSize))
    image: QImage = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter: QPainter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # 步骤 1：深色圆角底，保证浅色与深色主题下都能看清图标边界
        margin: float = side * 0.04
        background: QRectF = QRectF(
            margin,
            margin,
            side - margin * 2.0,
            side - margin * 2.0,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(BACKGROUND_COLOR))
        cornerRadius: float = side * 0.22
        painter.drawRoundedRect(background, cornerRadius, cornerRadius)

        # 步骤 2：复用运行时绘制逻辑，画三段白弧，保证图标与界面完全一致
        ringRadius: float = calculateRadius(side * 0.66)
        paintRing(
            painter,
            QPointF(side / 2.0, side / 2.0),
            ringRadius,
            QColor(RING_COLOR),
            isHovered=False,
            glowStrength=0.9,
        )
    finally:
        painter.end()
    return image


# 生成 ico 文件
def writeIcon(icoPath: Path) -> bool:
    """生成 .ico 并回读校验。

    Args:
        icoPath: 目标 ico 路径。

    Returns:
        True 表示生成且校验通过。
    """
    buildDir: Path = icoPath.parent
    buildDir.mkdir(parents=True, exist_ok=True)
    pngPath: Path = buildDir / "LegionRing.png"

    # 步骤 1：先存 PNG 便于人工查看
    image: QImage = buildIconImage(ICON_PIXEL_SIZE)
    if not image.save(str(pngPath), "PNG"):
        print(f"PNG 保存失败：{pngPath}", file=sys.stderr)
        return False

    # 步骤 2：用 Pillow 把 PNG 打包成多尺寸 ico
    try:
        from PIL import Image
    except ImportError:
        print("缺少 Pillow，无法生成 ico；请先安装 pillow", file=sys.stderr)
        return False

    with Image.open(pngPath) as source:
        source.load()
        source.save(str(icoPath), format="ICO", sizes=ICO_SIZES)

    # 步骤 3：回读校验，确认文件存在且尺寸正确
    if not icoPath.exists() or icoPath.stat().st_size < 1024:
        print(f"ico 生成异常：{icoPath}", file=sys.stderr)
        return False
    with Image.open(icoPath) as written:
        written.load()
        print(f"已生成 {icoPath}（{icoPath.stat().st_size} 字节，源尺寸 {written.size}）")
    return True


# 命令行入口
def main() -> int:
    """生成图标，返回进程退出码。"""
    projectDir: Path = Path(__file__).resolve().parent
    icoPath: Path = projectDir / "build" / "LegionRing.ico"
    application: QGuiApplication = QGuiApplication(sys.argv[:1])
    try:
        isOk: bool = writeIcon(icoPath)
    finally:
        application.quit()
    return 0 if isOk else 1


if __name__ == "__main__":
    raise SystemExit(main())
