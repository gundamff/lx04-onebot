# 任务：按配置向导重做配置入口，删除废弃旧页

## 目标
把配置入口统一到现有「老爱桌面 · 配置向导」（/phonebox/settings，文件大致是 phonebox-settings.html），删除废弃的旧配置预览页，尤其是带「额度与编码看板」的那套入口。/ 不应再打开旧页。

## 背景（请自行核对，勿盲信）
- 仓库：D:\gits\lx04-onebot-src，当前应在 main，HEAD 约 ae1f98d。
- server.py 目前把 /、/orb、/settings、/status 都送到旧的 src/lx04_onebot/web/static/index.html。
- 旧页标题「老爱桌面 · LX04-OneBot」，顶栏有「角色与对话 / 基础设置 / 额度与编码看板」。
- 真正在用的配置向导是 /phonebox/settings（phonebox-settings.html），标题「老爱桌面 · 配置向导」。
- 「额度与编码看板」属于额外能力，不要重新做进基础配置/向导。

## 必须做到
1. 配置入口以现有向导页为准。/ 打开配置时应落到向导（或等价地重定向/直接提供向导），不要再出现旧预览页那套顶栏与「额度与编码看板」。
2. 删除废弃部分：旧预览页里已经废弃的配置界面、基础配置入口上的额度看板相关 UI/路由。
3. 自行查清哪些是废弃入口、哪些仍被表情球或桌宠依赖。旧 index.html 若同时承载 /orb 表情球预览，不要把仍在用的音箱显示页删掉。保留向导页现有能力，以及音箱表情球/桌宠页面本身。
4. 不要重做外观，不要改 HOME，不要顺手改 PhoneBox 配置或桌宠 BASE 地址，不要扩大到实时对话/唤醒链路。
5. 跑相关测试（至少现有与 web/static、settings、phonebox 路由相关的测试；没有则补最小回归测试）。
6. 测试通过后：直接提交并推送到 origin/main（不要 force push）。提交信息说明「配置入口改向导、删除废弃旧页/额度看板入口」。只提交本次相关文件，不要把 _*.md、本地临时脚本、uv.lock、.gradle 等未跟踪垃圾一并提交。
7. 完成后在仓库根写一份简短报告 _cursor-settings-wizard-cleanup-report.md，写明：改了哪些文件、删了什么、路由现在怎么走、/ 与 /orb 与 /phonebox/settings 各自指向什么、测试命令与结果、提交号。

## 验收标准
- 打开 / 看到的是配置向导（或明确跳转到向导），页面上不再出现「额度与编码看板」作为配置入口。
- /phonebox/settings 向导仍可用。
- /orb 或音箱表情球/桌宠仍依赖的静态页仍在。
- git push origin main 成功。

开始前先在仓库内搜索「额度与编码看板」、phonebox-settings、/settings、index.html、/orb，自己确认依赖后再改。
