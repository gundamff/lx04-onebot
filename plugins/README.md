# `plugins/` — 各 Agent 适配插件与扩展能力（独立顶层目录）

> [!NOTE]
> 本目录属于仓库三块中的 **第 3 块：各 Agent 适配插件**，与 **音箱主体应用**（[`device/`](../device/README.md) + [`src/lx04_onebot/`](../src/lx04_onebot/)）及 **刷机和安装脚本**（[`flash/`](../flash/README.md)）严格拆分、互不混杂。  
> 当前状态：各平台提供 **PC 可测 prototype**（`AgentPluginAdapter` lifecycle + 本地忽略配置）。**不需要 LX04**。深度平台业务与音箱侧安装仍待后续；**绝不**反编译闭源 Nabu APK。

---

## 1. 职责边界：音箱主体应用 vs 扩展插件

| 归属 | 包含内容 | 所在目录 |
| :--- | :--- | :--- |
| **音箱主体应用（第 1 块）** | 自定义表情球、基础配置、三种对话模式、唤醒/听写旁路与播报 | [`device/`](../device/README.md) + [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/) |
| **刷机与安装脚本（第 2 块）** | 底标 LX04 核对、原机备份、SP5.5 底座说明、主体应用安装与授权、SP5.5 logcat 核对脚本 | [`flash/`](../flash/README.md) |
| **各 Agent 适配插件（第 3 块，本目录）** | AstrBot / DSH 酒馆 / Hermes 伴随能力，以及额度与编码状态看板采集桥接 | **`plugins/`**（宿主仅 [`src/lx04_onebot/plugins/`](../src/lx04_onebot/plugins/) 加载注册） |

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
├── astrbot-companion/     # prototype · adapter.py
├── dsh-tavern-companion/  # prototype · adapter.py
├── hermes-companion/      # prototype · adapter.py
└── quota-status-board/    # prototype · collector + adapter
```

| 插件 ID | 面向平台 | 状态 | 可选运行位置 | PC 可测内容 |
| :--- | :--- | :--- | :--- | :--- |
| `astrbot-companion` | AstrBot | **prototype** | `pc` / `speaker` | WebUI/OneBot 探测、表情 hint、TTS 分段、自定义指令列表 |
| `dsh-tavern-companion` | DSH 酒馆 | **prototype** | `pc` / `speaker` | 本地 persona JSON 加载、mood→orb 映射 |
| `hermes-companion` | Hermes | **prototype** | `pc` / `speaker` | Mode 3 handoff hooks、session status（不碰 Nabu APK） |
| `quota-status-board` | 状态看板 | **prototype** | `pc` / `speaker` | 采集 OpenCode Go / Cursor / Gemini 汇总 → `status.local.json` |

连接项示例：

- [`config/astrbot-companion.example.toml`](../config/astrbot-companion.example.toml)
- [`config/dsh-tavern-companion.example.toml`](../config/dsh-tavern-companion.example.toml)
- [`config/hermes-companion.example.toml`](../config/hermes-companion.example.toml)
- [`config/status.sources.example.toml`](../config/status.sources.example.toml)

复制为对应 `*.local.toml` / `status.sources.local.toml`（已被 gitignore）。密钥只放 `config/secrets.local.json`。

---

## 4. 插件接口与配置红线

1. **声明式清单**：`plugins/<plugin_id>/plugin.json` 符合 [`plugin-manifest.schema.json`](plugin-manifest.schema.json)。
2. **宿主接口**：`AgentPluginAdapter`（`manifest` / `start` / `stop` / `status`）；宿主通过 `load_plugin_adapter` 按 `entrypoint`（`adapter.py:ClassName`）加载。
3. **配置隔离**：插件私有选项严禁进入基础设置页。
4. **零密钥入库**：Token / Cookie / 密码不得提交。
5. **Goldloli / SP5.5 logcat**：仍为未验证 stub，本目录不发明实机正则。
