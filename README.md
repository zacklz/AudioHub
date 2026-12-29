<p align="center">
  <img src="./assets/icons/audiohub-icon-rounded.svg" width="96" height="96" alt="Audio Hub" />
</p>

<h1 align="center">Audio Hub · 音频资源下载中心</h1>

<p align="center">
  自托管有声书下载与追更工具，适合部署在 NAS 上长期挂机使用（<code>v0.4.0</code>）
</p>

---

## 为什么做这个工具（使用逻辑）

很多朋友部署前会问：**既然下载付费有声书还是需要平台会员，那为什么还要用 AudioHub？**

AudioHub **不是破解工具**，它的核心使用逻辑是 **「会员期本地留存 + 连载自动追更」**：

1. **趁会员有效期内，把闲置的每日下载额度变成自己的本地书库**
   平时有会员时你大可以直接在官方 App 里听，但把账号扫码托管在 NAS 上后，可以在后台按防风控节奏自动下载心仪的作品和「热门连载」，充分利用会员期内的每日额度，不至于空置浪费。
2. **会员到期后，依然可以在本地继续听**
   下载到本地的有声书会自动整理命名、生成封面和简介（`cover.jpg` / `description.txt` / `metadata.json`）并写入音频标签，直接接入 Audiobookshelf / 道理鱼等自建播放器。即使以后不再续费、或者平台下架作品，本地书库依然完整可听、无广告。
3. **无会员同样可用的能力**
   全网搜书、热门榜单、免费专辑（含免登录源），以及把本地其他途径获取的音频（支持 `.mp3`/`.m4a`/`.flac`/`.wma`/`.flv` 等）统一联网刮削、重命名整理与转码 MP3，均不依赖会员。

---

## 主要功能

- **多平台搜书与对比**：聚合喜马拉雅、QQ 音乐、酷我三源检索和热门榜单，支持按平台筛选、按播放量/集数/评分/上架时间排序，查看作品简介与切换演播版本。
- **元数据与文件管理**：支持自定义文件夹和单集命名格式，自动清理标题里的营销后缀与重复前缀；支持扫描本地目录进行联网刮削、硬链接 / 移动 / 复制 / 原地覆盖整理及可选后台转码 MP3（支持 `.mp3`/`.m4a`/`.flac`/`.wma`/`.flv` 等格式），同步生成 `cover.jpg`、`description.txt`、`metadata.json`（兼容 Audiobookshelf / 道理鱼）。
- **书库追更与限速排队**：支持连载自动追更、Audiobookshelf 章节追加，以及账号健康自动定时监测与会员信息展示；内置稳健/标准/极速限速档、断点续传与同演播跨源补漏。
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
      - AUDIOHUB_MEDIA_ROOT=/media
      # 可选：自定义下载与听书目录（默认 ${AUDIOHUB_MEDIA_ROOT}/听书）
      # - AUDIOHUB_LIBRARY_DIR=/media/audiobooks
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
