# 后端镜像：单进程 uvicorn（AGENTS.md §2.1）
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000

WORKDIR /app

# 先装依赖，利用层缓存（构建上下文是仓库根，依赖清单在根目录）
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/app ./app

# 数据目录挂载点
RUN mkdir -p /app/data
VOLUME ["/app/data"]

EXPOSE 8000

# 必须单进程：SQLite 单写者 + 进程内缓存
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
