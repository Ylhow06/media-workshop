FROM python:3.13-slim

# 系统依赖：FFmpeg + 清理工具
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 环境变量
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# 先安装依赖（利用 Docker 缓存层）
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 复制项目代码
COPY . .

# 创建存储目录
RUN mkdir -p /data/uploads /data/results

# 复制清理脚本
COPY deploy/cleanup.sh /opt/cleanup.sh
RUN chmod +x /opt/cleanup.sh

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
