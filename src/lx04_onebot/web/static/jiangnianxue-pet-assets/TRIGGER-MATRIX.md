# 江念雪桌宠动画触发对照表

- 角色：江念雪（项目所有者自有角色，素材由 Muse 媒体工具基于所有者提供的角色参考图生成）
- 收录片段：11（见下；状态片段优先，互动/无聊片段随包发布）

## 选用方式

- 桌宠页 URL 加查询参数：`/phonebox/dsh-pet?character=jiangnianxue`
- 目录接口：`GET /api/dsh-pet/catalog?character=jiangnianxue`
- 不带参数时行为与以往完全一致（默认 dsh-pet 角色）。

## 触发约定

- 对话状态循环：idle/listening/thinking/speaking/error 各映射本角色专属片段（待机池含无聊片段轮播）。
- 单击：互动池（挥手/害羞）随机 + 随机一句台词气泡（catalog `lines.click`）。
- 双击：双击-抱书转圈 + 台词气泡；对话进行中双击仍为停止回合。
- 无聊：空闲一段时间后从无聊池随机 + 台词气泡；不打断 listening/thinking/speaking。
- 进场问候：页面加载后按时段（晨/日/晚）冒一句问候台词。
- 主动触发：POST /api/dsh-pet/anim 可指定任意已收录片段名。

## 片段清单

- `待机呼吸.webm` — idle
- `聆听倾听.webm` — listening
- `抱书思考.webm` — thinking / synthesizing
- `抱书讲述.webm` — speaking
- `扶额叹气.webm` — error
- `点击回应-挥手打招呼.webm` — click, active
- `点击回应-害羞捂脸.webm` — click, active
- `双击-抱书转圈.webm` — double_click, active
- `无聊-伸懒腰哈欠.webm` — boredom, active
- `无聊-低头看书.webm` — boredom, active
- `无聊-闭眼哼歌.webm` — boredom, active
