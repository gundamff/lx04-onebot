# AstrBot 伴随插件已独立拆仓

`astrbot-companion` 不再在 `lx04-onebot` 仓库内保留第二份副本，已独立拆分至：

- **[https://github.com/gundamff/lx04-astrbot-plugin](https://github.com/gundamff/lx04-astrbot-plugin)**

## 使用方式

1. **安装到 AstrBot**：克隆 `https://github.com/gundamff/lx04-astrbot-plugin` 到 AstrBot 的 `data/plugins/` 目录并重载插件，详见该仓库 README。
2. **由 `lx04-onebot` 宿主按路径加载（可选 PC 联调）**：将独立仓库检出到本地目录（例如 `../lx04-astrbot-plugin`）后，使用 `lx04_onebot.plugins.load_plugin_adapter_from_dir("../lx04-astrbot-plugin")` 加载，无需在本目录复制代码。
