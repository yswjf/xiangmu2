# 基础镜像可通过构建参数替换（国内网络建议用镜像源前缀）
ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE}

ENV PYTHONUTF8=1 \
    PYTHONIOENCODING=utf-8 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

WORKDIR /app/backend

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# 应用代码、合成数据与前端
COPY backend/ ./
COPY data/ /app/data/
COPY web/ /app/web/

RUN mkdir -p /app/reports /app/runtime

ENV DATA_DIR=/app/data \
    REPORTS_DIR=/app/reports \
    WEB_DIR=/app/web \
    RUNTIME_DIR=/app/runtime \
    SQLITE_PATH=/app/runtime/logi_dispatch.db

EXPOSE 8000

HEALTHCHECK --interval=20s --timeout=5s --retries=5 --start-period=10s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health')"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
