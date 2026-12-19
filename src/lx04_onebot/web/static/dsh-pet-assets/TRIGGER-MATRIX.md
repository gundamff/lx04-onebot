# dsh-pet 动画触发对照表

- 上游来源：`dsh-pet@0.4.14` / https://github.com/PC2005-cloud/dsh-pet
- 许可：CC BY-NC-SA 4.0
- 收录片段：115（默认角色全量 `.webm`）

## 触发约定

- 单击：上游 clicks + 小动作分类；播完回当前对话状态循环。
- 双击：玩耍分类；对话进行中双击仍为停止回合，不播玩耍。
- 无聊：空闲一段时间后从吃什么/时节/文字/睡眠/白饭玩法/碎碎念等池随机；不打断 listening/thinking/speaking。
- 主动触发：POST /api/dsh-pet/anim 可指定任意已收录片段名（可带或不带 .webm）。
- 对话状态循环（idle/listening/thinking/speaking/error）在对应状态池内轮播（待机含悠闲哼歌/东张西望等空闲片段；聆听/思考/播报/出错各有多段），不被玩耍/吃什么覆盖。
- 未移植上游拖拽物理与行走路径；drag/moves 片段可通过主动触发作为原地 one-shot 播放。

## 分类清单

### 小动作（18）

- `悠闲哼歌.webm` — click, boredom, active
- `超大伸懒腰.webm` — click, boredom, active
- `原地敲击桌面互动.webm` — click, active
- `原地重力下蹲压缩.webm` — click, active
- `哈欠连天.webm` — click, boredom, active
- `原地小憩沉眠.webm` — click, boredom, active
- `女仆屈膝礼仪.webm` — click, active
- `被吓一跳.webm` — click, active
- `小幅度原地360度旋转展示.webm` — click, active
- `偷吃零食被抓住.webm` — click, active
- `用鲸鱼尾巴拍打地面.webm` — click, active
- `打瞌睡被惊醒.webm` — click, boredom, active
- `照镜子.webm` — click, active
- `整体换装试色.webm` — click, active
- `轻快记录.webm` — click, active
- `写代码.webm` — click, active
- `摇扇纳凉.webm` — click, active
- `晨间刷牙.webm` — click, active

### 玩耍（27）

- `原地专心玩魔方.webm` — double_click, active
- `原地蹲下玩玩具汽车.webm` — double_click, active
- `鲸鱼吐泡泡特效.webm` — double_click, active
- `原地跳跃抓碎头顶物品.webm` — double_click, active
- `玩游戏气急败坏.webm` — double_click, active
- `玩水枪.webm` — double_click, active
- `小提琴演奏.webm` — double_click, active
- `蓝鲸现世.webm` — double_click, active
- `优雅女仆舞.webm` — double_click, active
- `轻快摇摆舞.webm` — double_click, active
- `可爱宅舞.webm` — double_click, active
- `吹气球.webm` — double_click, active
- `动物环绕.webm` — double_click, active
- `放风筝.webm` — double_click, active
- `拆礼物.webm` — double_click, active
- `变鸽子.webm` — double_click, active
- `扑克魔术.webm` — double_click, active
- `抽陀螺.webm` — double_click, active
- `吹笛子.webm` — double_click, active
- `蝴蝶蜜蜂环绕头顶开花.webm` — double_click, active
- `撸猫.webm` — double_click, active
- `凭空生花.webm` — double_click, active
- `骑木马.webm` — double_click, active
- `三球抛接.webm` — double_click, active
- `踢毽子.webm` — double_click, active
- `下五子棋.webm` — double_click, active
- `荡秋千.webm` — double_click, active

### 吃什么（12）

- `吃白饭.webm` — boredom, active
- `大口吃零食.webm` — boredom, active
- `吃Token.webm` — boredom, active
- `吃早餐.webm` — boredom, active
- `吃午餐.webm` — boredom, active
- `吃晚餐.webm` — boredom, active
- `吃冰淇淋融化.webm` — boredom, active
- `吃大闸蟹.webm` — boredom, active
- `吃糖葫芦.webm` — boredom, active
- `吃长寿面.webm` — boredom, active
- `吃西瓜.webm` — boredom, active
- `涮火锅.webm` — boredom, active

### 时节（21）

- `被落叶淹没.webm` — boredom, active
- `中秋赏月吃月饼.webm` — boredom, active
- `堆雪人.webm` — boredom, active
- `放烟花.webm` — boredom, active
- `吃粽子.webm` — boredom, active
- `吃年糕.webm` — boredom, active
- `吃青团.webm` — boredom, active
- `吃腊八粥.webm` — boredom, active
- `吃重阳糕.webm` — boredom, active
- `收红包.webm` — boredom, active
- `写福字.webm` — boredom, active
- `穿针乞巧.webm` — boredom, active
- `舞狮头.webm` — boredom, active
- `讨糖南瓜灯.webm` — boredom, active
- `插茱萸赏菊.webm` — boredom, active
- `放河灯.webm` — boredom, active
- `萌化小幽灵.webm` — boredom, active
- `装点圣诞树.webm` — boredom, active
- `放孔明灯.webm` — boredom, active
- `吃汤圆.webm` — boredom, active
- `吃饺子.webm` — boredom, active

### 文字（2）

- `是啊，吃什么.webm` — boredom, active
- `深度思考碎碎念.webm` — boredom, active

## 其它池

### idle（1）
- `待机呼吸休闲.webm` — active

### turn（1）
- `东张西望.webm` — active

### drag（1）
- `被鼠标拖拽悬空反馈.webm` — active

### clicks（5）
- `点击回应-开心跃动.webm` — click, active
- `点击回应-害羞惊讶.webm` — click, active
- `点击回应-傲娇生气.webm` — click, active
- `点击回应-挠痒咯咯笑.webm` — click, active
- `点击回应-元气挥手.webm` — click, active

### impacts（1）
- `碰撞回应-眩晕扶额.webm` — active

### moves（3）
- `螃蟹走路.webm` — active
- `原地漂浮踏步.webm` — active
- `原地左转奔跑.webm` — active

### sleep_start（1）
- `睡觉-开始.webm` — boredom, active

### sleep_loop（1）
- `睡觉-循环.webm` — boredom, active

### sleep_end（1）
- `睡觉-起来.webm` — boredom, active

### baifan（5）
- `开心小跑.webm` — boredom, active
- `侧身急躁跑.webm` — boredom, active
- `期待开饭.webm` — boredom, active
- `吃饭·碗饭.webm` — boredom, active
- `吃饭团.webm` — boredom, active

### workStatus（6）
- `工作状态-思考冒泡.webm` — active
- `工作状态-忙碌点按.webm` — active
- `工作状态-清点归档.webm` — active
- `工作状态-原地踱步张望.webm` — active
- `工作状态-雀跃庆祝.webm` — active
- `工作状态-垂头叹气冒汗.webm` — active

### balance（6）
- `余额-钱袋满溢.webm` — active
- `余额-金袋叮当.webm` — active
- `余额-钱袋如常.webm` — active
- `余额-数金皱眉.webm` — active
- `余额-袋空如洗.webm` — active
- `余额-分文不剩.webm` — active

### whisper（3）
- `碎碎念-擦桌碎碎念.webm` — boredom, active
- `碎碎念-发呆碎碎念.webm` — boredom, active
- `碎碎念-对屏碎碎念.webm` — boredom, active

