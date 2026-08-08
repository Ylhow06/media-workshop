// pages/mine/mine.js
const app = getApp();

Page({
  data: {
    isLoggedIn: false,
    nickname: '',
    avatarUrl: '',
    apiKey: '',
    showKey: false,
    keyStatus: 'unconfigured'
  },

  onShow() {
    this.syncLoginState();
    if (app.globalData.token) {
      this.loadKeyStatus();
    }
  },

  /** 从 app.globalData 同步登录态，并将后端相对路径转为完整 URL */
  syncLoginState() {
    const loggedIn = !!app.globalData.token;
    const ui = app.globalData.userInfo || {};
    const baseUrl = app.globalData.baseUrl || '';
    let avatarUrl = ui.avatar_url || '';
    // 后端存储的相对路径（如 /static/avatars/xxx.png）需拼接 BASE_URL
    if (avatarUrl && avatarUrl.startsWith('/')) {
      avatarUrl = baseUrl + avatarUrl;
    }
    this.setData({
      isLoggedIn: loggedIn,
      nickname: ui.nickname || '',
      avatarUrl,
    });
  },

  /** 点击头像区域主动登录 */
  async login() {
    wx.showLoading({ title: '登录中...' });
    try {
      // 调用后端登录，doLogin 会自动写入 app.globalData.userInfo
      await app.doLogin();
      // 从 globalData 同步登录态，使用后端返回的真实昵称和头像
      this.syncLoginState();
      // 登录成功后加载 API Key 状态
      this.loadKeyStatus();
      wx.showToast({ title: '登录成功', icon: 'success' });
    } catch (e) {
      wx.showToast({ title: '登录失败，请重试', icon: 'none' });
    } finally {
      wx.hideLoading();
    }
  },

  /** 微信 chooseAvatar 回调 — 先本地预览，再上传到后端持久化 */
  onChooseAvatar(e) {
    const tempPath = e.detail.avatarUrl;
    // 先本地预览，让用户立刻看到反馈
    this.setData({ avatarUrl: tempPath });

    wx.showLoading({ title: '上传中...' });
    app.uploadFile('/api/user/avatar', tempPath)
      .then((res) => {
        wx.hideLoading();
        // 更新全局用户信息，确保切换页面不丢失
        app.globalData.userInfo = res;
        // 用后端返回的持久 URL 替换临时路径
        this.syncLoginState();
        wx.showToast({ title: '头像已保存', icon: 'success' });
      })
      .catch(() => {
        wx.hideLoading();
        wx.showToast({ title: '头像保存失败', icon: 'none' });
      });
  },

  /** 实时追踪输入框的最新值 — 解决 type=nickname 授权弹窗导致 blur 拿旧值的问题 */
  onNicknameInput(e) {
    this._pendingNickname = e.detail.value;
  },

  /** 昵称输入失焦时保存到后端 */
  onNicknameBlur(e) {
    // 优先用 input 事件追踪的最新值（微信昵称授权弹窗会导致 blur 的 value 是旧值）
    const nickname = (this._pendingNickname || e.detail.value || '').trim();
    this._pendingNickname = '';
    if (!nickname) return;
    // 先本地更新
    this.setData({ nickname });
    // 调用后端接口持久化
    app.request('/api/user/profile', 'PUT', { nickname })
      .then((res) => {
        // 更新全局用户信息
        app.globalData.userInfo = res;
      })
      .catch(() => {
        wx.showToast({ title: '昵称保存失败', icon: 'none' });
      });
  },

  async loadKeyStatus() {
    try {
      const res = await app.request('/api/apikey');
      this.setData({
        apiKey: res.masked_key || '',
        keyStatus: res.status
      });
    } catch (e) { /* 未登录或网络错误忽略 */ }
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
  goPrivacy() { /* 跳转隐私页 */ },

  logout() {
    wx.showModal({
      title: '退出登录',
      content: '退出后需要重新登录才能使用',
      success: (res) => {
        if (res.confirm) {
          app.logout();
          this.setData({
            isLoggedIn: false,
            nickname: '',
            avatarUrl: '',
            apiKey: '',
            showKey: false,
            keyStatus: 'unconfigured',
          });
        }
      },
    });
  },
});
