# LegionRing

任务栏左端的性能模式指示环。用一个小圆环的颜色显示联想拯救者当前的 performance mode，并支持直接切换。

程序直读直写 WMI 的 `LENOVO_GAMEZONE_DATA`，不依赖 Legion Zone 常驻，也不需要 Lenovo Legion Toolkit。读取和切换都需要管理员权限（访问 `root\WMI`）。

![深色主题 · 收起形态](docs/screenshots/theme-dark-collapsed.png)
![浅色主题 · 收起形态](docs/screenshots/theme-pink-collapsed.png)
![蓝色主题 · 收起形态](docs/screenshots/theme-blue-collapsed.png)

## 模式与颜色

| 状态 | 颜色 | 读回值 |
| --- | --- | --- |
| 安静 quiet | 蓝 `#3B82F6` | 1 |
| 均衡 balanced | 白 `#FFFFFF` | 2 |
| 野兽 performance | 红 `#EF4444` | 3 |
| 自定 custom | 紫 `#A855F7` | 224 |
| 不可用 / 无权限 | 灰 `#6B7280` | — |

三道圆弧的缺口分别位于 10 点、2 点、6 点方向，与机身开机键的指示灯一致。颜色是唯一的状态提示——悬停只做轻微提亮，不弹文字气泡。

## 交互

- **双击**圆环：按 `config.json` 的 `cycleOrder` 在四档之间循环。当前模式读不到时不写入，也不猜测。
- **单击**圆环：无动作，防误触。
- **右键**圆环：打开自绘菜单。

菜单左列自上而下是四档 2×2 胶囊、"循环档位"选择、"外观"展开入口、"自由拖动"开关、"开机自启"开关，以及"退出"。环被拖离原位时，"开机自启"同一行右侧会出现"复位"胶囊。按住 **Shift + 右键**可额外显示"校准模式值"行。

展开"外观"后，右列提供图标大小（24 / 32 / 40 / 48 DIP）、圆角（0 / 6 / 14 / 22 DIP）和 12 套主题。切换主题和图标大小时菜单保持打开，方便连续对比；其余操作点完即收。

键盘可用：方向键移动焦点环，Enter / 空格触发，Esc 关闭。焦点环只在按键后出现。

### 十二套主题

主题键保存在 `config.json` 的 `menuTheme`，默认 `dark`。

| 键 | 名称 | 键 | 名称 |
| --- | --- | --- | --- |
| `dark` | 曜黑 | `cha` | 暖棕 |
| `light` | 叙白 | `cyan` | 冷青 |
| `mist` | 清透（半透明） | `yunlv` | 筠绿 |
| `purple` | 黛紫 | `xiang` | 缃黄 |
| `gan` | 绀蓝 | `yao` | 瑶粉 |
| `zhe` | 赭红 | `brown` | 茶褐 |

老配置中的 `shuang` 自动迁移到叙白，`gray` 迁移到冷青。

## 环境要求

- Windows 11，联想拯救者笔记本（在 R9000P ADR10 / BIOS RLCN29WW / 2560×1440 @125% 上验证）
- WMI 中需要存在 `LENOVO_GAMEZONE_DATA` 类（`root\WMI`）
- **必须以管理员权限运行**：普通权限下 WMI 访问被拒，程序显示灰环并弹一次提示，不会崩溃
- 不需要安装 Python、Qt 或 VC++ 运行库（安装包已自带）

## 安装与运行

下载 `LegionRing-Setup-V1.0.0.exe` 直接安装。安装包会：

1. 询问目标路径（默认 `C:\Program Files\LegionRing`，可改）
2. 询问是否创建桌面快捷方式与开机自启
3. 注册开始菜单项与卸载项
4. 检测 BIOS 厂商，非联想机型给出提示（可继续安装，但圆环恒灰）

运行期数据写在 `%LOCALAPPDATA%\LegionRing\`，不写安装目录。`config.json` 缺失或损坏时自动用默认值重建。`legionring.log` 按 1 MB 轮转，保留 2 份。

**开机自启**：通过菜单开关。优先创建带 `HighestAvailable` 权限的计划任务，并处理笔记本上特有的三个坑——允许电池供电启动、拔电源不终止、无执行时限。计划任务创建失败时降级到注册表 Run 项。程序启动本身不会自动创建任何自启项。

## 从源码构建

```bat
build.bat            :: 生成图标 → 跑单元测试 → 归档旧包 → PyInstaller onedir → 部署
build_installer.bat  :: 用 Inno Setup 6 编译安装包
test.bat             :: 只跑单元测试
```

Python 3.13 + `PySide6-Essentials`、`pywin32`、`pyinstaller`、`pillow`。当前 **523 条单元测试**，全部使用 mock，不访问真实 WMI。

产物为 `dist\LegionRing\`（onedir 目录，约 68 MB），把整个目录拷走即可运行，免安装但没有开始菜单与卸载项。选 onedir 而非 onefile 是为了冷启动快、少一次解压，也减少杀软误报。

`build\LegionRing.spec` 是手工维护的：在 `COLLECT` 前裁掉 `opengl32sw.dll`、Qt 翻译、图片/图标插件和 Qml/Quick/Pdf/OpenGL 等 DLL，程序只用 QPainter 光栅绘制，这些对功能没有影响。`build.bat` 用归档而非删除旧产物（`dist\archive\`），避免宿主环境对批量删除的限制。

`build.bat` 和 `test.bat` 必须是 CRLF 换行且无 BOM，cmd.exe 不接受纯 LF 的批处理。

## 诊断

```bat
LegionRing.exe --probe      :: 打印 WMI 调用路径与读写结果，写入 probe.log
LegionRing.exe --calibrate  :: 重新标定档位写入值，写入 calibrate.log
LegionRing.exe --debug      :: 开启 DEBUG 级日志
LegionRing.exe --enable-autostart / --disable-autostart   :: 供安装器调用
```

`--probe` 对比三条读取路径：动态属性调用、`ExecMethod_`（程序实际采用）、实例枚举，并做一次不改变档位的原值回写。退出码 `0` 全部成功，`2` 拿不到实例（通常是权限不足），`3` 读不到当前值（跳过写入）。

`--calibrate` 依次写入 1 / 2 / 3 / 224，每次等 1.5 秒读回，最后恢复原值。自定义档不要求读回值等于 224——只要不是 1/2/3 就记为实际写入值。退出码 `2` 表示无管理员权限且零写入。常规菜单里的校准入口隐藏在 Shift + 右键之后。

## 实现要点

**档位编码**：`SetSmartFanMode` 不是 1..4 的连续枚举。真机实测：`1`/`2`/`3` 正常，`4` 是死值（BIOS 静默忽略），`255` 是 `224` 的别名，`224` 才是自定义模式的真实编码——与在 Legion Zone 里手动切到自定义后读到的值一致。`GetThermalMode` 只有 Get 没有 Set，因此做不出"强制强冷"档位。

**同步**：优先订阅 `LENOVO_GAMEZONE_SMART_FAN_MODE_EVENT`，模式变化即时刷新；订阅失败或中途断开则降级为 1 秒轮询。60 秒一次的轮询只用于兜住事件静默失效。手动切档走独立的写入→250 ms 回读路径，不受轮询间隔影响。

**启动等待**：开机自启时若任务栏或 WMI 尚未就绪，程序每 300 ms 检查一次，就绪即继续，上限 15 秒。等待期间不显示窗口、不弹提示。权限不足时提前结束等待。

**全屏隐藏**：用 `SHQueryUserNotificationState` 判定全屏（与 Windows 隐藏任务栏使用同一依据），并通过前台窗口几何校验避免开始菜单等被误判。任务栏被呼出时圆环同步出现。全屏期间不弹提示，恢复延迟不超过 1 秒。

**置顶**：监听前台窗口变化，用 `SetWindowPos(HWND_TOPMOST)` 重新断言置顶；开始菜单打开期间系统对第三方置顶窗口有输入压制，通过低级鼠标钩子在命中测试前捕获右键作为兜底。

## 排查

| 现象 | 检查 |
| --- | --- |
| 灰环、双击不切档 | 跑 `--probe` 看 `[A]`/`[B]` 哪条路径能读到值 |
| 灰环并提示权限不足 | 以管理员身份运行 |
| 右击圆环弹出任务栏菜单 | 看日志里是否有开始菜单期间的鼠标守卫记录 |
| 开机没自启 | `schtasks /Query /TN LegionRing`，再查注册表 Run 项 |
| 日志刷屏 | 连续相同失败已限流为每 30 秒一条，轮询退避上限 10 秒 |

## 已知限制

- 只适配验证过的机型；不同 BIOS 的自定义档写入值可能不是 224，可用 `--calibrate` 重新标定
- 均衡档是纯白，在浅色任务栏上对比度较低（约 1.1:1）
- 非管理员运行时只能显示灰环
- 多显示器下跟随主屏任务栏
- 安装包没有代码签名，首次运行会触发 SmartScreen，需点"更多信息 → 仍要运行"

## 项目结构

```
app.py                  入口
core/                   应用装配、绘制、WMI、菜单、配置、窗口与交互（24 个模块）
tests/                  unittest 测试（26 个文件，523 条）
build/                  LegionRing.spec、图标、版本资源
dist/LegionRing/        onedir 产物
docs/                   设计文档与截图
installer.iss           Inno Setup 脚本
build.bat / test.bat / deploy.bat / build_installer.bat / build_fs.py / MakeIcon.py
```

## 许可证

MIT，见 [LICENSE](LICENSE)。
