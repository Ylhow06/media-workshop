// pages/mine/mine.js
const app = getApp();
const constants = require('../../utils/constants');

Page({
  data: {
    isLoggedIn: false,
    nickname: '',
    avatarUrl: '',
    // 平台内置模型（替换用户自填 API Key）
    providers: [],            // GET /api/providers
    selectedProviderId: '',   // 用户选择的 provider_id（意愿）
    selectedProvider: '',     // 用户选择模型的展示名
    effectiveProviderId: '',  // 当前实际生效的 provider_id（积分不足或所选不可用时降级）
    effectiveProviderName: '',
    downgradeReason: '',      // '' | 'credits'（积分不足）| 'unavailable'（所选不可用）
    downgraded: false,        // 是否处于降级状态（来自积分接口）
    showProviderPicker: false,
    pickingProvider: false,
    // v1.3：积分签到
    credits: 0,
    todayChecked: false,
    checkingIn: false,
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
      this.loadProviders();
      this.loadCredits();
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
      this.loadProviders();
      this.loadCredits();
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

  /** 加载模型列表：区分「用户选择」与「当前实际生效」，并派生降级归因 */
  async loadProviders() {
    try {
      const res = await app.request('/api/providers');
      const selected = res.find((p) => p.selected) || res[0] || {};
      const effective = res.find((p) => p.effective) || {};
      const dropped = !!effective.provider_id && effective.provider_id !== selected.provider_id;
      // 归因：所选为付费而生效为免费 → 积分不足；其余降级视为所选模型暂不可用
      const reason = dropped
        ? ((!selected.is_free && effective.is_free) ? 'credits' : 'unavailable')
        : '';
      this.setData({
        providers: res,
        selectedProviderId: selected.provider_id || '',
        selectedProvider: selected.name || '',
        effectiveProviderId: effective.provider_id || '',
        effectiveProviderName: effective.name || '',
        downgradeReason: reason,
      });
    } catch (e) { /* 未登录或网络错误忽略 */ }
  },

  openProviderPicker() { this.setData({ showProviderPicker: true }); },
  closeProviderPicker() { this.setData({ showProviderPicker: false }); },

  /** 选择平台模型（切换）
   *  付费模型余额不足时后端返回 503 与具体原因，前端原样提示
   *  （如「积分不足，签到获取积分后可切换」），不做本地放行。
   */
  async selectProvider(e) {
    const { id, name, is_free: isFree } = e.currentTarget.dataset;
    if (this.data.pickingProvider) return;
    if (id === this.data.selectedProviderId) {
      // 已是所选模型：若此刻正被降级，需说明为何不是它在生效，否则用户点了没反应
      if (this.data.downgradeReason) {
        wx.showToast({
          title: this.data.downgradeReason === 'credits'
            ? '积分不足，暂无法使用该模型；签到后可恢复'
            : '该模型暂不可用，请稍后再试',
          icon: 'none',
        });
      }
      this.closeProviderPicker();
      return;
    }
    this.setData({ pickingProvider: true });
    wx.showLoading({ title: '切换中...' });
    try {
      const res = await app.request('/api/user/provider', 'POST', { provider_id: id });
      await this.loadProviders();
      await this.loadCredits();
      wx.hideLoading();
      this.setData({ pickingProvider: false });
      this.closeProviderPicker();
      wx.showToast({
        title: res.is_free ? `已切换至 ${res.name}（免费）` : `已切换至 ${res.name}`,
        icon: 'success',
      });
    } catch (err) {
      wx.hideLoading();
      this.setData({ pickingProvider: false });
      wx.showToast({ title: err.detail || '切换失败', icon: 'none' });
    }
  },

  /** 加载积分余额、签到状态与降级标记（降级信息随积分一并返回，无需额外请求） */
  async loadCredits() {
    try {
      const res = await app.request('/api/credits');
      this.setData({
        credits: res.balance || 0,
        todayChecked: !!res.today_checked,
        downgraded: !!res.downgraded,
      });
    } catch (e) { /* 未登录或网络错误忽略 */ }
  },

  /** v1.3：每日签到 */
  async doCheckin() {
    if (this.data.checkingIn || this.data.todayChecked) return;
    this.setData({ checkingIn: true });
    try {
      const res = await app.request('/api/checkin', 'POST');
      this.setData({
        credits: res.balance,
        todayChecked: true,
        checkingIn: false,
      });
      wx.showToast({ title: `签到成功 +${res.gained}`, icon: 'success' });
      // 积分回血后实际生效模型可能随之恢复，刷新展示避免提示滞后
      this.loadProviders();
      this.loadCredits();
    } catch (err) {
      this.setData({ checkingIn: false });
      wx.showToast({ title: err.detail || '签到失败', icon: 'none' });
    }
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
            providers: [],
            selectedProviderId: '',
            selectedProvider: '',
            effectiveProviderId: '',
            effectiveProviderName: '',
            downgradeReason: '',
            downgraded: false,
            showProviderPicker: false,
            credits: 0,
            todayChecked: false,
          });
        }
      },
    });
  },
});
