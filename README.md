# GPro Copilot for Windows

![platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6)
![python](https://img.shields.io/badge/Python-3.10%2B-3776AB)
![ui](https://img.shields.io/badge/UI-PyQt6-41CD52)
![protocol](https://img.shields.io/badge/agent%20protocol-v3%20%C2%B7%20TCP%2039876-blue)
![license](https://img.shields.io/badge/license-MIT-green)

**Redmi G Pro 27U 2026** 显示器的 Windows 原生桌面控制端（Python / PyQt6），移植自 macOS 开源项目 [silence1422/GProCopilot](https://github.com/silence1422/GProCopilot)。

- **一个程序管完全部设置**：亮度、对比度、音量、画面模式、色彩与控光、信号源、声音与均衡器、游戏增强（准星 / 320Hz / FreeSync）、氛围灯，以及场景预设和定时任务。
- **与官方显示器端 Agent 完全互通**：复用 [silence1422/GProCopilotAgent](https://github.com/silence1422/GProCopilotAgent) 的协议 v3（局域网 TCP 39876，JSON Lines + HMAC-SHA256 认证），同一台显示器、同一份凭据，Mac 与 Windows 可以交替控制。
- **内置 Agent 自动安装与配对**：首次配对自动下载 adb 与 Agent APK、安装、启动服务并交换随机密钥，**不需要单独安装显示器端应用**。
- **日常控制不依赖 adb**：配对完成后即可关闭显示器 ADB 调试，全部走局域网 TCP；只有信号源切换被系统拦截时才临时降级到无线 ADB。

## 界面预览

| 概览（浅色） | 自动化 · 时间线与任务卡片 |
| --- | --- |
| ![概览](docs/screenshots/overview.png) | ![自动化](docs/screenshots/automation.png) |
| **悬浮球快捷面板** | **游戏** |
| ![悬浮球面板](docs/screenshots/panel.png) | ![游戏](docs/screenshots/game.png) |

**概览（深色主题）**

![深色概览](docs/screenshots/overview-dark.png)

## 功能一览

| 页面 | 内容 |
| --- | --- |
| **概览** | 外接显示器亮度 / 音量 / 静音 / 对比度、显示模式（标准 / 电影 / 游戏及 HDR 档位）、色彩、画面优化、信号源、标准设置（自动调光、HDR 控光联动、USB-C 专业设置）、快捷设置（含仅关画面 / 假熄屏）；顶部出现「临时手动调整」提示条时可一键恢复自动化预设 |
| **场景预设** | AI 推荐设置（输入场景或点快捷场景生成整组参数，可一键套用 / 存为预设，存预设时可含当前声音 / 氛围灯配置）、场景预设列表与详情（应用 / 修改 / 删除，高亮差异项）、手动调整、Windows HDR 输出开关及自动切换开关、亮暗控光、色彩、清晰度与专业画质 |
| **声音** | 基础音频、音效模式、DAP 声场增强、5 段均衡器（120 Hz – 10 kHz，可重置） |
| **游戏** | 独立手动场景：游戏子模式、准星样式 / 动态准星 / 狙击镜（下拉框）、320Hz 与 FreeSync 联动、屏幕辅助（FPS 计数、秒表、定时器） |
| **氛围灯** | 炫彩灯模式、亮度挡位、照明色温、纯色颜色，按模式自动置灰不可用项，实时渐变预览 |
| **自动化** | 0–24h 时间线总览（全部启用任务、当前时间指针、冲突高亮），时间线下方任务卡片（生效中深蓝卡片，其余白底卡片），时间段定时任务（自动排序、冲突校验、启用 / 编辑 / 删除），预设与定时任务自动切换 Windows HDR 并回读信号域 |
| **设置** | 显示模式（自动识别 / 笔记本 / 台式机）、显示器与连接（重命名、搜索、配对、多设备列表、Agent 版本与升级状态、卸载显示器端 Agent）、设备信息、外观与启动、配置备份（导出 / 导入 JSON，不含配对凭据）、运行日志（实时查看 + 导出单文件脱敏诊断报告） |

其他特性：

- **仅关画面（假熄屏）· 在线省电**：只关闭显示器面板与背光（MTK 配置键 `g_audio__audio only=0`，硬件级关断，不是 AOD 屏保），Android、Wi‑Fi、Agent 与无线 ADB 全部保持在线，因此不会触发显示器待机 / 整机挂起，回来即可秒连。入口在概览「快捷设置」、悬浮球面板与托盘菜单；假熄屏期间自动暂停定时任务与周期回读。**只有本地物理键鼠会点亮画面**：程序用 Windows Raw Input 按设备路径识别输入来源，远程控制软件（VHF 虚拟 HID / RDP / 虚拟总线 / 远控虚拟键鼠等）与 `SendInput` 注入的键鼠都不会点亮物理显示器，远程操作时画面保持关闭；需要点亮时点击「点亮画面」即可（任何来源都可手动点亮）。设置页「外观与启动」还可关闭「仅关画面时键鼠自动点亮」，改为纯手动点亮；并可设置 **「无本地键鼠自动仅关画面」**（可自定义 0–1440 分钟，默认 10 分钟，0 = 关闭；设置页用「− / ＋」步进或直接输入）：连续 N 分钟没有本地物理键鼠输入时自动进入假熄屏，期间远程操作或 `SendInput` 输入不会重置计时，本地物理键鼠一动即点亮并重新计时，代替 Windows「N 分钟后关闭显示器」以避免切断 DP 信号触发显示器待机。连接 / 重连（含程序重启后的首次连接）时会从硬件回读一次 `g_audio__audio only`：如果面板实际处于仅关画面，界面会同步为「已息屏 · 在线」并显示「点亮画面」，移动本地键鼠或点击即可恢复，不会因重启程序而无法点亮。需要第三方 `MtkDirectTool.jar`（不随仓库分发，本地放入 `assets/runtime/` 即随打包带入，或用环境变量 `GPRO_MTK_TOOL_JAR` 指定）；缺失时三个入口自动禁用并提示。
- **音量与静音**：静音时仍保留「静音前音量」的记忆值，滑杆与数值不会跳回 0；在静音状态下拖动音量会自动先取消静音（同一条 `volume.set` 指令带 `unmute` 一起下发），取消静音 / 恢复音量不再出现先回弹再跳变的闪烁。
- **连接稳定与自动重连**：空闲时每 8 秒发送应用层心跳 `ping`（配合 TCP Keepalive），可发现网线 / Wi-Fi 静默断线；连接中断或首次连接失败后自动重连（退避基线 3s → 8s → 20s → 60s → 120s，每档叠加 ±10% 随机抖动避免同时重试，持续重试），连续失败时自动通过无线 ADB 重新拉起显示器端 Agent 服务（等于自动重开一次 ADB）；若显示器固件把「ADB 调试」开关也重置了，状态胶囊会直接提示 **「未连接 · 需重开 ADB」**（授权被撤销则提示「待授权 ADB」，悬停查看具体操作），重连成功后自动清除提示、刷新界面并补套当前生效的自动化预设。**无法自动恢复的错误**（认证失败 / 设备身份变化 / 未配对 / 权限不足等非重试错误）会立即停止自动重连并在界面给出原因，避免无用重试刷屏；**休眠唤醒**时自动对所有已连接会话做一次 1.8 秒 `ping` 探活，异常连接立即拆掉重建，待连接会话则跳过退避间隔立即重连。连接失败与中断都会归类为结构化诊断（类别 / 阶段 / 是否可重试 / 系统错误码），写入日志并显示在诊断报告中。
- **Agent 自动升级与卸载**：重连成功后会对比显示器端 Agent 的 `versionCode` 与随程序打包 / 缓存的 APK 版本，旧版自动通过无线 ADB 原地升级（`adb install -r`，升级前临时打开 ADB 调试，结束后恢复原状态；失败进入冷却，不反复重试，手动重新连接可清冷却再试）；设置页与多设备列表可查看 Agent 版本、升级状态，并一键 **卸载显示器端 Agent**（确认弹窗，经 ADB 卸载并清理本机配对凭据与会话，在线时恢复 ADB 开关）。
- **单文件脱敏诊断报告**：设置页「导出诊断日志」生成一个 `.txt` 报告，包含版本 / 环境 / 系统 / 显示器 / Agent / 连接状态 / 偏好设置（按固定分段排版）、最近 30 条告警与错误、以及合并后的近期运行日志；导出前统一脱敏（Bearer 令牌、`token/proof/nonce/password/secret` 等键值、64 位十六进制密钥、32 位标识只保留前 8 位、`C:\Users\<用户名>` 与 `/Users/<用户名>` 路径隐藏用户名），日志文件写入时同样先脱敏，可直接发给开发者排查问题。
- **Esc 关闭主窗口**：主窗口内按 `Esc` 关闭窗口（有模态弹窗 / 弹出菜单 / 正在编辑文本 / 正在录制快捷键时不触发，带 Ctrl / Alt / Shift / Meta 修饰键也不触发），与 macOS 原版行为一致；窗口内无输入框获得焦点或在普通页面按 Esc 即可退出。
- **悬浮球快捷控制**：屏幕常驻蓝色悬浮球（独立顶层窗口，主窗口最小化或隐藏到托盘时仍保持显示），悬停即展开控制面板，可拖动、右键固定；面板自上而下为 **Windows HDR 开关（置顶）**、画面模式快捷选择、亮度（笔记本含「跟随 / 独立」）、对比度、音量与静音、等宽信号源胶囊（HDMI / DP / USB-C 独立端口图标）、打开主窗口。
- **统一界面风格**：浅色 / 深色两套主题（可跟随系统），卡片标题带图标块、扁平无边框胶囊按钮（含悬停 / 按压 / 选中 / 禁用四态）、白色圆钮滑杆、自绘 24 网格线条图标（`ui/icons.py`，不依赖系统字体符号）、冷蓝渐变自绘背景。
- **系统集成**：托盘常驻（切源、静音、刷新、呼出悬浮球；单击切换主窗口显隐，双击只打开 / 还原主窗口，不会切换悬浮球显隐）、单实例运行、开机自启、DPAPI 加密保存配对凭据（仅当前 Windows 用户可解密）、按天轮转日志（`%APPDATA%\GProCopilotWin\logs\`，保留 7 天）。
- **可靠写入**：所有写入走「协议 → 固件约束 → 回读确认」闭环；连续拖动防抖合并；本地写入保护窗口防止旧状态回弹；场景预设 / AI 推荐套用后自动回读逐项核对，不一致自动补写重试并记录日志。

## Agent 自动安装与首次配对

**有，本程序已内置完整的 Agent 自动安装能力**（`core/provisioning.py`），因此仓库里不包含显示器端 Agent 源码或 APK，**也不需要另外上传 / 安装 Agent 项目**：

1. 在设置页点「搜索显示器」→ 局域网扫描 5555 端口，识别主机型号与 Android 版本，只把 Android 11+（API 30+）的设备列为候选（如 `xiaomi MiTV-MFFU1`），旧 Android 电视 / 机顶盒自动忽略。
2. 本机找不到 `adb` 时，自动从 Google 官方下载 `platform-tools` 并缓存到 `%APPDATA%\GProCopilotWin\runtime\`。
3. 自动从上游 [GProCopilotAgent Releases](https://github.com/silence1422/GProCopilotAgent/releases) 下载 `GProCopilotAgent.apk`，并用同目录的 `.apk.sha256` 校验完整性。
4. 通过无线 ADB 安装并启动 Agent 服务，写入一次性配对文件、交换随机 256 位令牌，令牌用 DPAPI 加密后保存；安装时一并加固 Agent 自启动（Doze 白名单、后台运行 / 前台服务启动 AppOps、HyperOS 自启动 op、`pm enable` BOOT_COMPLETED 接收器），降低显示器重启后 Agent 未被系统拉起、必须重新开 ADB 的概率。
5. 之后日常控制走 TCP 39876；需要时可在设置页「清除配对 / 重新配对」。

配对前需在显示器上准备：

1. 显示器与电脑连同一 Wi-Fi（路由器不要开启 AP 隔离）。
2. **设置 → 关于 → 产品型号**，用遥控器确认键连点 **7 次** 开启开发者模式。
3. **设置 → 账号与安全 → ADB 调试** 设为 **允许**。
4. 搜索并点击「首次配对」，显示器弹出 ADB 授权提示时点「允许」（建议勾选「始终允许」）。

## 快速开始

### 直接运行打包版（Windows）

```powershell
python -m PyInstaller --noconfirm GProCopilotWin.spec   # 生成 dist/GProCopilotWin.exe（单文件，无需 Python / adb）
```

也可以直接使用 `启动.bat`（优先运行 `dist\GProCopilotWin.exe`，否则 `python main.py`）。

### 从源码运行

```bash
pip install -r requirements.txt   # PyQt6、pywin32
python main.py
```

数据目录：`%APPDATA%\GProCopilotWin\`（`devices.dat` 配对凭据、场景预设与定时任务、`logs\` 日志、`runtime\` adb / APK 缓存）。

### 笔记本 / 台式机显示模式

设置页「显示模式」可设为「自动识别 / 笔记本 / 台式机」（默认自动检测内置屏与电池 / 翻盖）：

- 台式机：仅控制外接显示器背光，不显示笔记本专属控件；
- 笔记本：悬浮面板出现「跟随 / 独立」分段与内建屏亮度滑杆（WMI 调节）。

## 架构

```
GProCopilotWin
├─ main.py                 入口：单实例锁、主窗口、托盘、悬浮球
├─ core/
│  ├─ version.py           应用版本号与构建号
│  ├─ errors.py            连接错误分类（类别 / 阶段 / 是否可重试 / 系统错误码）与中文说明
│  ├─ diagnostics.py       日志脱敏与单文件诊断报告生成（快照采集 + 报告拼装）
│  ├─ protocol.py          协议 v3：TCP JSON Lines、HMAC-SHA256 挑战响应、心跳保活与超时判定
│  ├─ credentials.py       Windows DPAPI 凭据（多设备）/ 设置存储
│  ├─ logging.py           线程安全日志：内存缓冲 + 按天轮转文件、写入前脱敏
│  ├─ session.py           多显示器会话管理、断线退避重连、休眠唤醒探活、Agent 自动升级 / 卸载、同步广播
│  ├─ display_mode.py      自动识别笔记本 / 台式机模式
│  ├─ catalog.py           固件契约：选项、UI↔MTK 映射、SDR↔HDR 模式映射
│  ├─ snapshot.py          状态快照与 setting / JNI 编解码（含静音前音量记忆）
│  ├─ provisioning.py      局域网扫描、adb / Agent APK 自动下载安装、配对、ADB 兜底拉起 / 原地升级 / 卸载 Agent
│  ├─ pipeline.py          控制管线：刷新、写入、VRR 联动、统一套用通道与回读重试、出厂还原
│  ├─ recommend.py         本地场景语义引擎：生成整组画质参数与说明
│  ├─ automation.py        场景预设、时间段调度、临时手动层、HDR 控光联动
│  ├─ screen_off.py        仅关画面（假熄屏）：经 TvService 驱动 MTK 硬件仅关背光，键鼠输入检测
│  ├─ windows_hdr.py       Windows HDR 输出切换（DisplayConfig）
│  └─ config_io.py         配置导入导出（不含配对凭据）
├─ ui/
│  ├─ theme.py             调色板 / 自绘渐变背景 / QSS 主题
│  ├─ icons.py             统一线条图标（24 网格自绘 + 多分辨率 QIcon）
│  ├─ widgets.py           卡片、滑杆、选择器、自绘开关 / 下拉框、时间线等组件
│  ├─ dialogs.py           Apple 风格圆角模态弹窗与删除确认
│  ├─ quick_panel.py       悬浮球 + 悬停展开的快捷控制面板
│  ├─ raw_input.py         Raw Input 本地物理键鼠识别（忽略远程 / 虚拟键鼠与 SendInput 注入）
│  ├─ window.py            主窗口与各功能页、信号桥、命令队列
│  ├─ tray.py              系统托盘
│  └─ hud.py               顶部胶囊提示
├─ tests/
│  ├─ test_protocol.py     本地模拟 Agent 协议自测
│  └─ test_full.py         全功能验证（双屏模拟 Agent）
├─ docs/
│  ├─ screenshots/         界面截图
│  └─ 设计方案.md           详细设计与各轮改动记录
└─ assets/                 应用图标；可选 assets/runtime/MtkDirectTool.jar（不入库，打包时带入）
```

## 自测

```bash
python tests/test_protocol.py
python tests/test_full.py
```

`test_full.py` 使用临时 `APPDATA` 与两台本地模拟 Agent，不触碰真实凭据和显示器；覆盖协议、双屏同步、控件映射、防抖、防回弹、自动化调度、导入导出、悬浮球面板、Windows HDR / 画面模式联动、静音前音量记忆、Agent 自动升级与卸载、Esc 关闭判定、脱敏诊断报告导出、连接错误分类 / 退避抖动 / 休眠唤醒探活等。

## 参考项目与致谢

本项目的设计、数值契约与部分流程借鉴自以下开源项目（均为 MIT License，点击链接可查看原仓库）：

| 项目 | 链接 | 借鉴内容 |
| --- | --- | --- |
| **GProCopilot**（macOS / SwiftUI 原版） | [silence1422/GProCopilot](https://github.com/silence1422/GProCopilot) | 信息架构、页面分组与 Apple 风格界面；固件选项与数值契约（`ControlOptionCatalog` / `MonitorHardwareSpec` → `core/catalog.py`）；状态快照与编解码（`MonitorSnapshot` / `MonitorCodec` → `core/snapshot.py`）；配对流程（`AdbProvisioner` → `core/provisioning.py`）；场景预设与定时任务模型 |
| **GProCopilotAgent**（显示器端 Android Agent） | [silence1422/GProCopilotAgent](https://github.com/silence1422/GProCopilotAgent) | 协议 v3 与全部命令 / JNI 键定义（`core/protocol.py` 与之完全兼容）；本程序首次配对时自动下载其 Release APK 并复用其服务，**不需要单独上传此项目** |
| **Mimonitor_Toolbox**（Windows / ADB） | [YiHoooong/Mimonitor_Toolbox](https://github.com/YiHoooong/Mimonitor_Toolbox) | Windows 端控制思路与真机固件经验：写入时序（FreeSync / VRR 最先写，再写画面模式与参数，`core/pipeline.py`）、信号源切换的无线 ADB 降级方案、氛围灯模式映射 |

此外：界面与控件参考了用户提供的设计样图；所有线条图标在 `ui/icons.py` 中自绘；界面交互参考 Apple Human Interface Guidelines 的动效与可访问性原则。运行依赖 [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) 与 [pywin32](https://github.com/mhammond/pywin32)。

## 已知限制

- 已在 Redmi G Pro 27U 2026（Android 14 / HyperOS 3，`OS3.0.120.0.UFFMAMN`）上实测连接、状态读取、滑块控制与界面渲染；固件更新后个别控件可能变化，可导出脱敏诊断报告排查。
- 首次配对依赖无线 ADB，小米后续固件可能限制该行为；配对前会校验设备 Android 版本，避免把 Agent 装到旧电视 / 机顶盒上。
- AI 推荐设置为本地规则语义引擎，不联网、不需要 API Key。
- Windows HDR 输出切换依赖 Windows 11 24H2+ 的 DisplayConfig 与交互式桌面会话；远程桌面、锁屏等场景不可用（远程会话下显示页与悬浮球 HDR 开关会显示「不可用」并提示原因，套用与当前信号域相反的预设会被安全拦截，需在主机本地操作或先在本地关闭 HDR），可改在系统设置或显示器 OSD 切换。
- 定时任务时段内通过概览 / 悬浮球 / 游戏页 / 场景预设页做的手动调整视为一次性临时调整，设备回读每 12 秒检查一次且不自动回弹；点击「恢复自动化预设」、退出 / 重启、重连、切换任务或离开时段后按自动化预设还原。界面只在快照内容真正变化时刷新，避免周期回读导致控件反复跳动。
- 自动重连使用无线 ADB 兜底拉起 Agent 时需要显示器仍允许 ADB 调试（且与电脑处于同一 Wi-Fi）；部分固件在显示器关机重开后会把「ADB 调试」开关重置为关，程序无法绕过，此时状态胶囊会显示「未连接 · 需重开 ADB」，到显示器 **设置 → 账号与安全 → ADB 调试** 重新设为「允许」后即会自动连回（无需重启本程序）。若只是授权被撤销，则会提示「待授权 ADB」，在显示器弹窗点「允许」并勾选「始终允许」即可；若 ADB 不可达，程序会继续按退避间隔重试 TCP 连接。
- 重连时的 Agent 自动升级与设置页的「卸载显示器端 Agent」都依赖无线 ADB 仍可用；若固件把「ADB 调试」重置为关或撤销授权，升级会失败并保留旧版 Agent 继续工作（状态栏显示失败原因，恢复 ADB 后手动重新连接即可重试），卸载也会在确认后提示失败原因而不改动本机配对。非重试类错误（如认证失败 / 身份变化 / 未配对）会停止自动重连，需要重新配对或检查显示器端 Agent 后再手动连接。
- 仅关画面（假熄屏）依赖第三方 `MtkDirectTool.jar`（来自 Mimonitor_Toolbox），仓库不包含该文件：本地开发把 jar 放到 `assets/runtime/MtkDirectTool.jar` 或设置环境变量 `GPRO_MTK_TOOL_JAR`；打包版会随 `assets/` 带入。它通过显示器 `TvService` 执行 `app_process` 写 MTK 配置键 `g_audio__audio only`，需要显示器固件保留该服务与键名（Redmi G Pro 27U 2026 实测可用）；`Settings.Global power_picture_off` 只是固件镜像，直接改不会驱动硬件。假熄屏后若用遥控器电源键或显示器 OSD 强制待机，程序会在连接中断时自动复位状态，重连后按亮屏处理。
- 假熄屏的自动点亮只认「本地物理键鼠」：通过 Raw Input 设备路径排除 VHF / RDP / 虚拟总线 / 常见远控软件虚拟键鼠，`SendInput` 注入的输入不产生 Raw Input 也会被忽略；若某款自研远控驱动把键鼠模拟成普通 USB HID 设备，仍可能被当作本地输入，此时可在设置页关闭「仅关画面时键鼠自动点亮」，或在界面点击「点亮画面」手动控制。Raw Input 不可用的环境会回退为系统最近输入检测（此时远程操作可能点亮画面，自动熄屏计时也会被任何系统输入重置）。自动仅关画面设为「关闭」（0 分钟）后不会触发，空闲监听也随之关闭。
- 当**前台窗口属于更高权限进程**（例如以管理员身份运行的游戏，09 电竞等客户端启动的游戏）时，Windows 的 UIPI 会拦截 Raw Input，程序检测到后自动改用系统最近输入时间兜底（此时无法区分本地与远程 / 虚拟输入）：玩游戏时不会误判「无本地键鼠」而自动仅关画面，假熄屏期间操作键鼠也能自动点亮；离开该前台应用后立即恢复 Raw Input 判定。若遇到管理员权限游戏下仍被误熄屏，可在设置页把「无本地键鼠自动仅关画面」调大或设为 0。
- 笔记本内建屏亮度依赖 WMI，个别机型可能不支持；配置备份不含配对凭据与显示器自定义名称。

## 许可与声明

- 本项目以 [MIT License](LICENSE) 开源；上游 GProCopilot / GProCopilotAgent（Copyright © 2026 silenceLee，MIT）的版权声明已保留在 `LICENSE` 中。
- 本项目为个人开发，与小米 / Redmi 官方无关；仅限用于个人设备与可信局域网。通过 ADB / JNI 修改显示器设置存在固件风险，请自行评估。
- 界面依赖 PyQt6（GPL v3 / 商业双许可），再分发时请遵守其许可条款。
