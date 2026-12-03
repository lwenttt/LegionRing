# LegionRing

在 Windows 任务栏左端常驻一个三圆环图标，用颜色显示联想拯救者当前的**性能模式**，双击就能切档。

<sub>Windows 11 · Lenovo Legion · 需要管理员权限 · MIT · V1.0.0</sub>

<details>
<summary><b>English</b></summary>

LegionRing keeps a three-ring indicator at the left end of the Windows taskbar and colors it by the current Lenovo Legion performance mode — quiet (blue), balanced (white), performance (red), custom (purple), grey when unreadable.

It is not about "you cannot see the mode": the power button already has a mode LED. The real gap is a laptop standing upright behind an external monitor — that LED faces away and Fn+Q is out of reach, so checking the mode means opening Legion Zone. LegionRing puts the same three-ring shape on the taskbar, colored per mode, and lets you switch without opening Legion Zone: double-click to cycle, right-click to pick a mode directly.

It talks to `root\WMI` → `LENOVO_GAMEZONE_DATA` directly: no Legion Zone, no Lenovo Legion Toolkit, no fan curve or overclocking. Double-click the ring to cycle modes, right-click for a self-drawn menu with 12 themes, icon-size and corner sliders, per-mode cycle selection, free drag, autostart, calibration and fullscreen auto-hide.

Requires Windows 11, administrator rights, and a Legion machine that exposes the `LENOVO_GAMEZONE_DATA` WMI class.

`lenovo-legion` `taskbar` `performance-mode` `wmi` `pyside6` `windows-11`

</details>

它要解决的不是「看不到当前模式」——拯救者机身的开机键本来就有模式状态灯。真正的缺口出现在**笔记本立起来、外接显示器**的时候：机身朝外，状态灯落在视线之外，Fn+Q 也按不到，想知道当前档位只能去开 Legion Zone。

LegionRing 把那个灯搬到任务栏上：三圆环的造型和缺口角度照着开机键的状态灯做，用颜色区分四个档位，抬眼就能确认当前是哪一档。双击按「循环档位」切到下一档，右键在菜单里直接点某一档，单击不响应（防误触）——不开 Legion Zone，也不用摸机身。有没有外接屏走的是同一条路径，它跟着任务栏走，任务栏在哪它就在哪。

边界同样明确：读不到、无权限或正在校准时显灰环并禁用切档，不写入也不猜档位；全屏时跟任务栏一起隐藏；只认主屏；写入后 250 ms 回读，不一致退回原色，不显示一个假档位。

程序直接读写 `root\WMI` 下的 `LENOVO_GAMEZONE_DATA`，不依赖 Legion Zone 常驻，不需要 Lenovo Legion Toolkit，也不做风扇曲线、超频或电源管理——只负责「看」和「切」。读取与写入都需要管理员权限。

**收起形态**：面板固定 272×356 DIP。左为默认主题 `dark` 曜黑（真黑面板 `#08080A`），右为 `light` 叙白：

<p>
  <img src="docs/screenshots/collapsed-dark.png" alt="菜单收起形态（曜黑）" width="45%">
  <img src="docs/screenshots/collapsed-light.png" alt="菜单收起形态（叙白）" width="45%">
</p>

点「外观」后右列展开，图标大小、圆角与 12 套主题都在那里，见下文 [外观](#外观) 一节。

---

## 功能一览

**指示环**

- **常驻任务栏**：吸附任务栏左端；任务栏在屏幕上下左右四边都能算出位置（实测只在底部），读不到任务栏时贴屏幕左下角。
- **颜色即状态**：安静蓝 / 均衡白 / 野兽红 / 自定紫，读不到、无权限或检测失败显灰环。悬停只轻微提亮，不弹任何文字浮层。
- **双击切档**：按「循环档位」里的顺序走下一档；写入后 250 ms 回读，读回不一致会退回原色并提示，不会显示一个假档位。
- **单击无动作**：左键单击被吞掉，防误触。
- **全屏自动隐藏**：全屏游戏或视频时跟着任务栏一起消失，退出全屏、按 Win 呼出任务栏时立刻回来。
- **自由拖动**：菜单里打开开关后，按住 Shift + 左键才能拖动，松手落盘；每秒夹进工作区，改分辨率、缩放、任务栏位置都不会跑到屏幕外。
- **单实例**：已有一个在跑时，重复启动的进程静默退出，不会出现第二个环。
- **启动预热**：先等任务栏建好、WMI 可读再显示（上限 15 秒），避免开机瞬间出现位置错误的「幽灵环」和假的权限失败提示。

**右键菜单**（自绘，不是 QMenu）

- **四档 2×2 胶囊**：当前档近实心 + 2px 描边，点一下即切；模式未知、无权限或正在校准时整组置灰。
- **循环档位**：四颗小胶囊决定双击轮转哪些档，最少保留 2 档，改完菜单不关。
- **外观列**：点「外观」从右侧展开，含图标大小滑杆、圆角滑杆和 12 套主题；展开与收起同高。
- **自由拖动 / 开机自启**两个开关，环不在原位时「开机自启」同一行右侧才出现**复位**。
- **退出**：行尾显示当前版本号（`V1.0.0`）。
- **校准模式值**：只在 Shift + 右键时出现，用于重新标定档位写入值。
- **键盘可用**：方向键移焦点、Enter / Space 触发、Esc 关闭；焦点环只在按过键之后才出现。
- **点外面就收**：失焦或点到面板外自动关闭；贴屏幕底放不下时自动翻到鼠标上方。
- **右键热区比环大**：环周围沿任务栏左右各 28 DIP 的空白区右键也能开菜单，不用精确点中小圆环。

**外观**

- **12 套主题**：曜黑 / 叙白 / 清透 / 黛紫 / 绀蓝 / 赭红 / 茶褐 / 暖棕 / 冷青 / 筠绿 / 缃黄 / 瑶粉，4×3 网格。
- **图标大小**：24 / 32 / 40 / 48 DIP 四档滑杆，轨道下方直接标数值。
- **圆角**：0 / 6 / 14 / 22 DIP 四档，联动面板外框、胶囊、开关轨道和徽标。
- 两条滑杆都支持点刻度、拖动吸附、键盘左右调档。

**系统行为**

- **开机自启**：优先建计划任务（最高权限、登录触发），绕开笔记本三项默认限制；失败降级注册表 Run 项。
- **即时刷新**：优先订阅 WMI 事件，模式一变就刷新；订阅不可用时降级为 1 秒轮询，另有 60 秒兜底轮询。
- **失败退避**：连续读失败时轮询 1 → 10 秒退避，日志 30 秒汇总一条，同类提示 60 秒最多一次。
- **诊断模式**：`--probe` / `--calibrate` 不建窗口，直接输出 WMI 读写结果与退出码。

---

## 安装

从 [Releases](https://github.com/lwenttt/LegionRing/releases) 下载 `LegionRing-Setup-V1.0.0.exe`（约 22 MB）。

1. 双击安装，向导里可勾「创建桌面快捷方式」和「开机自动启动」
2. 完成页可直接勾选立即运行；任务栏左端出现圆环即成功
3. 卸载走「设置 → 应用」或开始菜单里的卸载项

安装包未做代码签名，首次运行会触发 SmartScreen，点「更多信息 → 仍要运行」即可。主 exe 的 manifest 是 `requireAdministrator`，每次启动都会请求管理员权限——`root\WMI` 读写绕不开这一步。

运行期数据写在 `%LOCALAPPDATA%\LegionRing\`，不写安装目录（安装到 `Program Files` 时那里面是只读的）：`config.json` 缺失或损坏会按默认值重建，`legionring.log` 按 1 MB 轮转、保留 2 份。卸载时这个目录连同配置和日志一起删掉。

---

## 使用

### 指示环上的操作

| 操作 | 行为 |
| --- | --- |
| 单击圆环 | 无动作，防误触 |
| 双击圆环 | 按 `cycleOrder` 循环切档；模式读不到时禁用切档，不写入、不猜测 |
| 右键圆环 | 打开菜单；环周围的任务栏空白区也算热区 |
| Shift + 右键 | 额外显示「校准模式值」行 |
| Shift + 左键拖动 | 只有「自由拖动」开关打开后生效，松开 Shift 即结束并落盘 |
| 方向键 / Enter / Space / Esc | 菜单内导航与触发 |

开始菜单开着、任务栏被 Win 键呼出时，系统会对第三方置顶窗口做输入压制，普通窗口收不到右键——程序用低级鼠标钩子把落在环上的右键吞下来再自己弹菜单，所以这种情况也能开。

### 右键菜单

菜单是**左右两列**：左列四档 2×2 胶囊、「循环档位」、展开入口「外观」、「自由拖动」、「开机自启」（环不在原位时这一行右侧多出「复位」）、「退出」；右列是外观，点「外观」才展开，含图标大小、圆角和主题。面板高度锁死 **356 DIP**：收起 272 宽、展开 552 宽，两条滑杆塞进右列原有留白，左列一行没动，展开与收起一样高。每次右键打开，外观列默认收起。

**切主题、切图标大小、切圆角、勾选循环档位时菜单保持打开**——前三类是为了连续对比，最后一类走原地改色；档位、开关、复位这些动作点完立即收起。这几类切换都不销毁内容控件，所以不会闪一下。

### 循环档位

「循环档位」下的四颗椭圆小胶囊决定**哪些档参与双击轮转**，与上方 2×2 四档按钮互不影响——移出循环不会让按钮消失，上方始终渲染全部四档。

- 最少保留 **2 档**；取消到只剩一档时静默忽略，不弹提示、不抖动
- 当前档还在循环里就顺 `cycleOrder` 走下一档；当前档被移出循环时，按固定枚举顺序找下一个仍在循环里的档
- 未知模式、无权限、校准中都拒绝切档，不写入
- 落盘 `cycleOrder` 与 `cycleOrderCustomized`：后者记录「用户主动改过」，防止老配置迁移把移出的档又补回来

---

## 外观

点「外观」后右列展开，图标大小、圆角和主题三组设置都在这里。下面左为默认主题 `dark` 曜黑，右为 `light` 叙白：

<p>
  <img src="docs/screenshots/appearance-expanded.png" alt="外观子菜单展开态（曜黑）：图标大小滑杆、圆角滑杆与 12 套主题" width="49%">
  <img src="docs/screenshots/appearance-expanded-light.png" alt="外观子菜单展开态（叙白）：同一组设置的浅色版本" width="49%">
</p>

### 主题

12 套，按 4 列 × 3 行网格排列；持久化键 `menuTheme` 写在运行期 `config.json`，默认 `dark`。

![12 套主题总览](docs/screenshots/themes-overview.png)

| | | | |
| --- | --- | --- | --- |
| `dark` 曜黑 | `light` 叙白 | `mist` 清透（半透明） | `purple` 黛紫 |
| `gan` 绀蓝 | `zhe` 赭红 | `brown` 茶褐 | `cha` 暖棕 |
| `cyan` 冷青 | `yunlv` 筠绿 | `xiang` 缃黄 | `yao` 瑶粉 |

面板不是纯色：所有主题统一叠一层纵向明度渐变和上半圈 1px 内高光，做出金属质感，渐变幅度按底色明度自适应，避免浅色顶白、深色掉黑。选中态胶囊、开关轨道、`Shift+Click` 徽标和复位按钮共用主题的 `track` 色：缃黄是深琥珀 `#A67C1B`，瑶粉是干玫瑰 `#9C5A6B`（白字 5.14:1），各有专属按钮色、不撞脸。

老配置里的 `shuang` 自动迁移到叙白，`gray` 迁移到冷青（`LEGACY_THEME_ALIASES`）。

### 图标大小与圆角

图标大小四档 24 / 32 / 40 / 48 DIP，改完立即重绘指示环；圆角 0 / 6 / 14 / 22 DIP 会同时联动面板外框、胶囊、开关轨道和徽标的圆角——默认 14 档逐像素等于旧版外观，0 档全直角，22 档面板更圆而胶囊维持椭圆上限。圆角滑杆两端标「矩形 / 圆润」，图标滑杆轨道下方直接标数值。

---

## 兼容性与限制

### 验证边界

**所有档位编码、任务栏几何与 WMI 行为都只在一台机器上实测过**：

- Legion R9000P ADR10（83LV），BIOS `RLCN29WW`
- Windows 11 26H2，2560×1440 @ 125% 缩放，任务栏在底部、高 48 DIP
- `root\WMI` 下存在 `LENOVO_GAMEZONE_DATA` 类

本机装了 Legion Zone 2.0.30，但数据链路不经过它。其它机型的自定义档写入值**可能不是 224**，任务栏布局也可能不同——请先用 `--probe` 确认可读，必要时用 `--calibrate` 重新标定。README 里所有「实测」字样都指上述环境，不是通用结论。

### 环境要求

- Windows 11 + 联想拯救者机型，WMI 中提供 `LENOVO_GAMEZONE_DATA`
- **管理员权限**：普通权限下 `root\WMI` 访问被拒，程序显示灰环并提示一次，不崩溃
- 安装版不需要另装 Python 或 Qt（随包分发）
- 非联想机型可以安装，但因读不到 WMI 类而恒显灰环

### 已知限制

- 只在一台机型上验证；不同 BIOS 的自定义档写入值可能不是 224，用 `--calibrate` 重新标定
- 均衡档纯白在浅色任务栏上对比度低（约 1.1:1），是明确接受的取舍
- 非管理员运行时只能显示灰环
- 模式未知时禁用切档，不猜测当前档位
- 环的位置与菜单定位只取主屏，多显示器下不会跟随副屏任务栏
- 全屏应用时看不见环是预期行为，与任务栏同步隐藏
- 已有实例在跑时重复启动会静默退出，不弹任何提示
- 安装包未做代码签名，首次运行会触发 SmartScreen

---

## 配置

`%LOCALAPPDATA%\LegionRing\config.json`，缺字段按默认值补齐、非法值回退默认，手改配置不会让程序崩掉。写入走「临时文件 + 原子替换 + 回读校验」，写一半断电不会留下半截 JSON。

- `iconSize`：默认 32，可选 24 / 32 / 40 / 48
- `menuTheme`：默认 `dark`；`panelCorner`：默认 14，可选 0 / 6 / 14 / 22
- `cycleOrder` / `cycleOrderCustomized`：参与双击循环的档位与「用户主动改过」标记
- `isFreeDragEnabled` / `freeDragX` / `freeDragY`：自由拖动开关与落点绝对 DIP 坐标（关闭开关＝锁定当前位置，不清坐标）
- `modeValueMap` / `modeSetValue` / `isCalibrated`：校准产出的「读回值 → 档位」「档位 → 写入值」双向映射
- `pollIntervalMs`：默认 1000，合法区间 300–5000

老配置升级时会自动补 `custom` 档、补 `modeValueMap` 里的 `224`；用户在菜单里主动移出的档不会被迁移补回来。循环被手改到只剩一档时自愈回默认四档。

## 开机自启

由菜单开关控制，优先创建计划任务（`RunLevel=HighestAvailable`、登录触发），并显式关掉 Windows 任务计划程序的三个笔记本默认行为：`DisallowStartIfOnBatteries=false`、`StopIfGoingOnBatteries=false`、`ExecutionTimeLimit=PT0S`。否则会出现「用电池开机不启动」「拔电源被杀掉」「连续跑 72 小时被强制结束」。

创建后回读任务 XML 校验这些字段，设置不符才重建；程序启动时若发现任务已存在但设置被改坏，管理员权限下会静默自愈一次。计划任务路径失败时降级到注册表 Run 项。

---

## 命令行

```bat
LegionRing.exe --probe      :: 输出 WMI 调用路径与读写结果，写入 probe.log
LegionRing.exe --calibrate  :: 重新标定档位写入值，写入 calibrate.log
LegionRing.exe --debug      :: 开启 DEBUG 日志
LegionRing.exe --enable-autostart / --disable-autostart   :: 供安装器与卸载器调用
```

`--probe` 对比动态属性调用、`ExecMethod_`（程序实际采用的路径）、实例枚举三种读法，并做一次不改变档位的原值回写。退出码：`0` 全部成功、`1` 致命错误、`2` 拿不到实例（通常是权限不足）、`3` 读不到当前值（跳过写入）。

`--calibrate` 依次写入 1 / 2 / 3 / 224，每次等 1.5 秒读回，最后尝试恢复进入前的原值。若原值不是已知可写档位，按安全约束**不回写**，只提示到 Legion Zone 里切回，避免把设备写进未知状态；恢复失败则不落盘任何映射。自定义档不要求读回值恰好等于 224——只要不是 1/2/3 就记为实际写入值，因为部分 BIOS 会返回别名。退出码：`0` 成功、`1` 致命错误、`2` 无管理员权限且零写入、`3` 读不到当前值、`4` 回读不一致。

## 日志与排查

日志在 `%LOCALAPPDATA%\LegionRing\legionring.log`，按 1 MB 轮转、保留 2 份；`--debug` 打开 DEBUG 级别。

| 现象 | 检查 |
| --- | --- |
| 灰环、双击不切档 | 跑 `--probe`，看三种读法里哪条能拿到当前值 |
| 灰环并提示权限不足 | 以管理员身份运行 |
| 双击后颜色没变 | 回读不一致会退回原色并提示，查日志里的 250 ms 回读记录 |
| 右键弹出任务栏菜单 | 查日志里开始菜单期间的鼠标守卫记录 |
| 开机没自启 | 查计划任务 `LegionRing` 的 XML 三项设置，再查注册表 Run 项 |
| 日志刷屏 | 已有限流，属正常；若仍持续增长，看是否触发了未归类的异常 |

---

## 从源码构建

```bat
build.bat            :: 生成图标 → 跑测试 → 归档旧产物 → PyInstaller onedir → 部署
build_installer.bat  :: 用 Inno Setup 6 编译安装包
test.bat             :: 只跑单元测试
```

Python 3.13，依赖 `PySide6-Essentials`、`pywin32`、`pyinstaller`、`pillow`。当前 **523 条单元测试 / 26 个测试文件**，全部用 mock，不访问真实 WMI。

产物是 `dist\LegionRing\`（onedir 目录，约 69 MB / 101 个文件），整个目录拷走即可运行，但没有开始菜单项与卸载项。

`build\LegionRing.spec` 手工维护：在 `COLLECT` 之前从 `a.datas`/`a.binaries` 剔除 `opengl32sw.dll`、Qt 翻译、imageformats/iconengines 插件，以及 `Qt6Qml` / `Qt6Quick` / `Qt6QmlModels` / `Qt6Pdf` / `Qt6OpenGL` 五个 DLL。这一部分**必须在 spec 阶段做**——PyInstaller 会顺着 `QtWidgets.pyd` 的二进制依赖把它们拉回来，`excludes` 只挡 Python 模块、挡不住这些 DLL；不裁的话产物要多出约 20 MB。程序只用 QPainter 光栅绘制，不需要这些模块。

`build.bat` 用**归档**代替删除旧产物（`dist\archive\`），便于回滚；`deploy.bat` 再把 onedir 镜像到 `D:\Tools\LegionRing\`，README 一起同步。

exe 版本资源在 `build\version_info.txt`，安装包显示名在 `installer.iss` 的 `MyAppDisplayVersion`，改版本号时两处要一起改。`core/VersionInfo.py` 直接读 exe 资源，所以退出行右侧的版本号自动跟随，源码运行则显示 `dev`。

安装包（Inno Setup 6）上有两处细节：`[Run]` 段用 `shellexec` 启动——主 exe 是 `requireAdministrator`，Inno 默认的 `CreateProcess` 会直接失败（错误 740）；安装时还会写 `RUNASADMIN` 兼容标记，避免 UAC 设成「不提示直接提升」的机器上看不到确认框、误以为没有管理员权限。

## 设计取舍

几个不那么显然的决定：

**为什么自绘菜单而不用 QMenu**：QMenu 只能「一行一个条目 + 行首图标列」，做不出 2×2 网格、椭圆胶囊和自定义圆角。代价是键盘导航、失焦关闭、屏幕边缘翻转都得自己实现。

**为什么自定义档写 224**：`SetSmartFanMode` 不是 1..4 的连续枚举。`4` 不报错但完全无效，`255` 能写入但会被 BIOS 在 1 秒内规整为 224，只有 `224` 能稳定保持。别家机型可能不同，所以提供校准入口。

**为什么白色均衡环在浅色任务栏上只有约 1.1:1 对比度却保留**：曾试过加宽纯黑底衬拉到 3:1 以上，但那改变了原版观感，最终回退；测试里因此只打印实测值，并加了一条「描边外沿不得出现纯黑加宽环」的守卫。

完整版八条（含外观列布局、全屏判定、低级鼠标钩子、事件订阅与失败处理）见 [docs/设计取舍.md](docs/设计取舍.md)。

## 项目结构

```
app.py                   入口，转交 core 包
core/                    24 个模块：装配、绘制、WMI、菜单、配置、窗口与交互
tests/                   26 个文件 / 523 条 unittest
build/                   LegionRing.spec、图标、version_info.txt 版本资源
dist/LegionRing/         onedir 产物
docs/                    设计文档与界面截图（docs/screenshots/）
installer.iss            Inno Setup 脚本
build.bat / test.bat / deploy.bat / build_installer.bat / build_fs.py / MakeIcon.py
```

## 许可证

MIT，见 [LICENSE](LICENSE)。
