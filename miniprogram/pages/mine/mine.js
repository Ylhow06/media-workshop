// pages/mine/mine.js
const app = getApp();
const constants = require('../../utils/constants');

Page({
  data: {
    isLoggedIn: false,
    nickname: '',
    avatarUrl: '',
    apiKey: '',
    maskedKey: '',
    keyStatus: 'unconfigured',
    serviceMode: 'deepseek',   // v1.1.3: 当前 AI 服务 "deepseek" | "agnes"
    agnesAvailable: false,     // v1.1.3: 服务端是否已配置 Agnes 免费模型
    isChangingKey: false,
    savingKey: false,
    togglingService: false,
    clearingKey: false,
    showAbout: false,
    // v1.2.4：版本更新记录弹窗
    showVersionHistory: false,
    versionHistory: constants.VERSION_HISTORY,
    // 协议弹窗
    showAgreement: false,
    checkedUser: false,
    checkedPrivacy: false,
    agreeing: false,
    agreementUserVersion: 0,
    agreementPrivacyVersion: 0,
  },

  onShow() {
    this.syncLoginState();
    if (app.globalData.token) {
      this.loadKeyStatus();
      this.checkAgreementStatus();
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
      const user = await app.doLogin();
      this.syncLoginState();
      this.loadKeyStatus();
      wx.hideLoading();
      // 检查是否需要弹出协议
      if (user.need_agree_user || user.need_agree_privacy) {
        this.showAgreementPopup(user.need_agree_user, user.need_agree_privacy);
      } else {
        wx.showToast({ title: '登录成功', icon: 'success' });
      }
    } catch (e) {
      wx.hideLoading();
      wx.showToast({ title: '登录失败，请重试', icon: 'none' });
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
        // 更新全局用户信息和本地缓存，确保切换页面不丢失
        app.globalData.userInfo = res;
        wx.setStorageSync('userInfo', res);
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
        // 更新全局用户信息和本地缓存
        app.globalData.userInfo = res;
        wx.setStorageSync('userInfo', res);
      })
      .catch(() => {
        wx.showToast({ title: '昵称保存失败', icon: 'none' });
      });
  },

  async loadKeyStatus() {
    try {
      const res = await app.request('/api/apikey');
      this.setData({
        maskedKey: res.masked_key || '',
        keyStatus: res.status,
        serviceMode: res.service_mode || 'deepseek',   // v1.1.3
        agnesAvailable: !!res.agnes_available,         // v1.1.3
        // 已配置时清空输入框和更换状态
        apiKey: res.status === 'configured' ? '' : this.data.apiKey,
        isChangingKey: false,
      });
    } catch (e) { /* 未登录或网络错误忽略 */ }
  },

  onKeyInput(e) { this.setData({ apiKey: e.detail.value }); },
  /** 点击更换按钮 — 展开输入框 */
  startChangeKey() {
    this.setData({ isChangingKey: true, apiKey: '' });
  },

  /** 取消更换 — 收起输入框 */
  cancelChangeKey() {
    this.setData({ isChangingKey: false, apiKey: '' });
  },

  async saveKey() {
    const key = (this.data.apiKey || '').trim();
    if (!key) {
      wx.showToast({ title: '请输入 API Key', icon: 'none' });
      return;
    }
    if (!key.startsWith('sk-')) {
      wx.showToast({ title: 'API Key 格式不正确，应以 sk- 开头', icon: 'none' });
      return;
    }

    this.setData({ savingKey: true });
    const wasChanging = this.data.isChangingKey;
    try {
      // 后端 PUT 接口已内置验证，直接保存即可（v1.1.3：保存的是 DeepSeek Key，service 默认 deepseek）
      const res = await app.request('/api/apikey', 'PUT', { api_key: key });
      this.setData({
        keyStatus: res.status,
        maskedKey: res.masked_key || '',
        serviceMode: res.service_mode || 'deepseek',   // v1.1.3
        agnesAvailable: !!res.agnes_available,         // v1.1.3
        apiKey: '',
        isChangingKey: false,
      });
      wx.showToast({ title: wasChanging ? 'API Key 已更新' : 'API Key 已保存', icon: 'success' });
    } catch (e) {
      wx.showToast({ title: e.detail || '保存失败', icon: 'none' });
    } finally {
      this.setData({ savingKey: false });
    }
  },

  /** v1.1.3 新增：切换 AI 服务提供方（deepseek ↔ agnes） */
  async onToggleService(e) {
    const newMode = e.detail.value ? 'deepseek' : 'agnes';
    if (this.data.togglingService) return;
    this.setData({ togglingService: true });
    wx.showLoading({ title: '切换中...' });
    try {
      const res = await app.request('/api/apikey/toggle', 'POST', { service_mode: newMode });
      this.setData({
        serviceMode: res.service_mode,
        keyStatus: 'configured',
      });
      wx.showToast({
        title: res.service_mode === 'deepseek' ? '切换至DeepSeek' : '切换至Agnes',
        icon: 'success',
      });
    } catch (err) {
      // 切换失败：回滚开关显示状态
      this.setData({ serviceMode: this.data.serviceMode });
      wx.showToast({ title: err.detail || '切换失败', icon: 'none' });
    } finally {
      this.setData({ togglingService: false });
      wx.hideLoading();
    }
  },

  /** v1.1.3 新增：清除用户配置的 DeepSeek API Key */
  async onDeleteKey() {
    const { maskedKey } = this.data;
    wx.showModal({
      title: '清除 API Key',
      content: `确认清除已保存的 DeepSeek API Key（${maskedKey}）？清除后将自动使用 Agnes 免费模型。`,
      confirmColor: '#E34D4D',
      success: async (res) => {
        if (!res.confirm) return;
        this.setData({ clearingKey: true });
        wx.showLoading({ title: '清除中...' });
        try {
          await app.request('/api/apikey', 'DELETE');
          this.loadKeyStatus();
          wx.hideLoading();
          wx.showToast({ title: '已清除，将使用 Agnes 免费模型', icon: 'success' });
        } catch (e) {
          wx.hideLoading();
          this.setData({ clearingKey: false });
          wx.showToast({ title: e.detail || '清除失败', icon: 'none' });
        }
      },
    });
  },

  goHelp() { wx.navigateTo({ url: '/pages/help/help' }); },
  goAbout() { this.setData({ showAbout: true }); },
  closeAbout() { this.setData({ showAbout: false }); },

  // v1.2.4：版本更新记录弹窗
  openVersionHistory() { this.setData({ showVersionHistory: true }); },
  closeVersionHistory() { this.setData({ showVersionHistory: false }); },
  goAgreement() { wx.navigateTo({ url: '/pages/agreement/agreement?type=user' }); },
  goPrivacy() { wx.navigateTo({ url: '/pages/agreement/agreement?type=privacy' }); },

  /** 检查协议状态（存量用户 onShow 触发，自带防重入） */
  async checkAgreementStatus() {
    if (this.data.showAgreement) return;
    try {
      const user = await app.request('/api/user/profile');
      app.globalData.userInfo = user;
      if (user.need_agree_user || user.need_agree_privacy) {
        this.showAgreementPopup(user.need_agree_user, user.need_agree_privacy);
      }
    } catch (e) {
      // token 过期或网络错误忽略
    }
  },

  /** 弹出协议弹窗，同时获取最新协议版本号 */
  showAgreementPopup(needUser, needPrivacy) {
    // 并行获取两个协议内容以拿到版本号
    const promises = [];
    if (needUser) {
      promises.push(app.request('/api/agreements/user'));
    }
    if (needPrivacy) {
      promises.push(app.request('/api/agreements/privacy'));
    }
    Promise.all(promises).then((results) => {
      let userVer = 0, privacyVer = 0;
      results.forEach((r) => {
        if (r.type === 'user') userVer = r.version;
        if (r.type === 'privacy') privacyVer = r.version;
      });
      this.setData({
        showAgreement: true,
        checkedUser: false,
        checkedPrivacy: false,
        agreementUserVersion: userVer,
        agreementPrivacyVersion: privacyVer,
      });
    }).catch(() => {
      wx.showToast({ title: '加载协议失败', icon: 'none' });
    });
  },

  /** 关闭协议弹窗（用户拒绝） */
  closeAgreement() {
    this.setData({ showAgreement: false });
  },

  /** 切换勾选 */
  toggleUserCheck() { this.setData({ checkedUser: !this.data.checkedUser }); },
  togglePrivacyCheck() { this.setData({ checkedPrivacy: !this.data.checkedPrivacy }); },

  /** 提交协议同意 */
  async submitAgreement() {
    if (!this.data.checkedUser || !this.data.checkedPrivacy) return;
    this.setData({ agreeing: true });
    const tasks = [];
    if (this.data.agreementUserVersion > 0) {
      tasks.push(app.request('/api/agreements/agree', 'POST', {
        type: 'user', version: this.data.agreementUserVersion,
      }));
    }
    if (this.data.agreementPrivacyVersion > 0) {
      tasks.push(app.request('/api/agreements/agree', 'POST', {
        type: 'privacy', version: this.data.agreementPrivacyVersion,
      }));
    }
    try {
      await Promise.all(tasks);
      this.setData({ showAgreement: false, agreeing: false });
      wx.showToast({ title: '登录成功', icon: 'success' });
    } catch (e) {
      this.setData({ agreeing: false });
      wx.showToast({ title: '提交失败，请重试', icon: 'none' });
    }
  },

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
            maskedKey: '',
            keyStatus: 'unconfigured',
            serviceMode: 'deepseek',
            agnesAvailable: false,
            isChangingKey: false,
          });
        }
      },
    });
  },
});
