# 官方 PhoneBox 集成与伴随屏说明（老爱桌面）

> **当前定位与边界**：
> - 产品名 **「老爱桌面」**；默认待机桌面 = **官方 PhoneBox**（[`ersinkoc/phonebox`](https://github.com/ersinkoc/phonebox)，常见包名 `net.oxog.phonebox.deskpanel`）；**语音唤醒 = 切入 PhoneBox 唤醒目标页**（默认 `laoai-orb` 的 `custom-html-only` Aora 风格表情球，也可在配置中替换为 `laoai-dsh-pet` 桌宠页或其它自定义 PhoneBox 页面；Kiosk 覆盖层 Activity 仅保留作过渡/降级兜底）。
> - **配置方式**：音箱 4 寸屏不承担正式配置录入；配置统一在电脑端 `http://127.0.0.1:8875/phonebox/settings`（配合 PhoneBox 电脑管理页 `http://127.0.0.1:8765/settings`）完成，通过两个正交下拉选择 **对话管道/后端** × **唤醒来源**（当前已交付组合为 **原生唤醒 + 轮次对话**）。
> - **端口分工**：宿主机服务默认 **`http://<宿主机局域网IP>:8875`**，音箱 APK 主动播报服务默认 **`:8876`**；**绝不抢占 PhoneBox 默认端口 `:8765`**。
> - **集成方式**：**不反编译、不 fork、不 vendor PhoneBox APK 或源码**；仅调用其公开 HTTP API（`GET/PUT /api/settings`、`POST /api/goto/<page>`、`POST /api/push/<key>`）。最终日常卡片与额度展示归口官方 PhoneBox。
> - **职责边界**：唤醒截流（Path B）、设备侧静音门控、TTS 播报与后台保活仍由本仓库服务/桥接完成，不塞进 Custom HTML 沙盒。
> - **系统边界**：保持 `MicoLauncher` 为系统 HOME，不把伴随屏能力硬塞进基础终端。详见 [`architecture.md`](architecture.md)、[`roadmap.md`](roadmap.md)、[`path-b-known-issues.md`](path-b-known-issues.md)。

社区开源的 [PhoneBox](https://github.com/ersinkoc/phonebox)（MIT）与 [DroidDeck-LX04](https://github.com/EtherealX2/DroidDeck-LX04)（MIT）各有侧重：前者桌面版式、卡片生态和配置完成度更高，后者在 LX04 伴随能力与插件化思路上具参考价值。本项目的原则是**保持各自独立，不将两者缝合成单体 App，也不整仓合并任何一方源码**。

---

## 1. 表情球页面化与电脑端管理配置

1. **PhoneBox 表情球页面（`GET /phonebox/orb` 与 `custom-html-only` 片段，宿主机 `:8875`）**：
   - 位于 `src/lx04_onebot/web/static/phonebox-orb.html` 与 `src/lx04_onebot/phonebox/client.py`：专为 4 寸横屏圆角屏幕设计，保持黑白表情球为视觉主体、底部紧凑字幕坞自动滚动并剥离 Markdown、真实 5 段 PCM WAV 音频频谱（`/api/audio/<name>/spectrum`，静音严格归零），以及播报结束自动回 PhoneBox 待机主页。**页面零配置表单**。
2. **PhoneBox 电脑管理配置页（`GET /phonebox/settings`）**：
   - `src/lx04_onebot/web/static/phonebox-settings.html`：提供四轴向导（唤醒 / 对话 / 后端 / 主动，带矩阵护栏禁止 `stock_xiaoai + custom_kws`）、端口冲突检测（`:8875` 避开 PhoneBox `:8765`）、唤醒目标页下拉（`laoai-orb` / `laoai-dsh-pet` / PhoneBox 已有页面 / 自定义 ID）、一键 `PUT /api/settings` 同步 `laoai-orb` 与/或 `laoai-dsh-pet` 页面（互不覆盖用户其它页面）、切页测试按钮与官方格式 JSON 导出（`{"phonebox":"pages","version":1,"pages":[...]}`）。
   - 音箱 4 寸屏访问 `/settings?device=1` 时自动锁定为只读提示，引导在电脑端完成配置。
3. **官方公开 HTTP API 客户端与同步 CLI（`src/lx04_onebot/phonebox/client.py`、`src/lx04_onebot/phonebox/dsh_pet.py`、`scripts/phonebox_sync.py`）**：
   - 仅调用 PhoneBox 公开端点：`GET/PUT /api/settings`、`POST /api/goto/<page>?countdown=0`、`POST /api/push/<key>`。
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
- **精简 12 段素材子集（约 5.0 MB）**：仅收录 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) `v0.4.0` 默认角色的 12 个 `.webm` 片段，托管于 `src/lx04_onebot/web/static/dsh-pet-assets/webm/`（对外路径 `/static/dsh-pet-assets/webm/`），**不整包搬运约 52.7 MB 全量素材，也不复制任何 `dsh-pet` JS/运行时源码**。

| `lx04-onebot` `/api/orb` 状态 | 播放片段（`/static/dsh-pet-assets/webm/`） | 播放方式 |
| :--- | :--- | :--- |
| `idle` | `待机呼吸休闲.webm` | 循环 |
| `listening`（唤醒/等待） | `工作状态-原地踱步张望.webm` | 循环 |
| `thinking` / `synthesizing` | `工作状态-思考冒泡.webm` | 循环 |
| `speaking` | `工作状态-雀跃庆祝.webm` | 播报期间循环（仅视觉，音箱走自有 TTS） |
| `error` | `工作状态-垂头叹气冒汗.webm` | 循环 |
| 本地点按互动（click / poke） | 随机抽取：`点击回应-开心跃动.webm`、`点击回应-挠痒咯咯笑.webm`、`点击回应-害羞惊讶.webm`、`点击回应-傲娇生气.webm`、`点击回应-元气挥手.webm`、`被吓一跳.webm`、`超大伸懒腰.webm` | 单次播放 + Q 弹缩放（v1 仅点击缩放，**不支持拖拽**），播完回到当前状态动画 |

### 如何在宿主机设置页切换唤醒页（默认仍为 `laoai-orb`）

1. 在电脑浏览器打开 `http://127.0.0.1:8875/phonebox/settings`，进入最后一步「PhoneBox 表情球」。
2. 点「检查自托管桌宠素材」确认 12/12 本地 `.webm` 就绪，按需点「写入桌宠页」或「同时写入两页」把 `laoai-dsh-pet` 注册进 PhoneBox（保留 `laoai-orb` 及用户已有页面）。
3. 若想把唤醒切入页从默认 `laoai-orb` 改为桌宠页，在「唤醒切入目标页」下拉选择 `laoai-dsh-pet`（或直接填写 `orb_page_id = "laoai-dsh-pet"`，亦可设置环境变量 `LX04_PHONEBOX_ORB_PAGE=laoai-dsh-pet`）并点击「保存全部配置」。
4. 随时可把 `orb_page_id` 改回 `laoai-orb` 切回默认表情球；预留的外部 DSH 桥接开关（`dsh_pet_bridge_enabled`）**默认关闭**。

### 12×6 网格布局与可导入示例

- `laoai-dsh-pet` 页面在 PhoneBox **12×6 网格**里默认放置两个可独立拖动、缩放的 Custom HTML widget，整屏铺满，字幕只占底下一行：
  - `laoai-dsh-pet-pet`（`x=0, y=0, w=12, h=5`）：自托管桌宠舞台（直接加载 `:8875/static/dsh-pet-assets/webm/...`，点按触发本地互动动画与 Q 弹缩放，无拖拽）。
  - `laoai-dsh-pet-caption`（`x=0, y=5, w=12, h=1`）：底栏对话字幕（自动剥离 Markdown）、5 段真实 PCM 音频频谱、思考进度与「待机」回主页按钮。
- 用户可在 PhoneBox 电脑管理页的 12×6 编辑器中自由调整宠物与字幕格子的位置与大小，也可直接导入仓库自带示例 [`config/phonebox-dsh-pet-page.example.json`](../config/phonebox-dsh-pet-page.example.json)（导入后把示例里的 `http://192.168.1.100:8875` 替换为宿主机实际局域网地址）。
- 本地浏览器预览整页可直接打开 `http://127.0.0.1:8875/phonebox/dsh-pet`（无需 iframe，单页自托管）；使用 URL widget 模式时可指向 `/phonebox/dsh-pet-widget` 与 `/phonebox/caption-widget`。

### WebView 透明 `.webm` 降级与署名许可

- **性能与 WebView 降级**：页面仅使用单个 `<video muted playsinline>` 以适配 LX04 512MB 内存；静态 `.webm` 返回缓存头减轻重复请求。若目标 WebView 不支持透明 `.webm` 解码或视频加载失败，页面会自动降级为轻量 CSS 表情球占位（仍随 `/api/orb` 状态变色并响应点按 Q 弹）。
- **署名与许可（CC BY-NC-SA 4.0）**：自托管桌宠页使用的 12 段默认角色动画素材源自 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) `v0.4.0`（大肥鱼社区二创），遵循 **CC BY-NC-SA 4.0** 许可（公开展示与二创须署名、**禁止商用**、衍生作品须按相同方式共享）；完整片段清单与许可说明见 [`src/lx04_onebot/web/static/dsh-pet-assets/LICENSE-ASSETS.md`](../src/lx04_onebot/web/static/dsh-pet-assets/LICENSE-ASSETS.md)。`dsh-pet` 上游代码遵循 MIT 许可，本仓库**未复制**其 JS/运行时源码，也不搬运聊天、碎碎念、待办、余额、通知或 dsh-pet 自带 TTS。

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

## 3. 明确不做的事

- 不反编译、不 fork、不 vendor PhoneBox APK 或源码；不与 DroidDeck-LX04 缝合成单体 App
- 不抢占 PhoneBox 默认端口 `:8765`
- 不在音箱 4 寸屏上做正式配置录入
- 不把截流 / 静音门控 / TTS 逻辑塞进 Custom HTML 沙盒
- 不修改系统 HOME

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
