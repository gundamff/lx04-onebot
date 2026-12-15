你在单位机仓库 D:\gits\lx04-onebot-src 工作。当前 HEAD 是 9e87baf。不要 git reset，不要 force push，不要改 HOME，不要卸载 Nabu，不要动 persist.mi.aivs.ip。不要打印任何 API key 或密钥文件内容。

任务：张鹏要求适配「对话前注入提示词」，让实时语音模型知道自己是连接 agent 的小爱语音助手。同时要考虑后续会追加其他实时语音接口，例如 Gemini Live。

产品口径：
- 模式 3 是公开的实时音频口子。音箱把麦克风和喇叭交出去，对方按约定接入。具体接哪一家由适配层决定，不要做成只绑定豆包的一次性实现，也不要把 Gemini Live、OpenAI Realtime 等都做成完整官方支持。
- 现在实际跑通的是音箱本地 Doubao Seeduplex 全双工。device 侧 DoubaoSeeduplexNativeSession.sendSessionCreate 目前只发 model 和音频格式/音色，没有发 session.instructions。
- 豆包全双工文档支持 session.create / session.update 的 session.instructions 作为系统提示词。
- 仓库里已有供应商无关契约 src/lx04_onebot/realtime/base.py 的 RealtimeVoiceBackend，以及 doubao_seeduplex.py、gemini_live.py。配置里已有 realtime.provider，支持 doubao_seeduplex、gemini_live 等。

要做成的结果：
1. 有一份可配置的会话系统提示词，默认表达：它是连接 agent 的小爱语音助手。提示词内容要能改，不要写死在豆包协议字段名上。
2. 当前豆包路径在对话开始前把这份提示词注入进去（设备原生 duplex 的 session.create 应带上 session.instructions；如果主机侧适配也会创建会话，同样要走同一份配置）。
3. 结构上为后续供应商预留映射：同一份中立配置，豆包映射到 session.instructions，Gemini Live 将来映射到它自己的系统指令字段。不要现在把 Gemini Live 做成完整新功能，但不要让后续接入必须重写提示词来源。
4. 不要实现自动挂断，不要加挂断工具，不要扩大到工具调用执行。张鹏这次只授权提示词适配和后续接口结构。
5. 音箱上已经安装了今早 X1 Path B 上的下行衰减修复，用来降低实时通话音量导致整机重启的风险。单位仓库 HEAD 还没有这份修复。参考副本在：
   C:\Users\zhangpeng\lx04-gain-ref\DoubaoSeeduplexNativeSession.java
   C:\Users\zhangpeng\lx04-gain-ref\WakeSpeechHelper.java
   C:\Users\zhangpeng\lx04-gain-ref\test_realtime_nabu_alignment.py
   改代码前先把这份衰减修复合进单位仓库的对应文件，保留 MAX_SAFE_DOWNLINK_GAIN、computeSafeDownlinkGain、scalePcm16InPlace，以及 WakeSpeechHelper 里已有的下行音量处理。不要用参考文件整文件覆盖后丢掉你后续的提示词改动；要合并。不要覆盖单位仓库里 9e87baf 已有的原生抢播抑制。

验证：
- 跑相关单测，至少覆盖：提示词会进入豆包 session.create 的 instructions；提示词来源是供应商无关配置；现有实时相关测试不回归；衰减修复仍在。
- 如果改了 Android 代码，构建 debug APK。不要安装到音箱，不要部署到 X1。提交和推送先不要做，留给审核。

完成后在日志末尾用中文写清：改了哪些文件、提示词默认内容、配置入口、豆包如何注入、为 Gemini Live 留了什么接口、是否合入衰减修复、测试命令和结果、APK 路径（如果构建了）、未做的事。
