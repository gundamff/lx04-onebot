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

## 1.5 表情球可替换：dsh-pet 桌宠页（`laoai-dsh-pet`）

本仓库通过**独立的 PhoneBox 页面 + 12×6 可调网格组件 + `:8875` 白名单局域网反代**支持将唤醒界面替换为 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet)（不整仓 vendor `dsh-pet` 源码或动画素材）。

### 安装与运行本机 dsh-pet（宿主机仅监听 `127.0.0.1`）

`dsh-pet` 的 `/dsh-pet-7340` 接口默认只绑 `127.0.0.1` 且无鉴权，**切勿将其直接暴露到公网，也无需改成监听 `0.0.0.0`**。二选一启动即可：

1. **独立模式（推荐，不依赖 DSH）**：
   - 通过 npm 安装运行：
     ```powershell
     npm install -g dsh-pet
     dsh-pet-standalone              # 默认 http://127.0.0.1:3080/dsh-pet-7340/
     ```
   - 或从 [PC2005-cloud/dsh-pet Releases](https://github.com/PC2005-cloud/dsh-pet/releases) 下载对应平台绿色包运行。
2. **已有 DSH 插件**：在 DSH 中安装 `dsh-pet` 插件后，将 `config/config.local.toml`（或 `/phonebox/settings`）中的 `phonebox.dsh_pet_upstream_url` 指向 DSH Web 的本机地址（如 `http://127.0.0.1:<dsh-port>`）。

### 局域网反代与安全边界

- 宿主机 `lx04-onebot`（`:8875`）通过 `/api/dsh-pet/proxy/...` 仅向局域网音箱放行桌宠舞台所需的白名单路径：`GET /health`、`GET /dsh-pet-7340/state`、`GET /dsh-pet-7340/config`（递归过滤潜在密钥字段）、`GET /dsh-pet-7340/thumb/<petId>/<file>`（仅 `.webm`/`.mov`）、`GET /dsh-pet-7340/logo`、`/character`、`/pic/<file>`、`POST/DELETE /dsh-pet-7340/work-status`、`POST /wake`、`/sleep`、`POST /anim`（仅允许池内 `name`，禁止外部 `url`）。
- **明确阻断（HTTP 403）**：`/shutdown`、`/quit`、`/reload`、`PUT/POST /config`、`/config/meta`、`/voice/speak`、`/voice/hear`、`/chat`、`/whisper`、`/balance`、`/todos`、`/models` 等管理、聊天与语音接口，避免音箱端双声播报或泄露宿主机凭据。

### 12×6 网格布局与可导入示例

- `laoai-dsh-pet` 页面在 PhoneBox **12×6 网格**里默认放置两个可独立拖动、缩放的 Custom HTML widget：
  - `laoai-dsh-pet-pet`（`x=0, y=0, w=6, h=6`）：dsh-pet 动画舞台（`<video muted playsinline autoplay>`，触屏点按触发 Q 弹与点击回应动画，离线时平滑展示提示卡）。
  - `laoai-dsh-pet-caption`（`x=6, y=0, w=6, h=6`）：对话字幕（自动剥离 Markdown）、5 段真实 PCM 音频频谱、思考进度与「待机」回主页按钮。
- 用户可在 PhoneBox 电脑管理页的 12×6 编辑器中自由调整宠物格子的位置与大小（例如缩小宠物格子、把字幕拖到底部、或加入时钟/天气卡片），也可直接导入仓库自带示例 [`config/phonebox-dsh-pet-page.example.json`](../config/phonebox-dsh-pet-page.example.json)（导入后把示例里的 `http://192.168.1.100:8875` 替换为宿主机实际局域网地址）。
- 若使用 PhoneBox ≥ 0.9.32 的 **Web 网页地址（URL widget）** 模式，可通过 `--use-url-widget` 指向 `http://<宿主机局域网IP>:8875/phonebox/dsh-pet-widget` 与 `/phonebox/caption-widget`；本地浏览器预览整页可打开 `http://127.0.0.1:8875/phonebox/dsh-pet`。

### 状态映射（不触发 dsh-pet 语音）

当 `phonebox.orb_page_id` 设为 `laoai-dsh-pet`（或开启 `dsh_pet_sync_work_status = true`）时，宿主机自动将对话状态映射到 `dsh-pet` 的 `/dsh-pet-7340/work-status`（并在唤醒时幂等调用 `/dsh-pet-7340/wake`）：

| `lx04-onebot` 状态 | `dsh-pet` 动作 / `work-status` 档位 | 默认对应动画槽位 |
| :--- | :--- | :--- |
| `idle` | `DELETE /dsh-pet-7340/work-status`（回空闲） | `animations.idle` |
| `listening` | `POST /wake` + `work-status = "waiting"` | `workStatus[3]`（张望等待） |
| `thinking`（等待回复） | `POST /wake` + `work-status = "thinking"` | `workStatus[0]`（思考冒泡） |
| `thinking`（`synthesizing` 合成语音） | `work-status = "working"` | `workStatus[1]`（忙碌点按） |
| `speaking` | `work-status = "success"`（仅视觉，音箱走自有 TTS） | `workStatus[4]`（雀跃庆祝） |
| `error` | `work-status = "error"` | `workStatus[5]`（垂头冒汗） |

### LX04 性能建议与署名许可

- **性能建议（800×480 横屏 / 512MB RAM）**：默认只放 **1 只宠物**（`dsh_pet_pet_id = "main"`），避免同页堆叠多个高码率透明视频动画；反代对 `.webm` 素材返回短缓存头以减轻重复拉流压力。
- **署名与许可**：桌宠项目来自 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet)（代码遵循 **MIT** 许可；默认角色动画素材遵循 **CC BY-NC-SA 4.0**，非商用、二创与公开展示须署名并按相同方式共享）。本仓库仅提供薄 HTTP 适配与反代，不收录其源码或素材文件。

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
