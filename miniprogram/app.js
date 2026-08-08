// app.js
const constants = require('./utils/constants');

App({
  onLaunch() {
    // 静默登录
    this.silentLogin();
  },

  async silentLogin() {
    const token = wx.getStorageSync('token');
    if (token) {
      this.globalData.token = token;
      return;
    }
    try {
      const { code } = await wx.login();
      const res = await this.request('/api/auth/login', 'POST', { code });
      this.globalData.token = res.token;
      wx.setStorageSync('token', res.token);
    } catch (e) {
      console.error('登录失败:', e);
    }
  },

  request(url, method = 'GET', data = {}) {
    return new Promise((resolve, reject) => {
      wx.request({
        url: constants.BASE_URL + url,
        method,
        data,
        header: {
          'Authorization': 'Bearer ' + (this.globalData.token || ''),
          'Content-Type': 'application/json'
        },
        success: (res) => {
          if (res.statusCode === 200 || res.statusCode === 201) {
            resolve(res.data);
          } else if (res.statusCode === 401) {
            wx.removeStorageSync('token');
            this.silentLogin().then(() => reject(res));
          } else {
            reject(res.data);
          }
        },
        fail: reject
      });
    });
  },

  globalData: {
    token: null,
    baseUrl: constants.BASE_URL,
  }
});
