# GPro Copilot for Windows

![platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6)
![python](https://img.shields.io/badge/Python-3.10%2B-3776AB)
![ui](https://img.shields.io/badge/UI-PyQt6-41CD52)
![protocol](https://img.shields.io/badge/agent%20protocol-v3%20%C2%B7%20TCP%2039876-blue)
![license](https://img.shields.io/badge/license-MIT-green)

**Redmi G Pro 27U 2026** 显示器的 Windows 原生控制端（Python / PyQt6），移植自 macOS 开源项目 [silence1422/GProCopilot](https://github.com/silence1422/GProCopilot)。复用官方显示器端 Agent 的协议 v3（局域网 TCP 39876，JSON Lines + HMAC-SHA256），同一台显示器、同一份凭据，Mac 与 Windows 可交替控制。

## 界面预览

| 概览（浅色） | 自动化 · 时间线与任务卡片 |
| --- | --- |
| ![概览](docs/screenshots/overview.png) | ![自动化](docs/screenshots/automation.png) |
| **悬浮球快捷面板** | **游戏** |
| ![悬浮球面板](docs/screenshots/panel.png) | ![游戏](docs/screenshots/game.png) |

**概览（深色主题）**

![深色概览](docs/screenshots/overview-dark.png)

## 主要功能

- **全功能控制**：亮度、音量 / 静音、对比度、显示模式与 HDR 档位、色彩与控光、信号源、声音与均衡器、游戏增强（准星 / 320Hz / FreeSync）、氛围灯；概览、场景预设（含本地 AI 推荐）、自动化定时任务、设置。
- **Agent 自动安装与配对**：内置 adb 与 [GProCopilotAgent](https://github.com/silence1422/GProCopilotAgent) APK 的下载、安装、启动与密钥交换，无需单独安装显示器端应用；日常控制不依赖 ADB。
- **Agent 自动升级与卸载**：重连时对比 Agent 版本并经无线 ADB 原地升级（失败进入冷却）；设置页可一键卸载显示器端 Agent。
- **仅关画面（假熄屏）**：硬件级关闭面板背光（MTK 配置键 `g_audio__audio only=0`），Android / Wi‑Fi / Agent 保持在线。仅本地物理键鼠自动点亮（Raw Input 排除远程 / 虚拟键鼠与 `SendInput`），可设置「无本地键鼠 N 分钟自动仅关画面」（默认 10 分钟，0 = 关闭）；管理员权限游戏位于前台时自动改用系统输入时间兜底；远程桌面会话期间冻结全部配置写入（含预设、定时任务与手动调整）并自动关闭画面，退出远程后自动点亮并恢复原定时预设逻辑，退出程序前面板仍关闭时也会先点亮。需要 `MtkDirectTool.jar`（打包版已内置）。
- **连接稳定**：8 秒应用层心跳；断线自动重连（3 / 8 / 20 / 60 / 120 秒 + ±10% 抖动），连续失败经 ADB 兜底拉起 Agent；认证失败 / 未配对等非重试错误停止自动重连并给出原因；休眠唤醒后 1.8 秒 `ping` 探活并重建僵死连接。
- **音量与静音**：保留静音前音量记忆，静音态拖动自动带 `unmute`，取消静音无闪烁。
- **Windows HDR 联动**：预设与定时任务自动切换系统 HDR 并回读信号域（仅本地交互式会话可用）。
- **脱敏诊断报告**：一键导出版本 / 环境 / 连接 / 最近告警 / 运行日志，令牌、密钥与用户名路径自动脱敏。
- **界面与系统集成**：浅色 / 深色主题、悬浮球快捷面板、托盘常驻、Esc 关闭主窗口、单实例、开机自启、DPAPI 加密凭据、按天轮转日志。

## 首次配对

1. 显示器与电脑连接同一 Wi‑Fi（路由器关闭 AP 隔离）。
2. 显示器上开启开发者模式：**设置 → 关于 → 产品型号**，用遥控器确认键连点 7 次；再把 **设置 → 账号与安全 → ADB 调试** 设为「允许」。
3. 运行 `GProCopilotWin.exe` → 设置页「搜索显示器」→「首次配对」，显示器弹出 ADB 授权时点「允许」（建议勾选「始终允许」）。
4. 配对完成后即可关闭显示器 ADB；信号源切换被系统拦截时会临时降级到无线 ADB。

## 运行与打包

- **打包版**：`dist\GProCopilotWin.exe`（单文件，无需 Python / adb），或运行 `启动.bat`。
- **从源码**：`pip install -r requirements.txt` → `python main.py`（Python 3.10+）。
- **重新打包**：`python -m PyInstaller --noconfirm GProCopilotWin.spec`。
- 数据目录：`%APPDATA%\GProCopilotWin\`（`devices.dat`、预设与任务、`logs\`、`runtime\`）。

## 项目结构

```
GProCopilotWin
├─ main.py        入口：单实例锁、主窗口、托盘、悬浮球
├─ core/          协议、凭据、日志与脱敏诊断、会话与重连、控制管线、场景自动化、假熄屏、Windows HDR、Agent 安装 / 升级 / 卸载
├─ ui/            主题与自绘控件、主窗口各页面、悬浮球、托盘、Raw Input 键鼠识别
├─ tests/         test_protocol.py / test_full.py（临时 APPDATA + 模拟 Agent）
├─ docs/          界面截图与设计方案.md
└─ assets/        应用图标；可选 assets/runtime/MtkDirectTool.jar
```

## 自测

```bash
python tests/test_protocol.py
python tests/test_full.py
```

`test_full.py` 使用临时 `APPDATA` 与两台本地模拟 Agent，不触碰真实凭据与显示器；覆盖协议、双屏同步、控件映射、防抖防回弹、自动化调度（含重连保持手动调整）、导入导出、悬浮球、Windows HDR、静音音量记忆、Agent 自动升级 / 卸载、Esc 关闭、脱敏诊断报告、连接错误分类 / 退避抖动 / 休眠唤醒探活、管理员权限前台输入兜底、色域 JNI 写入、远程会话配置冻结 / 关屏 / 退出远程恢复、非交互式会话暂缓切换 Windows HDR 并在进入本地会话 / 点亮面板后自动重试、断线期间自动化保持暂停、仅关画面写入回读重试等。

## 参考项目与致谢

- [silence1422/GProCopilot](https://github.com/silence1422/GProCopilot)（macOS 原版）：界面与信息架构、固件选项与数值契约、快照编解码、配对流程、预设与定时任务模型。
- [silence1422/GProCopilotAgent](https://github.com/silence1422/GProCopilotAgent)：协议 v3 与命令 / JNI 键定义；首次配对自动下载其 Release APK。
- [YiHoooong/Mimonitor_Toolbox](https://github.com/YiHoooong/Mimonitor_Toolbox)：写入时序、信号源 ADB 降级、氛围灯映射与 `MtkDirectTool.jar`。
- 依赖 [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) 与 [pywin32](https://github.com/mhammond/pywin32)；上游均为 MIT 许可，版权声明保留在 `LICENSE`。

## 已知限制

- 仅在 Redmi G Pro 27U 2026（Android 14 / HyperOS 3，`OS3.0.120.0.UFFMAMN`）实测；固件更新后个别控件可能变化，可导出脱敏诊断报告排查。
- 首次配对、Agent 升级 / 卸载依赖无线 ADB；固件重置「ADB 调试」时状态胶囊提示「未连接 · 需重开 ADB」，重新开启后自动连回；授权被撤销则提示「待授权 ADB」。
- Windows HDR 切换依赖 Windows 11 24H2+ 与本地交互式桌面会话，远程桌面 / 锁屏不可用（界面会明确提示并拦截相反信号域预设）。
- 假熄屏依赖 `MtkDirectTool.jar`（打包版已内置，源码需放 `assets/runtime/` 或设环境变量 `GPRO_MTK_TOOL_JAR`）；管理员权限游戏位于前台时无法区分本地与远程 / 虚拟输入，统一按系统输入时间判定；远程桌面（RDP）会话期间程序冻结全部显示器配置写入（预设、定时任务、HDR 联动与手动调整均不生效）并自动仅关画面，退出远程后自动点亮并恢复原定时预设逻辑（需主机端 ADB 调试开启才能关屏）；远程会话中 Windows HDR 不可切换；已断开的远程会话（非交互式）中需切换 Windows HDR 的预设会暂缓套用，进入本地控制台会话或点亮面板后自动重试。
- 定时任务时段内手动调整以「临时手动调整」保留：短暂断线重连不会覆盖；重启程序、退出程序、切换任务或点击「恢复自动化预设」时还原为预设。开启「随 HDR 状态切换精密控光」（亮度跟随）时，精密控光会按标准设置里的 HDR / SDR 档位持续接管。
- AI 推荐为本地规则语义引擎，不联网、无需 API Key；笔记本内建屏亮度依赖 WMI；配置备份不含配对凭据。

## 许可与声明

- 本项目以 [MIT License](LICENSE) 开源；上游版权声明已保留。
- 与小米 / Redmi 官方无关，仅限个人设备与可信局域网；通过 ADB / JNI 修改显示器设置存在固件风险，请自行评估。
- 界面依赖 PyQt6（GPL v3 / 商业双许可），再分发请遵守其许可条款。
