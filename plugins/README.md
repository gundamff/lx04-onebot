# `plugins/` — 扩展插件与仓库边界说明

> [!NOTE]
> 本项目已按职责拆分为三个独立仓库：
> - **音箱主体应用（本仓库 `lx04-onebot`）**：[`device/`](../device/README.md) + [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/)；日常待机桌面走官方 PhoneBox，当前交付为 **原生唤醒 + 轮次对话（Path B）**；
> - **刷机与安装脚本**：已独立拆出至 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)**；
> - **AstrBot 伴随插件**：已独立拆出至 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)**（本仓库不再保留第二份副本）。
>
> 本目录暂存 **DSH 酒馆 / Hermes** 两个 PC 可测 prototype，以及历史遗留原型 **`quota-status-board`**。**`quota-status-board` 不再作为本仓对外宣传能力**（日常桌面与额度展示统一走官方 PhoneBox）。DSH / Hermes 后续可各自独立成仓。**绝不**反编译闭源 Nabu APK。

---

## 1. 职责边界：音箱主体应用 vs 扩展插件

| 归属 | 包含内容 | 所在位置 |
| :--- | :--- | :--- |
| **音箱主体应用** | 自定义表情球（Powered by Aora Bot）、基础配置、原生唤醒 + 轮次对话主路径、听写旁路与播报；薄 Android Kiosk 后台服务 / 过渡降级壳 | 本仓库 [`device/`](../device/README.md) + [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/) |
| **刷机与安装脚本** | 底标 LX04 核对、原机备份、社区官改 SP5.5 指南、WebView/PhoneBox/米家辅助、Kiosk APK 安装与授权、SP5.5 logcat 采样 | 独立仓库 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** |
| **AstrBot 伴随插件** | AstrBot 标准插件（提示词/技能、`metadata.yaml`、`main.py`、`adapter.py` 等） | 独立仓库 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)**（指针见 [`astrbot-companion/README.md`](astrbot-companion/README.md)） |
| **本仓库内扩展插件** | 暂留原型 `dsh-tavern-companion` / `hermes-companion`；历史遗留 `quota-status-board`（不对外主推） | **`plugins/`**（宿主 [`src/lx04_onebot/plugins/`](../src/lx04_onebot/plugins/) 仅负责加载注册） |

---

## 2. 安装与运行位置可选：音箱（`speaker`）或电脑（`pc`）

| `supported_targets` 值 | 说明 | 典型适用场景 |
| :--- | :--- | :--- |
| `"speaker"` | 直接安装运行在 LX04（社区官改 SP5.5）音箱本机 | 轻量展示卡片、本地事件钩子 |
| `"pc"` | 运行在电脑 / 宿主机，通过 OneBot 或本地文件/HTTP 桥接 | AstrBot / DSH / Hermes 伴随 |

---

## 3. 目录与状态

```text
plugins/
├── README.md
├── plugin-manifest.schema.json
├── astrbot-companion/     # 指针 README -> https://github.com/gundamff/lx04-astrbot-plugin
├── dsh-tavern-companion/  # prototype · adapter.py（暂留本仓，后续可独立成仓）
├── hermes-companion/      # prototype · adapter.py（暂留本仓，后续可独立成仓）
└── quota-status-board/    # 历史遗留原型 · 不再作为对外主推能力
```

| 插件 ID | 面向平台 | 所在位置 | 状态 | 可选运行位置 | 说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `astrbot-companion` | AstrBot | **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | **prototype**（已独立拆仓） | `pc` / `speaker` | 提示词/技能、表情提示、TTS 分段、主动播报客户端与连通探测 |
| `dsh-tavern-companion` | DSH 酒馆 | 本仓 `plugins/dsh-tavern-companion/` | **prototype** | `pc` / `speaker` | 本地 persona JSON 加载、mood→orb 映射 |
| `hermes-companion` | Hermes | 本仓 `plugins/hermes-companion/` | **prototype** | `pc` / `speaker` | 后续实时管道相关 handoff hooks（不碰 Nabu APK） |
| `quota-status-board` | （遗留） | 本仓 `plugins/quota-status-board/` | **legacy / 不对外主推** | `pc` | 历史本地采集原型；日常额度展示请用官方 PhoneBox |

连接项示例：

- AstrBot 插件示例配置已迁至 [gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)
- [`config/dsh-tavern-companion.example.toml`](../config/dsh-tavern-companion.example.toml)
- [`config/hermes-companion.example.toml`](../config/hermes-companion.example.toml)
- [`config/status.sources.example.toml`](../config/status.sources.example.toml)（仅遗留原型参考）

复制为对应 `*.local.toml`（已被 gitignore）。密钥只放 `config/secrets.local.json`。
