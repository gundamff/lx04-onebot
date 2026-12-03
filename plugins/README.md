# `plugins/` — 各 Agent 适配插件与扩展能力（独立顶层目录，第一版仅接口与清单）

> [!NOTE]
> 本目录属于仓库三块中的 **第 3 块：各 Agent 适配插件**，与 **音箱主体应用**（[`device/`](../device/README.md) + [`src/lx04_onebot/`](../src/lx04_onebot/)）及 **刷机和安装脚本**（[`flash/`](../flash/README.md)）严格拆分、互不混杂。  
> **第一版仅保留插件接口、目录结构与 `plugin.json` 清单占位**；各具体平台按优先级逐步对接，**当前尚未实现 AstrBot / DSH 酒馆 / Hermes 的具体插件业务代码**。

---

## 1. 职责边界：音箱主体应用 vs 扩展插件

| 归属 | 包含内容 | 所在目录 |
| :--- | :--- | :--- |
| **音箱主体应用（第 1 块）** | 自定义表情球、基础配置、三种对话模式（官方原版小爱 / OneBot 协议后端 / 双向实时语音后端）、唤醒/听写旁路与播报 | [`device/`](../device/README.md) + [`src/lx04_onebot/`](../src/lx04_onebot/) + [`config/`](../config/) |
| **刷机与安装脚本（第 2 块）** | 底标 LX04 核对、原机备份、SP5.5 底座说明、主体应用安装与授权、SP5.5 logcat 核对脚本 | [`flash/`](../flash/README.md) |
| **各 Agent 适配插件（第 3 块，本目录）** | 面向各 Agent 平台的专属适配能力（**AstrBot**、**DSH 酒馆**、**Hermes** 等）以及额外扩展（如 **额度与编码状态看板** 数据桥接） | **`plugins/`**（本体全部留在此处；[`src/lx04_onebot/plugins/`](../src/lx04_onebot/plugins/) 仅作为外部 `plugins/` 的清单加载注册器与中立接口） |

---

## 2. 安装与运行位置可选：音箱（`speaker`）或电脑（`pc`）

额外功能统一走插件机制；每个插件在 `plugin.json` 中通过 `supported_targets` 声明支持的安装运行位置：

| `supported_targets` 值 | 说明 | 典型适用场景 |
| :--- | :--- | :--- |
| `"speaker"` | 直接安装运行在 LX04（社区官改 SP5.5）音箱本机 | 轻量展示卡片、本地事件钩子、离网辅助工具 |
| `"pc"` | 运行在电脑 / 宿主机（如家里 X1）上，通过标准 OneBot 或本地 HTTP 桥接与音箱通信 | 与 AstrBot / DSH 酒馆 / Hermes 进程紧耦合的能力、重算力任务、或采集本机编码额度 |

用户在安装插件时，可在其 `supported_targets` 允许的范围内自主选择装到 **音箱** 或运行在 **电脑** 上。

---

## 3. 第一版目录清单与对接优先级（如实标注占位状态）

```text
plugins/
├── README.md                          # 本说明（插件边界、接口契约与对接优先级）
├── plugin-manifest.schema.json        # plugin.json 清单 JSON Schema 规范
├── astrbot-companion/
│   └── plugin.json                    # [规划占位 · P1] AstrBot 伴随插件清单
├── dsh-tavern-companion/
│   └── plugin.json                    # [规划占位 · P2] DSH 酒馆适配插件清单
├── hermes-companion/
│   └── plugin.json                    # [规划占位 · P3] Hermes 适配插件清单
└── quota-status-board/
    └── plugin.json                    # [原型预览] 编码与额度状态看板桥接清单（非基础配置）
```

| 插件 ID | 面向平台 | 规划优先级 | 当前状态 | 可选运行位置 | 说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `astrbot-companion` | **AstrBot** | P1 | **`planned`（仅清单占位）** | `pc` / `speaker` | 配合模式 2（OneBot）扩展表情事件联动、分段播报提示与技能指令；模型和密钥留在 AstrBot 自身管理 |
| `dsh-tavern-companion` | **DSH 酒馆** | P2 | **`planned`（仅清单占位）** | `pc` / `speaker` | 面向角色卡对话与表情球情绪映射扩展；尚未编写平台对接代码 |
| `hermes-companion` | **Hermes** | P3 | **`planned`（仅清单占位）** | `pc` / `speaker` | 面向 Hermes 生态与模式 3 双向实时语音辅助扩展；绝不反编译或修改闭源 Nabu APK；尚未编写平台对接代码 |
| `quota-status-board` | **状态看板** | 额外能力 | **`prototype`（仅本地示例预览）** | `pc` / `speaker` | 采集 OpenCode Go、Cursor、Gemini/反重力 等本地额度汇总给 `/status` 展示（不含 Mac 专用功能）；当前仅提供示例数据与预览接口 |

---

## 4. 插件接口与配置红线

1. **声明式清单**：每个独立插件目录 `plugins/<plugin_id>/plugin.json` 需符合 [`plugin-manifest.schema.json`](plugin-manifest.schema.json)，由主体应用的注册器 [`src/lx04_onebot/plugins/registry.py`](../src/lx04_onebot/plugins/registry.py) 扫描加载。
2. **宿主接口契约**：Python 侧中立生命周期接口定义于 [`src/lx04_onebot/plugins/base.py`](../src/lx04_onebot/plugins/base.py)（`AgentPluginAdapter`：`manifest`、`start(install_target, config)`、`stop()`、`status()`）。音箱主体应用只依赖该接口与清单，不硬编码任何特定平台插件实现。
3. **配置严格隔离**：**插件私有选项严禁放进音箱基础设置页**；各平台 LLM API 密钥、模型选择与业务开关由对应平台或插件自身本地忽略配置管理。
4. **零密钥入库**：任何真实 Token、API Key、Cookie、密码均不得提交至本仓库。
