// 言影智剪 — 全局常量配置
// 复制此文件为 constants.js 并修改为你自己的配置
module.exports = {
  // 后端接口地址
  BASE_URL: 'http://localhost:8000',

  // 文件大小限制（字节）
  MAX_VIDEO_SIZE: 200 * 1024 * 1024,  // 200MB
  MAX_AUDIO_SIZE: 50 * 1024 * 1024,   // 50MB

  // 任务轮询
  POLL_INTERVAL: 3000,                 // 轮询间隔（毫秒）
  TASK_POLL_MAX_SECONDS: 300,          // 最大轮询时长（秒）

  // 分页
  PAGE_SIZE: 20,

  // v1.2.2：首页示例标签（精选 + 分类分组）
  FEATURED_TAGS: ['转成MP3', '合并视频', '视频增强', '音频降噪'],
  TAG_GROUPS: [
    { name: '格式',   tags: ['转成MP3', '转成MP4'] },
    { name: '画面',   tags: ['视频增强', '画面降噪', '裁剪前30秒', '旋转90°', '压缩视频'] },
    { name: '音频',   tags: ['音频降噪', '变调', '慢放', '混音'] },
    { name: '多文件', tags: ['合并视频', '拼接音频', '换背景音乐', '加配音', '去掉原声', '加图片水印'] },
    { name: '字幕',   tags: ['烧录字幕'] },
  ]
};
