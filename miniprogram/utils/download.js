// utils/download.js
// 结果文件的下载、缓存、保存、转发与预览工具
//
// 背景：wx.openDocument 仅支持 doc/xls/ppt/pdf 等文档格式，无法打开视频/音频，
// 因此结果文件改用以下官方能力获取：
//  - 视频：wx.saveVideoToPhotosAlbum 保存到系统相册（需相册授权）
//  - 视频/音频：wx.shareFileMessage 以文件消息转发到聊天（基础库 2.16.1+）
//  - 音频兜底：wx.saveFile 保存到小程序本地
// 预览同理需按类型分流（详见 previewResult）：
//  - 视频：下载到临时文件后 wx.previewMedia 全屏播放
//  - 音频：跳转独立播放页（innerAudioContext 没有界面，必须自建播放器）
//  - 文档：wx.openDocument（官方仅支持 doc/docx/xls/xlsx/ppt/pptx/pdf，音视频都不行）

const VIDEO_EXTS = ['mp4', 'avi', 'mov', 'mkv', 'wmv', 'flv', 'webm', 'm4v'];
const AUDIO_EXTS = ['mp3', 'wav', 'aac', 'flac', 'ogg', 'wma', 'm4a'];

// 结果音频预览页（音频需要进度条与播放控制，不能像视频那样用 previewMedia 弹出）
const AUDIO_PREVIEW_PAGE = '/pages/audio-player/audio-player';

// ── 结果文件本地缓存 ──────────────────────────────────────────────
// 微信限制：本地缓存文件 + 本地用户文件合计上限 200MB，单文件上限 100MB（错误码 1300202）。
// 因此用小预算 + "最旧优先"淘汰，避免大视频结果把配额撑爆。
// 缓存有效期与后端结果保留时长（30 分钟）对齐，过期即失效。
const CACHE_SUBDIR = 'result_cache';
const CACHE_BUDGET = 100 * 1024 * 1024;          // 缓存总量预算 100MB
const CACHE_MAX_FILES = 12;                      // 最多保留 12 个结果文件
const CACHE_TTL_MS = 30 * 60 * 1000;             // 缓存有效期 30 分钟

let cacheDirReady = false;

function cacheDir() {
  return `${wx.env.USER_DATA_PATH}/${CACHE_SUBDIR}`;
}

/**
 * Stats 时间戳转毫秒
 * 文档只说明 lastModifiedTime 是 UNIX 时间戳（秒级），这里做秒/毫秒兼容。
 */
function toMs(ts) {
  const n = Number(ts) || 0;
  if (!n) return 0;
  return n > 1e12 ? n : n * 1000;
}

function ensureCacheDir() {
  if (cacheDirReady) return true;
  try {
    const fs = wx.getFileSystemManager();
    const dir = cacheDir();
    try { fs.accessSync(dir); } catch (e) { fs.mkdirSync(dir, true); }
    cacheDirReady = true;
    return true;
  } catch (e) {
    return false;   // 目录不可用时退化为"不缓存"
  }
}

function cachePathOf(taskId, resultExt) {
  const ext = (resultExt || '').toLowerCase();
  return `${cacheDir()}/${taskId}${ext ? '.' + ext : ''}`;
}

/** 命中且未过期返回本地路径，否则返回空串（过期文件顺手删掉） */
function hitCache(taskId, resultExt) {
  if (!taskId || !ensureCacheDir()) return '';
  const path = cachePathOf(taskId, resultExt);
  const fs = wx.getFileSystemManager();
  try {
    const st = fs.statSync(path);
    if (!st.isFile()) return '';
    if (Date.now() - toMs(st.lastModifiedTime) > CACHE_TTL_MS) {
      try { fs.unlinkSync(path); } catch (e) { /* 删除失败忽略 */ }
      return '';
    }
    return path;
  } catch (e) {
    return '';
  }
}

/** 先清过期文件，再按总量/文件数淘汰最旧；protectPath 为调用方即将写入的文件，不参与淘汰 */
function pruneCache(protectPath) {
  try {
    const fs = wx.getFileSystemManager();
    const dir = cacheDir();
    const now = Date.now();
    const items = [];
    let total = 0;
    fs.readdirSync(dir).forEach((name) => {
      const path = `${dir}/${name}`;
      try {
        const st = fs.statSync(path);
        if (!st.isFile()) return;
        items.push({ path, size: st.size, modified: toMs(st.lastModifiedTime) });
        total += st.size;
      } catch (e) { /* 单个文件读取失败忽略 */ }
    });

    // 1) 过期文件直接删除
    const alive = [];
    items.forEach((it) => {
      if (it.path !== protectPath && now - it.modified > CACHE_TTL_MS) {
        try { fs.unlinkSync(it.path); total -= it.size; return; } catch (e) { /* 删除失败则保留 */ }
      }
      alive.push(it);
    });

    // 2) 仍超预算时按最旧优先淘汰
    if (total <= CACHE_BUDGET && alive.length <= CACHE_MAX_FILES) return;
    alive.sort((a, b) => a.modified - b.modified);   // 最旧的先删
    let count = alive.length;
    for (let i = 0; i < alive.length; i++) {
      if (total <= CACHE_BUDGET && count <= CACHE_MAX_FILES) break;
      const it = alive[i];
      if (it.path === protectPath) continue;
      try {
        fs.unlinkSync(it.path);
        total -= it.size;
        count -= 1;
      } catch (e) { /* 删除失败忽略 */ }
    }
  } catch (e) { /* 清理失败不影响主流程 */ }
}

/** 把下载好的临时文件存入缓存，返回缓存路径（失败返回空串） */
function saveToCache(tempPath, taskId, resultExt) {
  try {
    const fs = wx.getFileSystemManager();
    let size = 0;
    try { size = fs.statSync(tempPath).size; } catch (e) { size = 0; }
    if (!size || size > CACHE_BUDGET) return '';   // 超预算的文件不缓存，避免挤占配额
    if (!ensureCacheDir()) return '';
    const target = cachePathOf(taskId, resultExt);
    try { fs.unlinkSync(target); } catch (e) { /* 目标不存在则忽略 */ }
    pruneCache(target);
    fs.copyFileSync(tempPath, target);
    return target;
  } catch (e) {
    return '';   // 缓存失败不影响正常使用，继续用临时文件
  }
}

/** 删除某任务的缓存（任务被删除时调用） */
function removeCachedResult(taskId) {
  if (!taskId || !ensureCacheDir()) return;
  try {
    const fs = wx.getFileSystemManager();
    const dir = cacheDir();
    fs.readdirSync(dir).forEach((name) => {
      if (name !== taskId && name.indexOf(`${taskId}.`) !== 0) return;
      try { fs.unlinkSync(`${dir}/${name}`); } catch (e) { /* 删除失败忽略 */ }
    });
  } catch (e) { /* 忽略 */ }
}

/** 下载结果文件到临时路径，返回 Promise<tempFilePath> */
function downloadToTemp(taskId, token, baseUrl) {
  return new Promise((resolve, reject) => {
    wx.downloadFile({
      url: baseUrl + '/api/download/' + taskId,
      header: { 'Authorization': 'Bearer ' + token },
      success: (res) => {
        if (res.statusCode === 200) {
          resolve(res.tempFilePath);
        } else {
          // 后端错误信息在响应体中，读取后展示
          const fs = wx.getFileSystemManager();
          try {
            const data = fs.readFileSync(res.tempFilePath, 'utf8');
            const err = JSON.parse(data);
            reject(err.detail || '下载失败');
          } catch (e) {
            reject('下载失败');
          }
        }
      },
      fail: () => reject('下载失败，请检查网络')
    });
  });
}

/**
 * 获取结果文件：优先命中本地缓存，未命中才走下载并写入缓存
 * @returns {Promise<string>} 本地文件路径
 */
function getResultFile(taskId, token, baseUrl, resultExt) {
  const cached = hitCache(taskId, resultExt);
  if (cached) return Promise.resolve(cached);
  return downloadToTemp(taskId, token, baseUrl).then((tempPath) =>
    saveToCache(tempPath, taskId, resultExt) || tempPath
  );
}

/** 保存视频到系统相册，授权被拒时引导去设置开启 */
function saveVideoToAlbum(filePath) {
  return new Promise((resolve, reject) => {
    wx.saveVideoToPhotosAlbum({
      filePath,
      success: () => resolve(),
      fail: (err) => {
        const msg = (err && err.errMsg) || '';
        if (msg.includes('cancel')) {
          // 用户主动取消，不提示
          resolve();
        } else if (msg.includes('auth') || msg.includes('deny') || msg.includes('authorize')) {
          wx.showModal({
            title: '需要相册权限',
            content: '保存视频到相册需要授权，请在设置中开启"保存到相册"权限',
            confirmText: '去设置',
            success: (res) => {
              if (res.confirm) wx.openSetting({});
            }
          });
          reject('');
        } else {
          reject('保存失败，请重试');
        }
      }
    });
  });
}

/** 将本地文件以文件消息转发到聊天（好友/群聊/文件传输助手） */
function shareFileToChat(filePath, fileName) {
  return new Promise((resolve, reject) => {
    if (!wx.canIUse('shareFileMessage')) {
      reject('当前微信版本过低，请升级微信后再转发');
      return;
    }
    wx.shareFileMessage({
      filePath,
      fileName,
      success: () => resolve(),
      fail: (err) => {
        const msg = (err && err.errMsg) || '';
        if (msg.includes('cancel')) {
          // 用户取消选择，不提示
          resolve();
        } else {
          reject('转发失败，请重试');
        }
      }
    });
  });
}

/** 保存文件到小程序本地（音频兜底，后续仍可转发分享） */
function saveFileToLocal(filePath) {
  // 已经是本地用户文件（如缓存文件）则无需再存
  if (filePath.indexOf(wx.env.USER_DATA_PATH) === 0) return Promise.resolve(filePath);
  return new Promise((resolve, reject) => {
    wx.saveFile({
      tempFilePath: filePath,
      success: (res) => resolve(res.savedFilePath),
      fail: () => reject('保存失败，文件可能超过本地存储限制')
    });
  });
}

/** 拼接分享文件名：保留原文件名主体，扩展名换成结果扩展名 */
function buildShareName(originalFilename, resultExt) {
  const base = originalFilename ? originalFilename.replace(/\.[^./]+$/, '') : 'result';
  return resultExt ? `${base}.${resultExt}` : (originalFilename || 'result');
}

/**
 * 下载结果文件并弹出操作面板（保存相册 / 转发聊天）
 * @param {Object} opts
 *   taskId: 任务ID
 *   token: 登录令牌
 *   baseUrl: 后端地址
 *   resultExt: 结果文件扩展名（不含点，由后端返回）
 *   originalFilename: 原始文件名（用于拼接分享文件名）
 */
function showDownloadActions(opts) {
  const { taskId, token, baseUrl, resultExt, originalFilename } = opts;
  const ext = (resultExt || '').toLowerCase();
  const isVideo = VIDEO_EXTS.includes(ext);
  const isAudio = AUDIO_EXTS.includes(ext);

  // 视频：保存相册 + 转发；音频/未知：转发（+ 本地兜底）
  const itemList = isVideo ? ['保存到相册', '转发给好友']
    : isAudio ? ['转发给好友']
    : ['转发给好友', '保存到本地'];
  const actions = isVideo ? ['save', 'share']
    : isAudio ? ['share']
    : ['share', 'local'];

  const pick = () => new Promise((resolve) => {
    if (itemList.length === 1) { resolve(0); return; }
    wx.showActionSheet({
      itemList,
      success: (res) => resolve(res.tapIndex),
      fail: () => resolve(-1)
    });
  });

  pick().then((index) => {
    if (index < 0) return;
    const action = actions[index];
    wx.showLoading({ title: '下载中...' });
    getResultFile(taskId, token, baseUrl, resultExt)
      .then((tempPath) => {
        const fileName = buildShareName(originalFilename, resultExt);
        if (action === 'save') {
          wx.showLoading({ title: '保存中...' });
          return saveVideoToAlbum(tempPath);
        }
        if (action === 'local') {
          wx.showLoading({ title: '保存中...' });
          return saveFileToLocal(tempPath);
        }
        return shareFileToChat(tempPath, fileName);
      })
      .then(() => {
        wx.hideLoading();
        if (action === 'save') wx.showToast({ title: '已保存到相册', icon: 'success' });
        if (action === 'local') wx.showToast({ title: '已保存到小程序', icon: 'none' });
        // 转发成功由微信会话界面返回，无需额外提示
      })
      .catch((msg) => {
        wx.hideLoading();
        if (msg) wx.showToast({ title: msg, icon: 'none' });
      });
  });
}

/** 是否为音频类结果（音频需跳独立播放页：innerAudioContext 本身没有界面） */
function isAudioExt(resultExt) {
  return AUDIO_EXTS.includes((resultExt || '').toLowerCase());
}

/** 结果音频播放页地址 */
function buildAudioPreviewUrl(taskId, resultExt) {
  return `${AUDIO_PREVIEW_PAGE}?taskId=${taskId}&ext=${(resultExt || '').toLowerCase()}`;
}

/** 文档预览（仅 doc/docx/xls/xlsx/ppt/pptx/pdf 等文档格式可打开） */
function openWithDocument(tempPath) {
  return new Promise((resolve, reject) => {
    wx.openDocument({
      filePath: tempPath,
      showMenu: true,
      success: () => resolve(),
      fail: () => reject('打开文件失败'),
    });
  });
}

/**
 * 下载结果文件并预览（按扩展名分流）
 * @param {string} taskId 任务ID
 * @param {string} token 登录令牌
 * @param {string} baseUrl 后端地址
 * @param {string} resultExt 结果文件扩展名（不含点，由后端返回）
 */
function previewResult(taskId, token, baseUrl, resultExt) {
  const ext = (resultExt || '').toLowerCase();

  // 音频：跳独立播放页（自带进度条/播放控制，兜底防止漏判）
  if (AUDIO_EXTS.includes(ext)) {
    wx.navigateTo({ url: buildAudioPreviewUrl(taskId, ext) });
    return Promise.resolve();
  }

  return getResultFile(taskId, token, baseUrl, ext).then((tempPath) => {
    // 视频：全屏预览播放（wx.openDocument 不支持视频）
    if (VIDEO_EXTS.includes(ext)) {
      return new Promise((resolve, reject) => {
        wx.previewMedia({
          sources: [{ url: tempPath, type: 'video' }],
          current: tempPath,
          success: () => resolve(),
          fail: () => reject('预览失败'),
        });
      });
    }

    // 文档及其他格式：沿用 wx.openDocument
    return openWithDocument(tempPath);
  });
}

module.exports = {
  showDownloadActions,
  previewResult,
  getResultFile,
  removeCachedResult,
  isAudioExt,
  buildAudioPreviewUrl,
};
