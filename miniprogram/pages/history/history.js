// pages/history/history.js
const app = getApp();
const { formatSize, formatTime } = require('../../utils/format');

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

  onPullDownRefresh() { this.loadTasks(true).then(() => wx.stopPullDownRefresh()); },
  onReachBottom() { if (this.data.hasMore && !this.data.loading) this.loadTasks(); },

  setFilter(e) {
    this.setData({ filter: e.currentTarget.dataset.filter, expandedId: null });
    this.loadTasks(true);
  },

  async loadTasks(reset = false) {
    if (this.data.loading) return;
    this.setData({ loading: true });
    if (reset) { this.setData({ page: 1, tasks: [] }); }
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
      const tasks = this.data.tasks.map(t => {
        if (t.task_id === taskId) {
          return { ...t, _detail: detail };
        }
        return t;
      });
      this.setData({ tasks });
    } catch (e) { /* ignore */ }
  },

  downloadFile(e) {
    const taskId = e.currentTarget.dataset.id;
    wx.showLoading({ title: '下载中...' });
    wx.downloadFile({
      url: app.globalData.baseUrl + '/api/download/' + taskId,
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
          // 读取错误响应体，获取具体错误信息
          const fs = wx.getFileSystemManager();
          try {
            const data = fs.readFileSync(res.tempFilePath, 'utf8');
            const err = JSON.parse(data);
            wx.showToast({ title: err.detail || '下载失败', icon: 'none' });
          } catch (e) {
            wx.showToast({ title: '下载失败', icon: 'none' });
          }
        }
      },
      fail: () => {
        wx.hideLoading();
        wx.showToast({ title: '下载失败，请检查网络', icon: 'none' });
      }
    });
  },

  retryTask(e) {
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
