// pages/mine/mine.js
const app = getApp();

Page({
  data: {
    user: { nickname: '', avatar_url: '' },
    apiKey: '',
    showKey: false,
    keyStatus: 'unconfigured'  // unconfigured / configured
  },

  onShow() { this.loadKeyStatus(); },

  async login() {
    try {
      const { userInfo } = await wx.getUserProfile({ desc: '用于展示头像和昵称' });
      this.setData({ user: userInfo });
      await app.request('/api/auth/login', 'POST', { code: '' });  // 已在 app.js 静默登录
    } catch (e) { /* 用户取消 */ }
  },

  async loadKeyStatus() {
    try {
      const res = await app.request('/api/apikey');
      this.setData({
        apiKey: res.masked_key || '',
        keyStatus: res.status  // 'configured' / 'unconfigured'
      });
    } catch (e) { /* 未登录忽略 */ }
  },

  onKeyInput(e) { this.setData({ apiKey: e.detail.value }); },
  toggleKey() { this.setData({ showKey: !this.data.showKey }); },

  async saveKey() {
    if (!this.data.apiKey.trim()) { wx.showToast({ title: '请输入API Key', icon: 'none' }); return; }
    try {
      await app.request('/api/apikey', 'PUT', { api_key: this.data.apiKey });
      this.setData({ keyStatus: 'configured' });
      wx.showToast({ title: '保存成功' });
    } catch (e) { wx.showToast({ title: '保存失败', icon: 'none' }); }
  },

  goHelp() { wx.navigateTo({ url: '/pages/help/help' }); },
  goAbout() { wx.showModal({ title: '关于我们', content: '智能媒体工坊 - AI音视频处理工具', showCancel: false }); },
  goAgreement() { /* 跳转协议页 */ },
  goPrivacy() { /* 跳转隐私页 */ }
});
