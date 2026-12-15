# 归档材料清单

原文从单位机开发仓 `D:\gits\lx04-onebot-src` 的未跟踪过程文件复制而来，只改了文件名，没有改正文。报告中的「未提交」「未部署」等说法是写作当时的状态。

## reports/ 过程报告

| 文件 | 原文件 | 内容 |
|---|---|---|
| [2026-12-10-latency-call-route-report.md](reports/2026-12-10-latency-call-route-report.md) | `_runtime-logs/latency-opt-20261210/REPORT.md` | 同一 epoch 重新 arm 时保持通话路由放行（`30c7f47`） |
| [2026-12-13-agy-nabu-alignment-fix-report.md](reports/2026-12-13-agy-nabu-alignment-fix-report.md) | `_runtime-logs/week-review-20261213/agy-fix-report.md` | 实时通话流程对齐 Nabu 接管版重构 + Jev 路由（`b064fc8`） |
| [2026-12-14-agy-wakeup-local-start-report.md](reports/2026-12-14-agy-wakeup-local-start-report.md) | `_agy-wakeup-local-start-report.md` | 轮次/实时唤醒本地化、UI 与豆包并行启动（`ee7fed6`），含改前改后链路表 |
| [2026-12-14-cursor-realtime-callback-report.md](reports/2026-12-14-cursor-realtime-callback-report.md) | `_cursor-realtime-callback-report.md` | 实时回调统一、本地 agent 工具、三处收口（`9cbabdd`） |
| [2026-12-14-cursor-t72-local-tools-report.md](reports/2026-12-14-cursor-t72-local-tools-report.md) | `_cursor-t72-local-tools-report.md` | 本地唤醒启动的会话带上 `local_tools`（`ae1f98d`） |
| [2026-12-15-cursor-settings-wizard-cleanup-report.md](reports/2026-12-15-cursor-settings-wizard-cleanup-report.md) | `_cursor-settings-wizard-cleanup-report.md`（根目录已有同内容的已提交副本） | 配置入口改向导（`0d1f831`） |

## analysis/ 对照分析

| 文件 | 原文件 | 内容 |
|---|---|---|
| [2026-12-09-nabu-audio-chain.md](analysis/2026-12-09-nabu-audio-chain.md) | `docs/nabu-audio-chain.md` | Nabu 两个 APK 的实时拾音链路只读分析 |
| [2026-12-10-nabu-flow-compare.md](analysis/2026-12-10-nabu-flow-compare.md) | `_runtime-logs/nabu-flow-compare-20261210/flow-compare.md` | 我们的实时流程与 Nabu 的实机时间线对照 |
| [2026-12-13-agy-week-review.md](analysis/2026-12-13-agy-week-review.md) | `_runtime-logs/week-review-20261213/agy-review.md` | 一周实时链路修改的只读审查，含与 Nabu 差异、整机重启机制分析 |
| [2026-12-13-native-answer-overlap-brief.md](analysis/2026-12-13-native-answer-overlap-brief.md) | `_analysis-brief-native-opt.md` | 原生先答/叠音/重启问题的对照分析任务说明 |
| [2026-12-13-native-answer-overlap-cursor.md](analysis/2026-12-13-native-answer-overlap-cursor.md) | `_analysis-cursor.md` | Cursor 对照分析 |
| [2026-12-13-native-answer-overlap-opencode.md](analysis/2026-12-13-native-answer-overlap-opencode.md) | `_analysis-opencode.md` | OpenCode 对照分析 |

## prompts/ 历史任务提示词

| 文件 | 原文件 |
|---|---|
| [2026-12-13-listening-stop-prompt.md](prompts/2026-12-13-listening-stop-prompt.md) | `_runtime-logs/agy-listening-stop-prompt.md` |
| [2026-12-13-agy-native-opt-prompt.md](prompts/2026-12-13-agy-native-opt-prompt.md) | `_prompt-agy-native-opt.md` |
| [2026-12-14-agy-prompt-inject-prompt.md](prompts/2026-12-14-agy-prompt-inject-prompt.md) | `_prompt-agy-prompt-inject.md` |
| [2026-12-14-agy-wakeup-local-prompt.md](prompts/2026-12-14-agy-wakeup-local-prompt.md) | `_prompt-agy-wakeup-local.txt` |
| [2026-12-14-cursor-realtime-callback-prompt.md](prompts/2026-12-14-cursor-realtime-callback-prompt.md) | `_prompt-cursor-realtime-callback.md` |
| [2026-12-14-cursor-t72-local-tools-prompt.md](prompts/2026-12-14-cursor-t72-local-tools-prompt.md) | `_prompt-cursor-t72-local-tools.md` |
| [2026-12-15-cursor-settings-wizard-cleanup-prompt.md](prompts/2026-12-15-cursor-settings-wizard-cleanup-prompt.md) | `_prompt-cursor-settings-wizard-cleanup.md` |

提示词里写的约束（不改 HOME、不卸载、不提交密钥、不提交过程文件等）反映当时要求，仍可作为写新任务提示词的模板。

## 没有入库的过程文件

- 运行日志 `*.log`、`*.err`：`_agy-*.log`、`_analysis-*-run.log`、`_cursor-*-run.log`、`_runtime-logs/` 下各次 agy/Cursor/OpenCode 运行日志、桥日志、logcat 抓取。体积大、一次性，且可能夹带配置或会话内容。`.gitignore` 本来也忽略 `*.log`。
- `_runtime-logs/nabu-apk/`：Nabu 的 APK、dex、jadx 与反编译/smali 输出、jadx.zip，约 150 MB 第三方二进制与反编译产物，不适合放公开仓库。分析结论已在 `analysis/2026-12-09-nabu-audio-chain.md`。
- `_runtime-logs/week-review-20261213/deploy-b064fc8.zip`、`*.diff`：部署压缩包和审查用差异，可由 git 历史重建。
- `_runtime-logs/nabu-flow-compare-20261210/flow-compare.png`：对照截图，未入库。
- 一次性小脚本：`_extract*.py`、`_read_*.py`、`_readlogs.py`、`_review.py`、`_save_cursor.py`、`_search_native.*`、`_status_native.py`、`_prepend.py`、`_oc-msg.txt`，只用于当时读取或拼接文本。
- 一次性启动脚本：`_run-agy-*.bat`、`_run-cursor-*.ps1/.bat`、`_run-opencode-analysis.bat`、`_run_agy_native.ps1`、`_runtime-logs/run-*`、`cursor-smoke*.bat`。都写死单位机路径和单次任务文件名；调用方式已整理成 `scripts/handoff/run-cursor-agent.ps1`。
- `_cursor-*-exit.txt`：只有退出码。
- `_prompt-agy-native-opt.md.bak`：备份副本。
- `_agent-return-orb-fix.md` / `.log`：12-05 的早期表情球修复过程。
- `scripts/_keep.txt`、`scripts/_note.txt`：早期部署命令片段和 agy 启动命令，含会修改设备 appops 的命令，不是接手所需材料。
- `.cursorignore`、`uv.lock`、`device/android-webview-kiosk/.gradle/`、`local.properties`、`pytest-of-zhangpeng/`：本地工具配置与构建/测试缓存。
- 台式本地：`config/HOME_DESKTOP_SETUP_NOTES.md`（迁移时的本地笔记，内容已过时）、`config/*.pre-migrate.bak`、`config/config.local.toml`、`config/secrets.local.json`、`_settings-wizard-after.png`：本地配置、备份或截图，不入库。
