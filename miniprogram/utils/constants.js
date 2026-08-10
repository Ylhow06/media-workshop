// 言影智剪 — 全局常量配置
module.exports = {
  // 后端接口地址（开发阶段用 VPS IP，上线后改域名）
  // BASE_URL: 'http://localhost:8000',

  // 真机测试内网地址
  // BASE_URL: 'http://10.44.235.204:8000',
  BASE_URL: 'http://192.168.5.72:8000',
  // 文件大小限制（字节）
  MAX_VIDEO_SIZE: 200 * 1024 * 1024,  // 200MB
  MAX_AUDIO_SIZE: 50 * 1024 * 1024,   // 50MB

  // 任务轮询
  POLL_INTERVAL: 3000,                 // 轮询间隔（毫秒）
  TASK_POLL_MAX_SECONDS: 300,          // 最大轮询时长（秒）

  // 分页
  PAGE_SIZE: 20,
};
