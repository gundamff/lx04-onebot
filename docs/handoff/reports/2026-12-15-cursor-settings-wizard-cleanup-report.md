# 配置入口改向导 · 清理报告

## 改动文件

| 文件 | 变更 |
|------|------|
| `src/lx04_onebot/web/server.py` | `/`、`/settings` → 302 到 `/phonebox/settings`；`/orb`、`/status` 仍送 `index.html`；启动日志文案 |
| `src/lx04_onebot/web/static/index.html` | 删除整块「基础设置」`tab-settings`；顶栏去掉「基础设置 / 额度与编码看板」导航 |
| `src/lx04_onebot/web/static/app.js` | 无 settings DOM 时安全降级；设置 FAB/待机按钮跳转向导；废弃 `setStage('settings')` 内联页 |
| `src/lx04_onebot/web/static/phonebox-settings.html` | 去掉指向 `/settings` 的「高级设置」链，改为 `/orb` 联调预览 |
| `tests/test_web_and_plugins.py` | 断言 `/`、`/settings` 重定向与向导文案 |
| `tests/test_overnight_acceptance_2026_12_05.py` | 正交下拉改断言 `phonebox-settings.html` 的 `axWake`/`axDialogue` |

## 删除内容

- 旧预览页内完整 PC「基础设置」表单与顶栏「额度与编码看板」入口（`index.html` 约 520 行）。
- `/settings` 作为独立 HTML 预览的路由（现为重定向）。

**保留：**

- `/status` + `tab-status`：额度/编码插件看板（仅直链，不再出现在配置入口顶栏）。
- `/orb`：电脑端表情球 / OneBot 联调预览。
- `/phonebox/orb`、`/phonebox/dsh-pet`、`/phonebox/settings` 及全部 API。

## 路由一览

| 路径 | 行为 |
|------|------|
| `/` | **302 →** `/phonebox/settings`（配置向导） |
| `/settings` | **302 →** `/phonebox/settings` |
| `/phonebox/settings` | `phonebox-settings.html` |
| `/orb` | `index.html`（仅表情球/联调，无旧顶栏配置入口） |
| `/status` | `index.html`（额度看板 tab，额外能力） |
| `/phonebox/orb` | `phonebox-orb.html`（音箱侧表情球） |

## 测试

```text
uv run pytest tests/test_web_and_plugins.py tests/test_settings_desktop_and_aora_orb.py \
  tests/test_phonebox_dsh_pet.py tests/test_overnight_acceptance_2026_12_05.py::test_web_ui_and_android_shell_overnight_contracts \
  tests/test_webview_compat_and_device_packaging.py -q --tb=short
# 26 passed in ~19s
```

## 提交

`0d1f831` — 已推送 `origin/main`（`ae1f98d..0d1f831`）