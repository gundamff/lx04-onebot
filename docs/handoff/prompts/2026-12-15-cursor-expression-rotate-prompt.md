# 任务：同类表情随机轮询

## 目标
当前 aora-bot 与 dsh-pet 在待机/同类状态下会反复同一个表情或同一段视频，而不是在同类表情之间轮换。请改成：**当会话落在某一类表情时，在该类内随机轮询**，让画面能看出变化。

表情分组见 \`src/lx04_onebot/web/expressions.py\` 的 \`EXPRESSION_GROUPS\`：
- 静息 resting：idle / sleeping / drowsy / bored / waking / powering-down
- 处理中 attending
- 情绪 feeling
- 提示 signalling

结合用户诉求，**至少静息/待机这一类**要在同组表情之间随机轮换；若当前会话状态映射到某一类，就在该类里轮询。aora-bot 与 dsh-pet 都要覆盖。

## 约束（必须遵守）
1. **不要改会话状态机本身**（idle/listening/thinking/speaking/error 的状态切换逻辑保持不变）。
2. **手动点选或接口指定的某个表情，不要被自动轮询马上盖掉**，直到清除或到期后再回到该类轮询。
3. dsh-pet 素材少：多个静息表情可能落到同一段 webm。要在**该类实际能区分的片段**里轮换，并在报告里写清哪些表情共用同一段、轮询实际会落到哪些不同片段。
4. 不要改 HOME、不要卸载应用、不要重装 APK、不要扩大到实时通话其它未完成问题。
5. 不要提交密钥、本地配置、运行日志、\`_runtime-logs\`、\`local.properties\`、\`uv.lock\` 等。
6. 改完后跑相关测试（至少 expressions / dsh-pet / aora orb 相关 pytest），修到通过。
7. **不要自己 git commit / push**；只改代码与测试，最后在仓库根写一份简短报告文件：\`_runtime-logs/expression-rotate-report.md\`（该文件不要加入 git），说明：改了哪些文件、aora 与 dsh-pet 各自待机时会轮询哪些表情/片段、手动指定时的行为、测试命令与结果。

## 完成标准
- 无指定表情时，resting（及当前会话对应类）会在同类可区分表情/片段间随机轮换，而不是永远同一个。
- 有指定表情时，保持该表情直到清除/到期。
- 相关测试通过。
- 报告写清共用片段与可见轮询集合。

请先自行调查现有实现（expressions.py、aora-bot.js、dsh_pet.py / phonebox-dsh-pet 页、相关测试），再实现；自由选择合理轮询间隔与去重策略（刚播过的不要立刻重复同一片段更好）。