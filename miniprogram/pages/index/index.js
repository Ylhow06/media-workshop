// pages/index/index.js
const app = getApp();
const constants = require('../../utils/constants');
const { showDownloadActions, previewResult } = require('../../utils/download');

let fileSeq = 0; // 生成唯一 id，避免 wx:key 冲突

Page({
  data: {
    files: [],            // [{ id, path, name, size, kind }]
    description: '',
    inputFocused: false,
    canSubmit: false,
    processing: false,
    taskId: '',
    status: '',           // pending/processing/success/failed/timeout
    statusText: '',
    resultInfo: '',
    resultExt: '',
    errorMessage: '',
    tags: ['转成MP3', '合并视频', '换背景音乐', '裁剪前30秒', '拼接音频', '加图片水印', '慢放', '混音', '旋转90°', '压缩视频'],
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
      count: 9,                                    // 最多 9 个
      mediaType: ['video', 'audio', 'image'],      // 支持图片（水印用）
      sourceType: ['album', 'camera'],
      success: (res) => {
        res.tempFiles.forEach((f) => {
          const kind = f.fileType === 'video' ? 'video' : (f.fileType === 'image' ? 'image' : 'audio');
          this.addFile(f.tempFilePath, f.size, kind);
        });
      }
    });
  },

  chooseFromChat() {
    wx.chooseMessageFile({
      count: 9,
      type: 'all',
      success: (res) => {
        res.tempFiles.forEach((file) => {
          const name = file.name || '';
          let kind = '';
          if (/\.(mp4|avi|mov|mkv|wmv|flv|webm)$/i.test(name)) kind = 'video';
          else if (/\.(mp3|wav|aac|flac|ogg|wma|m4a)$/i.test(name)) kind = 'audio';
          else if (/\.(png|jpg|jpeg|webp)$/i.test(name)) kind = 'image';
          if (!kind) {
            wx.showToast({ title: '仅支持音视频或图片文件', icon: 'none', duration: 2000 });
            return;
          }
          this.addFile(file.path, file.size, kind, name);
        });
      }
    });
  },

  addFile(path, size, kind, overrideName) {
    const max = kind === 'video' ? constants.MAX_VIDEO_SIZE
              : kind === 'image' ? constants.MAX_IMAGE_SIZE : constants.MAX_AUDIO_SIZE;
    const limitLabel = kind === 'video' ? '200MB' : (kind === 'image' ? '10MB' : '50MB');
    const label = kind === 'video' ? '视频' : (kind === 'image' ? '图片' : '音频');

    if (size > max) {
      wx.showToast({ title: `${label}文件不能超过${limitLabel}`, icon: 'none', duration: 2500 });
      return;
    }

    // 从聊天记录选择的文件需要提取文件名
    let name = overrideName || path.split(/[\\/]/).pop() || '未知文件';

    const files = [...this.data.files, { id: ++fileSeq, path, name, size, kind }];
    this.setData({ files });
    this.checkCanSubmit();
  },

  removeFile(e) {
    const id = e.currentTarget.dataset.id;
    const files = this.data.files.filter(f => f.id !== id);
    this.setData({ files });
    this.checkCanSubmit();
  },

  moveFile(e) {
    const { id, dir } = e.currentTarget.dataset;
    const index = this.data.files.findIndex(f => f.id === id);
    if (index < 0) return;
    const target = index + Number(dir);
    if (target < 0 || target >= this.data.files.length) return;
    const files = [...this.data.files];
    [files[index], files[target]] = [files[target], files[index]];
    this.setData({ files });  // 合并/拼接顺序 = 数组顺序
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
    this.setData({ canSubmit: this.data.files.length > 0 && !!this.data.description.trim() });
  },

  async submitTask() {
    this.setData({ processing: true, status: 'pending' });
    const uploadedIds = [];   // 本次已成功上传的 file_id
    let taskCreated = false;
    try {
      // 1. 串行循环上传所有文件，拿 file_ids（顺序 = 数组顺序 = 合并顺序）
      for (const f of this.data.files) {
        const uploadRes = await this.uploadFile(f.path);
        uploadedIds.push(uploadRes.file_id);
      }
      // 2. 提交任务（file_ids 数组）
      const taskRes = await app.request('/api/tasks', 'POST', {
        file_ids: uploadedIds,
        description: this.data.description,
        original_filename: this.data.files[0].name
      });
      taskCreated = true;    // 任务已创建，文件由 process_task 统一清理
      this.setData({ taskId: taskRes.task_id, status: 'pending' });
      // 3. 开始轮询
      this.startPolling(taskRes.task_id);
    } catch (e) {
      // 任务未创建成功：清理已上传但未使用的文件，避免孤儿文件
      if (!taskCreated && uploadedIds.length > 0) {
        await this.cleanupUploadedFiles(uploadedIds);
      }
      this.setData({ processing: false, status: '' });
      wx.showToast({ title: (e && e.detail) || '提交失败', icon: 'none' });
    }
  },

  /** 删除已上传但任务未创建的文件（逐个忽略失败） */
  cleanupUploadedFiles(fileIds) {
    return Promise.all(fileIds.map((fid) =>
      app.request('/api/upload/' + fid, 'DELETE')
        .catch(() => { /* 忽略单个删除失败，兜底 cleanup 会处理 */ })
    ));
  },

  uploadFile(filePath) {
    return new Promise((resolve, reject) => {
      wx.uploadFile({
        url: app.globalData.baseUrl + '/api/upload',
        filePath: filePath,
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
            resultInfo: `结果大小: ${this.formatSize(res.result_size)}`,
            resultExt: res.result_ext || ''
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

  previewFile() {
    if (!this.data.taskId) return;
    wx.showLoading({ title: '下载中...' });
    previewResult(this.data.taskId, app.globalData.token, app.globalData.baseUrl)
      .then(() => wx.hideLoading())
      .catch((msg) => {
        wx.hideLoading();
        wx.showToast({ title: msg || '预览失败', icon: 'none' });
      });
  },

  downloadResult() {
    if (!this.data.taskId) return;
    showDownloadActions({
      taskId: this.data.taskId,
      token: app.globalData.token,
      baseUrl: app.globalData.baseUrl,
      resultExt: this.data.resultExt,
      originalFilename: (this.data.files[0] && this.data.files[0].name) || 'result',
    });
  },

  retryTask() {
    this.setData({ taskId: '', status: '', resultExt: '', errorMessage: '' });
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
