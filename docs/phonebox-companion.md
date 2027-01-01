# 官方 PhoneBox 集成与伴随屏说明（老爱桌面）

> **当前定位与边界**：
> - 产品名 **「老爱桌面」**；默认待机桌面 = **官方 PhoneBox**（[`ersinkoc/phonebox`](https://github.com/ersinkoc/phonebox)，常见包名 `net.oxog.phonebox.deskpanel`）；**语音唤醒 = 切入音箱桌面页**（默认表情球 `laoai-orb`，也可在配置向导中切换为自托管桌宠 `laoai-dsh-pet` 或其它自定义 PhoneBox 页面；Kiosk 壳界面仅作过渡/降级兜底）。
> - **配置方式**：音箱 4 寸屏不承担正式配置录入；配置统一在电脑端 `http://127.0.0.1:8875/phonebox/settings`（配合 PhoneBox 电脑管理页 `http://127.0.0.1:8765/settings`）完成，第 5 步「音箱桌面配置」支持选择桌面形象与调整表情球外观搭配。
> - **端口分工**：宿主机服务默认 **`http://<宿主机局域网IP>:8875`**，音箱 APK 主动播报服务默认 **`:8876`**，避开 PhoneBox 默认端口 **`:8765`**。
> - **集成方式**：直接配合官方 PhoneBox 使用，通过其公开接口注册与切换桌面页，日常卡片与额度展示归口官方 PhoneBox；贡献者开发边界详见 [`CONTRIBUTING.md`](../CONTRIBUTING.md)。
> - **职责边界**：唤醒截流、设备侧静音门控、TTS 播报与后台保活由本仓库宿主机服务与音箱后台服务完成；保持 `MicoLauncher` 为系统 HOME。详见 [`architecture.md`](architecture.md)、[`roadmap.md`](roadmap.md)、[`path-b-known-issues.md`](path-b-known-issues.md)。

社区开源的 [PhoneBox](https://github.com/ersinkoc/phonebox)（MIT）与 [DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04)（MIT）各有侧重：前者桌面版式、卡片生态和配置完成度更高，后者在 LX04 伴随能力与插件化思路上具参考价值。本项目的原则是**保持各自独立，不将两者缝合成单体 App，也不整仓合并任何一方源码**。

---

## 1. 表情球页面化与电脑端管理配置

1. **PhoneBox 表情球页面（`GET /phonebox/orb` 与 `custom-html-only` 片段，宿主机 `:8875`）**：
   - 位于 `src/lx04_onebot/web/static/phonebox-orb.html` 与 `src/lx04_onebot/phonebox/client.py`：专为 4 寸横屏圆角屏幕设计，优先加载宿主机 `:8875` 上的 Aora Bot 角色引擎并按 `[display]` 配置与对话状态驱动表情（老 WebView 或离线时自动降级为内置 CSS 表情球）；配合底部紧凑自动滚动字幕（自动剥离 Markdown）、真实 5 段 PCM WAV 音频频谱与播报结束自动回待机主页。**页面零配置表单**。
2. **电脑端配置向导（`GET /phonebox/settings`）**：
   - `src/lx04_onebot/web/static/phonebox-settings.html`：分步配置唤醒、语音播报、OneBot 助手连接与第 5 步「音箱桌面配置」（选择表情球 `laoai-orb` 或自托管桌宠 `laoai-dsh-pet`，选中表情球时可展开角色/画风/变体/配色/脸型搭配并实时预览，一键写入音箱桌面、音箱预览切页与导出 JSON）。
   - 音箱 4 寸屏访问 `/settings?device=1` 时自动锁定为只读提示，引导在电脑端完成配置。
3. **PhoneBox 公开接口客户端与同步 CLI（`src/lx04_onebot/phonebox/client.py`、`src/lx04_onebot/phonebox/dsh_pet.py`、`scripts/phonebox_sync.py`）**：
   - 通过官方 PhoneBox 公开 HTTP 接口完成页面注册、切页与状态推送（接口细节与开发边界见 [`CONTRIBUTING.md`](../CONTRIBUTING.md)）。
   - 命令行快速同步示例（在与音箱和 PhoneBox Agent 同局域网的宿主机执行）：
     ```powershell
     # 仅同步默认表情球页 laoai-orb
     python scripts/phonebox_sync.py --phonebox-url http://127.0.0.1:8765 --lx04-url http://<宿主机局域网IP>:8875 --install --custom-html-only --goto laoai-orb

     # 同时安装/更新 laoai-orb 与 laoai-dsh-pet 两页（保留用户所有其它 PhoneBox 页面）
     python scripts/phonebox_sync.py --phonebox-url http://127.0.0.1:8765 --lx04-url http://<宿主机局域网IP>:8875 --install --custom-html-only --all-pages

     # 仅安装/更新 dsh-pet 桌宠页（不影响 laoai-orb 及用户其它页面）
     python scripts/phonebox_sync.py --phonebox-url http://127.0.0.1:8765 --lx04-url http://<宿主机局域网IP>:8875 --install --custom-html-only --dsh-pet-only
     ```
4. **唤醒切页 + 后台服务播报 + 播完回主页（`scripts/device_wake_bridge.py` + `KioskKeepAliveService`）**：
   - `device_wake_bridge.py` 支持 `--ui-mode`（`auto` / `phonebox_page` / `kiosk_activity`，默认 `auto` 优先走 PhoneBox 页面）。
   - 唤醒获选（`ARB_WON`）时切至用户配置的唤醒目标页（沿用 `phonebox.orb_page_id` / 环境变量 `LX04_PHONEBOX_ORB_PAGE` / 参数 `--phonebox-orb-page`，默认 `laoai-orb`，也可设为 `laoai-dsh-pet` 或任意自定义页面 ID）；收到回复后由音箱后台 `KioskKeepAliveService` 通过 `STREAM_ALARM` 播报 TTS；播完上报 `/api/orb/tts-done` 并切回 PhoneBox 待机主页（配合页面 `idleSec` 双保险）。
5. **过渡 / 降级路径**：
   - 音箱壳内 `MainActivity` WebView 覆盖层仅作为过渡兼容路径（`--ui-mode kiosk_activity`、未装 PhoneBox、或老 WebView 未升级时降级使用）。**v1 降级 Kiosk 壳暂不接入 dsh-pet**，没有 PhoneBox 时仍使用原有表情球与降级卡片。

---

## 1.5 表情球可替换：自托管桌宠页（`laoai-dsh-pet`）

本仓库在宿主机 `:8875` **自托管**一个精简桌宠页（`/phonebox/dsh-pet`）与对应的 PhoneBox 12×6 可调网格组件（页面 ID 保持 `laoai-dsh-pet`）。**默认唤醒页仍保持 `laoai-orb`**；该桌宠页**不依赖 DSH、不要求运行 `dsh-pet` 进程、也无需 `:3080` 反代**。

### 工作方式与静态素材子集

- **直接轮询 `/api/orb`**：页面/组件直接轮询宿主机现有的 `/api/orb` 状态快照（并兼容 PhoneBox push），把对话状态映射为对应的本地 `.webm` 片段，静音循环播放（`<video muted playsinline autoplay>`，绝不与音箱自有 TTS 冲突）。
- **默认角色全量 `.webm` 包（约 56 MB，115 段）**：收录 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) 默认角色动画（catalog 钉在 npm `dsh-pet@0.4.14`），托管于 `src/lx04_onebot/web/static/dsh-pet-assets/webm/`（对外路径 `/static/dsh-pet-assets/webm/`），**不复制任何 `dsh-pet` JS/运行时源码**。分类与触发对照见 [`TRIGGER-MATRIX.md`](../src/lx04_onebot/web/static/dsh-pet-assets/TRIGGER-MATRIX.md)。

| `lx04-onebot` `/api/orb` 状态 / 触发 | 播放片段（`/static/dsh-pet-assets/webm/`） | 播放方式 |
| :--- | :--- | :--- |
| `idle` | `待机呼吸休闲.webm` | 循环 |
| `listening`（唤醒/等待） | `工作状态-原地踱步张望.webm` | 循环 |
| `thinking` / `synthesizing` | `工作状态-思考冒泡.webm` | 循环 |
| `speaking` | `工作状态-雀跃庆祝.webm` | 播报期间循环（仅视觉，音箱走自有 TTS） |
| `error` | `工作状态-垂头叹气冒汗.webm` | 循环 |
| 单击屏幕 | `clicks` +「小动作」池随机 | 单次 + Q 弹；空闲时一声轻提示音（**不支持拖拽**） |
| 双击屏幕（空闲） | 「玩耍」池随机；对话中双击仍为停止回合 | 单次 + 两声轻提示音 |
| 无聊（空闲约 45s） | 「吃什么」/「时节」/「文字」/睡眠等池 | 单次 |
| 主动推送 `POST /api/dsh-pet/anim` | 任意已收录片段名（可带/不带 `.webm`） | 写入 `pet_anim`，页轮询播放 |

### 第二位桌宠角色：江念雪（`jiangnianxue`）

自托管桌宠页支持多角色：默认角色之外新增 **江念雪**（Q 版形象，素材为项目所有者自有角色、由 AI 基于其参考图生成，托管于 `src/lx04_onebot/web/static/jiangnianxue-pet-assets/`，对外路径 `/static/jiangnianxue-pet-assets/webm/`）。

- **选用（推荐）**：电脑端配置向导「音箱桌面配置」里用「音箱桌面形象」下拉三选一（`aora-bot` / `dsh-pet` / `江念雪`；以后加角色也进同一下拉），选「江念雪」后保存 /「写入音箱桌面」会写入 `phonebox.orb_page_id = "laoai-dsh-pet"` 与 `phonebox.dsh_pet_character = "jiangnianxue"`，音箱页 URL / Custom HTML 自动带上该角色。
- **选用（手动）**：也可直接给桌宠页 URL 加查询参数，默认行为不变：`http://<宿主机>:8875/phonebox/dsh-pet?character=jiangnianxue`；目录接口同理：`GET /api/dsh-pet/catalog?character=jiangnianxue`（不带参数返回默认角色，并附 `characters` 角色清单）。
- **片段**：状态片段 待机呼吸/聆听倾听/抱书思考/抱书讲述/扶额叹气，互动片段 挥手/害羞/抱书转圈，无聊片段 哈欠/看书/哼歌；触发对照见 [`TRIGGER-MATRIX.md`](../src/lx04_onebot/web/static/jiangnianxue-pet-assets/TRIGGER-MATRIX.md)。
- **台词气泡**：浏览器整页和 PhoneBox 小组件都使用江念雪 catalog 的 `lines` 台词池：进场按时段问候，单击、双击或无聊时随机显示一句，约 4.5 秒后隐藏。默认角色没有台词，不显示气泡。
- **提示音**：两个自托管角色都只在空闲时响应点按发声，由 Web Audio 合成，不改视频音轨，不走 TTS。WebView 禁止发声或不支持 Web Audio 时，仍保留动画和气泡。已安装的 Custom HTML 是静态快照，升级宿主机后需用同一入口重新「写入音箱桌面」才会更新现有组件。

### 如何在宿主机设置页切换唤醒页（默认仍为 `laoai-orb`）

1. 在电脑浏览器打开 `http://127.0.0.1:8875/phonebox/settings`，进入「音箱桌面配置」。
2. 在「音箱桌面形象」下拉选择 `aora-bot` / `dsh-pet` / `江念雪`，可按需点「检查桌宠素材」确认本地动画就绪，然后点击「写入音箱桌面」（或「保存并写入音箱桌面」）即可：PhoneBox **只保留一个页面「老爱桌宠」**，页面内容随所选形象更新；旧的「老爱表情球」页会被合并移除，**Home / Sessions 等其它页面不动**。形象不在 PhoneBox 编辑器里再选。
3. 随时可在同一下拉切回 `aora-bot` 调整角色/画风/变体/配色/脸型；预留的外部 DSH 桥接开关（`dsh_pet_bridge_enabled`）**默认关闭**。

### 12×6 网格布局与可导入示例

- `laoai-dsh-pet` 页面在 PhoneBox **12×6 网格**里默认放置两个可独立拖动、缩放的 Custom HTML widget，整屏铺满，字幕只占底下一行：
  - `laoai-dsh-pet-pet`（`x=0, y=0, w=12, h=5`）：自托管桌宠舞台（直接加载 `:8875/static/dsh-pet-assets/webm/...`，点按触发本地互动动画与 Q 弹缩放，无拖拽）。
  - `laoai-dsh-pet-caption`（`x=0, y=5, w=12, h=1`）：底栏对话字幕（自动剥离 Markdown）、5 段真实 PCM 音频频谱、思考进度与「待机」回主页按钮。
- 用户可在 PhoneBox 电脑管理页的 12×6 编辑器中自由调整宠物与字幕格子的位置与大小，也可直接导入仓库自带示例 [`config/phonebox-dsh-pet-page.example.json`](../config/phonebox-dsh-pet-page.example.json)（导入后把示例里的 `http://192.168.1.100:8875` 替换为宿主机实际局域网地址）。
- 本地浏览器预览整页可直接打开 `http://127.0.0.1:8875/phonebox/dsh-pet`（无需 iframe，单页自托管）；使用 URL widget 模式时可指向 `/phonebox/dsh-pet-widget` 与 `/phonebox/caption-widget`。

### WebView 透明 `.webm` 降级与署名许可

- **性能与 WebView 降级**：页面针对 LX04 512MB 内存做轻量优化，使用双 `<video muted playsinline>` 预加载实现状态切换无缝过渡，静态 `.webm` 返回缓存头减轻重复请求。若目标 WebView 不支持透明 `.webm` 解码或视频加载失败，页面会自动降级为轻量 CSS 表情球占位（仍随 `/api/orb` 状态变色并响应点按 Q 弹）。
- **署名与许可（CC BY-NC-SA 4.0）**：自托管桌宠页使用的默认角色动画素材源自 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet)（大肥鱼社区二创，catalog 钉 `0.4.14`），遵循 **CC BY-NC-SA 4.0** 许可（公开展示与二创须署名、**禁止商用**、衍生作品须按相同方式共享）；完整片段清单与许可说明见 [`LICENSE-ASSETS.md`](../src/lx04_onebot/web/static/dsh-pet-assets/LICENSE-ASSETS.md)。`dsh-pet` 上游代码遵循 MIT 许可，本仓库**未复制**其 JS/运行时源码，也不搬运聊天、碎碎念、待办、余额、通知或 dsh-pet 自带 TTS。
- **主动通道（后端无关）**：宿主只编排「说话 / 桌宠片段 / 表情 / 组合」；**业务触发由 agent 后端拥有**（如 DSH 上的 `@goodandready/dsh-cron` HTTP 任务）。完整说明见 [`docs/proactive-channel.md`](proactive-channel.md)。
  - `GET /api/proactive/capabilities` — 能力与调用方示例
  - `POST /api/proactive/announce` — body 例：
    ```json
    {"text":"该站起来活动一下了。","clip":"超大伸懒腰","keep_orb":true,"source":"backend"}
    ```
    内部：先写 `pet_anim`/`expression`，再调音箱 `:8876 /v1/speak`；**仅 clip/expression 时**走 `show-orb(idle)` 并清空字幕，**不会**进入 thinking /「准备播报…」。
  - `POST /api/proactive/report` — 长任务完成后由**调用方**汇报（宿主无自动挂接）
  - OneBot：`lx04_proactive_announce` / `lx04_proactive_report`
  - CLI：`python scripts/proactive_announce.py announce|report|capabilities …`（调试用，不装 OS 计划任务）
  - 需在 `[proactive] speak_base_url_hint` 配置 `http://<音箱局域网IP>:8876`。

---

## 2. 设备准备与配对要点（三层分工）

### 2.1 设备底座共用（见 `lx04-flash`）
- 先按 [lx04-flash](https://github.com/gundamff/lx04-flash) 核对机身底标 **`LX04`**、做好备份并刷入社区官改 **SP5.5**。
- **System WebView**：PhoneBox 面板要求 **Chromium 83+**（完整缩放建议 **105+**）。刷完先探测版本；若仍为旧版 Chromium（如 `61.x`），可参考 `lx04-flash` 的 `06-webview-upgrade-prep` 备份后升级（已在 LX04 + SP5.5 上验证可达 `138.x`）。不把 WebView 升级写进 App，也不提交任何 APK。

### 2.2 应用并存
- **默认待机**：官方 PhoneBox 卡片桌面（含日常与最终额度卡）。
- **语音唤醒**：切至 PhoneBox 内的 `laoai-orb` 页面。
- **常见包名**：用户态安装后常见为 `net.oxog.phonebox.deskpanel`（部分构建为 `com.ersinkoc.phonebox`），均可在配置中调整。
- 保持原厂 HOME 为 `com.xiaomi.micolauncher/.Launcher`。

### 2.3 官方配对与端口错开
- **优先官方 USB 配对**；如无摄像头扫码受阻，可用 `lx04-flash` 的 `scripts/07-phonebox-pair-hint.ps1` 通过 ADB 打开 `phonebox://pair?...` deep link 并在音箱 4 寸屏确认校验码（见 [ersinkoc/phonebox#175](https://github.com/ersinkoc/phonebox/issues/175)）。
- 宿主机同时运行 PhoneBox Agent（`:8765`）与 `lx04-onebot`（`:8875`）时，端口天然错开；音箱 APK 主动播报服务独立监听 `:8876`。

---

## 3. 使用与开发边界

- 保持原厂 `MicoLauncher` 为系统 HOME，不抢占 PhoneBox 默认端口 `:8765`
- 正式配置统一在电脑端完成，不在音箱 4 寸屏做配置表单
- 更多贡献者工程纪律与合规边界见 [`CONTRIBUTING.md`](../CONTRIBUTING.md)

---

## 参考链接

- PhoneBox 仓库：<https://github.com/ersinkoc/phonebox>
- dsh-pet 仓库（代码 MIT / 默认素材 CC BY-NC-SA 4.0）：<https://github.com/PC2005-cloud/dsh-pet>
- PhoneBox 官方 SETUP：<https://github.com/ersinkoc/phonebox/blob/main/docs/SETUP.md>
- 无摄像头配对讨论：<https://github.com/ersinkoc/phonebox/issues/175>
- DroidDeck-LX04 仓库：<https://github.com/EtherealX2/DroidDeck-LX04>
- 刷机与设备准备仓库：[gundamff/lx04-flash](https://github.com/gundamff/lx04-flash)
- 老 WebView 降级说明：[webview-compat.md](webview-compat.md)
- Path B 已知问题与进展：[path-b-known-issues.md](path-b-known-issues.md)
