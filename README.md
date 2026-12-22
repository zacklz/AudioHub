<p align="center">
  <img src="./assets/icons/audiohub-icon-rounded.svg" width="96" height="96" alt="Audio Hub" />
</p>

<h1 align="center">Audio Hub · 音频资源下载中心</h1>

<p align="center">
  面向自托管 NAS 的多平台音频 / 有声书检索、合规防风控下载与自动化元数据整理控制台（<code>v0.3.0</code>）
</p>

---

## 核心特性

- **多平台资源检索与对比**：聚合喜马拉雅、QQ音乐、酷我三源检索与热门有声书榜单，支持多平台综合混排、源 Tab 筛选、按收听量/集数/评分/上架日期排序，以及作品简介查看与演播版本切换。
- **零刮削元数据与智能命名**：
  - 支持书目文件夹与单集命名预设（书名/演播顺序、序号格式、自定义模板）；
  - 自动清洗长标题营销后缀、单集重复书名与推广括号尾巴；
  - 下载即生成 `cover.jpg`、`description.txt`、`metadata.json`（兼容 Audiobookshelf / 道理鱼），并通过内置 `ffmpeg -c copy` 零重编码写入 ID3/MP4 音轨标签与内嵌封面流。
- **防风控调度与自动恢复**：
  - 稳健 / 标准 / 自定义限速档，单轮/日配额自动暂停并定时接力续下；
  - 默认同平台逐本排队防风控，支持二次警告确认后开启同平台多部并发；
  - 单集失败支持可选同演播跨源自动补下。
- **控制台与 Agent API**：
  - 首次启动自建账号与密码，支持 `Bearer` API Key + OpenAPI（`/docs`）供脚本与 AI Agent 调用；
  - 支持企业微信应用 / 企微机器人 / 通用 Webhook 推送与实时日志脱敏。

## 快速部署（Docker Compose）

镜像由 GitHub Actions 自动构建并发布至 GitHub Container Registry（支持 `linux/amd64` 与 `linux/arm64`）：

```yaml
services:
  AudioHub_main:
    container_name: AudioHub_main
    image: ghcr.io/zacklz/audiohub:latest
    ports:
      - "8120:8120"
    volumes:
      - ./config:/app/config
      - ./data:/app/data
      - /path/to/media:/media
    environment:
      - TZ=Asia/Shanghai
      - PUID=1000
      - PGID=10
      - UMASK=022
      - AUDIOHUB_CONFIG_DIR=/app/config
      - AUDIOHUB_DATA_DIR=/app/data
      - AUDIOHUB_MEDIA_ROOT=/media
    restart: unless-stopped
```

更新镜像：

```bash
docker compose pull && docker compose up -d
```

## 本地开发

```bash
# 后端测试
.venv/bin/pytest backend/tests -v

# 前端构建
cd frontend && npm ci && npm run build
```
