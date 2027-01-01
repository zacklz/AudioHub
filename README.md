<p align="center">
  <img src="./assets/icons/audiohub-icon-rounded.svg" width="96" height="96" alt="Audio Hub" />
</p>

<h1 align="center">Audio Hub</h1>

<p align="center">
  自托管有声书归档、元数据整理与追更管理工具，适合部署在 NAS 配合 Audiobookshelf 等本地播放器使用（<code>v0.5.2</code>）
</p>

---

## 简介

Audio Hub 面向习惯自建有声书库的 NAS 用户：

- **个人账号归档**：使用本人合法授权的平台账号扫码登录，将有权限收听的有声书与连载按温和频率离线归档至本地书库，方便离线播放与长期保存。
- **开箱即用整理**：自动清洗文件名、补全封面与简介（`cover.jpg` / `description.txt` / `metadata.json`）并写入音频标签，免去重复刮削。
- **独立文件管理**：不登录任何平台账号也可单独使用本地目录刮削、硬链接 / 移动 / 复制整理及后台转码 MP3。

## 主要功能

- **多源检索与榜单**：支持多平台检索、热门榜单浏览、演播版本对比与简介查看。
- **书库体检**：在「书库追更」中核对单本或当前列表。根据本地清单检查缺集、重复、顺序、文件大小和过短时长。体检不会修改文件或启动下载。没有清单时按各分卷目录检查音频大小和文件编号，只提示编号之间的疑似缺口。
- **修复预览**：在体检结果旁查看异常集号、连续未完成区间和处理建议。名称只差隐藏字符或 Unicode 编码形式时，仅在候选唯一且文件大小与清单一致时认作匹配。可展开对照原名与实际文件名。预览不改清单、文件或下载队列。
- **目录比对与补集**　打开「修复预览」后，可按需读取原平台目录。已绑定的书核对章节标识与编号。本地书可临时查找演播版本，不改变绑定。无清单时须至少两条标题吻合、同编号标题匹配率达到 95%，且缺口两侧都吻合。分卷、重号或无法识别的文件会阻止自动判断。编号可能包含片花和预告，选择时请核对标题。
- **试听和确认**　可试听书目根目录下能唯一定位的短音频或大小异常的音频。勾选 1–100 条缺集并确认后，才会创建补集任务。任务使用原有平台权限和限速，重新核对后只写入所选缺集，不覆盖已有音频。原有清单只更新成功的条目，无清单时不新建。文件系统需支持同目录硬链接。新上线的章节仍通过追更获取。
- **书库追更与同步**：支持连载定时追更、Audiobookshelf 章节追加，以及账号状态定时巡检与消息推送。
- **文件管理与转码**：支持自定义目录/集名模板、本地文件联网刮削、硬链接 / 移动 / 复制 / 原地覆盖整理，及非 MP3（如 `.m4a`/`.flac`/`.wma`/`.flv`）后台转码。
- **后台与接口**：支持自建账号登录、明暗主题切换、企业微信 / Webhook 通知、日志脱敏与 API Key 接口调用（`/docs`）。

## Docker 部署

支持 `linux/amd64` 和 `linux/arm64`，Docker Compose 示例：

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
      # 可选：自定义听书目录（默认 ${AUDIOHUB_MEDIA_ROOT}/听书）
      # - AUDIOHUB_LIBRARY_DIR=/media/audiobooks
    restart: unless-stopped
```

更新镜像：

```bash
docker compose pull && docker compose up -d
```

## 本地开发

```bash
# 先构建前端，后端测试会检查页面路由
(cd frontend && npm ci && npm run build)
.venv/bin/pytest backend/tests -v
```

## 免责声明

- 本项目仅供个人技术学习、研究及对**本人已合法获得授权内容**的个人离线归档与元数据整理使用。
- 本项目不包含任何绕过付费、破解加密或规避版权保护的机制，不存储、不提供也不分发任何音频资源。
- 使用者须严格遵守相关音频平台的用户协议及所在国家/地区的法律法规，严禁将本项目用于商业用途、二次传播或任何侵犯第三方合法权益的行为；因不当使用产生的一切法律责任由使用者自行承担。
- 如项目内容涉及任何权益问题，请通过 Issue 联系，将在核实后第一时间处理。
