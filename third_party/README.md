# Third-Party Components & Licenses

本目录存放 `lx04-onebot` 在前端界面中直接 vendoring 的第三方开源构建产物所对应的上游许可证与商标声明。

> **说明**：本目录仅声明所列第三方组件各自的开源许可；**`lx04-onebot` 本项目整体许可证仍为「许可待定（License TBD）」**，仓库根目录暂不添加 `LICENSE` 或 `NOTICE` 文件。

## 清单

| 组件 | npm 包与版本 | 上游仓库 | 许可证 | 许可文件 | 静态构建产物路径 | 用途 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Aora Bot** | `@aora-bot/element@0.3.0`（主线 MIT，非 `emotion-ball` 旧分支） | [sam70361/aora-bot](https://github.com/sam70361/aora-bot) | **MIT**（代码与角色设计均为 MIT；名称与官方标志遵循商标政策） | [`aora-bot/LICENSE`](aora-bot/LICENSE)<br>[`aora-bot/TRADEMARKS.md`](aora-bot/TRADEMARKS.md) | `src/lx04_onebot/web/static/vendor/aora-bot/aora-bot.js` | `<aora-bot>` Web Component 程序化角色引擎，驱动表情球状态机与角色/画风预览 |
| **Swiper** | `swiper@14.5.0` | [nolimits4web/swiper](https://github.com/nolimits4web/swiper) | **MIT** | [`swiper/LICENSE`](swiper/LICENSE) | `src/lx04_onebot/web/static/vendor/swiper/swiper-bundle.min.js`<br>`src/lx04_onebot/web/static/vendor/swiper/swiper-bundle.min.css` | 额度与编码状态看板多页轮播、触控滑动、分页与自动轮播进度控制 |
| **Chart.js** | `chart.js@4.6.2` | [chartjs/Chart.js](https://github.com/chartjs/Chart.js) | **MIT** | [`chartjs/LICENSE.md`](chartjs/LICENSE.md) | `src/lx04_onebot/web/static/vendor/chartjs/chart.umd.min.js` | 额度环形仪表盘（OpenCode Go / Cursor / Gemini / 反重力）与横向占比对比图 |
| **Lucide** | `lucide@1.87.0` | [lucide-icons/lucide](https://github.com/lucide-icons/lucide) | **ISC**（部分延续 Feather Icons MIT，详见许可正文） | [`lucide/LICENSE`](lucide/LICENSE) | `src/lx04_onebot/web/static/vendor/lucide/lucide.min.js` | 看板、导航栏、桥接指标与事件时间线矢量图标 |

## Aora Bot 商标注意事项

依据 [`aora-bot/TRADEMARKS.md`](aora-bot/TRADEMARKS.md)：
- 允许在页面、页脚与文档中如实标注「Powered by Aora Bot」或「基于 Aora Bot」并链接至 [https://github.com/sam70361/aora-bot](https://github.com/sam70361/aora-bot)；
- 禁止将本项目或衍生界面命名为 `Aora Bot` / `Aora Bot Pro` 等易混淆名称，禁止将 Aora Bot 官方标志作为本产品图标；
- 本仓库仅使用 MIT 主线的 `@aora-bot/element` 官方分发文件，**不使用** `emotion-ball` 旧分支，亦不使用 Nabu APK 内的旧社区许可视觉资产。
