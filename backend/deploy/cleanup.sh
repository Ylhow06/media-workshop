#!/bin/bash
# cleanup.sh — 清理超过指定天数的上传和结果文件
# 用于 Docker 环境：docker exec media-fastapi /opt/cleanup.sh
# 或通过宿主机 cron 定时执行

UPLOAD_DIR="${UPLOAD_DIR:-/data/uploads}"
RESULT_DIR="${RESULT_DIR:-/data/results}"
MAX_AGE_DAYS="${MAX_AGE_DAYS:-7}"

echo "[$(date '+%Y-%m-%d %H:%M:%S')] 开始文件清理..."

if [ -d "$UPLOAD_DIR" ]; then
    deleted_uploads=$(find "$UPLOAD_DIR" -type f -mtime "+$MAX_AGE_DAYS" -delete -print | wc -l)
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 清理 $UPLOAD_DIR: 删除 ${deleted_uploads} 个文件"
else
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $UPLOAD_DIR 目录不存在，跳过"
fi

if [ -d "$RESULT_DIR" ]; then
    deleted_results=$(find "$RESULT_DIR" -type f -mtime "+$MAX_AGE_DAYS" -delete -print | wc -l)
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 清理 $RESULT_DIR: 删除 ${deleted_results} 个文件"
else
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $RESULT_DIR 目录不存在，跳过"
fi

echo "[$(date '+%Y-%m-%d %H:%M:%S')] 清理完成。"
