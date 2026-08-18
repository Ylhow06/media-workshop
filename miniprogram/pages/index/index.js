// pages/index/index.js
const app = getApp();
const constants = require('../../utils/constants');

Page({
  data: {
    filePath: '',
    fileName: '',
    fileSize: '',
    fileSizeBytes: 0,
    description: '',
    inputFocused: false,
    canSubmit: false,
    processing: false,
    taskId: '',
    status: '',        // pending/processing/success/failed/timeout
    statusText: '',
    resultInfo: '',
    errorMessage: '',
    tags: ['转成MP3', '裁剪前30秒', '添加文字水印', '慢放', '旋转90°', '加大音量', '压缩视频', '裁成16:9', '倒放'],
    pollTimer: null
  },

  chooseFile() {
    wx.showActionSheet({
      itemList: ['从相册选择', '从聊天记录选择'],
      success: (res) => {
        if (res.tapIndex === 0) {
          this.chooseFromAlbum();
        } else {
          this.chooseFromChat();
        }
      }
    });
  },

  chooseFromAlbum() {
    wx.chooseMedia({
      count: 1,
      mediaType: ['video', 'audio'],
      sourceType: ['album', 'camera'],
      success: (res) => {
        const file = res.tempFiles[0];
        this.handleFileSelected(file.tempFilePath, file.size, file.fileType === 'video');
      }
    });
  },

  chooseFromChat() {
    wx.chooseMessageFile({
      count: 1,
      type: 'all',
      success: (res) => {
        const file = res.tempFiles[0];
        const name = file.name || '';
        const isVideo = /\.(mp4|avi|mov|mkv|wmv|flv|webm)$/i.test(name);
        const isAudio = /\.(mp3|wav|aac|flac|ogg|wma|m4a)$/i.test(name);
        if (!isVideo && !isAudio) {
          wx.showToast({ title: '仅支持视频或音频文件', icon: 'none', duration: 2000 });
          return;
        }
        this.handleFileSelected(file.path, file.size, isVideo, name);
      }
    });
  },

  handleFileSelected(filePath, size, isVideo, overrideName) {
    const maxSize = isVideo ? constants.MAX_VIDEO_SIZE : constants.MAX_AUDIO_SIZE;
    const label = isVideo ? '视频' : '音频';
    const limit = isVideo ? '200MB' : '50MB';

    if (size > maxSize) {
      wx.showToast({ title: `${label}文件不能超过${limit}`, icon: 'none', duration: 2500 });
      return;
    }

    // 从聊天记录选择的文件需要提取文件名
    let fileName = overrideName || '未知文件';
    if (!overrideName && filePath) {
      const match = filePath.match(/[^\\/]+$/);
      if (match) fileName = match[0];
    }

    this.setData({
      filePath: filePath,
      fileName: fileName,
      fileSize: this.formatSize(size),
      fileSizeBytes: size,
    });
    this.checkCanSubmit();
  },

  onInputChange(e) {
    this.setData({ description: e.detail.value });
    this.checkCanSubmit();
  },

  selectTag(e) {
    this.setData({ description: e.currentTarget.dataset.tag || e.target.dataset.tag });
    this.checkCanSubmit();
  },

  checkCanSubmit() {
    this.setData({ canSubmit: !!this.data.filePath && !!this.data.description.trim() });
  },

  async submitTask() {
    this.setData({ processing: true, status: 'pending' });
    try {
      // 1. 上传文件
      const uploadRes = await this.uploadFile();
      // 2. 提交任务
      const taskRes = await app.request('/api/tasks', 'POST', {
        file_id: uploadRes.file_id,
        description: this.data.description,
        original_filename: this.data.fileName
      });
      this.setData({ taskId: taskRes.task_id, status: 'pending' });
      // 3. 开始轮询
      this.startPolling(taskRes.task_id);
    } catch (e) {
      this.setData({ processing: false, status: '' });
      wx.showToast({ title: e.detail || '提交失败', icon: 'none' });
    }
  },

  uploadFile() {
    return new Promise((resolve, reject) => {
      wx.uploadFile({
        url: app.globalData.baseUrl + '/api/upload',
        filePath: this.data.filePath,
        name: 'file',
        header: { 'Authorization': 'Bearer ' + app.globalData.token },
        success: (res) => {
          if (res.statusCode === 200) {
            resolve(JSON.parse(res.data));
          } else {
            reject(JSON.parse(res.data));
          }
        },
        fail: reject
      });
    });
  },

  startPolling(taskId) {
    const startTime = Date.now();
    this.setData({ status: 'processing' });
    this.pollTimer = setInterval(async () => {
      if ((Date.now() - startTime) / 1000 > constants.TASK_POLL_MAX_SECONDS) {
        clearInterval(this.pollTimer);
        this.setData({ processing: false, status: 'timeout', statusText: '处理可能超时，请到历史页面查看' });
        return;
      }
      try {
        const res = await app.request('/api/tasks/' + taskId);
        this.setData({ status: res.status, statusText: this.getStageText(res) });
        if (res.status === 'success') {
          clearInterval(this.pollTimer);
          this.setData({
            processing: false,
            resultInfo: `结果大小: ${this.formatSize(res.result_size)}`
          });
        }
        if (res.status === 'failed') {
          clearInterval(this.pollTimer);
          this.setData({ processing: false, errorMessage: res.error_message });
        }
      } catch (e) { /* 轮询失败不中断 */ }
    }, constants.POLL_INTERVAL);
  },

  getStageText(res) {
    const map = {
      pending: 'AI分析任务中',
      processing: res.operation_type ? '正在处理文件' : '生成处理参数',
      success: '处理完成',
      failed: '处理失败'
    };
    return map[res.status] || '处理中';
  },

  downloadResult() {
    if (!this.data.taskId) return;
    wx.showLoading({ title: '下载中...' });
    wx.downloadFile({
      url: app.globalData.baseUrl + '/api/download/' + this.data.taskId,
      header: { 'Authorization': 'Bearer ' + app.globalData.token },
      success: (res) => {
        wx.hideLoading();
        if (res.statusCode === 200) {
          wx.openDocument({
            filePath: res.tempFilePath,
            showMenu: true,
            success: () => {},
            fail: () => wx.showToast({ title: '打开文件失败', icon: 'none' }),
          });
        } else {
          wx.showToast({ title: '下载失败', icon: 'none' });
        }
      },
      fail: () => {
        wx.hideLoading();
        wx.showToast({ title: '下载失败，请检查网络', icon: 'none' });
      }
    });
  },

  retryTask() {
    this.setData({ taskId: '', status: '', errorMessage: '' });
    this.submitTask();
  },

  formatSize(bytes) {
    if (!bytes || bytes === 0) return '0 B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
  },

  onUnload() {
    if (this.pollTimer) clearInterval(this.pollTimer);
  }
});
