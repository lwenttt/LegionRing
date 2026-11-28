"""冒烟自测：真实启动一次指示环窗口，核对位置与状态，并离屏渲染各模式配色。

刻意不截取用户屏幕（避免打扰正在全屏运行的程序），而是复用运行时的
RingRenderer 把四种模式 + 不可用态各渲染一张放大图，供人工核对弧线与缺口。
全程只读 WMI，绝不调用 SetSmartFanMode，不会改变风扇模式。

用法：python tests/SmokeTest.py
产出：build/smoke_ring_quiet.png 等 5 张图片
"""

import sys
import time
from pathlib import Path

PROJECT_DIR: Path = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from PySide6.QtCore import QTimer  # noqa: E402 - 需先补 sys.path
from PySide6.QtGui import QColor, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core.Config import RingConfig  # noqa: E402
from core.LegionRingApp import LegionRingApp  # noqa: E402
from core.Logger import setupLogger  # noqa: E402
from core.ModeModel import RingMode, colorForMode  # noqa: E402
from core.Paths import resolveConfigPath  # noqa: E402
from core.RingRenderer import calculateWidgetSide, renderRingImage  # noqa: E402

REPORT_DELAY_MS: int = 2200
EXIT_DELAY_MS: int = 2600
RENDER_ZOOM: int = 5
RING_SIZE_DIP: int = 32
TASKBAR_BACKGROUND: str = "#1F1F1F"
LIGHT_TASKBAR_BACKGROUND: str = "#F3F3F3"


# 离屏渲染五种状态的圆环图，供人工核对（深色 + 浅色两种底色）
def renderAllStates(outputDir: Path) -> None:
    """把四档模式与不可用态各渲染两张放大 PNG：深色底与浅色底各一版。"""
    outputDir.mkdir(parents=True, exist_ok=True)
    side: int = calculateWidgetSide(RING_SIZE_DIP) * RENDER_ZOOM
    states: list[tuple[str, RingMode | None]] = [
        ("quiet", RingMode.QUIET),
        ("balanced", RingMode.BALANCED),
        ("performance", RingMode.PERFORMANCE),
        ("custom", RingMode.CUSTOM),
        ("unavailable", None),
    ]
    margin: int = side // 3
    # 步骤 1：逐状态渲染，深色底模拟当前任务栏，浅色底验证「白环也能看清」
    for backgroundName, backgroundHex in (
        ("dark", TASKBAR_BACKGROUND),
        ("light", LIGHT_TASKBAR_BACKGROUND),
    ):
        for name, mode in states:
            ringImage = renderRingImage(side, colorForMode(mode), isHovered=False)
            canvas = QImage(
                side + margin * 2,
                side + margin * 2,
                QImage.Format.Format_ARGB32_Premultiplied,
            )
            canvas.fill(QColor(backgroundHex))
            painter = QPainter(canvas)
            try:
                painter.drawImage(margin, margin, ringImage)
            finally:
                painter.end()
            imagePath: Path = outputDir / f"smoke_ring_{name}_{backgroundName}.png"
            canvas.save(str(imagePath), "PNG")
            print(f"[冒烟] 渲染 {name}/{backgroundName} -> {imagePath}", flush=True)


# 打印一次运行态快照
def reportState(controller: "LegionRingApp") -> None:
    """输出窗口几何、状态与右键菜单项（已不再有悬停提示）。"""
    widget = controller.ringWidget
    print(
        f"[冒烟] 窗口矩形=({widget.x()}, {widget.y()}, {widget.width()}, {widget.height()}) "
        f"可见={widget.isVisible()}",
        flush=True,
    )
    print(
        f"[冒烟] 状态={controller.status.value} 模式={controller.currentMode} "
        f"原始值={controller.currentRawValue}",
        flush=True,
    )
    print(f"[冒烟] 窗口 toolTip={widget.toolTip()!r}（应为空串）", flush=True)

    # 步骤 1：只构建不弹出，避免干扰用户当前前台程序
    panel = controller.buildContextMenu()
    modeTexts = [f"{pill.text}{'[选中]' if pill.isSelected else '[ ]'}"
                 f"{'' if pill.isInteractive else '(灰)'}" for pill in panel.modePills.values()]
    print("[冒烟] 档位网格(2×2)：" + " | ".join(modeTexts), flush=True)
    panel.setAppearanceVisible(True)
    print(
        f"[冒烟] 图标大小滑杆：{panel.iconSlider.values} "
        f"当前={panel.iconSlider.currentValue()}",
        flush=True,
    )
    print(
        f"[冒烟] 圆角滑杆：{panel.cornerSlider.values} "
        f"两端={panel.cornerSlider.endLabels}",
        flush=True,
    )
    print(
        f"[冒烟] 主题分段：{[p.text for p in panel.themeSegment.buttons]} "
        f"当前={[v for v in panel.themeSegment.values]}",
        flush=True,
    )
    print(
        f"[冒烟] 开机自启开关={panel.autoStartRow.switch.isOn} 退出行={panel.exitRow.text!r}",
        flush=True,
    )
    print(f"[冒烟] 常规菜单校准行={panel.calibrationRow}（应为 None）", flush=True)

    shiftPanel = controller.buildContextMenu(withCalibration=True)
    print(
        f"[冒烟] Shift 菜单校准行={getattr(shiftPanel.calibrationRow, 'text', None)!r}",
        flush=True,
    )
    print(f"[冒烟] 面板尺寸={panel.size()}（宽应为 272 DIP）", flush=True)


# 冒烟脚本自己的收尾：不走 quit() 的 os._exit 兜底，避免与解释器卸载竞态
def shutdownQuietly(controller: "LegionRingApp", app: QApplication) -> None:
    """停定时器、隐藏窗口、关闭 WMI 线程，然后退出事件循环。"""
    controller.isQuitting = True
    controller.pollTimer.stop()
    controller.positionTimer.stop()
    controller.envChangeTimer.stop()
    controller.ringWidget.hide()
    controller.toastWindow.hide()
    controller.wmiService.shutdown()
    print("[冒烟] WMI 线程已收尾，退出事件循环", flush=True)
    app.quit()


# 冒烟测试入口
def main() -> int:
    """启动窗口、输出状态、离屏渲染、退出，返回进程退出码。"""
    baseDir: Path = PROJECT_DIR
    logger = setupLogger(baseDir, isDebug=True)
    app: QApplication = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    config: RingConfig = RingConfig(resolveConfigPath(baseDir), logger)
    config.load()
    controller = LegionRingApp(logger, config, baseDir, PROJECT_DIR / "app.py")
    print(f"[冒烟] 管理员={controller.hasPermission}", flush=True)
    controller.start()
    # 驱动 warm-up：真实环境下 1~3 秒内就绪；这里最多等 16 秒
    warmupDeadline: int = 16000
    while controller.isWarmingUp and warmupDeadline > 0:
        app.processEvents()
        time.sleep(0.05)
        warmupDeadline -= 50
    print(
        f"[冒烟] warm-up 结束：任务栏={controller.isTaskbarReady} "
        f"WMI={controller.isWmiReady} 同步机制={controller.describeSyncMechanism()}",
        flush=True,
    )
    renderAllStates(PROJECT_DIR / "build")
    QTimer.singleShot(REPORT_DELAY_MS, lambda: reportState(controller))
    QTimer.singleShot(EXIT_DELAY_MS, lambda: shutdownQuietly(controller, app))
    exitCode: int = app.exec()
    print(f"[冒烟] 事件循环退出，退出码 {exitCode}", flush=True)
    return exitCode


if __name__ == "__main__":
    raise SystemExit(main())
