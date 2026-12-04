# `plugins/` — 扩展插件与仓库边界说明

> [!NOTE]
> 本项目已按职责拆分为三个独立仓库：
> - **音箱主体应用（本仓库 `lx04-onebot`）**：[`device/`](../device/README.md) + [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/) + 本目录中的额度采集器与原型插件；
> - **刷机与安装脚本**：已独立拆出至 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)**；
> - **AstrBot 伴随插件**：已独立拆出至 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)**（本仓库不再保留第二份副本）。
>
> 当前本目录保留 **`quota-status-board`**（额度与编码看板本地采集器）以及 **DSH 酒馆 / Hermes** 两个 PC 可测 prototype 适配器；**DSH 酒馆与 Hermes 原型暂留在本仓库中，后续成熟后可各自独立成仓**。**绝不**反编译闭源 Nabu APK。

---

## 1. 职责边界：音箱主体应用 vs 扩展插件

| 归属 | 包含内容 | 所在位置 |
| :--- | :--- | :--- |
| **音箱主体应用** | 自定义表情球（Powered by Aora Bot）、基础配置、三种对话模式、唤醒/听写旁路、播报与 Android WebView Kiosk 壳 | 本仓库 [`device/`](../device/README.md) + [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/) |
| **刷机与安装脚本** | 底标 LX04 核对、原机备份、社区官改 SP5.5 底座说明、Kiosk APK 安装与授权、SP5.5 logcat 采样脚本 | 独立仓库 **[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)** |
| **AstrBot 伴随插件** | AstrBot 标准插件（`metadata.yaml`、`_conf_schema.json`、`main.py`、`adapter.py`、`plugin.json`） | 独立仓库 **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)**（指针见 [`astrbot-companion/README.md`](astrbot-companion/README.md)） |
| **本仓库内扩展插件** | `quota-status-board` 采集桥接；以及暂留原型的 `dsh-tavern-companion` / `hermes-companion`（后续可各自独立拆仓） | **`plugins/`**（宿主 [`src/lx04_onebot/plugins/`](../src/lx04_onebot/plugins/) 仅负责加载注册） |

---

## 2. 安装与运行位置可选：音箱（`speaker`）或电脑（`pc`）

| `supported_targets` 值 | 说明 | 典型适用场景 |
| :--- | :--- | :--- |
| `"speaker"` | 直接安装运行在 LX04（社区官改 SP5.5）音箱本机 | 轻量展示卡片、本地事件钩子 |
| `"pc"` | 运行在电脑 / 宿主机，通过 OneBot 或本地文件/HTTP 桥接 | AstrBot / DSH / Hermes 伴随、额度采集 |

---

## 3. 目录与状态

```text
plugins/
├── README.md
├── plugin-manifest.schema.json
├── astrbot-companion/     # 指针 README -> https://github.com/gundamff/lx04-astrbot-plugin
├── dsh-tavern-companion/  # prototype · adapter.py（暂留本仓，后续可独立成仓）
├── hermes-companion/      # prototype · adapter.py（暂留本仓，后续可独立成仓）
└── quota-status-board/    # prototype · collector + adapter
```

| 插件 ID | 面向平台 | 所在位置 | 状态 | 可选运行位置 | PC 可测内容 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `astrbot-companion` | AstrBot | **[gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)** | **prototype**（已独立拆仓） | `pc` / `speaker` | AstrBot 插件元数据、表情提示、TTS 分段、`/api/orb/state` 推送与连通探测 |
| `dsh-tavern-companion` | DSH 酒馆 | 本仓 `plugins/dsh-tavern-companion/`（后续可独立成仓） | **prototype** | `pc` / `speaker` | 本地 persona JSON 加载、mood→orb 映射 |
| `hermes-companion` | Hermes | 本仓 `plugins/hermes-companion/`（后续可独立成仓） | **prototype** | `pc` / `speaker` | Mode 3 handoff hooks、session status（不碰 Nabu APK） |
| `quota-status-board` | 状态看板 | 本仓 `plugins/quota-status-board/` | **prototype** | `pc` / `speaker` | 采集 OpenCode Go / Cursor / Gemini 汇总 → `status.local.json` |

连接项示例：

- AstrBot 插件示例配置已迁至 [gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)（`config/astrbot-companion.example.toml`）
- [`config/dsh-tavern-companion.example.toml`](../config/dsh-tavern-companion.example.toml)
- [`config/hermes-companion.example.toml`](../config/hermes-companion.example.toml)
- [`config/status.sources.example.toml`](../config/status.sources.example.toml)

复制为对应 `*.local.toml` / `status.sources.local.toml`（已被 gitignore）。密钥只放 `config/secrets.local.json`。

---

## 4. 插件接口、外部路径加载与配置红线

1. **声明式清单**：`plugin.json` 符合 [`plugin-manifest.schema.json`](plugin-manifest.schema.json)。
2. **宿主接口**：`AgentPluginAdapter`（`manifest` / `start` / `stop` / `status`）；宿主通过 `load_plugin_adapter`（仓内插件）或 `load_plugin_adapter_from_dir`（按路径加载独立外部插件仓库，例如 `../lx04-astrbot-plugin`）加载 `entrypoint`（`adapter.py:ClassName`）。
3. **配置隔离**：插件私有选项严禁进入基础设置页。
4. **零密钥入库**：Token / Cookie / 密码不得提交。
5. **Goldloli / SP5.5 logcat**：仍为未验证 stub，本目录不发明实机正则。
