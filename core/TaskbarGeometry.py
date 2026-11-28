"""任务栏几何计算：把屏幕/工作区/任务栏矩形换算成指示环窗口矩形。

坐标系约定：全部为 DIP（设备无关像素），原点为虚拟屏幕左上角。
矩形统一用 (left, top, right, bottom) 四元组，right/bottom 为排他边界。
本模块是纯函数，不依赖 Qt 与 pywin32，便于单元测试。
"""

from enum import Enum

Rect = tuple[int, int, int, int]

# 圆环窗口到屏幕/任务栏边缘的留白（DIP）
DEFAULT_MARGIN: int = 4

# 判断任务栏是否贴边时的容差（DIP），兼容 1px 边框误差
EDGE_TOLERANCE: int = 3


class TaskbarEdge(str, Enum):
    """任务栏停靠边。UNKNOWN 用于无法判断时回退到底部方案。"""

    BOTTOM = "bottom"
    TOP = "top"
    LEFT = "left"
    RIGHT = "right"
    UNKNOWN = "unknown"


# 由边角坐标构造矩形，必要时纠正反向输入
def makeRect(left: int, top: int, right: int, bottom: int) -> Rect:
    """构造规范化矩形，保证 left<=right、top<=bottom。"""
    return (
        min(left, right),
        min(top, bottom),
        max(left, right),
        max(top, bottom),
    )


# 计算矩形宽度
def rectWidth(rect: Rect) -> int:
    """返回矩形宽度（像素/DIP）。"""
    return rect[2] - rect[0]


# 计算矩形高度
def rectHeight(rect: Rect) -> int:
    """返回矩形高度（像素/DIP）。"""
    return rect[3] - rect[1]


# 判断矩形是否有正的面积
def isRectValid(rect: Rect | None) -> bool:
    """矩形非空且长宽为正时返回 True。"""
    if rect is None:
        return False
    return rectWidth(rect) > 0 and rectHeight(rect) > 0


# 判断子矩形是否完全落在父矩形内（带容差）
def isRectInside(inner: Rect, outer: Rect, tolerance: int = EDGE_TOLERANCE) -> bool:
    """判断 inner 是否位于 outer 内部（允许 tolerance 的溢出）。"""
    return (
        inner[0] >= outer[0] - tolerance
        and inner[1] >= outer[1] - tolerance
        and inner[2] <= outer[2] + tolerance
        and inner[3] <= outer[3] + tolerance
    )


# 判断任务栏停靠在哪条屏幕边
def detectTaskbarEdge(screenRect: Rect, workRect: Rect, taskbarRect: Rect | None) -> TaskbarEdge:
    """推断任务栏停靠边。

    Args:
        screenRect: 屏幕矩形（DIP）。
        workRect: 工作区矩形（DIP），任务栏隐藏时等于屏幕矩形。
        taskbarRect: 任务栏窗口矩形（DIP），自动隐藏或读不到时为 None。

    Returns:
        停靠边枚举。优先用 taskbarRect 的贴边关系判断，
        读不到任务栏时退回用 workRect 相对 screenRect 的收缩方向判断。
    """
    # 步骤 1：有任务栏矩形时，看它贴哪条屏幕边，并用长宽比区分水平/垂直任务栏
    if isRectValid(taskbarRect) and taskbarRect is not None:
        touchesBottom: bool = abs(taskbarRect[3] - screenRect[3]) <= EDGE_TOLERANCE
        touchesTop: bool = abs(taskbarRect[1] - screenRect[1]) <= EDGE_TOLERANCE
        touchesLeft: bool = abs(taskbarRect[0] - screenRect[0]) <= EDGE_TOLERANCE
        touchesRight: bool = abs(taskbarRect[2] - screenRect[2]) <= EDGE_TOLERANCE
        isHorizontal: bool = rectWidth(taskbarRect) >= rectHeight(taskbarRect)
        if touchesBottom and isHorizontal:
            return TaskbarEdge.BOTTOM
        if touchesTop and isHorizontal:
            return TaskbarEdge.TOP
        if touchesLeft and not isHorizontal:
            return TaskbarEdge.LEFT
        if touchesRight and not isHorizontal:
            return TaskbarEdge.RIGHT

    # 步骤 2：退回工作区收缩方向判断（自动隐藏任务栏时工作区等于整屏，落到 UNKNOWN）
    if workRect[1] > screenRect[1] + EDGE_TOLERANCE:
        return TaskbarEdge.TOP
    if workRect[3] < screenRect[3] - EDGE_TOLERANCE:
        return TaskbarEdge.BOTTOM
    if workRect[0] > screenRect[0] + EDGE_TOLERANCE:
        return TaskbarEdge.LEFT
    if workRect[2] < screenRect[2] - EDGE_TOLERANCE:
        return TaskbarEdge.RIGHT
    return TaskbarEdge.UNKNOWN


# 把矩形夹紧到屏幕范围内
def clampRect(x: int, y: int, width: int, height: int, screenRect: Rect) -> tuple[int, int, int, int]:
    """把 (x, y, w, h) 夹紧到屏幕矩形内，返回 (x, y, w, h)。"""
    maxX: int = max(screenRect[0], screenRect[2] - width)
    maxY: int = max(screenRect[1], screenRect[3] - height)
    clampedX: int = min(max(x, screenRect[0]), maxX)
    clampedY: int = min(max(y, screenRect[1]), maxY)
    return clampedX, clampedY, width, height


# 计算指示环窗口应放置的矩形
def calculateRingRect(
    screenRect: Rect,
    workRect: Rect,
    taskbarRect: Rect | None,
    ringSize: int,
    margin: int = DEFAULT_MARGIN,
) -> tuple[int, int, int, int]:
    """计算圆环窗口的位置与尺寸。

    Args:
        screenRect: 屏幕矩形（DIP），(left, top, right, bottom)。
        workRect: 工作区矩形（DIP）。
        taskbarRect: 任务栏窗口矩形（DIP），读不到传 None。
        ringSize: 圆环窗口边长（DIP）。
        margin: 与屏幕/任务栏边缘的留白。

    Returns:
        (x, y, width, height)，width/height 等于 ringSize。

    规则：
        任务栏在底部 —— x = 屏幕左边界 + margin，y 在任务栏内垂直居中；
        任务栏在顶部 —— 同理，y 在任务栏内垂直居中；
        任务栏在左侧 —— x 在任务栏内水平居中，y = 屏幕顶部 + margin；
        任务栏在右侧 —— 同理；
        任务栏自动隐藏/读不到 —— 贴屏幕左下角。
    """
    edge: TaskbarEdge = detectTaskbarEdge(screenRect, workRect, taskbarRect)
    screenLeft: int = screenRect[0]
    screenTop: int = screenRect[1]
    screenBottom: int = screenRect[3]
    size: int = max(1, ringSize)

    # 步骤 1：按停靠边给出候选坐标；底部/顶部时圆环在任务栏厚度内居中
    if edge is TaskbarEdge.BOTTOM and isRectValid(taskbarRect) and taskbarRect is not None:
        x = screenLeft + margin
        y = taskbarRect[1] + (rectHeight(taskbarRect) - size) // 2
    elif edge is TaskbarEdge.TOP and isRectValid(taskbarRect) and taskbarRect is not None:
        x = screenLeft + margin
        y = taskbarRect[1] + (rectHeight(taskbarRect) - size) // 2
    elif edge is TaskbarEdge.LEFT and isRectValid(taskbarRect) and taskbarRect is not None:
        x = taskbarRect[0] + (rectWidth(taskbarRect) - size) // 2
        y = screenTop + margin
    elif edge is TaskbarEdge.RIGHT and isRectValid(taskbarRect) and taskbarRect is not None:
        x = taskbarRect[0] + (rectWidth(taskbarRect) - size) // 2
        y = screenTop + margin
    elif edge is TaskbarEdge.TOP:
        x = screenLeft + margin
        y = screenTop + margin
    elif edge is TaskbarEdge.LEFT:
        x = screenLeft + margin
        y = screenTop + margin
    elif edge is TaskbarEdge.RIGHT:
        x = screenRect[2] - size - margin
        y = screenTop + margin
    else:
        # 步骤 2：底面兜底（含任务栏自动隐藏），贴屏幕左下角但不压任务栏预留区
        x = screenLeft + margin
        y = screenBottom - size - margin

    # 步骤 3：夹紧到屏幕内，避免缩放/分辨率突变时跑到屏幕外
    return clampRect(x, y, size, size, screenRect)


# 计算右键热区：环自身矩形 + 周围任务栏条带（第二十四轮）
def calculateClickHotRect(
    ringRect: Rect,
    taskbarRect: Rect | None,
    screenRect: Rect,
    padAlong: int,
    padCross: int,
) -> Rect:
    """把指示环的点击热区从"环自身矩形"扩大到"环周围的任务栏条带"。

    背景（真机反馈）：环在任务栏左下角，用户右击环**边上**的任务栏区域时
    期望同样唤出菜单，但那里不属于指示环窗口，点击落给了任务栏。
    实测正常人不会点到环附近去开任务栏设置，所以放大到环附近的任务栏条带
    不会带来误触（左下角区域本来也没有任务栏按钮）。

    规则：
        - 有有效任务栏矩形 → 沿任务栏**长度方向**向两侧各扩 padAlong，
          沿**厚度方向**限制在任务栏矩形内（不越出任务栏，避免吃到桌面/窗口）；
        - 没有任务栏矩形（自动隐藏等）→ 在四边都扩 padCross 作为兜底；
        - 四边各自独立夹紧到屏幕，不因一侧贴边而让另一侧多吃空间。

    Args:
        ringRect: 指示环窗口的 DIP 矩形。
        taskbarRect: 任务栏 DIP 矩形；无效时按兜底处理。
        screenRect: 屏幕 DIP 矩形。
        padAlong: 沿任务栏长度方向的扩展量（DIP）。
        padCross: 无任务栏时的四边扩展量（DIP）。

    Returns:
        扩大后的热区矩形 (left, top, right, bottom)。
    """
    left, top, right, bottom = ringRect
    screenLeft, screenTop, screenRight, screenBottom = screenRect

    # 步骤 1：确定四边的原始候选（未夹紧）
    if not isRectValid(taskbarRect) or taskbarRect is None:
        newLeft, newTop = left - padCross, top - padCross
        newRight, newBottom = right + padCross, bottom + padCross
    else:
        trayLeft, trayTop, trayRight, trayBottom = taskbarRect
        isHorizontal: bool = rectWidth(taskbarRect) >= rectHeight(taskbarRect)
        if isHorizontal:
            newLeft, newRight = left - padAlong, right + padAlong
            # 厚度方向不越出任务栏
            newTop = max(top, trayTop)
            newBottom = min(bottom, trayBottom)
        else:
            newTop, newBottom = top - padAlong, bottom + padAlong
            newLeft = max(left, trayLeft)
            newRight = min(right, trayRight)

    # 步骤 2：四边各自夹紧（独立，互不影响）
    newLeft = max(newLeft, screenLeft)
    newTop = max(newTop, screenTop)
    newRight = min(newRight, screenRight)
    newBottom = min(newBottom, screenBottom)

    # 步骤 3：退化保护——热区不得小于环本身
    if newRight - newLeft < right - left:
        newRight = min(newLeft + (right - left), screenRight)
    if newBottom - newTop < bottom - top:
        newBottom = min(newTop + (bottom - top), screenBottom)
    return (newLeft, newTop, newRight, newBottom)
