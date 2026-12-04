# quota-status-board

本机额度/编码状态采集桥接（额外能力，不属于基础设置）。

## PC 用法

1. 复制 [`config/status.sources.example.toml`](../../config/status.sources.example.toml) → `config/status.sources.local.toml`
2. 按需让本机脚本写出 `config/feeds/*.local.json`（已被 `config/*.local.json` 忽略），或配置 HTTP hook（Bearer 只放 `secrets.local.json`）
3. 运行：

```bash
PYTHONPATH=src python3 -m lx04_onebot --collect-status
```

4. 启动 Web：`python3 -m lx04_onebot --serve`，打开 `/status`。存在 `config/status.local.json` 时优先加载；否则回落 `status.sample.json`。

## 红线

- 不把 Token/Cookie 写入仓库或前端
- 源缺失时标记 `status=unavailable` 与 `used/limit=0`，**不会**回填 sample 里的示例数字
- LX04 WebView 实机轮播验证仍属 M2 实机项
