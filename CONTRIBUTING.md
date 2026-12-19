# 贡献者指南与工程纪律（`lx04-onebot`）

感谢关注 **老爱桌面（`lx04-onebot`）**。面向普通用户的使用与部署说明见 [`README.md`](README.md)；本文件集中说明参与开发时必须遵守的工程边界、合规纪律与测试要求。

---

## 1. 第三方应用与合规边界

- **绝不反编译、不 fork、不 vendor 官方 PhoneBox 或 Nabu**：
  - 官方 [PhoneBox](https://github.com/ersinkoc/phonebox) 作为待机桌面，本仓库**仅**通过其公开 HTTP API 集成（`GET/PUT /api/settings`、`POST /api/goto/<page>`、`POST /api/push/<key>`）。
  - 不反编译、不修改、不搬运 PhoneBox APK 或整仓源码，也不反编译、不 fork、不 vendor Nabu 或其他闭源签名 APK。
- **不把伴随屏或外部插件揉成单体 App**：
  - 保持三仓拆分职责边界：主体应用在 [`lx04-onebot`](https://github.com/gundamff/lx04-onebot)，刷机/备份与设备准备在 [`lx04-flash`](https://github.com/gundamff/lx04-flash)，AstrBot 伴随插件在 [`lx04-astrbot-plugin`](https://github.com/gundamff/lx04-astrbot-plugin)。
  - 不将 DroidDeck-LX04 等外部项目整仓合入本仓库。
- **开源许可与商标合规**：
  - **Aora Bot**：使用官方 MIT 主线 `@aora-bot/element@0.3.0`，保留 [`third_party/aora-bot/`](third_party/aora-bot/) 中的 `LICENSE` 与 `TRADEMARKS.md`；产品名保持「老爱桌面」，不以 Aora Bot 命名产品，不使用其官方 logo 作产品图标，对外按要求标注 **Powered by Aora Bot**。
  - **自托管桌宠素材（`dsh-pet`）**：[`src/lx04_onebot/web/static/dsh-pet-assets/`](src/lx04_onebot/web/static/dsh-pet-assets/LICENSE-ASSETS.md) 收录 [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) 默认角色全量 `.webm`（catalog 钉 npm `0.4.14`，**CC BY-NC-SA 4.0**）。不复制 `dsh-pet` JS/运行时源码；触发对照见同目录 `TRIGGER-MATRIX.md`。
  - **根目录许可**：当前阶段仓库根目录暂不添加 `LICENSE` 或 `NOTICE` 文件（由单元测试校验）。

---

## 2. 系统与架构护栏

- **端口分工**：
  - `:8765` 保留给官方 PhoneBox Agent，**本仓库绝不抢占 `:8765`**；
  - `:8875` 为本仓库宿主机 Web 与预览服务默认端口；
  - `:8876` 为音箱端 APK 主动播报与拉起桌面页 HTTP API 默认端口。
- **保持原厂系统边界**：
  - 不修改系统默认 HOME（保留 `com.xiaomi.micolauncher` 承担多设备就近唤醒仲裁，`.HomeLauncherAlias` 默认禁用）；
  - 原版小爱透传模式（`stock_xiaoai`）仅允许原生唤醒且绝不停用米家；
  - 唤醒截流、静音门控、TTS 播报与保活留在宿主机桥接或音箱后台服务中，不塞进 PhoneBox Custom HTML 沙盒；
  - 正式配置统一在电脑端 Web 页完成，音箱 4 寸屏不承担正式配置表单。
- **老 WebView 兼容**：
  - PhoneBox Custom HTML 与 `phonebox-orb.html` 内的脚本保持 ES5 安全（避免 `?.`、`??`、`replaceAll(`、正则后行断言、以及 `innerHTML` 写入字幕），在不支持 `<aora-bot>` 的旧 WebView 上自动降级至 CSS 表情球。

---

## 3. 仓库卫生与隐私红线

提交前请确认**不包含**以下任何内容：

- 真实 API Key、Token、Cookie、密码、完整 Webhook URL 或本机私密路径；
- 本机忽略配置文件：`config/config.local.toml`、`config/secrets.local.json`、`config/status.local.json`；
- 构建与本地产物：APK 二进制、`_agent-work/`、`.gradle/`、`local.properties`、IDE 元数据（`.project`、`.classpath`、`.settings`）及未跟踪锁文件；
- 个人设备序列号、个人设备昵称或日记式日期流水账。

---

## 4. 本地验证

提交 PR 前请在仓库根目录运行：

```powershell
# Windows PowerShell
$env:PYTHONPATH = "src"
python -m pytest tests/ -q
python -m lx04_onebot --check-config config/config.example.toml
```

如需验证文档与仓库边界，重点关注 `tests/test_repo_boundaries.py`、`tests/test_phonebox_dsh_pet.py` 与 `tests/test_overnight_acceptance_2026_12_05.py`。
