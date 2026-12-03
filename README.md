# LegionRing

在 Windows 任务栏左端放一个三圆环，颜色对应联想拯救者当前的**性能模式**，双击就能切档。

<sub>Windows 11 · 联想拯救者 · 需要管理员权限 · MIT · V1.0.0</sub>

<p>
  <img src="docs/screenshots/collapsed-dark.png" alt="菜单收起形态，曜黑主题 dark" width="45%">
  <img src="docs/screenshots/collapsed-light.png" alt="菜单收起形态，叙白主题 light" width="45%">
</p>

<details>
<summary><b>English</b></summary>

LegionRing keeps a three-ring indicator at the left end of the Windows taskbar and colors it by the current Lenovo Legion performance mode, with quiet in blue, balanced in white, performance in red, custom in purple, and grey when the mode cannot be read.

The mode LED is on the power button. With the laptop standing upright behind an external monitor, that side faces away, Fn+Q is out of reach, and checking the mode means opening Legion Zone. LegionRing moves the same three-ring shape onto the taskbar and keeps it in view whatever the monitor layout is. Double-click to cycle through the modes you put in the cycle, right-click to pick one directly.

It reads and writes `root\WMI` → `LENOVO_GAMEZONE_DATA` directly, with no Legion Zone, no Lenovo Legion Toolkit, and no fan curve or overclocking. Administrator rights are required for reading and writing alike.

Requires Windows 11 and a Legion machine that exposes the `LENOVO_GAMEZONE_DATA` WMI class.

`lenovo-legion` `taskbar` `performance-mode` `wmi` `pyside6` `windows-11`

</details>

## 它解决什么

拯救者机身是有模式状态灯的，灯长在开机键上。笔记本立起来、外接显示器的时候，那一面朝着墙，灯看不见，Fn+Q 也按不到，想知道现在跑在安静还是野兽，只能去开 Legion Zone。

LegionRing 把那个环搬到任务栏左端，跟着任务栏走。接不接外接屏、屏幕怎么摆，它都在同一个地方。四个档位用颜色区分，双击按「循环档位」切下一档，右键在菜单里点某一档直接切。全程不用打开 Legion Zone，也不用伸手去摸机身。

它直接读写 `root\WMI` 下的 `LENOVO_GAMEZONE_DATA`，不依赖 Legion Zone 常驻，不需要 Lenovo Legion Toolkit，不碰风扇曲线、超频和电源管理。读和写都要管理员权限，这是 WMI 这一层绕不开的。

读不到、没权限或者正在校准的时候，环变灰并拒绝切档，不写入，也不猜当前是哪一档。全屏时它跟任务栏一起隐藏。

---

## 功能一览

**指示环**

- **跟着任务栏走。** 贴任务栏左端，任务栏在上、下、左、右四边都能算出位置（只在底部实测过）；读不到任务栏时贴屏幕左下角。
- **颜色就是状态。** 安静蓝、均衡白、野兽红、自定紫；读不到、没权限、检测失败都显灰环，外圈发光也跟着压暗。鼠标移上去描边加粗一成，只给这一点反馈，不弹文字。
- **双击切档。** 按「循环档位」的顺序走下一档，切完 250 ms 回读，读回来的和写下去的对不上就退回原色并提示。
- **单击没有反应。** 左键单击被吞掉，手滑不会误切。
- **全屏自动隐藏。** 任务栏看不见的时候它也不出现，退出全屏或用 Win 键呼出任务栏之后立刻回来。
- **自由拖动。** 菜单里打开开关，再按住 Shift 加左键才能挪，松手落盘。每秒往工作区里夹一次，改分辨率、改缩放、挪任务栏都不会把它甩到屏幕外。
- **只跑一个。** 已经有一个在跑，再启动的进程静默退出，不会出现第二个环。
- **开机不闪。** 启动先等任务栏建好、WMI 能读再显示，最多等 15 秒，避免开机瞬间出现位置不对的环和假的权限报错。

**右键菜单**（自己画的，不是 QMenu）

- **四档 2×2 胶囊。** 当前档接近实心，外加 2px 描边，点一下即切；模式未知、没权限或正在校准时整组置灰。
- **循环档位。** 四颗小胶囊决定双击轮转哪几档，最少留 2 档，改完菜单不关。
- **外观列。** 点「外观」从右侧展开，图标大小、圆角、12 套主题都在里面，展开和收起一样高。
- **两个开关。** 自由拖动和开机自启；环不在原位时，「开机自启」那行右侧才出现复位。
- **校准模式值。** 只在 Shift 加右键时出现，用来重新标定档位写入值。
- **键盘能用。** 方向键移焦点，Enter 或空格触发，Esc 关掉；焦点框只在按过键之后才画出来。
- **点外面就收。** 失焦或点到面板外自动关闭；屏幕底部放不下时翻到鼠标上方。
- **右键热区比环大。** 沿任务栏向左右各扩出一段空白区，右键照样能开菜单，不用精确点中小圆环。
- **版本号。** 退出那一行的末尾带着当前版本。

**外观**

- **12 套主题。** 4 列 3 行，其中清透是半透明的，其余十一套是不透明底色。
- **图标与圆角。** 图标大小 24 / 32 / 40 / 48 DIP 四档，改完立刻重绘；圆角 0 / 6 / 14 / 22 DIP 四档，同时联动面板外框、胶囊、开关轨道和徽标。
- **两条滑杆。** 都能点刻度、拖动吸附、键盘左右调档。

**系统行为**

- **开机自启。** 优先建计划任务（最高权限、登录触发），绕开笔记本的三项默认限制；失败降级到注册表 Run 项。
- **即时刷新。** 优先订阅 WMI 事件，模式一变就刷新；订阅不可用时降到 1 秒轮询，另有 60 秒兜底轮询。
- **失败退避。** 连续读失败时轮询从 1 秒退到 10 秒，日志 30 秒汇总一条，同类提示 60 秒最多一次。
- **诊断模式。** `--probe` 和 `--calibrate` 不建窗口，直接输出 WMI 读写结果和退出码。

---

## 安装

需要 Windows 11 和一台在 WMI 里提供 `LENOVO_GAMEZONE_DATA` 的拯救者。安装版自带 Python 和 Qt，不用另装运行库。

从 [Releases](https://github.com/lwenttt/LegionRing/releases) 下载 `LegionRing-Setup-V1.0.0.exe`（约 22 MB）。

1. 双击安装，向导里可以勾「创建桌面快捷方式」和「开机自动启动」
2. 完成页可以直接勾选立即运行，任务栏左端出现圆环就算成了

安装包没有做代码签名，首次运行会被 SmartScreen 拦一下，点「更多信息 → 仍要运行」。主 exe 的 manifest 是 `requireAdministrator`，每次启动都请求管理员权限，`root\WMI` 的读写绕不开这一步。

配置和日志放在 `%LOCALAPPDATA%\LegionRing\`，不写安装目录，因为装到 `Program Files` 时那里是只读的。`config.json` 缺失或损坏会按默认值重建，`legionring.log` 按 1 MB 轮转、留 2 份。卸载走「设置 → 应用」或者开始菜单里的卸载项，这个目录连同配置和日志一起删掉。

---

## 使用

装完第一次打开，环出现在任务栏左端，颜色就是当前档位。

### 环上的操作

| 操作 | 行为 |
| --- | --- |
| 单击圆环 | 无动作，防误触 |
| 双击圆环 | 按 `cycleOrder` 循环切档；模式读不到时禁用切档，不写入、不猜测 |
| 右键圆环 | 打开菜单；环周围的任务栏空白区也算热区 |
| Shift 加右键 | 额外显示「校准模式值」行 |
| Shift 加左键拖动 | 只有「自由拖动」开关打开后生效，松开 Shift 即结束并落盘 |
| 方向键 / Enter / Space / Esc | 菜单内移焦点、触发、关闭 |

开始菜单开着、任务栏被 Win 键呼出的时候，系统会对第三方置顶窗口做输入压制，普通窗口收不到右键。程序用低级鼠标钩子把落在环上的右键吞下来，再自己弹菜单，所以这种情况也能开。

### 右键菜单

菜单分左右两列。左列是四档 2×2 胶囊、「循环档位」、展开入口「外观」、「自由拖动」、「开机自启」，最下面是「退出」。右列是外观，点「外观」才展开，里面是图标大小、圆角和主题。

面板高度锁死 356 DIP，收起 272 宽、展开 552 宽。两条滑杆塞进右列原有留白，左列一行没动，所以展开和收起一样高。每次右键打开，外观列默认收起。

切主题、切图标大小、切圆角、勾选循环档位时菜单保持打开，前三类方便连续对比，最后一类原地改色。档位、开关、复位这些动作点完立即收起。这几类切换都不销毁内容控件，不会闪一下。

### 循环档位

「循环档位」下面那四颗椭圆小胶囊决定哪些档参与双击轮转，和上方 2×2 按钮互不影响。把某一档移出循环，按钮不会消失，上方始终渲染全部四档。

- 最少留 2 档，取消到只剩一档时静默忽略，不弹提示、不抖动
- 当前档还在循环里就顺 `cycleOrder` 走下一档；当前档被移出循环时，按固定枚举顺序找下一个仍在循环里的档
- 未知模式、没权限、校准中都拒绝切档，不写入
- `cycleOrder` 和 `cycleOrderCustomized` 都落盘，后者记录「用户主动改过」，防止老配置迁移把移出的档又补回来

---

## 外观

点「外观」后右列展开，图标大小、圆角和主题三组设置都在这里。左为默认主题 `dark` 曜黑，右为 `light` 叙白。

<p>
  <img src="docs/screenshots/appearance-expanded.png" alt="外观子菜单展开态（曜黑），含图标大小滑杆、圆角滑杆与 12 套主题" width="49%">
  <img src="docs/screenshots/appearance-expanded-light.png" alt="外观子菜单展开态（叙白），同一组设置的浅色版本" width="49%">
</p>

### 主题

12 套，4 列 3 行，从左到右、从上到下依次是曜黑、叙白、清透、黛紫、绀蓝、赭红、茶褐、暖棕、冷青、筠绿、缃黄、瑶粉。格子里的中文名下面是 `menuTheme` 的取值，改配置时照抄那个英文键。

![12 套主题总览](docs/screenshots/themes-overview.png)

面板不是纯色。所有主题统一叠一层纵向明度渐变，再加半圈 1px 内高光，做出金属的层次；渐变幅度跟着底色明度自适应，浅色不会顶白，深色不会掉黑。选中态胶囊、开关轨道、Shift 徽标和复位按钮共用主题的 `track` 色，缃黄用深琥珀 `#A67C1B`，瑶粉用干玫瑰 `#9C5A6B`（白字 5.14:1），各有专属按钮色，不会和默认色撞脸。

老配置里的 `shuang` 自动迁移到叙白，`gray` 迁移到冷青（`LEGACY_THEME_ALIASES`）。

### 图标大小与圆角

图标大小四档 24 / 32 / 40 / 48 DIP，改完立即重绘指示环。

圆角 0 / 6 / 14 / 22 DIP 会同时改面板外框、胶囊、开关轨道和徽标的圆角。默认 14 档逐像素等于旧版外观，0 档全直角，22 档面板更圆但胶囊维持椭圆上限。圆角滑杆两端标「矩形」和「圆润」，图标滑杆的轨道下方直接标数值。

---

## 兼容性与限制

### 能装在哪

- Windows 11 加联想拯救者机型，WMI 里要有 `LENOVO_GAMEZONE_DATA` 类
- 必须管理员权限。普通权限下 `root\WMI` 被拒，程序显示灰环并提示一次，不会崩
- 非联想机型可以装，但读不到那个 WMI 类，恒显灰环

### 已知限制

- 只在一台机器上验证过。别的 BIOS 自定档写入值可能不是 224，用 `--calibrate` 重新标定
- 均衡档是纯白，放在浅色任务栏上对比度只有约 1.1:1，这是明确接受的取舍
- 只认主屏。多显示器下环和菜单都不会跟到副屏
- 全屏应用时看不见环是预期行为，它跟任务栏一起隐藏
- 安装包没做代码签名，首次运行会被 SmartScreen 拦一下

### 测试环境

所有档位编码、任务栏几何和 WMI 行为都只在这一台机器上实测过。

- Legion R9000P ADR10（83LV），BIOS `RLCN29WW`
- Windows 11 26H2，2560×1440，125% 缩放，任务栏在底部、高 48 DIP
- `root\WMI` 下存在 `LENOVO_GAMEZONE_DATA` 类

这台机器上装了 Legion Zone 2.0.30，但数据链路不经过它。别的机型如果读不到当前档位，先跑 `--probe` 看三种读法里哪条能拿到值，必要时再用 `--calibrate` 重新标定。README 里写「实测」的地方，指的都是上面这套环境。

---

## 配置

`%LOCALAPPDATA%\LegionRing\config.json`。缺字段按默认值补齐，非法值回退默认，手改配置不会让程序崩掉。写入走「临时文件加原子替换，再回读校验」，写一半断电不会留下半截 JSON。

- `iconSize` 默认 32，可选 24 / 32 / 40 / 48
- `menuTheme` 默认 `dark`；`panelCorner` 默认 14，可选 0 / 6 / 14 / 22
- `cycleOrder` 与 `cycleOrderCustomized`，参与双击循环的档位，以及「用户主动改过」的标记
- `isFreeDragEnabled` / `freeDragX` / `freeDragY`，自由拖动开关与落点绝对 DIP 坐标。关掉开关等于锁在当前位置，坐标不清空
- `modeValueMap` / `modeSetValue` / `isCalibrated`，校准产出的双向映射，读回值对应哪一档、每一档写什么值
- `pollIntervalMs` 默认 1000，合法区间 300 到 5000

老配置升级时会自动补 `custom` 档，补上 `modeValueMap` 里的 `224`。用户在菜单里主动移出的档不会被迁移补回来；循环被手改到只剩一档时，自愈回默认四档。

## 开机自启

由菜单开关控制。优先创建计划任务（`RunLevel=HighestAvailable`、登录触发），并显式关掉任务计划程序在笔记本上的三个默认行为，也就是 `DisallowStartIfOnBatteries=false`、`StopIfGoingOnBatteries=false`、`ExecutionTimeLimit=PT0S`。不关的话会出现「用电池开机不启动」「拔掉电源被杀掉」「连续跑 72 小时被强制结束」。

创建之后回读任务 XML，校验这几个字段，设置不符才重建。程序启动时如果发现任务还在但设置被改坏了，管理员权限下会静默修一次。计划任务这条路失败，降级到注册表 Run 项。

---

## 命令行

```bat
LegionRing.exe --probe      :: 输出 WMI 调用路径与读写结果，报告写到 probe.log
LegionRing.exe --calibrate  :: 重新标定档位写入值，报告写到 calibrate.log
LegionRing.exe --debug      :: 开启 DEBUG 级别日志
LegionRing.exe --enable-autostart / --disable-autostart   :: 供安装器和卸载器调用
```

`probe.log` 和 `calibrate.log` 落在 `%LOCALAPPDATA%\LegionRing\`，跟 `legionring.log` 同一个目录，不在 exe 旁边。

`--probe` 把三种读法都试一遍，动态属性调用、`ExecMethod_`（程序实际走的这条）、实例枚举，最后做一次不改变档位的原值回写。退出码 `0` 全部成功、`1` 致命错误、`2` 拿不到实例（通常是权限不足）、`3` 读不到当前值（跳过写入）。

`--calibrate` 依次写入 1 / 2 / 3 / 224，每次等 1.5 秒读回，最后尝试恢复进入前的原值。原值不是已知可写档位时按安全约束不回写，只提示到 Legion Zone 里切回，避免把设备写进未知状态；恢复失败则一个映射都不落盘。自定义档不要求读回值恰好等于 224，只要不是 1/2/3 就按实际写入值记下来，部分 BIOS 会返回别名。退出码 `0` 成功、`1` 致命错误、`2` 无管理员权限且零写入、`3` 读不到当前值、`4` 回读不一致。

## 日志与排查

日志在 `%LOCALAPPDATA%\LegionRing\legionring.log`，按 1 MB 轮转、留 2 份，`--debug` 打开 DEBUG 级别。

| 现象 | 检查 |
| --- | --- |
| 灰环、双击不切档 | 跑 `--probe`，看三种读法里哪条能拿到当前值 |
| 灰环并提示权限不足 | 以管理员身份运行 |
| 双击后颜色没变 | 回读不一致会退回原色并提示，查日志里的 250 ms 回读记录 |
| 右键弹出任务栏菜单 | 查日志里开始菜单期间的鼠标守卫记录 |
| 开机没自启 | 查计划任务 `LegionRing` 的 XML 三项设置，再查注册表 Run 项 |
| 日志刷屏 | 已有限流，属正常；仍持续增长就看是否触发了未归类的异常 |

---

## 从源码构建

```bat
build.bat            :: 生成图标 → 跑测试 → 归档旧产物 → PyInstaller onedir → 部署
build_installer.bat  :: 用 Inno Setup 6 编译安装包
test.bat             :: 只跑单元测试
```

Python 3.13，依赖 `PySide6-Essentials`、`pywin32`、`pyinstaller`、`pillow`。当前有 523 条单元测试，分布在 26 个 `Test*.py` 文件里，全部用 mock，不访问真实 WMI。

产物是 `dist\LegionRing\`（onedir 目录，约 69 MB、101 个文件）。整个目录拷走就能跑，但没有开始菜单项和卸载项。

`build\LegionRing.spec` 是手工维护的，在 `COLLECT` 之前从 `a.datas` 和 `a.binaries` 里剔掉 `opengl32sw.dll`、Qt 翻译、imageformats 和 iconengines 插件，以及 `Qt6Qml`、`Qt6Quick`、`Qt6QmlModels`、`Qt6Pdf`、`Qt6OpenGL` 五个 DLL。这一步必须在 spec 阶段做，因为 PyInstaller 会顺着 `QtWidgets.pyd` 的二进制依赖把它们拉回来，`excludes` 只挡 Python 模块，挡不住这些 DLL。不裁的话产物要多出约 20 MB。程序只用 QPainter 光栅绘制，不需要这些模块。

`build.bat` 用归档代替删除旧产物，放在 `dist\archive\`，便于回滚。`deploy.bat` 再把 onedir 镜像到 `D:\Tools\LegionRing\`，README 一起同步。

exe 的版本资源在 `build\version_info.txt`，安装包显示名在 `installer.iss` 的 `MyAppDisplayVersion`，改版本号时两处要一起改。`core/VersionInfo.py` 直接读 exe 资源，所以退出行右侧的版本号自动跟随，源码运行则显示 `dev`。

安装包用 Inno Setup 6 编译，有两处细节。`[Run]` 段用 `shellexec` 启动，因为主 exe 是 `requireAdministrator`，Inno 默认的 `CreateProcess` 会直接失败（错误 740）。安装时还会写 `RUNASADMIN` 兼容标记，避免 UAC 设成「不提示直接提升」的机器上看不到确认框，误以为没拿到管理员权限。

## 设计取舍

**自绘菜单而不是 QMenu。** QMenu 只能一行一个条目、行首一列图标，做不出 2×2 网格、椭圆胶囊和自定义圆角。代价是键盘导航、失焦关闭、屏幕边缘翻转都得自己实现。

**自定义档写 224。** `SetSmartFanMode` 不是 1 到 4 的连续枚举。写 `4` 不报错但完全无效，写 `255` 能成功但会被 BIOS 在 1 秒内规整成 224，只有 224 能稳定保持。别家机型可能不一样，所以留了校准入口。

**白色均衡环的对比度。** 纯白在浅色任务栏上只有约 1.1:1。试过加宽纯黑底衬拉到 3:1 以上，但那改掉了原版观感，最后回退。测试里因此只打印实测值，另加一条「描边外沿不得出现纯黑加宽环」的守卫。

完整八条（含外观列布局、全屏判定、低级鼠标钩子、事件订阅与失败处理）见 [docs/设计取舍.md](docs/设计取舍.md)。

## 项目结构

```
app.py                   入口，转交 core 包
core/                    24 个模块，装配、绘制、WMI、菜单、配置、窗口与交互
tests/                   26 个文件 / 523 条 unittest
build/                   LegionRing.spec、图标、version_info.txt 版本资源
dist/LegionRing/         onedir 产物
docs/                    设计文档与界面截图（docs/screenshots/）
installer.iss            Inno Setup 脚本
build.bat / test.bat / deploy.bat / build_installer.bat / build_fs.py / MakeIcon.py
```

## 许可证

MIT，见 [LICENSE](LICENSE)。
