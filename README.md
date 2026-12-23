# 守夜人 NightWatch

> **⚠️ 机型支持范围（先读）**
>
> 当前版本**只支持并在 `LENOVO 83VK`（Legion Y7000X IAX11，Ultra 7 251HX + RTX 5060）上做过真机写入验证**，系统为 Windows 11 64 位。
>
> 其它拯救者机型默认进入**只读模式**（只显示读数、不写任何硬件）；非联想机型不支持。  
> 本项目是个人学习/自用工具，**不是联想官方软件**，与 Lenovo / Legion 无关联。写入功耗墙、热模式、Windows 电源计划存在风险，请自行评估并保留回退手段。

守夜人是一个 Windows 托盘小工具：夜间到点自动压低功耗与风扇噪音，白天恢复；附带电池养护、五档手动档位、一键回满血、悬浮开关和本地 HTTP IPC。

守夜人**不写风扇转速、不改风扇曲线、不改 BIOS/EC**。它写的是联想固件暴露的 11 项 CPU/GPU 功耗与温度墙、系统热模式（`smartFanMode`）、当前 Windows 电源方案的 CPU 频率/睿频/最大核心数，以及电池充电模式；风扇变慢是功耗被压下来后的自然结果。

## 功能

- **夜间自动**：默认 23:00–07:00 自动进入指定档位，过点自动退出并恢复出厂基线；夜间结束时会自动关掉一键开关（纯手动打开的开关不受影响）。
- **五档手动档位**：一档·极静、二档·安静、三档·轻静、四档·微静、五档·满血；每档有独立功耗墙、温度护栏、风扇转速上限（目标值，不是硬写转速）以及可选的 CPU 限频/限核。
- **一键开关**：主面板、托盘菜单、桌面悬浮小开关、命令行、IPC 都可切换；已开启时再点会关闭当前档位（夜间自动生效时会一并关掉夜间自动，确保真正退出）。
- **一键回满血**：切到五档·满血（PL1 100W / PL2 120W / TGP 100W，热模式 3），并关闭夜间自动；不是恢复出厂设置。
- **回出厂设置**：关闭开关与夜间自动，把 11 项功耗/温度参数写回出厂基线，并恢复进入前的热模式与 CPU 电源计划设置。
- **电池养护**：插电时走联想养护模式（约 80% 停止充电），低电量提醒阈值可调。
- **闭环调速**：进入档位后每 2 秒读取温度与风扇，先按温度护栏降功耗，再按风扇目标微调；写入失败会进入待重试队列，不假装成功。
- **环境自检与只读降级**：`python -m nightwatch doctor` 检查管理员、机型、`nw_helper.exe`、联想 WMI 能力、电池 IOCTL、CPU 限频接口、功耗读数与 IPC 端口；不满足条件时只读运行，不写硬件。
- **实时显示**：主面板和悬浮窗每秒显示 CPU / GPU 功耗（Windows PDH RAPL 与 NVIDIA NVML；读不到显示 `-- W`）、温度、风扇、当前档位与来源。

## 支持环境

| 项目 | 要求 |
| --- | --- |
| 机型 | **仅 `LENOVO 83VK`（Legion Y7000X IAX11）**；其它机型只读或不可用 |
| 系统 | Windows 11 64 位 |
| 权限 | 安装、环境自检、首次运行需要管理员；安装后由计划任务以最高权限启动 |
| Python | 3.15 64 位，默认路径 `%LOCALAPPDATA%\Programs\Python\Python315\pythonw.exe`（`install.ps1` 目前写死该路径，不兼容其它 Python 版本/路径） |
| Python 依赖 | `pystray`、`Pillow`（`pip install pystray pillow`） |
| 硬件助手 | 仓库自带 `bin/nw_helper.exe`（源码 `src/nw_helper.cs`，需要 .NET Framework 4 的 `csc.exe` 才能重新编译） |
| 联想组件 | 机器自带 Lenovo EnergyDrv / 联想 WMI 接口（Legion Zone 正常可用即可） |

当前分发形态是**源码 + 预编译的 `nw_helper.exe`**，没有做成免安装 Python 的便携包或 exe 安装包。Windows 10 未验证；其它 Legion 机型（如 16IAX10）没有写入支持，只会只读运行。

## 安装

> 以下命令在仓库根目录执行。安装前请先退出 Legion Zone 等会改功耗/热模式的工具，并确保没有旧的守夜人实例在运行。

1. 安装依赖（普通 PowerShell）：

   ```powershell
   python -m pip install pystray pillow
   ```

2. 可选：重新编译硬件助手（需要 .NET Framework 4，通常仓库自带的 `bin\nw_helper.exe` 可直接用）：

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\build.ps1
   ```

3. 管理员 PowerShell 自检（必须在 `src` 目录下）：

   ```powershell
   cd src
   python -m nightwatch doctor
   ```

   10 项检查全绿（退出码 0）才表示可写；如果显示「只读模式」，先看 `docs/排错手册-v1.0-20261228.md`。只读模式下程序仍可打开，但不会写任何硬件。

4. 管理员 PowerShell 安装并启动（注册计划任务 `NightWatch-守夜人`，登录时以最高权限自启）：

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 -StartNow
   ```

   不传 `-StartNow` 只注册计划任务，下次登录启动。

5. 查看状态 / 打开面板：

   ```powershell
   cd src
   python -m nightwatch status
   ```

   托盘中会出现守夜人图标，右键菜单可打开主面板、悬浮一键开关或退出。

### 安装注意点

- **只在一个地方运行**：程序有单实例互斥体；重复启动会被拦下，不会出现两个引擎同时写 WMI。
- **必须管理员**：计划任务必须以最高权限（Interactive + Highest）运行；普通 PowerShell 里运行 `doctor` 可能提示不是管理员，这是正常的。
- **不要和 Legion Zone 同时改模式**：守夜人会写热模式/功耗墙，Legion Zone 也可能改，二者同时操作会互相覆盖。
- **首次启动会先做「启动清理」**：把 11 项功耗参数写回出厂基线，并补还上次异常退出没来得及还原的热模式和 CPU 电源计划设置。
- **配置/状态目录**：`%APPDATA%\NightWatch\`（`config.json`、`state.json`、`ipc.json`、`nightwatch.log`、`startup_trace.log`）。卸载不会删除它；彻底清理请手动删除。
- **睡眠/重启**：CPU 频率与最大核心数写入当前 Windows 电源方案；退出、回出厂、夜间结束、异常重启后的启动清理都会按 `state.json` 快照还原并回读校验，失败会保留快照继续重试。

## 卸载

管理员 PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
```

卸载脚本会：移除计划任务 → 尽量通过运行中实例的 `POST /restore` 完整还原 → 若应用已退出则按 `state.json` 兜底还原热模式和 CPU 电源计划 → 结束残留进程 → 写回 11 项出厂功耗基线并恢复电池普通充电模式。卸载不会删除 `%APPDATA%\NightWatch\`。

如果卸载中途出错或担心残留，可先在主面板点「回出厂设置」，再在 Legion Zone 里切一次模式让固件重刷出厂功耗设置，最后手动运行卸载脚本。

## 使用摘要

- **主面板**：顶部显示当前模式、实时 CPU/GPU 功耗、温度风扇；大按钮「一键开关」；金色「一键回满血」；5 个档位按钮；夜间时段设置与「应用」；电池养护设置与「应用」；「进阶设置」；红色「回出厂设置」（带确认弹窗）。
- **悬浮一键开关**：点一下切换；按住拖动可移动并记住位置（4 像素以内抖动算点击，不会误当拖动）；换分辨率后越界位置会自动夹回可见屏幕。
- **托盘菜单**：状态行、一键开关、一键回满血、手动档位子菜单、夜间时段自动、打开主面板、悬浮一键开关、回出厂设置（同样弹确认）、退出。
- **只读模式**：主面板和悬浮窗显示只读提示，主面板的开关/档位/满血/回出厂按钮禁用，托盘对应项禁用，IPC 的硬件写接口返回 `409`。

### 命令行（在 `src` 目录下）

```powershell
python -m nightwatch status          # 看状态（有常驻实例时走 IPC）
python -m nightwatch toggle          # 一键开关
python -m nightwatch on | off        # 显式开 / 关
python -m nightwatch tier 2          # 切换手动档位（1–5）
python -m nightwatch night on|off    # 夜间自动开 / 关
python -m nightwatch restore         # 回出厂设置
python -m nightwatch doctor          # 环境自检；--json 输出机器可读报告
python -m nightwatch snapshot        # 原始硬件读数 JSON（需管理员）
python -m nightwatch diag            # 是否管理员、IPC 地址
```

### 本地 IPC（给桌宠/其他本机工具）

常驻实例会在 `%APPDATA%\NightWatch\ipc.json` 写入 `{"port": 47653, "url": "http://127.0.0.1:47653", "app": "NightWatch"}`，只监听 `127.0.0.1`。请求时请绕过系统代理。

| 请求 | 作用 |
| --- | --- |
| `GET /state` | 完整状态快照 |
| `GET /doctor` | 启动时的兼容性自检报告 |
| `GET /ping` | 存活检查 |
| `POST /toggle` | 切换一键开关（`{}`） |
| `POST /switch` | `{"on": true}` / `{"on": false}` |
| `POST /tier` | `{"id": 2}` 设置手动档位 |
| `POST /night` | `{"enabled": false, "start": "23:00", "end": "07:00", "tier": 1}`，字段任选 |
| `POST /restore` | 回出厂设置 |

只读模式下 `/toggle`、`/switch`、`/tier`、`/restore` 返回 `409`；`/night` 只改配置，仍允许。

## 项目结构

```text
src/nightwatch/         Python 主程序（控制器、托盘/主面板、配置、自检、IPC、CPU 电源计划、功耗读数）
src/nw_helper.cs        C# 硬件助手源码（联想 WMI / 电池 IOCTL）
bin/nw_helper.exe       预编译硬件助手
assets/                 图标与固件风扇表参考
scripts/                安装 / 卸载 / 编译脚本
tools/test_*.py         单元测试与发布前全量按钮审计
docs/                   使用说明、兼容性矩阵、排错手册、发布前审计报告
```

## 测试

普通 PowerShell（不需要管理员；`test_py_wmi.py` 会只读打开 EnergyDrv）：

```powershell
$py = "$env:LOCALAPPDATA\Programs\Python\Python315\python.exe"
Get-ChildItem tools\test_*.py | ForEach-Object { & $py $_.FullName; if ($LASTEXITCODE -ne 0) { throw "FAILED: $_" } }
```

发布前全量按钮审计（真实 Tk 控件 + 真实托盘菜单，硬件与保存全部用 fake 替换）：

```powershell
& $py tools\test_all_buttons_audit.py
& $py tools\test_release_audit.py
```

审计覆盖：主面板 6 个按钮、5 个档位单选、2 个复选框、3 个输入框、1 个下拉框、进阶设置 55 个输入框 + 2 个按钮、悬浮窗点击/抖动/拖动/越界、托盘 14 个菜单项与只读模式；详情见 `docs\发布前审计报告-v1.0-20261223.md`。

## 已知限制

- **只支持 83VK**：没有第二台拯救者真机验证；其它机型只读，非联想不支持。
- **没有免安装包**：需要 Python 3.15 + `pystray` + `Pillow`，且安装脚本写死 Python 3.15 路径；Windows 10 未验证。
- **真机验证范围**：功耗/温度墙、热模式、CPU 限频/限核/还原、安装卸载链路在 83VK 上验证过；发布前按钮审计是**自动化 + fake 硬件**，不能替代真机长时间满载/重启实测。
- **电池 80% 停充与 20% 提醒**：依赖联想 EnergyDrv；软件侧已实现写入回读与提醒逻辑，但不同电量起点的实机表现可能不同。
- **无开源许可证文件**：默认保留所有权利；如需转载、修改后再发布，请先联系仓库所有者。

## 文档

- `docs/使用说明.md`：界面、档位默认值、命令行、IPC 与安全回退。
- `docs/守夜人-兼容性矩阵-v1.0-20261224.md`：机型/权限/能力降级矩阵。
- `docs/排错手册-v1.0-20261228.md`：10 类故障的排查与恢复。
- `docs/发布前审计报告-v1.0-20261223.md`：发布前审计发现、修复与全按钮枚举结果。

## 免责声明

本项目按「现状」提供，不附带任何明示或暗示担保。修改功耗墙、热模式、CPU 电源计划与电池充电模式可能导致温度、噪音、性能或续航变化；使用风险由使用者自行承担。遇到异常请立即执行「回出厂设置」或卸载脚本，必要时用 Legion Zone 恢复默认模式。