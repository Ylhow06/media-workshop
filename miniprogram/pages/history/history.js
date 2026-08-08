// pages/history/history.js
const app = getApp();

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
      this.setData({
        tasks: reset ? res.items : [...this.data.tasks, ...res.items],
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
    this.setData({ expandedId: this.data.expandedId === id ? null : id });
  },

  downloadFile(e) {
    const taskId = e.currentTarget.dataset.id;
    wx.downloadFile({
      url: app.globalData.baseUrl + '/api/download/' + taskId,
      header: { 'Authorization': 'Bearer ' + app.globalData.token },
      success: (res) => {
        wx.saveFile({ tempFilePath: res.tempFilePath, success: () => wx.showToast({ title: '保存成功' }) });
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
