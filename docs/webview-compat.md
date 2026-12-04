# 老 Android WebView 兼容说明（LX04 / SP5.5 预备）

> **状态**：电脑端可测的降级逻辑已落地；**尚未在真实 LX04（Android 8.1 级 System WebView）/ 社区官改 SP5.5 上验证。**

## 调查结论：不兼容点

面向 Xiaomi LX04 + 社区 SP5.5 常见的 **Android 8.1 时代 WebView（Chromium 约 61–70）**，当前 M0 前端主要风险如下：

| 资产 | 问题 | 表现 |
| :--- | :--- | :--- |
| `@aora-bot/element@0.3.0`（`aora-bot.js`） | 大量 **class private fields (`#`)**（Chrome 74+） | 脚本在解析阶段直接失败，`<aora-bot>` 不会注册 |
| 历史 `type="module"` 引用 | 老 WebView 对 module 脚本更挑剔；且该 bundle 实为 IIFE | 改为兼容层按需以经典脚本加载 |
| `app.js`（改造前） | `?.` / `??` / `String.replaceAll`（约 Chrome 80–85+） | 主 UI 逻辑整页挂掉 |
| `app.css` | `color-mix()`、`:has()`；`inset` 在极老引擎上弱 | 光晕/选中态丢失 |
| Swiper 14 / Chart.js 4 / Lucide UMD | 构建产物含 `?.` / `??` | 轮播与图表脚本无法解析 |

## 已做的降级（优先保留 Aora Bot）

1. **`webview-compat.js`**：特性探测（private fields / optional chaining / color-mix / :has）。
2. **仅当引擎能解析时**才加载 Aora Bot / Swiper / Chart.js / Lucide；否则：
   - 启用 **CSS 表情球降级**（`aora-fallback.css`），idle / listening / thinking / speaking 仍有动画；
   - 状态页改用 **CSS 轮播 + CSS 进度条**；
   - 图标改为纯文字（隐藏 Lucide）。
3. **`app.js`** 自身降到 ES2017 可解析子集（无 `?.` / `??` / `replaceAll`），并补 `FileReader`、`toggleAttribute` 兜底。
4. **`app.css`** 为 `color-mix` / `:has` 提供可回退写法；`html.no-color-mix` / `.mode-card.is-checked` 等类名由兼容层维护。

产品名仍为 **LX04-OneBot**，页脚与预览区继续标注 **Powered by Aora Bot（MIT）**；不把产品改名为 Aora Bot。

## 与板端壳的关系

[`device/android-webview-kiosk/`](../device/android-webview-kiosk/README.md) 只是薄 WebView 容器，加载上述同一套页面。壳能装上 ≠ 唤醒旁路/TTS 焦点已在 SP5.5 验证。
