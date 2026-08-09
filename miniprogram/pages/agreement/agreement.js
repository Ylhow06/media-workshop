// pages/agreement/agreement.js
const app = getApp();
const { markdownToHtml } = require('../../utils/format');

Page({
  data: {
    title: '',
    htmlContent: '',
    loading: true,
  },

  onLoad(options) {
    const type = options.type || 'user';
    this.loadAgreement(type);
  },

  async loadAgreement(type) {
    const apiPath = type === 'privacy'
      ? '/api/agreements/privacy'
      : '/api/agreements/user';
    try {
      const res = await app.request(apiPath);
      this.setData({
        title: res.title,
        htmlContent: markdownToHtml(res.content),
        loading: false,
      });
      wx.setNavigationBarTitle({ title: res.title });
    } catch (e) {
      wx.showToast({ title: '加载失败', icon: 'none' });
      this.setData({ loading: false });
    }
  },
});
