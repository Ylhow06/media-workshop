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
        q: 'Agnes 免费模型和 DeepSeek 有什么区别？',
        a: 'Agnes 2.5 Flash 是平台免费提供的 AI 模型，无需配置 API Key 即可使用（有使用额度限制，以平台配置为准）。DeepSeek 需你自备 API Key，使用你自己的账户配额、无平台限制。两者功能等价，均支持全部 11 种操作。'
      },
      {
        q: '为什么我无法使用 AI 服务？',
        a: '未配置 DeepSeek API Key 且平台免费模型未开启时，AI 服务不可用。请在"我的"页面配置 DeepSeek API Key，或联系管理员开通免费模型。'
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
