// pages/help/help.js
Page({
  data: {
    expandedFaq: null,
    faqs: [
      {
        q: 'API Key是什么？怎么获取？',
        a: 'API Key 是 DeepSeek 的访问凭证。请前往 platform.deepseek.com 注册并创建 API Key，然后在"我的"页面填入即可。'
      },
      {
        q: '支持哪些文件格式和操作？',
        a: '视频支持 MP4、AVI、MOV、MKV 等格式；音频支持 MP3、WAV、AAC、FLAC 等格式。支持 11 种操作：格式转换、裁剪、分辨率调整、提取音频、添加水印、调速、旋转/翻转、调音量、压缩、裁剪画面、倒放。'
      },
      {
        q: '文件大小有限制吗？',
        a: '视频文件最大 200MB，音频文件最大 50MB。过大文件建议先压缩后再上传。'
      },
      {
        q: '倒放长视频/音频为什么失败？',
        a: '倒放需要将整段媒体缓存在内存中处理，暂不支持超过 1 分钟的文件。请先用"裁剪"功能截取更短的片段后再倒放。'
      },
      {
        q: '处理失败怎么办？',
        a: '可能是文件格式不支持、任务描述不够清晰或AI服务暂时不可用。请检查文件格式，用更简单的语言描述任务后重试。'
      },
      {
        q: '我的文件安全吗？',
        a: '原始文件处理完成后立即删除，结果文件保留30分钟后自动删除。API Key 经过加密存储，不会泄露给第三方。'
      }
    ]
  },

  toggleFaq(e) {
    const idx = e.currentTarget.dataset.index;
    this.setData({ expandedFaq: this.data.expandedFaq === idx ? null : idx });
  }
});
