<p align="center">
  <img src="./assets/icons/audiohub-icon-rounded.svg" width="96" height="96" alt="Audio Hub" />
</p>

<h1 align="center">Audio Hub · 音频资源下载中心</h1>

<p align="center">
  自托管有声书与音频下载工具，适合部署在 NAS 上长期挂机使用（<code>v0.3.0</code>）
</p>

---

## 主要功能

- **多平台搜书与对比**：聚合喜马拉雅、QQ 音乐、酷我三源检索和热门榜单，支持按平台筛选、按播放量/集数/评分/上架时间排序，查看作品简介与切换演播版本。
- **元数据与文件整理**：支持自定义文件夹和单集命名格式，自动清理标题里的营销后缀与重复前缀；下载时同步生成 `cover.jpg`、`description.txt`、`metadata.json`（兼容 Audiobookshelf / 道理鱼），并用 `ffmpeg` 无损封入内嵌封面与音轨标签。
- **限速排队与断点续传**：内置稳健/标准/自定义限速档，单轮或日配额到达后自动暂停并定时接力；默认同平台逐本排队（可按需解锁多本并发），支持同演播跨源补漏和重启断点续传。
- **控制台与接口**：支持自建账号登录、白天/夜间模式、企业微信/Webhook 通知和日志脱敏，并提供 API Key 鉴权与 `/docs` 接口文档供脚本或 Agent 调用。

## Docker 部署

支持 `linux/amd64` 和 `linux/arm64`，Docker Compose 配置示例：

```yaml
services:
  audiohub:
    container_name: AudioHub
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
