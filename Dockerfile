ARG NODE_IMAGE=node:20-alpine
ARG PYTHON_IMAGE=python:3.12-slim
ARG FFMPEG_IMAGE=mwader/static-ffmpeg:7.1

# Stage 1: Frontend assets (reuse prebuilt frontend/dist if present, else build with Vite)
FROM ${NODE_IMAGE} AS frontend-builder
ARG NPM_REGISTRY=https://registry.npmmirror.com
WORKDIR /build
COPY frontend/ ./frontend/
RUN mkdir -p /out && \
    if [ -f ./frontend/dist/index.html ]; then \
      cp -r ./frontend/dist/* /out/; \
    elif [ -f ./frontend/package.json ]; then \
      cd ./frontend && npm install --registry="${NPM_REGISTRY}" --no-audit --no-fund && npm run build && cp -r dist/* /out/; \
    else \
      printf '%s\n' '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>Audio Hub</title></head><body><h1>Audio Hub</h1><a href="/docs">/docs</a></body></html>' > /out/index.html; \
    fi

# Stage 2: Static ffmpeg / ffprobe (no Debian X11/GUI bloat)
FROM ${FFMPEG_IMAGE} AS ffmpeg-bin

# Stage 3: Runtime image (Python 3.12 + static ffmpeg/ffprobe, <350MB)
FROM ${PYTHON_IMAGE}
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    PUID=1000 \
    PGID=10 \
    UMASK=022 \
    AUDIOHUB_CONFIG_DIR=/app/config \
    AUDIOHUB_DATA_DIR=/app/data \
    AUDIOHUB_MEDIA_ROOT=/media

COPY --from=ffmpeg-bin /ffmpeg /ffprobe /usr/local/bin/

RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

WORKDIR /app
COPY backend/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -i "${PIP_INDEX_URL}" -r /app/requirements.txt

ARG AUDIOHUB_COMMIT=""
ARG AUDIOHUB_BUILD_TIME=""
ENV AUDIOHUB_COMMIT=${AUDIOHUB_COMMIT} \
    AUDIOHUB_BUILD_TIME=${AUDIOHUB_BUILD_TIME}

COPY backend/app /app/app
COPY --from=frontend-builder /out /app/static
COPY deploy/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod -R a+rX /app/app /app/static && chmod +x /usr/local/bin/entrypoint.sh

EXPOSE 8120
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8120"]
