// pages/history/history.js
const app = getApp();
const { formatSize, formatTime } = require('../../utils/format');
const { showDownloadActions, previewResult } = require('../../utils/download');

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
      const tasks = this.data.tasks.map(t => {
        if (t.task_id === taskId) {
          return { ...t, _detail: { ...detail, files, totalSizeText: formatSize(totalSize), stepText } };
        }
        return t;
      });
      this.setData({ tasks });
    } catch (e) { /* ignore */ }
  },

  previewFile(e) {
    const taskId = e.currentTarget.dataset.id;
    wx.showLoading({ title: '下载中...' });
    previewResult(taskId, app.globalData.token, app.globalData.baseUrl)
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
          this.loadTasks(true);
        }
      }
    });
  }
});
