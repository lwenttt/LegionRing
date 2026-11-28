"""LegionRing 核心包：联想拯救者性能模式指示环的全部组件。

模块职责一览：
    Paths              —— 运行时目录定位与单实例互斥量
    Logger             —— 轮转日志
    ModeModel          —— 模式枚举、标签、颜色、寄存器值解析
    Config             —— config.json 读写与校验
    TaskbarGeometry    —— 任务栏几何计算（纯函数，可单测）
    RingRenderer       —— 三同心弧的绘制算法（纯绘制，可单测）
    RingWidget         —— 无边框透明窗口 + 交互
    Toast              —— 失败提示小窗
    WmiControl         —— LENOVO_GAMEZONE_DATA 的 COM 封装（非 Qt）
    WmiService         —— 把 WMI 调用搬到工作线程并做超时保护
    AutoStart          —— 计划任务 / 注册表开机自启
    Win32Shell         —— 管理员判定、任务栏矩形读取
    WindowEventFilter  —— 分辨率 / 任务栏变化消息监听
    LegionRingApp      —— 应用装配与业务编排
"""

APP_NAME: str = "LegionRing"
APP_TITLE: str = "性能指示环"
TASK_NAME: str = "LegionRing"
