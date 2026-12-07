# Desktop-Pet Character Animation Assets Attribution & License

## Source & License

- **Upstream project**: [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) (v0.4.0)
- **Character assets**: Default character animations from `dsh-pet` v0.4.0 (大肥鱼社区二创)
- **Asset license**: **CC BY-NC-SA 4.0** (Creative Commons Attribution-NonCommercial-ShareAlike 4.0 International, <https://creativecommons.org/licenses/by-nc-sa/4.0/>)
  - **Attribution (BY)**: Credit [PC2005-cloud/dsh-pet](https://github.com/PC2005-cloud/dsh-pet) and the 大肥鱼社区二创 default character assets in public distribution/display.
  - **NonCommercial (NC)**: Commercial use of these character assets is prohibited.
  - **ShareAlike (SA)**: Adaptations or redistributed derivatives of these assets must be shared under the same CC BY-NC-SA 4.0 license.
- **Upstream code note**: `dsh-pet` source code is MIT-licensed and is **not** copied or vendored into `lx04-onebot`. Only the small 12-clip `.webm` subset listed below is included for the optional self-hosted PhoneBox pet page (`laoai-dsh-pet`).

## Included Subset (12 clips, 5,004,519 bytes total)

This directory contains **only** the following 12 `.webm` clips (not the full upstream pack):

| Role | Filename | Size (bytes) |
| :--- | :--- | ---: |
| `idle` (loop) | `webm/待机呼吸休闲.webm` | 441,437 |
| `listening` / wake / waiting (loop) | `webm/工作状态-原地踱步张望.webm` | 471,725 |
| `thinking` / `synthesizing` (loop) | `webm/工作状态-思考冒泡.webm` | 408,849 |
| `speaking` (loop) | `webm/工作状态-雀跃庆祝.webm` | 488,024 |
| `error` (loop) | `webm/工作状态-垂头叹气冒汗.webm` | 198,937 |
| click / poke pool | `webm/点击回应-开心跃动.webm` | 538,110 |
| click / poke pool | `webm/点击回应-挠痒咯咯笑.webm` | 425,393 |
| click / poke pool | `webm/点击回应-害羞惊讶.webm` | 538,281 |
| click / poke pool | `webm/点击回应-傲娇生气.webm` | 392,336 |
| click / poke pool | `webm/点击回应-元气挥手.webm` | 421,669 |
| click / poke pool | `webm/被吓一跳.webm` | 282,771 |
| click / poke pool | `webm/超大伸懒腰.webm` | 396,987 |

## WebView Compatibility Fallback Note

These clips are `.webm` videos with alpha transparency. If a target WebView does not decode transparent `.webm` cleanly or asset playback fails, the self-hosted pet page automatically falls back to a lightweight CSS orb placeholder that still reflects `idle` / `listening` / `thinking` / `speaking` / `error` states and local tap squash feedback.
