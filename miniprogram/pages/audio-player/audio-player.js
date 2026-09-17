// pages/audio-player/audio-player.js
// 结果音频预览页：下载到本地后提供进度条 / 播放暂停 / 停止
// 背景：wx.previewMedia 只支持图片和视频，wx.openDocument 只支持文档，
// 音频必须用 innerAudioContext 自建播放界面（否则点了"预览"没有任何反馈）。
const app = getApp();
const { getResultFile } = require('../../utils/download');

Page({
  data: {
    ext: '',
    loading: true,
    error: '',
    currentTime: 0,
    duration: 0,
    currentText: '00:00',
    durationText: '00:00',
    paused: false
  },

  onLoad(options) {
    this.taskId = options.taskId || '';
    this.seeking = false;
    this.setData({ ext: (options.ext || '').toLowerCase() });
    // iOS 静音开关打开时 innerAudioContext 会无声且不报错，需显式关闭"跟随系统静音"
    try {
      wx.setInnerAudioOption({ obeyMuteSwitch: false });
    } catch (e) { /* 低版本不支持则忽略 */ }
    this.load();
  },

  onUnload() {
    this.destroyCtx();
    // 清理 fixExt 产生的临时副本（缓存命中时不会创建）
    if (this.tempCopy) {
      try { wx.getFileSystemManager().unlinkSync(this.tempCopy); } catch (e) { /* ignore */ }
      this.tempCopy = null;
    }
  },

  /** 取结果文件（优先本地缓存）并开始播放 */
  load() {
    if (!this.taskId) {
      this.setData({ loading: false, error: '缺少任务信息，无法播放' });
      return;
    }
    this.setData({ loading: true, error: '' });
    getResultFile(this.taskId, app.globalData.token, app.globalData.baseUrl, this.data.ext)
      .then((tempPath) => {
        this.setData({ loading: false });
        this.play(tempPath);
      })
      .catch((msg) => {
        this.setData({ loading: false, error: msg || '音频加载失败' });
      });
  },

  retry() {
    this.load();
  },

  /**
   * 保证本地文件带正确扩展名
   * Android 端 wx.downloadFile 的临时文件可能没有后缀，innerAudioContext 会因
   * 格式识别失败报 100001 / systemErrCode:200333420。
   */
  fixExt(filePath) {
    const ext = this.data.ext;
    if (!ext || /\.[a-z0-9]+$/i.test(filePath)) return filePath;
    try {
      const target = `${wx.env.USER_DATA_PATH}/preview_${Date.now()}.${ext}`;
      wx.getFileSystemManager().copyFileSync(filePath, target);
      this.tempCopy = target;   // 离开页面时删除，避免残留占用配额
      return target;
    } catch (e) {
      return filePath;   // 复制失败则退回原路径，交给播放器自行判断
    }
  },

  play(filePath) {
    this.destroyCtx();
    const ctx = wx.createInnerAudioContext();
    this.ctx = ctx;
    ctx.src = this.fixExt(filePath);
    ctx.onCanplay(() => this.updateTime(ctx.currentTime, ctx.duration));
    ctx.onTimeUpdate(() => {
      if (this.seeking) return;   // 拖动中不被进度回调覆盖
      this.updateTime(ctx.currentTime || 0, ctx.duration || this.data.duration);
    });
    ctx.onPlay(() => this.setData({ paused: false }));
    ctx.onPause(() => this.setData({ paused: true }));
    ctx.onStop(() => this.setData({ paused: true }));
    ctx.onEnded(() => {
      this.seeking = false;
      this.updateTime(0, this.data.duration);
      this.setData({ paused: true });
    });
    ctx.onError((err) => {
      console.warn('[audio-player] 播放失败', err && err.errCode, err && err.errMsg);
      this.setData({ error: '音频播放失败，请返回使用「保存/转发」' });
    });
    ctx.play();
  },

  /** 播放/暂停切换 */
  togglePlay() {
    const ctx = this.ctx;
    if (!ctx) return;
    this.seeking = false;
    if (this.data.paused) {
      // 播完再按播放 → 从头重播
      if (this.data.duration > 0 &&
          this.data.currentTime >= this.data.duration - 0.5) {
        try { ctx.seek(0); } catch (e) { /* ignore */ }
      }
      ctx.play();
      this.setData({ paused: false });
    } else {
      ctx.pause();
      this.setData({ paused: true });
    }
  },

  /** 停止并回到起点 */
  stopPlay() {
    const ctx = this.ctx;
    if (ctx) { try { ctx.stop(); } catch (e) { /* ignore */ } }
    this.seeking = false;
    this.updateTime(0, this.data.duration);
    this.setData({ paused: true });
  },

  /** 拖动过程中（只更新展示，不真正 seek） */
  onSeeking(e) {
    this.seeking = true;
    const t = Math.max(0, Number(e.detail.value) || 0);
    this.setData({ currentTime: t, currentText: this.formatTime(t) });
  },

  /** 松手后真正跳转 */
  onSeek(e) {
    this.seeking = false;
    const ctx = this.ctx;
    const t = Math.max(0, Number(e.detail.value) || 0);
    if (!ctx) return;
    try { ctx.seek(t); } catch (err) { /* ignore */ }
    this.updateTime(t, this.data.duration);
  },

  updateTime(current, duration) {
    this.setData({
      currentTime: current,
      duration: duration || 0,
      currentText: this.formatTime(current),
      durationText: this.formatTime(duration)
    });
  },

  /** mm:ss 格式化 */
  formatTime(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return (m < 10 ? '0' + m : '' + m) + ':' + (r < 10 ? '0' + r : '' + r);
  },

  destroyCtx() {
    if (!this.ctx) return;
    try { this.ctx.stop(); } catch (e) { /* ignore */ }
    try { this.ctx.destroy(); } catch (e) { /* ignore */ }
    this.ctx = null;
  }
});
