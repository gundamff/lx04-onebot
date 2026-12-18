# 自托管桌宠全量表情 + 主动推送设计

## 背景

音箱页 `laoai-dsh-pet` 原先只收录 12 段 `.webm`，用户看不到「玩耍」「吃什么」等分类。APK `:8876` 的 `show-orb` 只能传会话 `state`，不能指定具体片段。

## 目标

1. 收录上游默认角色全部 `.webm`（以 `dsh-pet@0.4.14` / `assets/config.jsonc` 为准）。
2. 四类触发：单击、双击、无聊、主动指定片段；对话状态循环不被破坏。
3. 宿主机 `:8875` 提供主动推送入口，风格对齐现有 `/api/orb/*`。

## 方案（已选）

**扩展自托管页 + 新 `POST /api/dsh-pet/anim`，不改 APK 也不重复造桥。**

| 方式 | 行为 |
| --- | --- |
| 单击 | `clicks` + `小动作` 池随机 one-shot |
| 双击 | 空闲时 `玩耍` 池；对话中仍为停止回合 |
| 无聊 | idle 约 45s 后从吃什么/时节/文字/睡眠等池随机 |
| 主动 | 优先 `POST /api/proactive/announce`（可带 `text`+`clip`）；亦可 `POST /api/dsh-pet/anim` |

主动通道设计见 `2026-12-18-proactive-channel-design.md`。对照表：`TRIGGER-MATRIX.md`。

## 未移植（非丢片）

- 拖拽物理 / 行走路径：片在仓库，仅主动/无聊可播。
- 上游聊天/碎碎念 HUD/余额 UI/dsh-pet TTS：不暴露。

## 验证

单元/集成测试覆盖：115 文件齐全、catalog、单击/双击分流、无聊计时、`/api/dsh-pet/anim` 指定片段。不声称实机验证。
