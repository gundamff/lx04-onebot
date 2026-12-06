> **历史设计切片（2026-12-04）**：下文保留当时 PC 可测范围记录。当前产品口径已变更——日常桌面与额度展示走官方 PhoneBox；`quota-status-board` 仅作仓内遗留原型、不对外主推；不再以「三种模式 / Mode 3」作为产品包装。

# PC 可完成切片：额度采集 + Mode 3 loopback + 平台插件 prototype

**日期：** 2026-12-04  
**范围：** 不依赖 LX04 实机的软件；开 PR 不合并。  
**约束：** 不发明 SP5.5 Goldloli regex；不反编译 Nabu；无根 LICENSE；无密钥入库；保留 WebView 兼容；`status.local.json` 沿用既有 gitignore 方案。

## 目标

1. **额度看板真实本地数据**：本机 collector 写入 `config/status.local.json`；无本地文件时 `/api/status` 仍回落 `status.sample.json`。禁止把示例数字伪装成 live。
2. **Mode 3 PC 可测切片**：新增 `local_loopback` 实时后端，走既有 `RealtimeVoiceBackend` 契约；云厂商 provider 仍为诚实 stub。
3. **平台插件 PC 体**：AstrBot / DSH 酒馆 / Hermes / quota-status-board 实现 `AgentPluginAdapter` 可测 lifecycle；连接项只进忽略配置。

## 方案（选定）

| 块 | 做法 | 不做什么 |
| :--- | :--- | :--- |
| Collector | 插件目录 `plugins/quota-status-board/` + CLI `--collect-status`；源优先 `feed_file`，可选 HTTP（Bearer 仅 secrets.local.json） | 不提交 feed/token；不在无源时写假 used/limit |
| Mode 3 | `provider=local_loopback` 文本回环 + 可选 TTS；`openai_realtime` 等保持 stub | 不做麦/喇叭实机交接、不做云实流 |
| Plugins | `entrypoint: adapter.py:Class`；宿主 `registry.load_plugin_adapter` 用 importlib 加载 | 宿主目录仍不含平台业务实现 |

## 数据流

```
feed_file / HTTP hook (secrets) → collector → config/status.local.json
                                              ↓
web runtime: local override if present else status.sample.json → /api/status → 现有前端
```

## 明确缺口（文档保留）

- Goldloli / 听写 logcat / SP5.5 路径：未验证 stub
- Mode 3 云厂商实流与音箱音频焦点
- `/status` 在 LX04 WebView 实机渲染
- 各插件与真实 AstrBot/DSH/Hermes 进程的深度业务耦合（本切片仅 PC hook / 映射 / 探测）
