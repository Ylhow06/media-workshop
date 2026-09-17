// pages/history/history.js
const app = getApp();
const { formatSize, formatTime } = require('../../utils/format');
const { showDownloadActions, previewResult, isAudioExt, buildAudioPreviewUrl, removeCachedResult } = require('../../utils/download');

Page({
  data: {
    filter: 'all',
    tasks: [],
    page: 1,
    pageSize: 20,
    hasMore: true,
    loading: false,
    expandedId: null
  },

  onShow() { this.loadTasks(true); },

  /** 页面隐藏时收回展开的记录，防止切回时展开数据不全（详情为异步加载，列表刷新后会丢失） */
  onHide() {
    this.setData({ expandedId: null });
  },

  onPullDownRefresh() { this.loadTasks(true).then(() => wx.stopPullDownRefresh()); },
  onReachBottom() { if (this.data.hasMore && !this.data.loading) this.loadTasks(); },

  setFilter(e) {
    this.setData({ filter: e.currentTarget.dataset.filter, expandedId: null });
    this.loadTasks(true);
  },

  async loadTasks(reset = false) {
    if (this.data.loading) return;
    this.setData({ loading: true });
    if (reset) { this.setData({ page: 1, tasks: [], expandedId: null }); }
    try {
      const res = await app.request(
        `/api/tasks?filter=${this.data.filter}&page=${this.data.page}&page_size=${this.data.pageSize}`
      );
      const items = res.items.map(t => ({
        ...t,
        fileSizeText: formatSize(t.file_size),
        resultSizeText: t.result_size ? formatSize(t.result_size) : '',
        createdAtText: formatTime(t.created_at),
      }));
      this.setData({
        tasks: reset ? items : [...this.data.tasks, ...items],
        hasMore: res.items.length === this.data.pageSize,
        page: this.data.page + 1
      });
    } catch (e) { /* ignore */ }
    finally { this.setData({ loading: false }); }
  },

  loadMore() {
    if (this.data.hasMore && !this.data.loading) {
      this.loadTasks();
    }
  },

  goHome() {
    wx.switchTab({ url: '/pages/index/index' });
  },

  toggleDetail(e) {
    const id = e.currentTarget.dataset.id;
    const isExpanding = this.data.expandedId !== id;
    this.setData({ expandedId: isExpanding ? id : null });
    if (isExpanding) {
      this.loadTaskDetail(id);
    }
  },

  async loadTaskDetail(taskId) {
    try {
      const detail = await app.request('/api/tasks/' + taskId);
      // 预计算输入文件的格式化大小和类型标签（WXML 无法直接调用 formatSize）
      const files = (detail.files || []).map(f => ({
        ...f,
        sizeText: formatSize(f.file_size),
        kindLabel: f.kind === 'video' ? '视频' : (f.kind === 'audio' ? '音频' : '图片'),
      }));
      // 所有输入文件大小总和
      const totalSize = (files || []).reduce((sum, f) => sum + (f.file_size || 0), 0);
      // v1.3：多步任务步骤进度（仅 processing 且多步时展示）
      let stepText = '';
      if (detail.status === 'processing' && detail.total_steps && detail.total_steps > 1) {
        stepText = '正在处理第 ' + (detail.current_step || 1) + ' / ' + detail.total_steps + ' 步';
      }
      // 长 FFmpeg 命令折叠：命令过多/过长时默认只展示前两行，并提供"展开全文"
      const { cmdCollapsible, cmdPreview } = this._buildCmdPreview(detail.ffmpeg_command || '');
      const tasks = this.data.tasks.map(t => {
        if (t.task_id === taskId) {
          return {
            ...t,
            _detail: {
              ...detail, files, totalSizeText: formatSize(totalSize), stepText,
              cmdExpanded: false, cmdCollapsible, cmdPreview,
            },
          };
        }
        return t;
      });
      this.setData({ tasks });
    } catch (e) { /* ignore */ }
  },

  // 计算 FFmpeg 命令折叠状态：超过 2 行或单行超长（>200 字符）才折叠
  _buildCmdPreview(rawCmd) {
    if (!rawCmd) return { cmdCollapsible: false, cmdPreview: '' };
    const MAX_LINES = 2;
    const MAX_CHARS = 200;
    const lines = rawCmd.split('\n').filter(Boolean);
    const needByLines = lines.length > MAX_LINES;
    const needByChars = !needByLines && rawCmd.length > MAX_CHARS;
    if (!needByLines && !needByChars) {
      return { cmdCollapsible: false, cmdPreview: rawCmd };
    }
    let preview = rawCmd;
    if (needByLines) {
      preview = lines.slice(0, MAX_LINES).join('\n');
    }
    if (preview.length > MAX_CHARS) {
      preview = preview.slice(0, MAX_CHARS);
    }
    preview += '\n…';
    return { cmdCollapsible: true, cmdPreview: preview };
  },

  // 展开/收起 FFmpeg 命令
  toggleCmd(e) {
    const taskId = e.currentTarget.dataset.id;
    const tasks = this.data.tasks.map(t => {
      if (t.task_id === taskId && t._detail) {
        return { ...t, _detail: { ...t._detail, cmdExpanded: !t._detail.cmdExpanded } };
      }
      return t;
    });
    this.setData({ tasks });
  },

  previewFile(e) {
    const taskId = e.currentTarget.dataset.id;
    const task = this.data.tasks.find(t => t.task_id === taskId);
    if (!task) return;
    // 音频走独立播放页（innerAudioContext 无界面，需自带播放器）
    if (isAudioExt(task.result_ext)) {
      wx.navigateTo({ url: buildAudioPreviewUrl(taskId, task.result_ext) });
      return;
    }
    wx.showLoading({ title: '下载中...' });
    previewResult(taskId, app.globalData.token, app.globalData.baseUrl, task.result_ext)
      .then(() => wx.hideLoading())
      .catch((msg) => {
        wx.hideLoading();
        wx.showToast({ title: msg || '预览失败', icon: 'none' });
      });
  },

  downloadFile(e) {
    const taskId = e.currentTarget.dataset.id;
    const task = this.data.tasks.find(t => t.task_id === taskId);
    if (!task) return;
    showDownloadActions({
      taskId,
      token: app.globalData.token,
      baseUrl: app.globalData.baseUrl,
      resultExt: task.result_ext,
      originalFilename: task.original_filename,
    });
  },

  // v1.2.4：历史记录继续处理 — 跳到首页并进入"基于结果继续处理"状态
  continueProcess(e) {
    const taskId = e.currentTarget.dataset.id;
    const task = this.data.tasks.find(t => t.task_id === taskId);
    if (!task) return;
    // 通过全局数据传递继续处理上下文（switchTab 无法用 eventChannel）
    app.globalData.pendingReuse = {
      baseTaskId: task.task_id,
      baseResultName: task.result_filename || '',
    };
    wx.switchTab({ url: '/pages/index/index' });
  },

  async deleteTask(e) {
    const taskId = e.currentTarget.dataset.id;
    wx.showModal({
      title: '确认删除',
      content: '删除后无法恢复',
      success: async (res) => {
        if (res.confirm) {
          await app.request(`/api/tasks/${taskId}`, 'DELETE');
          removeCachedResult(taskId);   // 任务删除后同步清掉本地缓存
          this.loadTasks(true);
        }
      }
    });
  }
});
