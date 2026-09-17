// pages/index/index.js
const app = getApp();
const constants = require('../../utils/constants');
const { showDownloadActions, previewResult, isAudioExt, buildAudioPreviewUrl } = require('../../utils/download');

let fileSeq = 0; // 生成唯一 id，避免 wx:key 冲突

Page({
  data: {
    files: [],            // [{ id, path, name, size, kind }]
    description: '',
    inputFocused: false,
    canSubmit: false,
    processing: false,
    taskId: '',
    status: '',           // pending/processing/success/failed/timeout
    statusText: '',
    resultInfo: '',
    resultExt: '',
    resultExpired: false,      // v1.2.4：结果文件是否已过期
    errorMessage: '',
    // v1.2.4：继续处理"基础文件上下文"（做法 Y：不加假本地路径）
    baseTaskId: '',            // 旧任务 task_id（reuse 目标）
    baseResultName: '',        // 结果文件名（用于展示"基于上次结果"提示）
    canReuse: false,           // 是否处于"继续处理"状态（提交走 reuse）
    // v1.2.2：首页示例标签（精选 + 分类分组，来自 constants）
    featuredTags: constants.FEATURED_TAGS,
    tagGroups: constants.TAG_GROUPS,
    showTagPanel: false,
    pollTimer: null,
    audioCtx: null,
    // v1.2.1 内联音频播放器状态
    audioExpandedId: null,    // 当前展开播放器的文件 id（null = 未展开）
    audioPaused: false,       // 是否暂停
    audioCurrentTime: 0,      // 当前播放位置（秒）
    audioDuration: 0,         // 总时长（秒），元数据加载后才有值
    audioCurrentText: '00:00',
    audioDurationText: '00:00',
    // 预检澄清（preview → clarify 循环 → plan 确认 → 创建）
    showClarifyPopup: false,
    clarifyQuestions: [],      // 当前需澄清的问题 [{key,question,input,options}]
    clarifySelect: {},         // key -> select 临时选中
    clarifyText: {},           // key -> text 输入值
    showPlanConfirm: false,
    planSteps: [],             // type=plan 的步骤 [{operation,params}]
    // 澄清收敛与终止
    clarifyRemaining: 0,       // 还剩几次补充机会（后端返回）
    showTerminatePopup: false,
    terminateMessage: '',      // 终止原因提示（含改写方向）
    terminateSpent: 0          // 本次提交链路累计消耗的积分
  },

  chooseFile() {
    wx.showActionSheet({
      itemList: ['从相册选择', '从聊天记录选择'],
      success: (res) => {
        if (res.tapIndex === 0) {
          this.chooseFromAlbum();
        } else {
          this.chooseFromChat();
        }
      }
    });
  },

  chooseFromAlbum() {
    wx.chooseMedia({
      count: 9,                                    // 最多 9 个
      mediaType: ['video', 'audio', 'image'],      // 支持图片（水印用）
      sourceType: ['album', 'camera'],
      success: (res) => {
        res.tempFiles.forEach((f) => {
          const kind = f.fileType === 'video' ? 'video' : (f.fileType === 'image' ? 'image' : 'audio');
          this.addFile(f.tempFilePath, f.size, kind);
        });
      }
    });
  },

  chooseFromChat() {
    wx.chooseMessageFile({
      count: 9,
      type: 'all',
      success: (res) => {
        res.tempFiles.forEach((file) => {
          const name = file.name || '';
          let kind = '';
          if (/\.(mp4|avi|mov|mkv|wmv|flv|webm)$/i.test(name)) kind = 'video';
          else if (/\.(mp3|wav|aac|flac|ogg|wma|m4a)$/i.test(name)) kind = 'audio';
          else if (/\.(png|jpg|jpeg|webp)$/i.test(name)) kind = 'image';
          else if (/\.(srt|ass)$/i.test(name)) kind = 'subtitle';
          if (!kind) {
            wx.showToast({ title: '仅支持音视频、图片或字幕文件', icon: 'none', duration: 2000 });
            return;
          }
          this.addFile(file.path, file.size, kind, name);
        });
      }
    });
  },

  addFile(path, size, kind, overrideName) {
    let max, limitLabel, label;
    if (kind === 'video') { max = constants.MAX_VIDEO_SIZE; limitLabel = '200MB'; label = '视频'; }
    else if (kind === 'image') { max = constants.MAX_IMAGE_SIZE; limitLabel = '10MB'; label = '图片'; }
    else if (kind === 'subtitle') { max = constants.MAX_SUBTITLE_SIZE; limitLabel = '2MB'; label = '字幕'; }
    else { max = constants.MAX_AUDIO_SIZE; limitLabel = '50MB'; label = '音频'; }

    if (size > max) {
      wx.showToast({ title: `${label}文件不能超过${limitLabel}`, icon: 'none', duration: 2500 });
      return;
    }

    // 从聊天记录选择的文件需要提取文件名
    let name = overrideName || path.split(/[\\/]/).pop() || '未知文件';

    const files = [...this.data.files, { id: ++fileSeq, path, name, size, kind }];
    this.setData({ files });
    this.checkCanSubmit();
  },

  removeFile(e) {
    const id = e.currentTarget.dataset.id;
    if (id === this.data.audioExpandedId) this.stopAudio();   // 删除正在播放的文件则停止
    const files = this.data.files.filter(f => f.id !== id);
    this.setData({ files });
    this.checkCanSubmit();
  },

  moveFile(e) {
    const { id, dir } = e.currentTarget.dataset;
    const index = this.data.files.findIndex(f => f.id === id);
    if (index < 0) return;
    const target = index + Number(dir);
    if (target < 0 || target >= this.data.files.length) return;
    const files = [...this.data.files];
    [files[index], files[target]] = [files[target], files[index]];
    this.setData({ files });  // 合并/拼接顺序 = 数组顺序
  },

  // ── v1.2.1 新增：点击文件预览（图片/视频/音频）────────────────
  previewFileItem(e) {
    const id = e.currentTarget.dataset.id;
    const file = this.data.files.find(f => f.id === id);
    if (!file) return;
    if (file.kind === 'image') {
      const urls = this.data.files.filter(f => f.kind === 'image').map(f => f.path);
      wx.previewImage({ current: file.path, urls });
    } else if (file.kind === 'video') {
      wx.previewMedia({
        sources: this.data.files
          .filter(f => f.kind === 'video')
          .map(f => ({ url: f.path, type: 'video' })),
        current: file.path,
        fail: () => wx.showToast({ title: '预览失败', icon: 'none' })
      });
    } else if (file.kind === 'subtitle') {
      wx.showToast({ title: '字幕文件暂不支持预览', icon: 'none' });
    } else {
      this.openAudioPlayer(file);
    }
  },

  // ── v1.2.1：内联音频播放器（支持进度跳转 / 暂停 / 停止）────────

  /** 打开某音频文件的内联播放器并播放；再次点击同一文件则切换播放/暂停 */
  openAudioPlayer(file) {
    if (this.data.audioExpandedId === file.id && this.audioCtx) {
      this.toggleAudioPlay();
      return;
    }
    this.stopAudio();                                   // 停掉上一个并收起面板
    const ctx = wx.createInnerAudioContext();
    this.audioCtx = ctx;
    ctx.src = file.path;
    this.setData({
      audioExpandedId: file.id,
      audioPaused: false,
      audioCurrentTime: 0,
      audioDuration: 0,
      audioCurrentText: '00:00',
      audioDurationText: '00:00'
    });

    ctx.onCanplay(() => {
      if (ctx.duration > 0) this.updateAudioTime(ctx.currentTime, ctx.duration);
    });
    ctx.onTimeUpdate(() => {
      // 拖动进度条时以滑块值为准，避免被 onTimeUpdate 覆盖
      if (this._audioSeeking) return;
      this.updateAudioTime(ctx.currentTime || 0, ctx.duration || this.data.audioDuration);
    });
    ctx.onEnded(() => {
      this._audioSeeking = false;
      this.setData({ audioCurrentTime: 0, audioPaused: true, audioCurrentText: '00:00' });
    });
    ctx.onError(() => {
      this.stopAudio();
      wx.showToast({ title: '音频播放失败', icon: 'none' });
    });
    ctx.play();
  },

  /** 播放/暂停切换 */
  toggleAudioPlay() {
    const ctx = this.audioCtx;
    if (!ctx) return;
    this._audioSeeking = false;
    if (this.data.audioPaused) {
      // 播完再按播放 → 从头重播
      if (this.data.audioDuration > 0 &&
          this.data.audioCurrentTime >= this.data.audioDuration - 0.5) {
        ctx.seek(0);
      }
      ctx.play();
      this.setData({ audioPaused: false });
    } else {
      ctx.pause();
      this.setData({ audioPaused: true });
    }
  },

  /** 停止播放并收起播放器面板 */
  stopAudioPlay() {
    if (this.audioCtx) { try { this.audioCtx.stop(); } catch (e) { /* ignore */ } }
    this.stopAudio();
  },

  /** 拖动进度条过程中（实时预览位置，不真正 seek） */
  onAudioSeeking(e) {
    this._audioSeeking = true;
    const t = Math.max(0, Number(e.detail.value) || 0);
    this.setData({ audioCurrentTime: t, audioCurrentText: this.formatTime(t) });
  },

  /** 松开进度条 → 真正跳转到该位置 */
  onAudioSeek(e) {
    this._audioSeeking = false;
    const ctx = this.audioCtx;
    if (!ctx) return;
    const t = Math.max(0, Number(e.detail.value) || 0);
    try { ctx.seek(t); } catch (err) { /* ignore */ }
    this.updateAudioTime(t, this.data.audioDuration);
  },

  /** 更新播放进度显示（秒数 + 格式化文本） */
  updateAudioTime(current, duration) {
    this.setData({
      audioCurrentTime: current,
      audioDuration: duration || 0,
      audioCurrentText: this.formatTime(current),
      audioDurationText: this.formatTime(duration)
    });
  },

  /** mm:ss 格式化 */
  formatTime(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return (m < 10 ? '0' + m : '' + m) + ':' + (r < 10 ? '0' + r : '' + r);
  },

  /** 停止并释放音频播放器（含收起面板；切换文件/删除/提交/离开页面时调用） */
  stopAudio() {
    if (this.audioCtx) {
      try { this.audioCtx.destroy(); } catch (e) { /* 忽略销毁异常 */ }
      this.audioCtx = null;
    }
    this._audioSeeking = false;
    if (this.data.audioExpandedId !== null) {
      this.setData({
        audioExpandedId: null,
        audioPaused: false,
        audioCurrentTime: 0,
        audioDuration: 0,
        audioCurrentText: '00:00',
        audioDurationText: '00:00'
      });
    }
  },

  onInputChange(e) {
    this.setData({ description: e.detail.value });
    this.checkCanSubmit();
  },

  selectTag(e) {
    this.setData({
      description: e.currentTarget.dataset.tag || e.target.dataset.tag,
      showTagPanel: false,
    });
    this.checkCanSubmit();
  },

  // ── v1.2.2 标签分类面板 ──
  openTagPanel() {
    this.setData({ showTagPanel: true });
  },

  closeTagPanel() {
    this.setData({ showTagPanel: false });
  },

  checkCanSubmit() {
    // v1.2.4：继续处理状态下结果文件在服务器端，files 可为空，有描述即可提交
    if (this.data.canReuse) {
      this.setData({ canSubmit: !!this.data.description.trim() });
      return;
    }
    this.setData({ canSubmit: this.data.files.length > 0 && !!this.data.description.trim() });
  },

  /** 入口：提交前先预检澄清（preview → clarify 循环 → plan 确认 → 创建）。
   *  继续处理同样走预检，只是输入多一个基础文件副本（up0）。
   */
  async submitTask() {
    this.stopAudio();                                     // 提交前停止试听
    if (this.data.processing) return;

    // 上次因澄清终止而暂存的服务端文件：输入未变则直接复用，避免重复上传大文件
    const staged = this._takeStaged();
    this.setData({ processing: true, status: 'pending' });
    if (staged) return this.runPreviewAndCreate(staged);

    if (this.data.canReuse && this.data.baseTaskId) return this.runReuseFlow();
    return this.runFreshFlow();
  },

  /** 输入签名：文件集合与提交模式未变时，上次暂存的服务端文件仍可复用 */
  _inputSignature() {
    const paths = (this.data.files || []).map((f) => f.path).join('|');
    return `${paths}#${this.data.canReuse ? this.data.baseTaskId : ''}`;
  },

  /** 取上次澄清终止时暂存的服务端文件；输入已变则清理旧暂存，避免孤儿长期堆积 */
  _takeStaged() {
    const ctx = this._stagedCtx;
    const same = this._stagedSig && this._stagedSig === this._inputSignature();
    this._stagedSig = '';
    this._stagedCtx = null;
    if (!ctx) return null;
    if (!same) {
      this.cleanupUploadedFiles(ctx.fileIds);
      return null;
    }
    return ctx;
  },

  /** 普通提交：上传全部文件（顺序即 upN）后进入预检流程 */
  async runFreshFlow() {
    const fileIds = [];
    try {
      for (const f of this.data.files) {
        fileIds.push((await this.uploadFile(f.path)).file_id);
      }
      if (fileIds.length === 0) {
        this.setData({ processing: false, status: '' });
        wx.showToast({ title: '没有可处理的上传文件', icon: 'none' });
        return;
      }
      return this.runPreviewAndCreate({ reuseTaskId: '', baseFileId: '', fileIds });
    } catch (e) {
      if (fileIds.length) await this.cleanupUploadedFiles(fileIds);
      this.setData({ processing: false, status: '' });
      wx.showToast({ title: (e && e.detail) || '文件上传失败，请重试', icon: 'none' });
    }
  },

  /** 继续处理：预置基础文件副本（up0）后再上传新增文件（up1 起），
   *  使引用编号与普通提交完全一致，从而复用同一套预检流程与确认快照。
   */
  async runReuseFlow() {
    const fileIds = [];
    try {
      const base = await app.request('/api/tasks/' + this.data.baseTaskId + '/reuse/prepare', 'POST');
      fileIds.push(base.file_id);
      for (const f of this.data.files) {
        fileIds.push((await this.uploadFile(f.path)).file_id);
      }
      return this.runPreviewAndCreate({
        reuseTaskId: this.data.baseTaskId,
        baseFileId: base.file_id,
        fileIds,
      });
    } catch (e) {
      if (fileIds.length) await this.cleanupUploadedFiles(fileIds);
      this.setData({ processing: false, status: '' });
      wx.showToast({ title: (e && e.detail) || '继续处理失败，请重试', icon: 'none' });
    }
  },

  /** 执行 preview → clarify（≤ MAX_CLARIFY_ROUNDS 轮）→ plan 确认 → 创建。
   *
   *  ctx.fileIds 为已就绪的服务端文件（继续处理时首个是基础文件副本 up0），
   *  因此本方法不再负责上传。澄清无法收敛时由后端返回 terminated：此时**不清理文件**，
   *  而是暂存 id 供用户改写描述后重试时复用（避免重传大文件）。
   */
  async runPreviewAndCreate(ctx) {
    const fileIds = ctx.fileIds || [];
    const history = [];                 // 已累积澄清问答，发给后端作上下文
    let round = 0;                      // 已完成的澄清轮数
    let spentTotal = 0;                 // 本次提交链路累计消耗的积分
    let lastAnswers = [];               // 上一轮提交的答案（后端据此判「是否提供有效信息」）
    let taskCreated = false;
    this._clarifyResolve = null;
    this._planResolve = null;
    this._proceedCreate = false;
    this._pendingDowngrade = '';

    try {
      for (;;) {
        if (round >= constants.MAX_CLARIFY_ROUNDS) {
          // 双保险：后端同样会在超限时拒收，此处提前收尾省一次无意义往返
          this.showTerminate(constants.CLARIFY_LIMIT_MESSAGE, spentTotal, ctx);
          return;
        }
        const res = await app.request('/api/tasks/preview', 'POST', {
          description: this.data.description,
          file_ids: fileIds,            // 让 LLM 读到真实文件名，减少无谓澄清
          clarify_history: history,
          clarify_round: round,
          last_answers: lastAnswers,
        });
        spentTotal += res.credits_spent || 0;

        if (res.type === 'terminated') {
          this.showTerminate(res.message, spentTotal, ctx);
          return;
        }
        if (res.type === 'clarify') {
          round += 1;
          // 渲染澄清问题，等待用户填写
          await new Promise((resolve) => {
            this._clarifyResolve = resolve;
            this.setData({
              showClarifyPopup: true,
              clarifyQuestions: res.questions || [],
              clarifyRemaining: res.remaining_rounds || 0,
              clarifySelect: {},
              clarifyText: {},
            });
          });
          lastAnswers = this._clarifyAnswer || [];
          lastAnswers.forEach((a) => history.push(a));
          this._clarifyAnswer = null;
          if (this._previewCancelled) { this._previewCancelled = false; break; }
          continue;
        }

        // type === 'plan'：确认弹窗展示步骤，用户确认后创建
        this._pendingDowngrade = res.downgraded ? (res.effective_provider_name || '') : '';
        await new Promise((resolve) => {
          this._planResolve = resolve;
          this.setData({ showPlanConfirm: true, planSteps: (res.steps || []) });
        });
        break;
      }

      if (!this._proceedCreate) {
        // plan 取消 / 澄清取消 → 清理本次孤儿上传
        await this.cleanupUploadedFiles(fileIds);
        this.setData({ processing: false });
        return;
      }

      // 只回传执行必需字段，剥离仅展示用的 describe，避免其落入 task.plan
      const planForExec = (this.data.planSteps || []).map((s) => ({
        operation: s.operation,
        params: s.params || {},
        sources: s.sources || [],
      }));
      let taskRes;
      if (ctx.reuseTaskId) {
        taskRes = await app.request('/api/tasks/' + ctx.reuseTaskId + '/reuse', 'POST', {
          description: this.data.description,
          base_file_id: ctx.baseFileId,
          file_ids: fileIds.slice(1),        // 首个是预置的基础文件副本
          preview_plan: planForExec,
        });
      } else {
        taskRes = await app.request('/api/tasks', 'POST', {
          file_ids: fileIds,
          description: this.data.description,
          original_filename: (this.data.files[0] && this.data.files[0].name) || '',
          preview_plan: planForExec,
        });
      }
      taskCreated = true;
      this.setData({
        taskId: taskRes.task_id,
        status: 'pending',
        processing: false,
        canReuse: false,
        baseTaskId: '',
        baseResultName: '',
      });
      this.startPolling(taskRes.task_id);
    } catch (e) {
      // 网络失败或 422 等 → 清理未归属任务的孤儿上传
      if (!taskCreated && fileIds.length) await this.cleanupUploadedFiles(fileIds);
      this.setData({ processing: false, status: '' });
      wx.showToast({ title: (e && e.detail) || '预检失败，请重试', icon: 'none' });
    }
  },

  /** clarify：select 单选 */
  onClarifySelect(e) {
    const { key, option } = e.currentTarget.dataset;
    this.setData({ [`clarifySelect.${key}`]: option });
  },

  /** clarify：text 输入 */
  onClarifyTextInput(e) {
    const key = e.currentTarget.dataset.key;
    this.setData({ [`clarifyText.${key}`]: e.detail.value });
  },

  /** clarify：提交本轮答案，进入下一轮 preview */
  submitClarifyStep() {
    const answers = (this.data.clarifyQuestions || []).map((q) => {
      const val = q.input === 'select'
        ? (this.data.clarifySelect[q.key] || '')
        : (this.data.clarifyText[q.key] || '').trim();
      return { key: q.key, question: q.question, answer: val };
    });
    this.setData({ showClarifyPopup: false });
    this._clarifyAnswer = answers;
    if (this._clarifyResolve) { const r = this._clarifyResolve; this._clarifyResolve = null; r(); }
  },

  /** clarify：取消 */
  closeClarifyPopup() {
    this.setData({ showClarifyPopup: false });
    this._previewCancelled = true;
    if (this._clarifyResolve) { const r = this._clarifyResolve; this._clarifyResolve = null; r(); }
  },

  /** plan 确认：执行创建。积分不足降级只在此时提示一次，多轮澄清期间不重复打扰 */
  onConfirmPlan() {
    this._proceedCreate = true;
    this.setData({ showPlanConfirm: false });
    if (this._pendingDowngrade) {
      wx.showToast({
        title: `积分不足，本次已使用免费模型 ${this._pendingDowngrade}`,
        icon: 'none',
        duration: 2500,
      });
      this._pendingDowngrade = '';
    }
    if (this._planResolve) { const r = this._planResolve; this._planResolve = null; r(); }
  },

  /** plan 取消 */
  closePlanConfirm() {
    this._proceedCreate = false;
    this.setData({ showPlanConfirm: false });
    if (this._planResolve) { const r = this._planResolve; this._planResolve = null; r(); }
  },

  /** 澄清终止：保留描述与已暂存文件（下次提交直接复用），仅清空澄清答案 */
  showTerminate(message, spent, ctx) {
    this._stagedSig = this._inputSignature();
    this._stagedCtx = ctx;
    this.setData({
      processing: false,
      clarifySelect: {},
      clarifyText: {},
      showTerminatePopup: true,
      terminateMessage: message || constants.CLARIFY_LIMIT_MESSAGE,
      terminateSpent: spent || 0,
    });
  },

  /** 关闭终止提示，回到可编辑状态（描述与文件均已保留） */
  closeTerminatePopup() {
    this.setData({ showTerminatePopup: false });
  },



  // v1.2.4：点击「继续处理」— 清空描述/files，进入继续处理状态
  continueProcess() {
    this.stopAudio();
    this.setData({
      files: [],
      description: '',
      taskId: '',
      status: '',
      statusText: '',
      resultInfo: '',
      resultExt: '',
      resultExpired: false,
      errorMessage: '',
      canReuse: true,          // 进入继续处理状态
    });
    this.checkCanSubmit();     // 更新按钮状态（描述已清空 → 禁用）
    wx.pageScrollTo({ scrollTop: 0 });
  },

  // v1.2.4：放弃继续处理，回到普通提交状态
  resetReuse() {
    this.setData({ canReuse: false, baseTaskId: '', baseResultName: '' });
    this.checkCanSubmit();
  },

  /** 删除已上传但任务未创建的文件（逐个忽略失败） */
  cleanupUploadedFiles(fileIds) {
    return Promise.all(fileIds.map((fid) =>
      app.request('/api/upload/' + fid, 'DELETE')
        .catch(() => { /* 忽略单个删除失败，兜底 cleanup 会处理 */ })
    ));
  },

  uploadFile(filePath) {
    return new Promise((resolve, reject) => {
      wx.uploadFile({
        url: app.globalData.baseUrl + '/api/upload',
        filePath: filePath,
        name: 'file',
        header: { 'Authorization': 'Bearer ' + app.globalData.token },
        success: (res) => {
          if (res.statusCode === 200) {
            resolve(JSON.parse(res.data));
          } else {
            reject(JSON.parse(res.data));
          }
        },
        fail: reject
      });
    });
  },

  startPolling(taskId) {
    const startTime = Date.now();
    this.setData({ status: 'processing' });
    this.pollTimer = setInterval(async () => {
      if ((Date.now() - startTime) / 1000 > constants.TASK_POLL_MAX_SECONDS) {
        clearInterval(this.pollTimer);
        this.setData({ processing: false, status: 'timeout', statusText: '处理可能超时，请到历史页面查看' });
        return;
      }
      try {
        const res = await app.request('/api/tasks/' + taskId);
        this.setData({ status: res.status, statusText: this.getStageText(res) });
        if (res.status === 'success') {
          clearInterval(this.pollTimer);
          // v1.2.4：结果文件名 + 大小
          const resultName = res.result_filename || '';
          this.setData({
            processing: false,
            resultInfo: resultName
              ? `结果文件: ${resultName}（${this.formatSize(res.result_size)}）`
              : `结果大小: ${this.formatSize(res.result_size)}`,
            resultExt: res.result_ext || '',
            resultExpired: res.result_expired || false,
            // v1.2.4：存"基础文件上下文"，供「继续处理」使用
            baseTaskId: taskId,
            baseResultName: resultName,
            canReuse: false,
          });
        }
        if (res.status === 'failed') {
          clearInterval(this.pollTimer);
          this.setData({ processing: false, errorMessage: res.error_message });
        }
      } catch (e) { /* 轮询失败不中断 */ }
    }, constants.POLL_INTERVAL);
  },

  getStageText(res) {
    const map = {
      pending: 'AI 分析任务中',
      processing: res.operation_type ? '正在处理文件' : 'AI 生成处理步骤',
      success: '处理完成',
      failed: '处理失败'
    };
    let text = map[res.status] || '处理中';
    // v1.3：多步任务显示步骤进度
    if (res.status === 'processing' && res.total_steps && res.total_steps > 1) {
      text = '正在处理第 ' + (res.current_step || 1) + ' / ' + res.total_steps + ' 步';
    }
    return text;
  },

  previewFile() {
    if (!this.data.taskId) return;
    // 音频走独立播放页（innerAudioContext 无界面，需自带播放器）
    if (isAudioExt(this.data.resultExt)) {
      wx.navigateTo({ url: buildAudioPreviewUrl(this.data.taskId, this.data.resultExt) });
      return;
    }
    wx.showLoading({ title: '下载中...' });
    previewResult(this.data.taskId, app.globalData.token, app.globalData.baseUrl, this.data.resultExt)
      .then(() => wx.hideLoading())
      .catch((msg) => {
        wx.hideLoading();
        wx.showToast({ title: msg || '预览失败', icon: 'none' });
      });
  },

  downloadResult() {
    if (!this.data.taskId) return;
    showDownloadActions({
      taskId: this.data.taskId,
      token: app.globalData.token,
      baseUrl: app.globalData.baseUrl,
      resultExt: this.data.resultExt,
      originalFilename: (this.data.files[0] && this.data.files[0].name) || 'result',
    });
  },

  retryTask() {
    this.setData({ taskId: '', status: '', resultExt: '', errorMessage: '' });
    this.submitTask();
  },

  formatSize(bytes) {
    if (!bytes || bytes === 0) return '0 B';
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
  },

  // v1.2.4：从历史记录跳转"继续处理"时，进入基于结果继续处理状态
  onShow() {
    const pending = app.globalData.pendingReuse;
    if (pending && pending.baseTaskId) {
      // 记下上下文后清除全局标记，避免重复进入
      const ctx = { baseTaskId: pending.baseTaskId, baseResultName: pending.baseResultName || '' };
      app.globalData.pendingReuse = null;
      this.stopAudio();
      this.setData({
        files: [],
        description: '',
        taskId: '',
        status: '',
        statusText: '',
        resultInfo: '',
        resultExt: '',
        resultExpired: false,
        errorMessage: '',
        canReuse: true,
        baseTaskId: ctx.baseTaskId,
        baseResultName: ctx.baseResultName,
      });
      this.checkCanSubmit();
      wx.pageScrollTo({ scrollTop: 0 });
    }
  },

  onHide() {
    this.stopAudio();       // 切到其他页/后台时停止试听，避免声音残留
  },

  onUnload() {
    if (this.pollTimer) clearInterval(this.pollTimer);
    this.stopAudio();
  }
});
