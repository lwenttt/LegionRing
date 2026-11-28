# LegionRing

LegionRing 在 Windows 任务栏左端放置一个三圆环图标。程序用颜色显示联想拯救者笔记本的当前性能模式。

## 界面预览

菜单默认收起时，程序显示四档切换与常用功能。

![收起菜单](docs/screenshots/menu-collapsed.png)

你点「外观」后，程序展开右列；深色主题显示图标大小、圆角与十二主题。

![展开外观（深色主题）](docs/screenshots/menu-expanded-dark.png)

「清透」主题会透出桌面背景。

![展开外观（清透主题）](docs/screenshots/menu-expanded-mist.png)

## 状态颜色

| 状态 | 颜色 | 常见读回值 |
| --- | --- | --- |
| 安静 quiet | 蓝 `#3B82F6` | 1 |
| 均衡 balanced | 白 `#FFFFFF` | 2 |
| 野兽 performance | 红 `#EF4444` | 3 |
| 自定 custom | 紫 `#A855F7` | 224 |
| 不可用 / 检测失败 | 灰 `#6B7280` | 无 |

## 运行环境

- 你使用 Windows 11；程序在 Legion R9000P ADR10（BIOS RLCN29WW）上验证过。
- 你使用管理员权限运行程序；普通权限下程序显示灰环并弹一次提示。
- 你机器提供 `root\WMI` 命名空间下的 `LENOVO_GAMEZONE_DATA` 类；程序通过 `GetSmartFanMode` 与 `SetSmartFanMode` 读写模式。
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

## 使用

- 你双击圆环，程序按 quiet → balanced → performance → custom 循环切换；顺序由 `config.json` 的 `cycleOrder` 控制。
- 你单击圆环，程序不响应。
- 你把鼠标悬停在圆环上，程序只做轻微提亮，不显示文字。
- 你右键圆环，程序打开自绘菜单；菜单提供四档切换、外观、开机自启与退出。
- 你按住 Shift 再右键，菜单额外显示「校准模式值」。
- 你点「退出」，程序隐藏窗口并结束进程；WMI 线程超时后程序强制退出。

## 档位写入值

| 写入值 | 结果 |
| --- | --- |
| 1 | 安静 |
| 2 | 均衡 |
| 3 | 野兽 |
| 4 | 死值，BIOS 静默忽略 |
| 255 | 224 的别名 |
| 224 | 自定义，稳定保持 |

## 诊断与校准

- 你运行 `LegionRing.exe --probe` 检查 WMI 调用路径；程序把结果写入 `probe.log`。
- 你运行 `LegionRing.exe --calibrate` 重新标定档位；程序依次写 1 / 2 / 3 / 224 并恢复原值。
- 你通过 Shift + 右键也能启动校准。
- 你查看 `calibrate.log` 获取校准输出。

## 开机自启

- 你通过菜单开关自启；程序优先创建计划任务，失败时降级到注册表 Run 项。
- 你运行 `schtasks /Query /TN LegionRing` 确认计划任务存在。
- 你运行 `reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v LegionRing` 确认注册表降级路径存在。

## 配置与日志

- 安装版把 `config.json` 与 `legionring.log` 放在 `%LOCALAPPDATA%\LegionRing\`。
- 源码版把这两个文件放在项目根目录。
- `legionring.log` 按 1 MB 轮转并保留 2 份。
- `config.json` 缺失或损坏时，程序用默认值重建。

## 行为要点

- 程序在全屏应用运行时隐藏圆环，退出全屏后恢复。
- 程序启动时等待任务栏与 WMI 就绪，最长 15 秒。
- 程序优先使用 WMI 事件订阅，不可用时降级为 1 秒轮询。
- 程序在连续读取失败时把轮询间隔从 1 秒逐步退避到 10 秒。
- 程序把同类错误提示冷却 60 秒。
- 程序提供十二套菜单主题，主题保存在 `config.json` 的 `menuTheme`。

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

本文件依据项目原有 README 精简重述 (LegionRing Project, README.md)。原版已保存在 Git 首个提交 `cc6ea1f`，可随时恢复。

### Works Cited

- Choose a License. "MIT License." *Choose a License*, choosealicense.com/licenses/mit/. Accessed 28 Nov. 2026.
- LegionRing Project. "README.md." 28 Nov. 2026, D:\WorkBuddyData\WorkBuddy\workspace\2026-11-07-19-06-08\legion-ring\README.md.
