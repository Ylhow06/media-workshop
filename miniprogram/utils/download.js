// utils/download.js
// 结果文件的下载、保存与转发工具
//
// 背景：wx.openDocument 仅支持 doc/xls/ppt/pdf 等文档格式，无法打开视频/音频，
// 因此结果文件改用以下官方能力获取：
//  - 视频：wx.saveVideoToPhotosAlbum 保存到系统相册（需相册授权）
//  - 视频/音频：wx.shareFileMessage 以文件消息转发到聊天（基础库 2.16.1+）
//  - 音频兜底：wx.saveFile 保存到小程序本地

const VIDEO_EXTS = ['mp4', 'avi', 'mov', 'mkv', 'wmv', 'flv', 'webm', 'm4v'];
const AUDIO_EXTS = ['mp3', 'wav', 'aac', 'flac', 'ogg', 'wma', 'm4a'];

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
    downloadToTemp(taskId, token, baseUrl)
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

/** 下载结果文件并预览（wx.openDocument 打开） */
function previewResult(taskId, token, baseUrl) {
  return downloadToTemp(taskId, token, baseUrl).then((tempPath) => new Promise((resolve, reject) => {
    wx.openDocument({
      filePath: tempPath,
      showMenu: true,
      success: () => resolve(),
      fail: () => reject('打开文件失败'),
    });
  }));
}

module.exports = { showDownloadActions, previewResult };
