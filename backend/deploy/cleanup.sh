#!/bin/bash
# cleanup.sh — 兜底清理，删除超过 60 分钟的上传和结果文件
# 正常流程由 arq 延迟任务负责（原始文件立即删除，结果文件 30 分钟后删除）
# 此脚本仅作安全网，防止 arq 任务遗漏

UPLOAD_DIR="${UPLOAD_DIR:-/data/uploads}"
RESULT_DIR="${RESULT_DIR:-/data/results}"
MAX_AGE_MINUTES="${MAX_AGE_MINUTES:-60}"

echo "[$(date '+%Y-%m-%d %H:%M:%S')] 开始兜底文件清理..."

if [ -d "$UPLOAD_DIR" ]; then
    deleted_uploads=$(find "$UPLOAD_DIR" -type f -mmin "+$MAX_AGE_MINUTES" -delete -print | wc -l)
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 清理 $UPLOAD_DIR: 删除 ${deleted_uploads} 个文件"
else
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $UPLOAD_DIR 目录不存在，跳过"
fi

if [ -d "$RESULT_DIR" ]; then
    deleted_results=$(find "$RESULT_DIR" -type f -mmin "+$MAX_AGE_MINUTES" -delete -print | wc -l)
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] 清理 $RESULT_DIR: 删除 ${deleted_results} 个文件"
else
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $RESULT_DIR 目录不存在，跳过"
fi

echo "[$(date '+%Y-%m-%d %H:%M:%S')] 清理完成。"
