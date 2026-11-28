# LegionRing

在 Windows 任务栏左端常驻一个三圆环图标，用颜色显示联想拯救者当前的**性能模式**，并支持直接切档。

它解决的是一个很具体的缺口：Fn+Q 和 Legion Zone 都能改模式，但改完之后没有任何常驻反馈，想知道当前档位得自己打开控制面板或凭风扇声音猜。LegionRing 把档位变成任务栏上一个始终可见的颜色。

程序直接读写 `root\WMI` 下的 `LENOVO_GAMEZONE_DATA`，不依赖 Legion Zone 常驻，不需要 Lenovo Legion Toolkit，也不做风扇曲线、超频或电源管理——只负责「看」和「切」。读取与写入都需要管理员权限。

**收起形态**（默认主题 `dark`，墨绿面板）

![菜单收起形态](docs/screenshots/theme-dark-collapsed.png)

**展开形态**（点「外观」后右列出现）

![菜单展开形态](docs/screenshots/theme-dark-expanded.png)

---

## 模式与配色

| 状态 | 颜色 | `GetSmartFanMode` 读回值 |
| --- | --- | --- |
| 安静 quiet | 蓝 `#3B82F6` | 1 |
| 均衡 balanced | 白 `#FFFFFF` | 2 |
| 野兽 performance | 红 `#EF4444` | 3 |
| 自定 custom | 紫 `#A855F7` | 224 |
| 不可用 / 无权限 / 检测失败 | 灰 `#6B7280` | — |

圆环由三段同心弧加外发光组成，用 QPainter 光栅绘制。按 `core/RingRenderer.py` 的几何约定：以 3 点钟为 0°、逆时针为正，三个缺口中心在 30° / 150° / 270°，缺口宽 24°，每段弧跨 96°——造型取自机身开机键的三圆环。

**颜色是唯一的状态载体**：悬停只做轻微提亮，不显示任何文字浮层。因此配色可辨识度有单元测试覆盖（WCAG 相对亮度对比度，非文本图形阈值 3:1）。

## 交互

| 操作 | 行为 |
| --- | --- |
| 单击圆环 | 无动作，防误触 |
| 双击圆环 | 按 `config.json` 的 `cycleOrder` 循环切档；当前模式读不到时禁用切档，不写入、不猜测 |
| 右键圆环 | 打开自绘菜单 |
| Shift + 右键 | 额外显示「校准模式值」行 |
| 方向键 / Enter / Space / Esc | 菜单内导航，焦点环只在按键后出现 |

菜单是**左右两列**：左列是四档 2×2 胶囊、「循环档位」选择、「外观」展开入口、「自由拖动」开关、「开机自启」开关和「退出」（行尾显示版本号）。右列在点「外观」后展开，提供图标大小（24 / 32 / 40 / 48 DIP）、圆角（0 / 6 / 14 / 22 DIP）和 12 套主题。

两个例外不按「点完即收」处理：**切换主题、图标大小、圆角时菜单保持打开**，因为这三类的用途就是连续对比；档位、开关、复位等动作点完立即收起。环被拖离原位时，「开机自启」同行右侧才出现「复位 ›」胶囊——在原位时它不渲染，避免给一个没有对象的操作留按钮。

### 主题

12 套，按截图中的 4×3 网格排列；持久化键保存在 `config.json` 的 `menuTheme`，默认 `dark`。

| | | | |
| --- | --- | --- | --- |
| `dark` 曜黑 | `light` 叙白 | `mist` 清透（半透明） | `purple` 黛紫 |
| `gan` 绀蓝 | `zhe` 赭红 | `brown` 茶褐 | `cha` 暖棕 |
| `cyan` 冷青 | `yunlv` 筠绿 | `xiang` 缃黄 | `yao` 瑶粉 |

老配置里的 `shuang` 自动迁移到叙白，`gray` 迁移到冷青（`LEGACY_THEME_ALIASES`）。

---

## 验证边界

这一点值得先说清楚：**所有档位编码、任务栏几何与 WMI 行为都只在一台机器上实测过**。

- Legion R9000P ADR10（83LV），BIOS `RLCN29WW`
- Windows 11 26H2，2560×1440 @ 125% 缩放，任务栏在底部、高 48 DIP
- `root\WMI` 下存在 `LENOVO_GAMEZONE_DATA` 类

本机装了 Legion Zone 2.0.30，但数据链路不经过它。其它机型的自定义档写入值**可能不是 224**，任务栏布局也可能不同——请先用 `--probe` 确认可读、必要时用 `--calibrate` 重新标定。README 里所有「实测」字样都指上述环境，不是通用结论。

## 环境要求

- Windows 11 + 联想拯救者机型，WMI 中提供 `LENOVO_GAMEZONE_DATA`
- **管理员权限**：普通权限下 `root\WMI` 访问被拒，程序显示灰环并提示一次，不崩溃
- 安装版不需要另装 Python 或 Qt（随包分发）
- 非联想机型可以安装，但因读不到 WMI 类而恒显灰环

## 安装与运行

下载 `LegionRing-Setup-V1.0.0.exe`。安装脚本（Inno Setup 6）：

1. 目标目录默认 `{autopf}\LegionRing`，可在向导里改
2. 可选桌面快捷方式与开机自启两个任务
3. 读 BIOS 厂商/机型信息用于判断是否为联想机器
4. `[Run]` 段用 `shellexec` 启动——主 exe 的 manifest 是 `requireAdministrator`，Inno 默认的 `CreateProcess` 会直接失败（错误 740）

运行期数据在 `%LOCALAPPDATA%\LegionRing\`，不写安装目录：`config.json` 缺失或损坏时按默认值重建，`legionring.log` 按 1 MB 轮转、保留 2 份。

**开机自启**由菜单开关控制，优先创建计划任务（`RunLevel=HighestAvailable`、登录触发），并显式关掉 Windows 任务计划程序的三个笔记本默认行为：`DisallowStartIfOnBatteries=false`、`StopIfGoingOnBatteries=false`、`ExecutionTimeLimit=PT0S`。否则会出现「用电池开机不启动」「拔电源被杀掉」「连续跑 72 小时被强制结束」。创建后会回读任务 XML 校验这些字段，设置不符才重建。计划任务路径失败时降级到注册表 Run 项。

---

## 从源码构建

```bat
build.bat            :: 生成图标 → 跑测试 → 归档旧产物 → PyInstaller onedir → 部署
build_installer.bat  :: 用 Inno Setup 6 编译安装包
test.bat             :: 只跑单元测试
```

Python 3.13，依赖 `PySide6-Essentials`、`pywin32`、`pyinstaller`、`pillow`。当前 **523 条单元测试 / 26 个测试文件**，全部用 mock，不访问真实 WMI。

产物是 `dist\LegionRing\`（onedir 目录，约 68 MB / 101 个文件），整个目录拷走即可运行，但没有开始菜单项与卸载项。

`build\LegionRing.spec` 手工维护：在 `COLLECT` 之前从 `a.datas`/`a.binaries` 剔除 `opengl32sw.dll`、Qt 翻译、imageformats/iconengines 插件，以及 `Qt6Qml` / `Qt6Quick` / `Qt6QmlModels` / `Qt6Pdf` / `Qt6OpenGL` 五个 DLL。这一部分**必须在 spec 阶段做**——PyInstaller 会顺着 `QtWidgets.pyd` 的二进制依赖把它们拉回来，`excludes` 只挡 Python 模块、挡不住这些 DLL；不裁的话产物会从 68 MB 涨到 88 MB。程序只用 QPainter 光栅绘制，不需要这些模块。

`build.bat` 用**归档**代替删除旧产物（`dist\archive\`），便于回滚；`deploy.bat` 再把 onedir 镜像到 `D:\Tools\LegionRing\`。

## 诊断

```bat
LegionRing.exe --probe      :: 输出 WMI 调用路径与读写结果，写入 probe.log
LegionRing.exe --calibrate  :: 重新标定档位写入值，写入 calibrate.log
LegionRing.exe --debug      :: 开启 DEBUG 日志
LegionRing.exe --enable-autostart / --disable-autostart   :: 供安装器调用
```

`--probe` 对比动态属性调用、`ExecMethod_`（程序实际采用的路径）、实例枚举三种读法，并做一次不改变档位的原值回写。退出码：`0` 全部成功、`1` 致命错误、`2` 拿不到实例（通常是权限不足）、`3` 读不到当前值（跳过写入）。

`--calibrate` 依次写入 1 / 2 / 3 / 224，每次等 1.5 秒读回，最后恢复进入前的原值。自定义档不要求读回值恰好等于 224——只要不是 1/2/3 就记为实际写入值，因为部分 BIOS 会返回别名。退出码：`0` 成功、`1` 致命错误、`2` 无管理员权限且零写入、`3` 读不到当前值、`4` 回读不一致。

---

## 设计取舍

这里记的是几个不那么显然的决定，以及各自付出的代价。

**为什么自绘菜单而不用 QMenu**：QMenu 只能「一行一个条目 + 行首图标列」，做不出 2×2 网格、椭圆胶囊和自定义圆角。代价是键盘导航、失焦关闭、屏幕边缘翻转都得自己实现，全在 `core/CapsuleMenu.py`。取舍依据记在 `docs/LegionRing-右键菜单风格备选方案.md`。

**为什么自定义档写 224**：`SetSmartFanMode` 不是 1..4 的连续枚举。三轮实测结论是 `4` 不报错但完全无效（读回仍是原值），`255` 能写入但 BIOS 会在 1 秒内规整为 224，`224` 才能直接写入并稳定保持、还能与 1/2/3 反复来回切。代价是别家机型可能不同，所以提供校准入口。`GetThermalMode` 只有 Get 没有 Set，因此做不出「强制强冷」档位。

**为什么白色均衡环在浅色任务栏上对比度只有约 1.1:1 却保留**：曾试过加宽纯黑底衬把它拉到 3:1 以上，但那改变了原版观感，最终按用户要求回退。测试里因此不做浅色底的硬断言，只打印实测值，并加了一条「描边外沿不得出现纯黑加宽环」的守卫，防止底衬被悄悄加回来。这是一个明确接受的可辨识度取舍，不是遗漏。

**为什么全屏判定用 `SHQueryUserNotificationState`**：它与 Windows 隐藏任务栏用的是同一依据，能覆盖无边框全屏。但 `QUNS_BUSY` 会被开始菜单误报，所以再用前台窗口是否铺满整块显示器做否决；真全屏游戏一定铺满，不受影响。复用已有的 1 秒位置定时器，不新增线程。

**为什么需要低级鼠标钩子**：开始菜单/呼出任务栏期间，Windows 对第三方 topmost 窗口做输入压制，实测连发 `SetWindowPos(HWND_TOPMOST)` 都夺不回命中权，右键会直接落到任务栏上。z 序层面无解，唯一出路是 `WH_MOUSE_LL`——它在系统做窗口命中测试**之前**就能看到事件并吞掉，再由程序自己唤出菜单。钩子只过滤 `WM_RBUTTONDOWN`，其余一律放行。

**为什么事件订阅之外还要轮询**：程序优先订阅 `LENOVO_GAMEZONE_SMART_FAN_MODE_EVENT`，模式变化即时刷新；订阅失败或中途断开降级为 1 秒轮询，并记一条 WARNING。订阅建立后仍保留 60 秒一次的安全轮询，用于兜住事件静默失效。手动切档走独立的「写入 → 250 ms 回读」路径，不受轮询间隔影响。

**失败处理**：连续读取失败时轮询间隔从 1 秒退避到上限 10 秒，读成功立刻退回 1 秒；连续相同失败日志限流为每 30 秒一条汇总；同类错误提示 60 秒内最多弹一次。

---

## 排查

| 现象 | 检查 |
| --- | --- |
| 灰环、双击不切档 | 跑 `--probe`，看三种读法里哪条能拿到当前值 |
| 灰环并提示权限不足 | 以管理员身份运行 |
| 右键弹出任务栏菜单 | 查日志里开始菜单期间的鼠标守卫记录 |
| 切了模式颜色没变 | 查日志里的 250 ms 回读不一致记录 |
| 开机没自启 | 查计划任务 `LegionRing` 的 XML 三项设置，再查注册表 Run 项 |
| 日志刷屏 | 已有限流，属正常；若仍持续增长，看是否触发了未归类的异常 |

## 已知限制

- 只在一台机型上验证；不同 BIOS 的自定义档写入值可能不是 224，用 `--calibrate` 重新标定
- 均衡档纯白在浅色任务栏上对比度低（约 1.1:1），是明确接受的取舍
- 非管理员运行时只能显示灰环
- 模式未知时禁用切档，不猜测当前档位
- 安装包未做代码签名，首次运行会触发 SmartScreen，需点「更多信息 → 仍要运行」

## 项目结构

```
app.py                   入口，转交 core 包
core/                    24 个模块：装配、绘制、WMI、菜单、配置、窗口与交互
tests/                   26 个文件 / 523 条 unittest
build/                   LegionRing.spec、图标、版本资源
dist/LegionRing/         onedir 产物
docs/                    设计文档与界面截图
installer.iss            Inno Setup 脚本
build.bat / test.bat / deploy.bat / build_installer.bat / build_fs.py / MakeIcon.py
```

## 许可证

MIT，见 [LICENSE](LICENSE)。
