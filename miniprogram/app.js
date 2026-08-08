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
      this.globalData.isLoggedIn = true;
      return;
    }
    try {
      const { code } = await wx.login();
      const res = await this.request('/api/auth/login', 'POST', { code });
      this.globalData.token = res.token;
      this.globalData.isLoggedIn = true;
      this.globalData.userInfo = res.user;
      wx.setStorageSync('token', res.token);
    } catch (e) {
      console.error('登录失败:', e);
    }
  },

  /** 供页面主动触发的登录，返回登录后的用户信息 */
  async doLogin() {
    const { code } = await wx.login();
    const res = await this.request('/api/auth/login', 'POST', { code });
    this.globalData.token = res.token;
    this.globalData.isLoggedIn = true;
    this.globalData.userInfo = res.user;
    wx.setStorageSync('token', res.token);
    return res.user;
  },

  /** 退出登录 */
  logout() {
    wx.removeStorageSync('token');
    this.globalData.token = null;
    this.globalData.isLoggedIn = false;
    this.globalData.userInfo = null;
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
            this.globalData.token = null;
            this.globalData.isLoggedIn = false;
            this.silentLogin().then(() => reject(res));
          } else {
            reject(res.data);
          }
        },
        fail: reject
      });
    });
  },

  /** 上传文件（头像等），自动携带 Authorization */
  uploadFile(url, filePath, formData = {}) {
    return new Promise((resolve, reject) => {
      wx.uploadFile({
        url: constants.BASE_URL + url,
        filePath,
        name: 'avatar',
        formData,
        header: {
          'Authorization': 'Bearer ' + (this.globalData.token || ''),
        },
        success: (res) => {
          if (res.statusCode === 200 || res.statusCode === 201) {
            resolve(JSON.parse(res.data));
          } else if (res.statusCode === 401) {
            wx.removeStorageSync('token');
            this.globalData.token = null;
            this.globalData.isLoggedIn = false;
            reject(res);
          } else {
            try { reject(JSON.parse(res.data)); } catch (_) { reject(res); }
          }
        },
        fail: reject
      });
    });
  },

  globalData: {
    token: null,
    isLoggedIn: false,
    userInfo: null,
    baseUrl: constants.BASE_URL,
  }
});
