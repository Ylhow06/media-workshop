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
      // 优先从本地缓存恢复 userInfo，同时异步拉取最新数据
      const cached = wx.getStorageSync('userInfo');
      if (cached) {
        this.globalData.userInfo = cached;
      }
      this.fetchUserInfo().catch(() => {});
      return;
    }
    try {
      const { code } = await wx.login();
      const res = await this.request('/api/auth/login', 'POST', { code });
      this.globalData.token = res.token;
      this.globalData.isLoggedIn = true;
      this.globalData.userInfo = res.user;
      wx.setStorageSync('token', res.token);
      wx.setStorageSync('userInfo', res.user);
    } catch (e) {
      console.error('登录失败:', e);
    }
  },

  /** 从后端拉取最新用户信息，更新 globalData 和本地缓存 */
  async fetchUserInfo() {
    try {
      const user = await this.request('/api/user/profile');
      this.globalData.userInfo = user;
      wx.setStorageSync('userInfo', user);
      return user;
    } catch (e) {
      // token 过期或网络错误时忽略，页面已有本地缓存兜底
      console.error('获取用户信息失败:', e);
      throw e;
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
    wx.setStorageSync('userInfo', res.user);
    return res.user;
  },

  /** 退出登录 */
  logout() {
    wx.removeStorageSync('token');
    wx.removeStorageSync('userInfo');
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
          'Content-Type': 'application/json',
          ...(this.globalData.token ? { 'Authorization': 'Bearer ' + this.globalData.token } : {})
        },
        success: (res) => {
          if (res.statusCode === 200 || res.statusCode === 201) {
            resolve(res.data);
          } else if (res.statusCode === 401) {
            wx.removeStorageSync('token');
            wx.removeStorageSync('userInfo');
            this.globalData.token = null;
            this.globalData.isLoggedIn = false;
            this.globalData.userInfo = null;
            this.silentLogin().then(() => reject(res));
          } else if (res.statusCode === 403 && res.data && res.data.detail === 'AGREEMENT_REQUIRED') {
            // 协议未同意，标记需要弹窗并提示用户
            this.globalData.needAgreementCheck = true;
            wx.showToast({ title: '请先同意协议', icon: 'none' });
            reject(res.data);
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
          ...(this.globalData.token ? { 'Authorization': 'Bearer ' + this.globalData.token } : {})
        },
        success: (res) => {
          if (res.statusCode === 200 || res.statusCode === 201) {
            resolve(JSON.parse(res.data));
          } else if (res.statusCode === 401) {
            wx.removeStorageSync('token');
            wx.removeStorageSync('userInfo');
            this.globalData.token = null;
            this.globalData.isLoggedIn = false;
            this.globalData.userInfo = null;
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
