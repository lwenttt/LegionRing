# LegionRing

LegionRing 在 Windows 任务栏左端放置一个三圆环图标。程序用颜色显示联想拯救者笔记本的当前性能模式。程序通过 WMI 读取模式，也通过 WMI 切换模式。程序需要管理员权限访问 `root\WMI`。

本文件依据项目原有 README 重述并补充功能说明 (LegionRing Project, "README.md")。

## 宣传主图

你提供了 6 张截图；我把它们按 3 组 × 2 种形态排列。下面 3 张是各组的收起形态，适合作为宣传主图。

![第 1 组收起形态](docs/screenshots/theme-dark-collapsed.png)

![第 2 组收起形态](docs/screenshots/theme-pink-collapsed.png)

![第 3 组收起形态](docs/screenshots/theme-blue-collapsed.png)

## 界面预览

### 第 1 组：深色外观

第 1 组的收起形态显示四档切换、循环档位、自由拖动、开机自启与退出。

![第 1 组收起形态](docs/screenshots/theme-dark-collapsed.png)

第 1 组的展开形态显示图标大小、圆角与十二主题。

![第 1 组展开形态](docs/screenshots/theme-dark-expanded.png)

### 第 2 组：浅色外观

第 2 组的收起形态使用浅色面板与深色文字。

![第 2 组收起形态](docs/screenshots/theme-pink-collapsed.png)

第 2 组的展开形态显示浅色主题下的滑杆与主题按钮。

![第 2 组展开形态](docs/screenshots/theme-pink-expanded.png)

### 第 3 组：蓝色外观

第 3 组的收起形态使用深蓝面板与蓝色开关。

![第 3 组收起形态](docs/screenshots/theme-blue-collapsed.png)

第 3 组的展开形态显示半透明面板与桌面背景。

![第 3 组展开形态](docs/screenshots/theme-blue-expanded.png)

## 状态颜色

程序只用颜色表达当前模式。程序不显示悬停文字。

| 状态 | 颜色 | 常见读回值 |
| --- | --- | --- |
| 安静 quiet | 蓝 `#3B82F6` | 1 |
| 均衡 balanced | 白 `#FFFFFF` | 2 |
| 野兽 performance | 红 `#EF4444` | 3 |
| 自定 custom | 紫 `#A855F7` | 224 |
| 不可用 / 检测失败 | 灰 `#6B7280` | 无 |

三圆弧的缺口位于 10 点、2 点与 6 点方向。程序用 QPainter 光栅绘制图标；程序不创建 OpenGL 上下文，也不加载 Qt 翻译文件。

## 它解决什么问题

联想拯救者的性能模式可以通过 Legion Zone 或 Fn+Q 改变。任务栏本身不显示当前档位。LegionRing 把当前档位变成一个常驻的小图标；你把鼠标移到任务栏左端就能看到颜色。程序还允许你直接通过圆环切档，不需要先打开 Legion Zone。

程序依赖 `root\WMI` 命名空间下的 `LENOVO_GAMEZONE_DATA` 类。程序调用 `GetSmartFanMode` 读取当前值；程序调用 `SetSmartFanMode` 写入新值。程序不依赖 Lenovo Legion Toolkit；程序也不要求 Legion Zone 常驻运行。

## 核心功能

### 四档切换

你双击圆环，程序按 quiet → balanced → performance → custom 循环切换。`config.json` 的 `cycleOrder` 控制这个顺序。当前模式读不到时，程序禁用双击与菜单档位；程序不猜测当前档位。

写入值不是 1、2、3、4 的连续枚举。真机实测的对应关系如下。

| 写入值 | 结果 |
| --- | --- |
| 1 | 安静 |
| 2 | 均衡 |
| 3 | 野兽 |
| 4 | 死值，BIOS 静默忽略 |
| 255 | 224 的别名 |
| 224 | 自定义，稳定保持 |

自定义档位写入 224。程序把 255 视为 224 的别名；程序把 4 视为无效值。`GetThermalMode` 只有读取接口；程序不能通过它写入模式。

### 自绘右键菜单

你右键圆环，程序打开自绘面板。面板不使用 QMenu。左列放功能项；右列默认收起，点「外观」后展开。

- 左列提供四档 2×2 胶囊、循环档位、自由拖动、外观入口、开机自启与退出。
- 右列提供图标大小滑杆、圆角滑杆与十二主题按钮。
- 图标大小有 24、32、40、48 四档；默认值是 32。
- 圆角有 0、6、14、22 DIP 四档；默认值是 14 DIP。
- 十二套主题保存在 `config.json` 的 `menuTheme`；默认主题是 `dark`。
- 常规菜单不显示校准入口；你按住 Shift 再右键才会看到「校准模式值」。
- 菜单支持方向键移动焦点、Enter 或空格触发、Esc 关闭；焦点环只在按键后出现。

程序把整个窗口当作点击热区。分层窗口按 alpha 判定鼠标命中；程序在绘制开始时铺一层 alpha=1 的填充，避免透明区域把点击漏给任务栏。

### 状态同步

程序优先订阅 `LENOVO_GAMEZONE_SMART_FAN_MODE_EVENT` 事件。订阅可用时，模式一变程序立刻刷新；程序同时保留 60 秒一次的兜底轮询。订阅建立失败或中途断开时，程序降级为 1 秒轮询，并记一条 WARNING。

手动切档不走事件回传。程序写入新值后等 250ms 回读确认；右键点档位会立刻变色。轮询只影响「在 Legion Zone 里改模式」或「按 Fn+Q 改模式」之后圆环跟上的速度。

### 启动等待

开机自启时任务栏或 WMI 服务可能还没就绪。程序先建立单实例互斥，然后每 300ms 检查任务栏窗口与首次 WMI 读取。两个条件都满足时程序立刻结束等待；上限是 15 秒。等待期间程序不显示圆环、不弹提示条、不写 WARNING。权限不足时程序提前结束等待。

### 全屏隐藏

程序调用 `SHQueryUserNotificationState` 判断全屏状态。`QUNS_BUSY` 与 `QUNS_RUNNING_D3D_FULL_SCREEN` 会让程序隐藏圆环；其他状态让程序显示圆环。程序复用已有的 1 秒位置校准定时器，不新增线程。全屏期间程序跳过任务栏读取与窗口移动，也不弹提示条。退出全屏后程序在 1 秒内恢复显示。

### 失败处理

连续读取失败时，程序把轮询间隔从 1 秒逐步退避到 10 秒；读成功后程序立刻退回 1 秒。程序把连续相同失败的日志限流为每 30 秒一条汇总。同类错误提示 60 秒内最多弹一次。提示条放在圆环上方；提示条与圆环相交时程序改放右侧。

### 诊断与校准

你运行 `LegionRing.exe --probe`，程序检查 WMI 调用路径。程序把结果写入 `probe.log`。`--probe` 会打印动态属性调用、`ExecMethod_` 调用、实例枚举与回写测试；程序实际优先使用 `ExecMethod_`。

你运行 `LegionRing.exe --calibrate`，程序重新标定档位。程序依次写 1、2、3、224，每次等 1.5 秒读回，最后恢复进入前的原值。自定义档位不要求读回值等于 224；只要读回值不是 1、2、3，程序就把它记为实际写入值。程序把结果写成 `modeValueMap` 与 `modeSetValue`，并把 `isCalibrated` 置为 `true`。

### 开机自启

你通过菜单开关自启。程序优先创建计划任务；计划任务使用 `HighestAvailable` 权限、登录触发、无电池限制、无执行时限。程序创建后会回读 XML 校验关键项。计划任务创建失败时，程序降级到注册表 Run 项；降级路径启动时没有管理员预授权。

已存在的错误任务会在管理员权限下异步自愈。程序只在设置不符合预期时重建任务；设置正确时程序不写任何东西。

### 退出

你点「退出」，程序隐藏窗口并请求退出。WMI 工作线程在后台收尾；3 秒内没结束时程序调用 `os._exit(0)` 强制结束。日志会记录窗口隐藏、后台收尾与收尾结果。

## 运行环境

- 你使用 Windows 11；程序在 Legion R9000P ADR10（BIOS RLCN29WW）上验证过。
- 你使用管理员权限运行程序；普通权限下程序显示灰环并弹一次提示。
- 你机器提供 `root\WMI` 命名空间下的 `LENOVO_GAMEZONE_DATA` 类。
- 你不需要运行 Legion Zone；程序不依赖 Lenovo Legion Toolkit。
- 源码依赖 `PySide6-Essentials`、`pywin32`、`pyinstaller` 与 `pillow`。

## 快速开始

- 你运行 `dist\LegionRing\LegionRing.exe` 使用打包版。
- 你运行 `python app.py` 使用源码版。
- 你运行 `python app.py --debug` 查看调试日志。
- 你运行 `test.bat` 执行单元测试；测试使用 mock，不访问真实 WMI。
- 你运行 `build.bat` 生成 onedir 包并部署到 `D:\Tools\LegionRing\`。
- 你运行 `build_installer.bat` 生成 Inno Setup 安装包；脚本需要 Inno Setup 6 的 `ISCC.exe`。
- 你确保 `build.bat` 与 `test.bat` 使用 CRLF 换行且无 BOM。

`build.bat` 依次生成图标、跑单元测试、归档旧产物、打包 onedir 并部署到 D 盘。`build\LegionRing.spec` 是手工维护的；程序在 `COLLECT` 之前裁掉用不到的 Qt 模块。程序用归档而不是删除旧产物，避免批量删除被宿主策略拒绝。

## 使用

- 你双击圆环，程序按 `cycleOrder` 循环切换四档。
- 你单击圆环，程序不响应。
- 你把鼠标悬停在圆环上，程序只做轻微提亮，不显示文字。
- 你右键圆环，程序打开自绘菜单。
- 你按住 Shift 再右键，菜单额外显示「校准模式值」。
- 你点「退出」，程序隐藏窗口并结束进程。

## 档位写入值

| 写入值 | 结果 |
| --- | --- |
| 1 | 安静 |
| 2 | 均衡 |
| 3 | 野兽 |
| 4 | 死值，BIOS 静默忽略 |
| 255 | 224 的别名 |
| 224 | 自定义，稳定保持 |

## 配置与日志

- 安装版把 `config.json` 与 `legionring.log` 放在 `%LOCALAPPDATA%\LegionRing\`。
- 源码版把这两个文件放在项目根目录。
- `legionring.log` 按 1 MB 轮转并保留 2 份。
- `config.json` 缺失或损坏时，程序用默认值重建。

`config.json` 保存图标大小、循环顺序、值映射、写入值映射、校准标记与轮询间隔。程序启动后读取这些字段；你改完保存后重启程序生效。

## 分发

- 目标机需要是联想机型；非联想机型显示灰环。
- 安装包没有代码签名；Windows SmartScreen 会拦截首次运行。
- 程序每次手动启动都会请求 UAC；开机自启由计划任务提权后不弹。
- 目标机不需要安装 Python 或 Qt。
- 你直接运行新版安装包即可升级；安装脚本会先结束旧进程。

## 排查

| 现象 | 排查方向 |
| --- | --- |
| 圆环是灰色、双击不切档 | 你运行 `--probe`，检查 WMI 调用路径。 |
| 圆环是灰色并提示权限 | 你用管理员身份运行程序。 |
| 圆环不见了 | 你查看 `legionring.log` 的定位记录并重启程序。 |
| 双击无反应 | 你查看日志中的模式未知、权限不足或档位值缺失记录。 |
| 切了模式颜色没变 | 你查看日志中的回读不一致记录。 |
| 开机没自启 | 你查询计划任务或注册表 Run 项。 |

## 已知限制

- 程序只支持主屏任务栏；多显示器时跟随主屏。
- 非管理员运行时，程序只能显示灰环。
- 均衡档的白色环在浅色任务栏上对比度较低。
- 程序不显示任何悬停文字。
- 自定义档的写入值随 BIOS 而异；本机实测为 224。
- 程序在模式未知时禁用切档，不猜测当前档位。
- 程序退出时最多等待 3 秒再强制结束。
- 程序把整块 38 × 38 DIP 窗口作为点击热区。
- 程序没有强制强冷档位；本机 `GetSmartFanSetting` 与 `GetFanCoolingStatus` 返回「无效的对象」。

## 许可证

本仓库采用 MIT 许可证；你查看 `LICENSE` 获取全文 (Choose a License, "MIT License")。MIT 许可证允许你使用、复制、修改、分发软件；你需要在副本中保留版权与许可声明 (Choose a License, "MIT License")。

## 目录

- `app.py`：入口。
- `core/`：业务与绘制代码。
- `tests/`：单元测试。
- `build/`：图标、spec、语言包与中间产物。
- `dist/`：onedir 构建产物。
- `docs/`：设计文档与界面截图。
- `installer.iss`：Inno Setup 脚本。

## 来源

本文件依据项目原有 README 重述 (LegionRing Project, "README.md")。原版已保存在 Git 首个提交 `cc6ea1f`，可随时恢复。

### Works Cited

- Choose a License. "MIT License." *Choose a License*, choosealicense.com/licenses/mit/. Accessed 28 Nov. 2026.
- LegionRing Project. "README.md." 28 Nov. 2026, D:\WorkBuddyData\WorkBuddy\workspace\2026-11-07-19-06-08\legion-ring\README.md.
