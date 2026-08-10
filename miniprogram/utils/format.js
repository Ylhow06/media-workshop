/** 格式化文件大小：bytes → KB / MB */
function formatSize(bytes) {
  if (!bytes || bytes === 0) return '0 B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}

/** 将 Markdown 转为 HTML（覆盖协议常用语法：标题、加粗、列表、分隔线、段内换行） */
function markdownToHtml(md) {
  if (!md) return '';
  let html = md;

  // 转义 HTML 特殊字符（防止注入）
  html = html.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

  // 按双换行分割为块
  const blocks = html.split(/\n\n+/);
  const result = [];

  for (let block of blocks) {
    block = block.trim();
    if (!block) continue;

    // 分隔线
    if (/^[-*_]{3,}$/.test(block)) {
      result.push('<hr style="border:none;border-top:1px solid #eee;margin:24rpx 0;"/>');
      continue;
    }

    // 标题 (必须在列表之前，避免 `- ` 被误判)
    if (/^### (.+)$/m.test(block)) {
      const text = block.replace(/^### /, '').trim();
      result.push(`<h3 style="font-size:30rpx;font-weight:700;color:#1a1a1a;margin:24rpx 0 12rpx;">${inline(text)}</h3>`);
      continue;
    }
    if (/^## (.+)$/m.test(block)) {
      const text = block.replace(/^## /, '').trim();
      result.push(`<h2 style="font-size:32rpx;font-weight:700;color:#1a1a1a;margin:28rpx 0 14rpx;">${inline(text)}</h2>`);
      continue;
    }
    if (/^# (.+)$/m.test(block)) {
      const text = block.replace(/^# /, '').trim();
      result.push(`<h1 style="font-size:36rpx;font-weight:700;color:#1a1a1a;margin:32rpx 0 16rpx;">${inline(text)}</h1>`);
      continue;
    }

    // 无序列表（连续 `- ` 开头的行）
    if (/^- /.test(block)) {
      const items = block.split('\n').filter(l => /^- /.test(l)).map(l => `<li style="font-size:28rpx;color:#333;line-height:1.8;margin-bottom:6rpx;">${inline(l.replace(/^- /, '').trim())}</li>`);
      result.push(`<ul style="padding-left:32rpx;margin:12rpx 0;">${items.join('')}</ul>`);
      continue;
    }

    // 有序列表（连续 `N. ` 开头的行）
    if (/^\d+\.\s/.test(block)) {
      const items = block.split('\n').filter(l => /^\d+\.\s/.test(l)).map(l => `<li style="font-size:28rpx;color:#333;line-height:1.8;margin-bottom:6rpx;">${inline(l.replace(/^\d+\.\s/, '').trim())}</li>`);
      result.push(`<ol style="padding-left:32rpx;margin:12rpx 0;">${items.join('')}</ol>`);
      continue;
    }

    // 普通段落
    const lines = block.split('\n').map(l => inline(l.trim())).join('<br/>');
    result.push(`<p style="font-size:28rpx;color:#333;line-height:1.8;margin:12rpx 0;">${lines}</p>`);
  }

  return result.join('');
}

/** 将 UTC ISO 时间字符串转为北京时间 yyyy-MM-dd HH:mm:ss */
function formatTime(isoString) {
  if (!isoString) return '';
  // 判断是否已带时区信息（+00:00、Z 等）
  const hasTz = /[Z+\-]\d{2}:\d{2}$/.test(isoString) || isoString.endsWith('Z');
  // 无时区的裸字符串视为 UTC，补上 +00:00 避免 JS 误当成本地时间
  const d = hasTz ? new Date(isoString) : new Date(isoString + '+00:00');
  if (isNaN(d.getTime())) return isoString;
  const pad = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** 行内样式：加粗、内联代码 */
function inline(text) {
  // 加粗 **text**
  text = text.replace(/\*\*(.+?)\*\*/g, '<strong style="font-weight:700;">$1</strong>');
  // 内联代码 `code`（恢复转义的反引号）
  text = text.replace(/`(.+?)`/g, '<code style="background:#f5f5f5;padding:2rpx 8rpx;border-radius:4rpx;font-family:monospace;font-size:26rpx;">$1</code>');
  return text;
}

module.exports = { formatSize, formatTime, markdownToHtml };
