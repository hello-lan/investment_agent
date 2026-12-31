let currentSessionId=null,currentTaskId=null,currentEventSource=null,totalInputTokens=0,totalOutputTokens=0,currentAgentId=null,currentModelId=null,currentContextMode='chat',currentCollaborationMode='agent',currentThinkMode=false,currentFile=null,currentStreamState=null;
let currentGroupId=null,currentGroup=null;
let groupMap={};
let _shareMode=false,_shareExporting=false;
let allSessions=[],agentMap={},modelMap={},modelList=[],defaultModelId='';
let userScrolledUp=false, hasNewContentSinceScroll=false;

const MAX_UPLOAD_BYTES = 100 * 1024 * 1024;
const ALLOWED_EXTS = new Set(['.txt','.md','.pdf','.xlsx','.xls','.docx','.doc']);
let _toastTimer = null;

function showToast(message, type){
  let el = document.getElementById('appToast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'appToast';
    el.className = 'app-toast';
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    document.body.appendChild(el);
  }
  el.textContent = message || '';
  el.className = 'app-toast' + (type === 'error' ? ' is-error' : '');
  el.hidden = false;
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(function(){ el.hidden = true; }, 2500);
}

function _announceRunStatus(text){
  let el = document.getElementById('runStatusLive');
  if (!el) {
    el = document.createElement('div');
    el.id = 'runStatusLive';
    el.className = 'sr-only';
    el.setAttribute('aria-live', 'polite');
    document.body.appendChild(el);
  }
  el.textContent = '';
  requestAnimationFrame(function(){ el.textContent = text || ''; });
}
const STREAM_RENDER_INTERVAL_MS = 60;
const DATA_PATH_RE = /data[/\\](?:[^/\\\s`'"<>|]+[/\\])+[^/\\\s`'"<>|]+[/\\]?/gi;
const TITLE_GENERATE_MAX_USER_MSGS = 3;
const _titleGenerating = new Set();
const _titleGenSeq = Object.create(null);
const _titleOverrides = Object.create(null);
/** Fork 后需在用户首次发送消息时强制重命名的 session_id */
const _forceTitleSessions = new Set();

let _drawerNavStack = [];
let _drawerEscBound = false;
const DRAWER_WIDTH_KEY = 'fileDrawerWidth';
const DRAWER_MIN_WIDTH = 320;
const DRAWER_MAX_WIDTH_RATIO = 0.92;
let _drawerResizing = false;
let _drawerCurrentFile = null;
/** 抽屉打开来源：'tree' 目录树 | 'chat' 对话路径（默认） */
let _drawerOpenSource = 'chat';
let _drawerOutsideBound = false;

const LEFT_SPLIT_KEY = 'leftPanelHistoryRatio_v3';
/** 会话约 40% / 文件约 60%：兼顾会话可扫性与文件树展开空间 */
const LEFT_SPLIT_DEFAULT = 0.4;
const LEFT_SPLIT_MIN_PX = 120;
let _leftSplitResizing = false;
let _chatFileLoadedPaths = Object.create(null);
let _chatFileActiveRow = null;
let _chatFileCount = 0;
const FILE_VIEW_KEY = 'chatFileViewMode';
const FILE_FOCUS_KEY = 'chatFileFocusMode';
const STOCK_CODE_SEG_RE = /^\d{6}$/;
let _chatFileViewMode = 'list'; // list | icons
let _chatFileRootNodes = [];
let _chatFileIconPath = '';
let _chatFileIconNodes = [];
let _chatFileActivePath = '';
let _chatFileFocusMode = false;
let _chatFileFocusCodes = [];
let _chatFileFocusGroups = [];
let _chatFileFocusTimer = null;
let _chatFileFocusSeq = 0;

function escapeHtml(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}

const DEFAULT_AGENT_AVATAR = '/static/img/avatar-agent.svg';
const DEFAULT_GROUP_AVATAR = '/static/img/avatar-group.svg';
const DEFAULT_USER_AVATAR = '/static/img/avatar-user.svg';

function _agentAvatarSrc(agent){
  const path = agent && agent.avatar ? String(agent.avatar).replace(/^\/+/, '') : '';
  if (!path) return DEFAULT_AGENT_AVATAR;
  const version = agent.updated_at ? ('?v=' + encodeURIComponent(agent.updated_at)) : '';
  return '/data-files/' + path + version;
}

function _groupAvatarSrc(group){
  const path = group && group.avatar ? String(group.avatar).replace(/^\/+/, '') : '';
  if (!path) return DEFAULT_GROUP_AVATAR;
  const version = group.updated_at ? ('?v=' + encodeURIComponent(group.updated_at)) : '';
  return '/data-files/' + path + version;
}

function _msgIdentityHtml(role){
  const isUser = role === 'user';
  const agent = !isUser && currentAgentId ? agentMap[currentAgentId] : null;
  const name = isUser ? '我' : ((agent && agent.name) || 'Agent');
  const src = isUser ? DEFAULT_USER_AVATAR : _agentAvatarSrc(agent);
  const fallback = isUser ? DEFAULT_USER_AVATAR : DEFAULT_AGENT_AVATAR;
  return '<div class="msg-meta">' +
    '<img class="msg-avatar" alt="" src="' + escapeHtml(src) + '" onerror="this.onerror=null;this.src=\'' + fallback + '\'">' +
    '<span class="msg-name">' + escapeHtml(name) + '</span>' +
  '</div>';
}

/* ---- 群聊（多 Agent）身份与气泡 ---- */

const _MEMBER_COLORS = ['#1a73e8', '#188038', '#d93025', '#9334e6', '#e37400', '#0b8043', '#c5221f', '#1967d2'];

function _memberColor(key){
  const s = String(key || '');
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return _MEMBER_COLORS[h % _MEMBER_COLORS.length];
}

function _identityFor(ev){
  const speaker = ev && ev.speaker ? String(ev.speaker) : '';
  const agent = speaker ? agentMap[speaker] : null;
  const avatar = (ev && ev.avatar) || (agent && agent.avatar) || (speaker === 'host' && currentGroup && currentGroup.avatar) || '';
  return {
    speaker,
    name: (ev && ev.speaker_name) || (agent && agent.name) || speaker || '成员',
    avatar,
    color: _memberColor(speaker || (ev && ev.speaker_name) || ''),
    isHost: speaker === 'host',
  };
}

function _msgIdentityHtmlFor(identity){
  const fallback = DEFAULT_AGENT_AVATAR;
  const src = identity.avatar ? _agentAvatarSrc({avatar: identity.avatar}) : fallback;
  const colorStyle = identity.color ? ' style="color:' + identity.color + '"' : '';
  return '<div class="msg-meta">' +
    '<img class="msg-avatar" alt="" src="' + escapeHtml(src) + '" onerror="this.onerror=null;this.src=\'' + fallback + '\'">' +
    '<span class="msg-name"' + colorStyle + '>' + escapeHtml(identity.name) + '</span>' +
  '</div>';
}

function _appendSpeakerBubble(identity, md, messageId, taskId){
  const colorStyle = identity.color ? ' style="--member-color:' + identity.color + '"' : '';
  const idAttr = messageId ? ' data-message-id="' + escapeHtml(String(messageId)) + '"' : '';
  const taskAttr = taskId ? ' data-task-id="' + escapeHtml(String(taskId)) + '"' : '';
  const node = _appendShareRow(
    '<div class="msg assistant member"' + colorStyle + idAttr + taskAttr + '>' +
      _msgIdentityHtmlFor(identity) +
      '<div class="msg-bubble">' + renderMarkdown(md) + '</div>' +
      _msgCopyBtnHtml(true) +
    '</div>'
  );
  _setMsgCopyText(node, md);
  if (messageId) node.dataset.messageId = String(messageId);
  if (taskId) node.dataset.taskId = String(taskId);
  if (window.MdCharts) window.MdCharts.enhance(node.querySelector('.msg-bubble') || node);
  return node;
}

function _appendRouteHint(ev){
  const direct = !!ev.direct;
  const names = (ev.members || []).map(m => {
    if (!m || !m.name) return '';
    const score = direct || m.score === null || m.score === undefined
      ? ''
      : '(' + Number(m.score).toFixed(2) + ')';
    return m.name + score;
  }).filter(Boolean);
  if (!names.length) return;
  const roundTag = ev.round ? '<span class="route-round">第 ' + escapeHtml(String(ev.round)) + ' 轮</span>' : '';
  const directTag = direct
    ? '<span class="route-round route-direct" title="用户在输入框中直接指定，跳过主持人路由">直接指派</span>'
    : '';
  const skipped = (ev.skipped || [])
    .filter(s => s && s.name)
    .map(s => s.name + '(' + Number(s.score || 0).toFixed(2) + ')');
  const skipTag = skipped.length
    ? '<span class="route-round" title="低于匹配阈值，未派发">跳过 ' + escapeHtml(skipped.join('、')) + '</span>'
    : '';
  _append(
    '<div class="route-hint">' +
      '<span class="route-host">' + escapeHtml(ev.speaker_name || '主持人') + '</span>' +
      '<span class="route-arrow">→</span>' +
      '<span class="route-targets">@' + escapeHtml(names.join('、')) + '</span>' +
      directTag +
      roundTag +
      skipTag +
    '</div>'
  );
}

function _appendRoundDivider(ev){
  const round = ev.round ? String(ev.round) : '';
  const maxRounds = ev.max_rounds ? String(ev.max_rounds) : '';
  const label = round
    ? '第 ' + round + ' 轮讨论' + (maxRounds ? ' / 最多 ' + maxRounds + ' 轮' : '')
    : '新一轮讨论';
  _append('<div class="round-divider"><span class="round-label">' + escapeHtml(label) + '</span></div>');
}

function _msgCopyBtnHtml(withShare, withUserExtras){
  const share = withShare
    ? '<button type="button" class="btn-share-msg" title="分享" aria-label="分享">' +
        '<svg width="16" height="16" viewBox="0 0 256 256" fill="currentColor" aria-hidden="true"><path d="M240.49,103.52l-80-80A12,12,0,0,0,140,32V68.74c-25.76,3.12-53.66,15.89-76.75,35.47-29.16,24.74-47.32,56.69-51.14,90A16,16,0,0,0,39.67,207h0c10.46-11.14,47-45.74,100.33-50.42V192a12,12,0,0,0,20.48,8.48l80-80A12,12,0,0,0,240.49,103.52ZM164,163V144a12,12,0,0,0-12-12c-49,0-86.57,21.56-109.79,40.11,7.13-18.16,19.63-35.22,36.57-49.59C101.3,103.41,128.67,92,152,92a12,12,0,0,0,12-12V61l51,51Z"/></svg>' +
      '</button>'
    : '';
  const fork = withShare
    ? '<button type="button" class="btn-fork-msg" title="从此处开新会话" aria-label="从此处开新会话">' +
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="6" r="2"/><circle cx="6" cy="18" r="2"/><circle cx="18" cy="18" r="2"/><path d="M12 8v2a4 4 0 0 1-4 4H8"/><path d="M12 10a4 4 0 0 0 4 4h0"/><path d="M8 16v2"/><path d="M16 16v2"/></svg>' +
      '</button>'
    : '';
  const download = withShare
    ? '<button type="button" class="btn-download-log" title="下载本轮执行日志" aria-label="下载本轮执行日志">' +
        '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3.5v9.6"/><path d="M7.4 8.6 12 13.2l4.6-4.6"/><path d="M4.6 15.2v2.3A2.5 2.5 0 0 0 7.1 20h9.8a2.5 2.5 0 0 0 2.5-2.5v-2.3"/></svg>' +
      '</button>'
    : '';
  const userExtras = withUserExtras
    ? '<button type="button" class="btn-edit-msg" title="编辑并重跑" aria-label="编辑并重跑">' +
        '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>' +
      '</button>'
    : '';
  return '<div class="msg-actions">' +
    '<button type="button" class="btn-copy-msg" title="复制" aria-label="复制">' +
      '<svg class="icon-copy" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>' +
      '<svg class="icon-check" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>' +
    '</button>' + download + userExtras + fork + share + '</div>';
}

function _shareCheckHtml(){
  return '<label class="share-check">' +
    '<input type="checkbox" class="share-check-input" aria-label="选择这条消息">' +
    '<span class="share-check-dot" aria-hidden="true"></span>' +
  '</label>';
}

function _setMsgCopyText(node, text){
  if (node) node.dataset.copyText = String(text == null ? '' : text);
}

function _messageCopyText(msg){
  if (!msg) return '';
  if (typeof msg.dataset.copyText === 'string') return msg.dataset.copyText;
  const body = msg.querySelector('.bubble-content') || msg.querySelector('.msg-bubble');
  if (!body) return '';
  const clone = body.cloneNode(true);
  clone.querySelectorAll('.think-process, .thinking-inline, .model-reasoning').forEach(el => el.remove());
  return (clone.innerText || '').replace(/\u00a0/g, ' ').trim();
}

function _copyViaTextarea(text){
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (_) { ok = false; }
  ta.remove();
  return ok;
}

async function copyMessage(btn){
  const msg = btn.closest('.msg');
  const text = _messageCopyText(msg);
  let ok = false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      ok = true;
    }
  } catch (_) {}
  if (!ok) ok = _copyViaTextarea(text);
  if (!ok) return;
  btn.classList.add('copied');
  btn.title = '已复制';
  btn.setAttribute('aria-label', '已复制');
  clearTimeout(btn._copyTimer);
  btn._copyTimer = setTimeout(function(){
    btn.classList.remove('copied');
    btn.title = '复制';
    btn.setAttribute('aria-label', '复制');
  }, 1500);
}

/* ---- 下载本次对话的执行日志（trace_log 导出） ---- */

function _flashActionBtn(btn, text, ms){
  if (!btn) return;
  const prevTitle = btn.dataset.defaultTitle || btn.title;
  const prevAria = btn.dataset.defaultAria || btn.getAttribute('aria-label') || '';
  btn.dataset.defaultTitle = prevTitle;
  btn.dataset.defaultAria = prevAria;
  clearTimeout(btn._flashTimer);
  btn.title = text;
  btn.setAttribute('aria-label', text);
  btn._flashTimer = setTimeout(function(){
    btn.title = prevTitle;
    btn.setAttribute('aria-label', prevAria);
  }, ms || 1800);
}

function _filenameFromDisposition(header){
  const raw = String(header || '');
  const star = /filename\*=UTF-8''([^;]+)/i.exec(raw);
  if (star) {
    try { return decodeURIComponent(star[1].trim()); } catch (_) { return star[1].trim(); }
  }
  const plain = /filename="?([^";]+)"?/i.exec(raw);
  return plain ? plain[1].trim() : '';
}

async function downloadTraceLog(btn){
  const msg = btn && btn.closest ? btn.closest('.msg') : null;
  const taskId = (msg && msg.dataset.taskId) || '';
  const sid = currentSessionId || (msg && msg.dataset.sessionId) || '';
  if (!sid) {
    _flashActionBtn(btn, '暂无会话');
    return;
  }
  if (btn && btn.dataset.busy === '1') return;
  if (btn) {
    btn.dataset.busy = '1';
    btn.disabled = true;
    btn.classList.add('is-downloading');
  }
  try {
    const params = new URLSearchParams({ session_id: sid });
    if (taskId) params.set('task_id', taskId);
    const res = await fetch('/api/observability/export/traces?' + params.toString());
    if (!res.ok) {
      let detail = taskId ? '该轮任务暂无执行日志' : '该会话暂无执行日志';
      try {
        const data = await res.json();
        if (data && typeof data.detail === 'string') detail = data.detail;
      } catch (_) {}
      _flashActionBtn(btn, detail);
      return;
    }
    const blob = await res.blob();
    let filename = _filenameFromDisposition(res.headers.get('Content-Disposition'));
    if (!filename) {
      const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 15);
      filename = 'trace_' + sid.slice(0, 48)
        + (taskId ? '_' + taskId.slice(0, 32) : '')
        + '_' + stamp + '.json';
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function(){ URL.revokeObjectURL(url); }, 1500);
    _flashActionBtn(btn, taskId ? '已下载本轮日志' : '该条无任务记录，已导出整段会话');
  } catch (e) {
    _flashActionBtn(btn, '下载失败');
  } finally {
    if (btn) {
      btn.dataset.busy = '';
      btn.disabled = false;
      btn.classList.remove('is-downloading');
    }
  }
}

function _shareRows(){
  return Array.from(document.querySelectorAll('#messages .msg-row'));
}

function _selectedShareCount(){
  return document.querySelectorAll('#messages .share-check-input:checked').length;
}

function _updateShareCount(){
  const n = _selectedShareCount();
  const el = document.getElementById('shareCount');
  if (el && !_shareExporting) el.textContent = '已选 ' + n + ' 条';
  document.querySelectorAll('.share-dock-btn').forEach(function(btn){
    if (_shareExporting) return;
    btn.disabled = n === 0;
  });
}

function enterShareMode(msg){
  if (_shareExporting) return;
  const rows = _shareRows();
  rows.forEach(function(row){
    const input = row.querySelector('.share-check-input');
    if (input) input.checked = false;
  });
  const row = msg && msg.closest ? msg.closest('.msg-row') : null;
  if (!row) return;
  const input = row.querySelector('.share-check-input');
  if (input) input.checked = true;
  const idx = rows.indexOf(row);
  for (let i = idx - 1; i >= 0; i--) {
    const prev = rows[i].querySelector('.msg');
    if (prev && prev.classList.contains('user')) {
      const prevInput = rows[i].querySelector('.share-check-input');
      if (prevInput) prevInput.checked = true;
      break;
    }
  }
  _shareMode = true;
  _setGroupMembersOpen(false);
  const main = document.querySelector('.main');
  if (main) main.classList.add('share-mode');
  const messages = document.getElementById('messages');
  if (messages) messages.classList.add('share-mode');
  const header = document.getElementById('shareHeader');
  const dock = document.getElementById('shareDock');
  if (header) header.hidden = false;
  if (dock) dock.hidden = false;
  _updateShareCount();
  if (msg && msg.scrollIntoView) msg.scrollIntoView({ block: 'nearest' });
}

function exitShareMode(){
  if (_shareExporting) return;
  if (!_shareMode && !document.querySelector('.main.share-mode')) return;
  _shareMode = false;
  const main = document.querySelector('.main');
  if (main) main.classList.remove('share-mode');
  const messages = document.getElementById('messages');
  if (messages) messages.classList.remove('share-mode');
  const header = document.getElementById('shareHeader');
  const dock = document.getElementById('shareDock');
  if (header) header.hidden = true;
  if (dock) dock.hidden = true;
  document.querySelectorAll('#messages .share-check-input').forEach(function(input){
    input.checked = false;
  });
  _setShareBusy(false);
}

function _onShareKeydown(e){
  if (e.key !== 'Escape' || !_shareMode || _shareExporting) return;
  const drawer = document.getElementById('fileDrawer');
  if (drawer && drawer.classList.contains('open')) return;
  e.preventDefault();
  exitShareMode();
}

function _setShareBusy(busy){
  _shareExporting = !!busy;
  document.querySelectorAll('.share-dock-btn').forEach(function(btn){
    const label = btn.querySelector('.share-dock-label');
    if (busy) {
      btn.disabled = true;
      if (label) {
        if (!btn.dataset.label) btn.dataset.label = label.textContent;
        label.textContent = '生成中';
      }
    } else if (label && btn.dataset.label) {
      label.textContent = btn.dataset.label;
    }
  });
  if (!busy) _updateShareCount();
}

function _shareFilename(ext){
  const d = new Date();
  const p = function(n){ return String(n).padStart(2, '0'); };
  const stamp = d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '_' + p(d.getHours()) + p(d.getMinutes());
  return '对话分享_' + stamp + '.' + ext;
}

function _rasterizeImage(src, box){
  return new Promise(function(resolve){
    if (!src) { resolve(''); return; }
    if (String(src).indexOf('data:') === 0) { resolve(src); return; }
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = function(){
      try {
        const canvas = document.createElement('canvas');
        let w = img.naturalWidth || box || 64;
        let h = img.naturalHeight || box || 64;
        if (box) { w = box; h = box; }
        const maxEdge = 1600;
        if (w > maxEdge || h > maxEdge) {
          const ratio = Math.min(maxEdge / w, maxEdge / h);
          w = Math.max(1, Math.round(w * ratio));
          h = Math.max(1, Math.round(h * ratio));
        }
        canvas.width = Math.max(1, w);
        canvas.height = Math.max(1, h);
        canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
        resolve(canvas.toDataURL('image/png'));
      } catch (_) {
        resolve(src);
      }
    };
    img.onerror = function(){ resolve(src); };
    img.src = src;
  });
}

function _isSameOriginUrl(src){
  try {
    return new URL(src, window.location.origin).origin === window.location.origin;
  } catch (_) {
    return false;
  }
}

async function _buildShareSheet(){
  const sheet = document.createElement('div');
  sheet.className = 'share-export';
  const rows = _shareRows().filter(function(row){
    const input = row.querySelector('.share-check-input');
    return input && input.checked;
  });
  for (const row of rows) {
    const msg = row.querySelector('.msg');
    if (!msg) continue;
    const item = document.createElement('div');
    item.className = 'msg ' + (msg.classList.contains('user') ? 'user' : 'assistant');
    const meta = msg.querySelector('.msg-meta');
    if (meta) {
      const metaClone = meta.cloneNode(true);
      const avatar = metaClone.querySelector('.msg-avatar');
      if (avatar) {
        const png = await _rasterizeImage(avatar.currentSrc || avatar.src, 128);
        avatar.removeAttribute('onerror');
        if (png) avatar.src = png;
      }
      item.appendChild(metaClone);
    }
    const bubble = msg.querySelector('.msg-bubble');
    if (bubble) {
      const bubbleClone = bubble.cloneNode(true);
      bubbleClone.querySelectorAll('.path-chip').forEach(function(chip){
        const text = chip.querySelector('.path-text');
        const span = document.createElement('span');
        span.textContent = text ? text.textContent : (chip.textContent || '');
        chip.replaceWith(span);
      });
      bubbleClone.querySelectorAll('.think-process, .thinking-inline, .model-reasoning, .retry-area, .msg-actions').forEach(function(el){
        el.remove();
      });
      bubbleClone.querySelectorAll('button').forEach(function(el){ el.remove(); });
      // 图表是 SVG/canvas，克隆拿不到渲染结果，按索引换成原图的 PNG
      await _replaceChartsWithImages(bubble, bubbleClone);
      const imgs = Array.from(bubbleClone.querySelectorAll('img'));
      for (const img of imgs) {
        const src = img.getAttribute('src') || '';
        if (!src || src.indexOf('data:') === 0 || !_isSameOriginUrl(src)) continue;
        const png = await _rasterizeImage(src);
        if (png) img.src = png;
      }
      item.appendChild(bubbleClone);
    }
    sheet.appendChild(item);
  }
  return sheet;
}

// 导出前把图表按索引替换成静态 PNG（ECharts 的 SVG/canvas 无法直接克隆）
async function _replaceChartsWithImages(sourceBubble, cloneBubble){
  if (!sourceBubble || !cloneBubble) return;
  const srcCharts = Array.from(sourceBubble.querySelectorAll('.md-chart'));
  const cloneCharts = Array.from(cloneBubble.querySelectorAll('.md-chart'));
  if (!cloneCharts.length) return;
  for (let i = 0; i < cloneCharts.length; i++){
    const cloneEl = cloneCharts[i];
    const srcEl = srcCharts[i];
    let dataUrl = '';
    try {
      dataUrl = (srcEl && window.MdCharts)
        ? await window.MdCharts.chartToDataUrl(srcEl)
        : '';
    } catch (_) {
      dataUrl = '';
    }
    const canvas = cloneEl.querySelector('.md-chart-canvas');
    const titleEl = cloneEl.querySelector('.md-chart-title');
    if (dataUrl) {
      const img = document.createElement('img');
      img.src = dataUrl;
      img.className = 'md-chart-export-img';
      img.alt = titleEl ? titleEl.textContent : '图表';
      if (canvas) canvas.replaceWith(img); else cloneEl.appendChild(img);
    } else {
      const tip = document.createElement('div');
      tip.className = 'md-chart-error';
      tip.textContent = '图表未能导出';
      if (canvas) canvas.replaceWith(tip); else cloneEl.appendChild(tip);
    }
  }
}

async function _waitForImages(root){
  if (!root) return;
  const images = Array.from(root.querySelectorAll('img'));
  await Promise.all(images.map(function(img){
    if (img.complete) return Promise.resolve();
    return new Promise(function(resolve){
      img.addEventListener('load', resolve, { once: true });
      img.addEventListener('error', resolve, { once: true });
    });
  }));
}

async function _downloadShareImage(sheet){
  if (!window.html2canvas) {
    showToast('图片导出组件未加载，请刷新后重试', 'error');
    return;
  }
  await new Promise(function(resolve){
    requestAnimationFrame(function(){ requestAnimationFrame(resolve); });
  });
  const height = Math.ceil(sheet.scrollHeight);
  const width = Math.ceil(sheet.scrollWidth);
  const MAX = 16384;
  if (height < 1 || width < 1) throw new Error('empty share sheet');
  let scale = 2;
  if (height * scale > MAX || width * scale > MAX) {
    scale = Math.min(MAX / height, MAX / width, 2);
    scale = Math.floor(scale * 100) / 100;
  }
  if (scale < 1) {
    showToast('选中的消息太长，无法生成图片。请少选几条后再试。', 'error');
    return;
  }
  const canvas = await window.html2canvas(sheet, {
    scale: scale,
    useCORS: true,
    backgroundColor: '#ffffff',
    logging: false,
  });
  const blob = await new Promise(function(resolve){ canvas.toBlob(resolve, 'image/png'); });
  if (!blob) throw new Error('png');
  _triggerBlobDownload(blob, _shareFilename('png'));
}

async function _downloadSharePdf(sheet){
  if (!window.html2pdf) {
    showToast('PDF 导出组件未加载，请刷新后重试', 'error');
    return;
  }
  const worker = window.html2pdf().set({
    margin: [12, 12, 12, 12],
    filename: _shareFilename('pdf'),
    image: { type: 'jpeg', quality: 0.95 },
    html2canvas: { scale: 2, logging: false, useCORS: true, backgroundColor: '#ffffff' },
    jsPDF: { unit: 'mm', format: 'a4', orientation: 'portrait' },
    pagebreak: { mode: ['css', 'legacy'], avoid: '.msg' },
  }).from(sheet).save();
  if (worker && typeof worker.then === 'function') await worker;
}

async function _exportShare(kind){
  if (_shareExporting || !_shareMode) return;
  if (_selectedShareCount() === 0) return;
  _setShareBusy(true);
  let sheet = null;
  try {
    sheet = await _buildShareSheet();
    if (!sheet.firstElementChild) {
      showToast('请至少选择一条消息', 'error');
      return;
    }
    const host = document.createElement('div');
    host.className = 'share-export-host';
    sheet.style.position = 'relative';
    sheet.style.left = '0';
    sheet.style.top = '0';
    host.appendChild(sheet);
    document.body.appendChild(host);
    if (kind === 'pdf') await _downloadSharePdf(sheet);
    else await _downloadShareImage(sheet);
  } catch (err) {
    console.error(err);
    showToast('导出失败。内容太长或无法绘制时，请少选几条后再试。', 'error');
  } finally {
    if (sheet) {
      const host = sheet.parentNode;
      if (host && host.classList && host.classList.contains('share-export-host')) host.remove();
      else if (sheet.parentNode) sheet.parentNode.removeChild(sheet);
    }
    _setShareBusy(false);
  }
}

function _initShareMode(){
  const cancel = document.getElementById('shareCancel');
  if (cancel) cancel.addEventListener('click', exitShareMode);
  const imageBtn = document.getElementById('shareImageBtn');
  const pdfBtn = document.getElementById('sharePdfBtn');
  if (imageBtn) imageBtn.addEventListener('click', function(){ _exportShare('image'); });
  if (pdfBtn) pdfBtn.addEventListener('click', function(){ _exportShare('pdf'); });
  document.addEventListener('keydown', _onShareKeydown);
  const messages = document.getElementById('messages');
  if (messages) {
    messages.addEventListener('change', function(e){
      if (e.target && e.target.classList && e.target.classList.contains('share-check-input')) {
        _updateShareCount();
      }
    });
  }
}

function _pathExt(name){
  const m = String(name || '').toLowerCase().match(/(\.[a-z0-9]+)$/);
  return m ? m[1] : '';
}

function _inferPathFtype(displayPath){
  const p = String(displayPath || '').replace(/\\/g, '/');
  if (/\/$/.test(p)) return 'folder';
  const base = p.split('/').pop() || '';
  const ext = _pathExt(base);
  if (!ext) return 'folder';
  if (ext === '.json') return 'json';
  if (ext === '.pdf') return 'pdf';
  if (ext === '.md' || ext === '.markdown') return 'markdown';
  return 'text';
}

function _toApiPath(displayPath){
  let p = String(displayPath || '').trim().replace(/\\/g, '/');
  p = p.replace(/\/+$/, '');
  if (/^data\//i.test(p)) p = p.slice(5);
  return p;
}

function _displayDataPath(apiPath){
  const p = String(apiPath || '').replace(/\\/g, '/').replace(/^\/+/, '');
  return p ? ('data/' + p) : 'data';
}

function _buildPathChip(displayPath){
  const ftype = _inferPathFtype(displayPath);
  const apiPath = _toApiPath(displayPath);
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'path-chip';
  btn.dataset.path = apiPath;
  btn.dataset.ftype = ftype;
  btn.title = '打开 ' + displayPath;
  const icon = document.createElement('span');
  icon.className = 'path-icon path-icon-' + ftype;
  icon.setAttribute('aria-hidden', 'true');
  const text = document.createElement('span');
  text.className = 'path-text';
  text.textContent = displayPath.replace(/\\/g, '/');
  btn.appendChild(icon);
  btn.appendChild(text);
  return btn;
}

function _shouldSkipPathNode(node){
  let el = node.parentElement;
  while (el) {
    if (el.tagName === 'A' || el.tagName === 'BUTTON') return true;
    if (el.classList && el.classList.contains('path-chip')) return true;
    el = el.parentElement;
  }
  return false;
}

function linkifyDataPaths(html){
  const src = String(html || '');
  if (!src || !/data[/\\]/i.test(src)) return src;
  const wrap = document.createElement('div');
  wrap.innerHTML = src;
  const walker = document.createTreeWalker(wrap, NodeFilter.SHOW_TEXT, null);
  const nodes = [];
  let n;
  while ((n = walker.nextNode())) nodes.push(n);
  for (const textNode of nodes) {
    if (_shouldSkipPathNode(textNode)) continue;
    const value = textNode.nodeValue;
    if (!value || !/data[/\\]/i.test(value)) continue;
    DATA_PATH_RE.lastIndex = 0;
    let match;
    let last = 0;
    const frag = document.createDocumentFragment();
    let changed = false;
    while ((match = DATA_PATH_RE.exec(value)) !== null) {
      let raw = match[0];
      // Strip trailing punctuation that the char-class may have absorbed
      raw = raw.replace(/[.,;:!?，。；：！？、）)】》」』]+$/u, '');
      if (!raw || !/[/\\]/.test(raw.slice(4))) continue;
      const absEnd = match.index + match[0].length;
      const usedEnd = match.index + raw.length;
      if (match.index > last) {
        frag.appendChild(document.createTextNode(value.slice(last, match.index)));
      }
      frag.appendChild(_buildPathChip(raw));
      if (usedEnd < absEnd) {
        frag.appendChild(document.createTextNode(value.slice(usedEnd, absEnd)));
      }
      last = absEnd;
      changed = true;
    }
    if (!changed) continue;
    if (last < value.length) frag.appendChild(document.createTextNode(value.slice(last)));
    textNode.parentNode.replaceChild(frag, textNode);
  }
  return wrap.innerHTML;
}

function _safeUrl(url){
  const u = String(url || '').trim();
  if (!u) return '#';
  if (u.startsWith('/')) return u;
  try {
    const p = new URL(u, window.location.origin);
    if (['http:', 'https:', 'mailto:'].includes(p.protocol)) return p.href;
  } catch (_) {}
  return '#';
}

function _normalizeRendererArgs(args){
  if (args.length === 1 && args[0] && typeof args[0] === 'object') {
    return { href: args[0].href || '', title: args[0].title || '', text: args[0].text || '' };
  }
  return { href: args[0] || '', title: args[1] || '', text: args[2] || '' };
}

function _renderAssistantText(bodyEl, text){
  // 整体重渲染前释放旧图表实例，避免流式刷新时 ECharts 泄漏
  if (window.MdCharts && bodyEl) window.MdCharts.dispose(bodyEl);
  bodyEl.innerHTML = renderMarkdown(text);
  // 内容里已经没有图表时，撤销占满宽度的 class
  const msgEl = bodyEl && bodyEl.closest ? bodyEl.closest('.msg') : null;
  if (msgEl && !bodyEl.querySelector('.md-chart')) msgEl.classList.remove('has-chart');
}

function _scheduleAssistantRender(s, bodyEl){
  if (s.renderTimer) return;
  s.renderTimer = window.setTimeout(function(){
    s.renderTimer = null;
    _renderAssistantText(bodyEl, s.aText);
  }, STREAM_RENDER_INTERVAL_MS);
}

function _flushAssistantRender(s, bodyEl){
  if (s.renderTimer) {
    clearTimeout(s.renderTimer);
    s.renderTimer = null;
  }
  _renderAssistantText(bodyEl, s.aText);
}

function _finalizeAssistantRender(s){
  const b = s.replyBlock;
  if (!b) return;
  _flushAssistantRender(s, b.bodyEl);
  // 流式结束后才真正建图，中途只显示骨架
  if (window.MdCharts) window.MdCharts.enhance(b.bodyEl);
}

function _resetStreamRenderState(s){
  if (s.renderTimer) {
    clearTimeout(s.renderTimer);
    s.renderTimer = null;
  }
}

function _createStreamState(replyBlock){
  return {
    replyBlock: replyBlock || null,
    aText: '',
    reasoningText: '',
    pendingTool: null,
    thinkSteps: [],
    thinkStepSeq: 0,
    thinkLive: true,
    renderTimer: null,
    lastTextStep: null,
    memberStates: Object.create(null),
  };
}

function renderMarkdown(t){
  const src = String(t || '');
  // 先把 ```chart 图表块抽成占位符，剩下的才算 Markdown
  const charts = window.MdCharts ? window.MdCharts.extract(src) : null;
  const mdSrc = charts ? charts.text : src;
  if (!window.marked || !window.DOMPurify) {
    const plain = linkifyDataPaths(escapeHtml(mdSrc).replace(/\n/g, '<br>'));
    return charts && charts.blocks.length
      ? window.MdCharts.substitute(plain, charts.blocks)
      : plain;
  }
  try {
    marked.setOptions({ gfm: true, breaks: false, headerIds: false, mangle: false });
    const renderer = new marked.Renderer();
    renderer.link = function(...args){
      const { href, title, text } = _normalizeRendererArgs(args);
      const safe = _safeUrl(href);
      const tAttr = title ? ` title="${escapeHtml(title)}"` : '';
      return `<a href="${safe}" target="_blank" rel="noopener noreferrer"${tAttr}>${text}</a>`;
    };
    renderer.image = function(...args){
      const { href, title, text } = _normalizeRendererArgs(args);
      const safe = _safeUrl(href);
      const tAttr = title ? ` title="${escapeHtml(title)}"` : '';
      return `<img src="${safe}" alt="${escapeHtml(text || '')}" loading="lazy"${tAttr}>`;
    };
    const raw = marked.parse(mdSrc, { renderer });
    const withCharts = charts && charts.blocks.length
      ? window.MdCharts.substitute(raw, charts.blocks)
      : raw;
    const clean = DOMPurify.sanitize(withCharts, { USE_PROFILES: { html: true } });
    return linkifyDataPaths(clean);
  } catch (_) {
    const plain = linkifyDataPaths(escapeHtml(mdSrc).replace(/\n/g, '<br>'));
    return charts && charts.blocks.length
      ? window.MdCharts.substitute(plain, charts.blocks)
      : plain;
  }
}

/* ====== 加载状态 ====== */

function _showSkeleton(containerId, count){
  const el = document.getElementById(containerId);
  if (!el) return;
  let html = '';
  for (let i = 0; i < count; i++){
    html += '<div class="skeleton-item' + (i % 2 ? ' short' : '') + '"></div>';
  }
  el.innerHTML = html;
}

function _showSpinner(containerId, text){
  const el = document.getElementById(containerId);
  if (!el) return;
  el.innerHTML = '<div class="loading-spinner">' + escapeHtml(text || '加载中...') + '</div>';
}

/* ====== Agent list ====== */

async function loadAgents(){
  try {
    const agents = await fetch('/api/agents').then(r => r.json());
    Object.keys(agentMap).forEach(k => { delete agentMap[k]; });
    agents.forEach((a) => { agentMap[a.id] = a; });
    renderComposerAgents();
    renderGroupMembers();
    return agents;
  } catch(e) {
    console.error('loadAgents', e);
    return [];
  }
}

function resetUsageStats(){
  totalInputTokens = 0;
  totalOutputTokens = 0;
  updateStats();
}

function _modelDisplayName(modelId){
  if (!modelId) return '';
  const m = modelMap[modelId];
  return m ? (m.name || m.model || modelId) : modelId;
}

function _effectiveModelEntry(){
  if (currentModelId && modelMap[currentModelId]) return modelMap[currentModelId];
  if (currentGroupId && currentGroup) {
    const hostId = String(currentGroup.host_model_id || '').trim()
      || defaultModelId
      || ((modelList[0] && modelList[0].id) || '');
    return hostId ? modelMap[hostId] : null;
  }
  const agent = currentAgentId ? agentMap[currentAgentId] : null;
  const boundId = agent && String(agent.model_id || '').trim();
  if (boundId && modelMap[boundId]) return modelMap[boundId];
  if (defaultModelId && modelMap[defaultModelId]) return modelMap[defaultModelId];
  return modelList[0] || null;
}

let _thinkModeModelKey = null;

function _effectiveModelKey(){
  const model = _effectiveModelEntry();
  return model ? String(model.id || '') : '';
}

function _syncThinkModeUI(forceReset){
  const btn = document.getElementById('thinkModeLabel');
  if (!btn) return;
  const model = _effectiveModelEntry();
  const supports = !!(model && model.supports_thinking);
  const modelKey = _effectiveModelKey();
  if (!supports || currentGroupId) {
    btn.hidden = true;
    _thinkModeModelKey = modelKey;
    return;
  }
  if (forceReset || modelKey !== _thinkModeModelKey) {
    currentThinkMode = model.enable_thinking !== false && model.enable_thinking !== 0;
    _thinkModeModelKey = modelKey;
  }
  btn.hidden = false;
  btn.textContent = '思考';
  btn.classList.toggle('is-on', !!currentThinkMode);
  btn.setAttribute('aria-pressed', currentThinkMode ? 'true' : 'false');
  btn.title = currentThinkMode
    ? '深度思考已开启（点击关闭）· 模型内部推理，与左侧规划无关'
    : '深度思考已关闭（点击开启）· 模型内部推理，与左侧规划无关';
}

function toggleThinkMode(){
  const model = _effectiveModelEntry();
  if (!model || !model.supports_thinking || currentGroupId) return;
  currentThinkMode = !currentThinkMode;
  _syncThinkModeUI(false);
}

function _appendThinkMode(payload){
  const model = _effectiveModelEntry();
  if (!model || !model.supports_thinking || currentGroupId) return;
  payload.think_mode = !!currentThinkMode;
}

function _agentBoundModelLabel(agent){
  if (!agent) return '系统默认';
  const boundId = (agent.model_id || '').trim();
  if (!boundId) return '系统默认';
  return _modelDisplayName(boundId) || boundId;
}

function _effectiveModelLabel(){
  if (currentModelId) return _modelDisplayName(currentModelId) || currentModelId;
  const agent = currentAgentId ? agentMap[currentAgentId] : null;
  return _agentBoundModelLabel(agent);
}

function _groupHostModelLabel(group){
  const configuredId = String((group && group.host_model_id) || '').trim();
  const fallbackId = defaultModelId || ((modelList[0] && modelList[0].id) || '');
  const effectiveId = configuredId || fallbackId;
  if (!effectiveId) return '未配置';
  return _modelDisplayName(effectiveId) || effectiveId;
}

function _groupMemberParticipants(){
  if (!currentGroup) return [];
  const participants = [{
    id: 'host',
    name: String(currentGroup.host_name || '').trim() || '主持人',
    avatar: _groupAvatarSrc(currentGroup),
    fallback: DEFAULT_GROUP_AVATAR,
    isHost: true,
    missing: false,
  }];
  const seen = new Set();
  const memberIds = Array.isArray(currentGroup.member_agent_ids)
    ? currentGroup.member_agent_ids
    : [];
  memberIds.forEach(rawId => {
    const id = String(rawId || '').trim();
    if (!id || seen.has(id)) return;
    seen.add(id);
    const agent = agentMap[id];
    if (agent) {
      participants.push({
        id,
        name: String(agent.name || '').trim() || '未命名成员',
        avatar: _agentAvatarSrc(agent),
        fallback: DEFAULT_AGENT_AVATAR,
        isHost: false,
        missing: false,
      });
      return;
    }
    participants.push({
      id,
      name: '成员已删除',
      avatar: DEFAULT_AGENT_AVATAR,
      fallback: DEFAULT_AGENT_AVATAR,
      isHost: false,
      missing: true,
    });
  });
  return participants;
}

function _setGroupMembersOpen(open, restoreFocus){
  const toggle = document.getElementById('groupMembersToggle');
  const panel = document.getElementById('groupMembersPanel');
  const canOpen = !!(open && currentGroupId && currentGroup);
  if (panel) panel.hidden = !canOpen;
  if (toggle) toggle.setAttribute('aria-expanded', canOpen ? 'true' : 'false');
  if (!canOpen && restoreFocus && toggle) toggle.focus();
}

function renderGroupMembers(){
  const root = document.getElementById('groupMembers');
  const toggle = document.getElementById('groupMembersToggle');
  const avatarStack = document.getElementById('groupMemberAvatarStack');
  const countEl = document.getElementById('groupMemberCount');
  const panelCountEl = document.getElementById('groupMembersPanelCount');
  const list = document.getElementById('groupMembersList');
  if (!root || !toggle || !avatarStack || !countEl || !panelCountEl || !list) return;

  if (!currentGroupId || !currentGroup) {
    root.hidden = true;
    _setGroupMembersOpen(false);
    avatarStack.innerHTML = '';
    list.innerHTML = '';
    return;
  }

  const participants = _groupMemberParticipants();
  const count = participants.length;
  root.hidden = false;
  countEl.textContent = String(count);
  panelCountEl.textContent = count + ' 人';
  toggle.setAttribute('aria-label', '查看群成员，共 ' + count + ' 人');
  toggle.title = '查看群成员';

  const visible = participants.slice(0, 3);
  avatarStack.innerHTML = visible.map(p =>
    '<img class="group-member-avatar" src="' + escapeHtml(p.avatar) + '" alt="" ' +
      'onerror="this.onerror=null;this.src=\'' + p.fallback + '\'">'
  ).join('') + (count > visible.length
    ? '<span class="group-member-avatar group-member-overflow">+' + (count - visible.length) + '</span>'
    : '');

  list.innerHTML = participants.map(p =>
    '<div class="group-member-row' + (p.missing ? ' is-missing' : '') + '">' +
      '<img class="group-member-row-avatar" src="' + escapeHtml(p.avatar) + '" alt="" ' +
        'onerror="this.onerror=null;this.src=\'' + p.fallback + '\'">' +
      '<span class="group-member-row-name">' + escapeHtml(p.name) + '</span>' +
      (p.isHost ? '<span class="group-member-host-badge">主持人</span>' : '') +
    '</div>'
  ).join('');
}

function _initGroupMembers(){
  const toggle = document.getElementById('groupMembersToggle');
  const panel = document.getElementById('groupMembersPanel');
  if (!toggle || !panel) return;
  toggle.addEventListener('click', function(e){
    e.stopPropagation();
    _setGroupMembersOpen(panel.hidden);
  });
  document.addEventListener('click', function(e){
    if (panel.hidden) return;
    if (toggle.contains(e.target) || panel.contains(e.target)) return;
    _setGroupMembersOpen(false);
  });
  document.addEventListener('keydown', function(e){
    if (e.key !== 'Escape' || panel.hidden) return;
    e.preventDefault();
    _setGroupMembersOpen(false, true);
  });
}

function _refreshAgentModelUI(){
  if (currentGroupId && currentGroup) {
    const modelEl = document.getElementById('centerModelName');
    if (modelEl) modelEl.textContent = _groupHostModelLabel(currentGroup);
    renderGroupMembers();
    _syncThinkModeUI(false);
    return;
  }
  const agent = currentAgentId ? agentMap[currentAgentId] : null;
  if (!agent) return;

  const header = document.getElementById('centerHeader');
  const nameEl = document.getElementById('centerAgentName');
  const modelEl = document.getElementById('centerModelName');
  if (header && nameEl) {
    header.style.display = '';
    nameEl.textContent = agent.name;
  }
  if (modelEl) modelEl.textContent = _effectiveModelLabel();
  renderGroupMembers();
  _syncThinkModeUI(false);
}

async function _initGroupMode(groupId){
  try {
    const g = await fetch('/api/groups/' + encodeURIComponent(groupId)).then(r => r.json());
    if (!g || !g.id) return false;
    groupMap[g.id] = g;
    currentGroup = g;
    currentGroupId = g.id;
    currentAgentId = null;
    _setGroupMembersOpen(false);
    const header = document.getElementById('centerHeader');
    const nameEl = document.getElementById('centerAgentName');
    const modelEl = document.getElementById('centerModelName');
    if (header) header.style.display = '';
    if (nameEl) nameEl.textContent = '群聊 · ' + (g.name || '');
    if (modelEl) modelEl.textContent = _groupHostModelLabel(g);
    renderComposerAgents();
    renderGroupMembers();
    return true;
  } catch (e) {
    console.error('initGroupMode', e);
    return false;
  }
}

async function selectGroup(id){
  const group = groupMap[id];
  if (!group) return;
  exitShareMode();
  currentAgentId = null;
  currentModelId = null;
  const ok = await _initGroupMode(id);
  if (!ok) return;
  currentSessionId = null;
  _renderWelcome();
  resetUsageStats();
  setUserMsgCount(0);
  renderComposerAgents();
  loadSessions();
}

function _exitGroupMode(){
  currentGroupId = null;
  currentGroup = null;
  renderGroupMembers();
  renderComposerAgents();
  _refreshAgentModelUI();
  loadSessions();
}

function selectAgent(id, silent){
  currentAgentId = id;
  const agent = agentMap[id];
  renderComposerAgents();
  if (!agent) return;

  // 切换 Agent 时重置为该 Agent 绑定模型（默认）
  currentModelId = null;
  _refreshAgentModelUI();

  if (!silent) {
    exitShareMode();
    currentSessionId = null;
    _renderWelcome();
    resetUsageStats();
    setUserMsgCount(0);
  }
  loadSessions();
}

function _composerEntries(){
  const entries = [];
  Object.values(agentMap).forEach(a => {
    if (a && a.show_in_composer) {
      entries.push({
        kind: 'agent',
        id: a.id,
        name: a.name,
        sort: Number(a.composer_sort) || 0,
        created_at: a.created_at,
        data: a,
      });
    }
  });
  Object.values(groupMap).forEach(g => {
    if (g && g.show_in_composer) {
      entries.push({
        kind: 'group',
        id: g.id,
        name: g.name,
        sort: Number(g.composer_sort) || 0,
        created_at: g.created_at,
        data: g,
      });
    }
  });
  entries.sort((a, b) => {
    if (a.sort !== b.sort) return a.sort - b.sort;
    return String(a.created_at || '').localeCompare(String(b.created_at || ''));
  });
  return entries;
}

function renderComposerAgents(){
  const el = document.getElementById('composerAgents');
  if (!el) return;
  const entries = _composerEntries();
  if (!entries.length) {
    el.hidden = true;
    el.innerHTML = '';
    return;
  }
  el.hidden = false;
  el.innerHTML = entries.map(entry => {
    const isGroup = entry.kind === 'group';
    const active = isGroup
      ? entry.id === currentGroupId
      : (!currentGroupId && entry.id === currentAgentId);
    const avatar = isGroup ? _groupAvatarSrc(entry.data) : _agentAvatarSrc(entry.data);
    const fallback = isGroup ? DEFAULT_GROUP_AVATAR : DEFAULT_AGENT_AVATAR;
    const label = entry.name || (isGroup ? '群聊' : 'Agent');
    const title = isGroup ? label + ' · 群聊' : label;
    return '<button type="button" class="composer-agent-chip' + (active ? ' active' : '') +
      (isGroup ? ' is-group' : '') + '" data-kind="' + entry.kind +
      '" data-id="' + escapeHtml(entry.id) + '" aria-pressed="' + (active ? 'true' : 'false') +
      '" title="' + escapeHtml(title) + '">' +
      '<img alt="" src="' + escapeHtml(avatar) + '" onerror="this.onerror=null;this.src=\'' + fallback + '\'">' +
      '<span>' + escapeHtml(label) + '</span>' +
    '</button>';
  }).join('');
}

function _initComposerAgents(){
  const el = document.getElementById('composerAgents');
  if (!el) return;
  el.addEventListener('click', (e) => {
    const btn = e.target.closest('.composer-agent-chip');
    if (!btn) return;
    const kind = btn.getAttribute('data-kind') || 'agent';
    const id = btn.getAttribute('data-id');
    if (!id) return;
    if (kind === 'group') {
      if (id === currentGroupId) return;
      selectGroup(id);
      return;
    }
    if (id === currentAgentId && !currentGroupId) return;
    if (currentGroupId) {
      currentGroup = null;
      currentGroupId = null;
    }
    selectAgent(id);
  });
}

// 默认选中输入框上方胶囊中的第一个成员（Agent 或群聊）
async function _selectFirstComposerEntry(){
  const entries = _composerEntries();
  for (const entry of entries) {
    if (entry.kind === 'group') {
      exitShareMode();
      currentAgentId = null;
      currentModelId = null;
      const ok = await _initGroupMode(entry.id);
      if (ok) return true;
      currentGroupId = null;
      currentGroup = null;
      continue;
    }
    currentGroupId = null;
    currentGroup = null;
    currentAgentId = entry.id;
    currentModelId = null;
    renderComposerAgents();
    _refreshAgentModelUI();
    return true;
  }
  return false;
}

async function loadGroups(){
  try {
    const groups = await fetch('/api/groups').then(r => r.json());
    Object.keys(groupMap).forEach(k => { delete groupMap[k]; });
    (Array.isArray(groups) ? groups : []).forEach(g => { if (g && g.id) groupMap[g.id] = g; });
    renderComposerAgents();
    return groups;
  } catch(e) {
    console.error('loadGroups', e);
    return [];
  }
}

async function loadModels(){
  try {
    const data = await fetch('/api/settings/models').then(r => r.json());
    modelList = data.list || [];
    defaultModelId = data.default || '';
    Object.keys(modelMap).forEach(k => { delete modelMap[k]; });
    modelList.forEach(m => { modelMap[m.id] = m; });
    _refreshAgentModelUI();
    return modelList;
  } catch(e) {
    console.error('loadModels', e);
    modelList = [];
    defaultModelId = '';
    return [];
  }
}

/* ====== Sessions (right panel) ====== */

const _SESSION_TZ = 'Asia/Shanghai'; // UTC+8

function _parseSessionDate(iso){
  const raw = String(iso || '').trim();
  if (!raw) return null;
  let d = new Date(raw);
  if (isNaN(d.getTime())) d = new Date(raw.replace(' ', 'T'));
  if (isNaN(d.getTime())) return null;
  return d;
}

function _sessionPartsInTz(d){
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: _SESSION_TZ,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(d);
  const map = {};
  for (const p of parts) {
    if (p.type !== 'literal') map[p.type] = p.value;
  }
  return {
    year: map.year,
    month: map.month,
    day: map.day,
    hour: map.hour,
    minute: map.minute,
    dateKey: map.year + '-' + map.month + '-' + map.day,
  };
}

function _sessionGroupKey(iso){
  const d = _parseSessionDate(iso);
  if (!d) return 'earlier';
  const that = _sessionPartsInTz(d);
  const today = _sessionPartsInTz(new Date());
  const startThat = Date.UTC(+that.year, +that.month - 1, +that.day);
  const startToday = Date.UTC(+today.year, +today.month - 1, +today.day);
  const diffDays = Math.round((startToday - startThat) / 86400000);
  if (diffDays <= 0) return 'today';
  if (diffDays === 1) return 'yesterday';
  if (diffDays < 7) return 'week';
  if (diffDays < 30) return 'month';
  return 'earlier';
}

const _SESSION_GROUP_LABELS = {
  today: '今天',
  yesterday: '昨天',
  week: '近 7 天',
  month: '近 30 天',
  earlier: '更早',
};

function _formatSessionTime(iso){
  const raw = String(iso || '');
  const d = _parseSessionDate(iso);
  if (!d) return raw.slice(5, 16) || '';
  const p = _sessionPartsInTz(d);
  const group = _sessionGroupKey(iso);
  if (group === 'today' || group === 'yesterday') return p.hour + ':' + p.minute;
  return p.year + '-' + p.month + '-' + p.day;
}

function _renderSessionRow(s){
  const active = s.id === currentSessionId ? ' active' : '';
  const running = s.status === 'running';
  const naming = !running && _titleGenerating.has(s.id);
  const runningCls = running ? ' is-running' : (naming ? ' is-naming' : '');
  const spinner = running
    ? '<span class="running-spinner" aria-hidden="true"></span>'
    : (naming ? '<span class="running-spinner title-spinner" aria-hidden="true"></span>' : '');
  const title = _titleOverrides[s.id] || s.title || '未命名';
  const safeTitle = escapeHtml(title).replace(/"/g, '&quot;');
  const time = _formatSessionTime(s.updated_at || s.created_at);
  return `<div class="session-row${active}${runningCls}" data-sid="${s.id}" role="button" tabindex="0" onclick="loadSession('${s.id}')" onkeydown="handleSessionRowKey(event, '${s.id}')" title="${safeTitle}">
    <div class="sess-title">${spinner}<span class="sess-title-text">${escapeHtml(title)}</span></div>
    <span class="sess-meta">${escapeHtml(time)}</span>
    <button type="button" class="btn-del" onclick="event.stopPropagation();deleteSession('${s.id}')" aria-label="删除会话" title="删除">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
    </button>
  </div>`;
}

function handleSessionRowKey(event, sid){
  if (!event || (event.key !== 'Enter' && event.key !== ' ')) return;
  if (event.target && event.target.closest && event.target.closest('.btn-del')) return;
  event.preventDefault();
  loadSession(sid);
}

async function loadSessions(){
  const list = document.getElementById('historyList');
  const countEl = document.getElementById('historyCount');
  _showSkeleton('historyList', 4);
  try {
    allSessions = await fetch('/api/sessions').then(r => r.json());
  } catch(e) {
    allSessions = [];
  }

  const filtered = currentGroupId
    ? allSessions.filter(s => s.group_id === currentGroupId)
    : (currentAgentId ? allSessions.filter(s => s.agent_id === currentAgentId) : []);

  countEl.textContent = filtered.length ? String(filtered.length) : '';

  if (!filtered.length) {
    list.innerHTML = '<div class="history-empty">暂无历史会话</div>';
    return;
  }

  let html = '';
  let lastGroup = null;
  filtered.forEach(s => {
    const group = _sessionGroupKey(s.updated_at || s.created_at);
    if (group !== lastGroup) {
      html += '<div class="history-group-label">' + _SESSION_GROUP_LABELS[group] + '</div>';
      lastGroup = group;
    }
    html += _renderSessionRow(s);
  });
  list.innerHTML = html;
}

function _userMsgCountEl(){
  let el = document.getElementById('userMsgCount');
  if (!el) {
    el = document.createElement('span');
    el.id = 'userMsgCount';
    el.hidden = true;
    el.textContent = '0';
    const main = document.querySelector('.main') || document.body;
    main.insertBefore(el, main.firstChild);
  }
  return el;
}

function getUserMsgCount(){
  const n = parseInt(_userMsgCountEl().textContent, 10);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

function setUserMsgCount(n){
  const v = Math.max(0, Number(n) || 0);
  _userMsgCountEl().textContent = String(v);
}

function incrementUserMsgCount(){
  setUserMsgCount(getUserMsgCount() + 1);
}

function _countUserMessages(messages){
  return (messages || []).filter(m => m && m.role === 'user').length;
}

function _sessionRowEl(sid){
  return document.querySelector('.session-row[data-sid="' + sid + '"]');
}

function _setActiveSession(sid){
  document.querySelectorAll('.session-row.active').forEach(el => {
    if (!sid || el.getAttribute('data-sid') !== sid) el.classList.remove('active');
  });
  if (!sid) return;
  const row = _sessionRowEl(sid);
  if (row) row.classList.add('active');
}

function _updateHistoryCount(){
  const countEl = document.getElementById('historyCount');
  if (!countEl) return;
  const n = currentAgentId
    ? allSessions.filter(s => s.agent_id === currentAgentId).length
    : 0;
  countEl.textContent = n ? String(n) : '';
}

function _markSessionRunning(sid){
  const s = allSessions.find(x => x.id === sid);
  if (s) {
    s.status = 'running';
    if (currentTaskId) s.current_task_id = currentTaskId;
  }
  const row = _sessionRowEl(sid);
  if (!row) return;
  row.classList.add('is-running');
  row.classList.remove('is-naming');
  const titleEl = row.querySelector('.sess-title');
  if (!titleEl) return;
  const old = titleEl.querySelector('.running-spinner');
  if (old) old.remove();
  const spin = document.createElement('span');
  spin.className = 'running-spinner';
  spin.setAttribute('aria-hidden', 'true');
  titleEl.insertBefore(spin, titleEl.firstChild);
}

function _clearSessionRunning(sid){
  const s = allSessions.find(x => x.id === sid);
  if (s && s.status === 'running') {
    s.status = 'active';
    s.current_task_id = null;
  }
  const row = sid ? _sessionRowEl(sid) : null;
  if (!row) return;
  row.classList.remove('is-running');
  const spin = row.querySelector('.running-spinner:not(.title-spinner)');
  if (spin) spin.remove();
}

function _insertSessionRow(session){
  const list = document.getElementById('historyList');
  if (!list) return;
  const empty = list.querySelector('.history-empty');
  if (empty) empty.remove();

  let label = null;
  for (const el of list.children) {
    if (el.classList && el.classList.contains('history-group-label') && el.textContent === _SESSION_GROUP_LABELS.today) {
      label = el;
      break;
    }
  }
  if (!label) {
    label = document.createElement('div');
    label.className = 'history-group-label';
    label.textContent = _SESSION_GROUP_LABELS.today;
    list.prepend(label);
  }
  label.insertAdjacentHTML('afterend', _renderSessionRow(session));
  _updateHistoryCount();
}

function _ensureSessionRow(session){
  const idx = allSessions.findIndex(x => x.id === session.id);
  if (idx >= 0) Object.assign(allSessions[idx], session);
  else allSessions.unshift(session);
  const stored = allSessions.find(x => x.id === session.id) || session;
  if (currentAgentId && stored.agent_id && stored.agent_id !== currentAgentId) return;
  if (!_sessionRowEl(stored.id)) _insertSessionRow(stored);
}

function _activateSentSession(sessionId, previewText){
  const existing = allSessions.find(x => x.id === sessionId);
  if (existing) {
    existing.status = 'running';
    if (currentTaskId) existing.current_task_id = currentTaskId;
    _setActiveSession(sessionId);
    _markSessionRunning(sessionId);
    return;
  }
  const title = (previewText || '').trim().slice(0, 50) || '未命名';
  const now = new Date().toISOString();
  _ensureSessionRow({
    id: sessionId,
    agent_id: currentAgentId,
    group_id: currentGroupId,
    conversation_type: currentGroupId ? 'group' : 'single',
    title: title,
    status: 'running',
    current_task_id: currentTaskId,
    created_at: now,
    updated_at: now,
    context_mode: currentContextMode,
  });
  _setActiveSession(sessionId);
}

function _markSessionNaming(sid){
  const row = _sessionRowEl(sid);
  if (!row || row.classList.contains('is-running')) return;
  row.classList.add('is-naming');
  const titleEl = row.querySelector('.sess-title');
  if (titleEl && !titleEl.querySelector('.title-spinner')) {
    const spin = document.createElement('span');
    spin.className = 'running-spinner title-spinner';
    spin.setAttribute('aria-hidden', 'true');
    titleEl.insertBefore(spin, titleEl.firstChild);
  }
}

function _clearSessionNaming(sid){
  const row = _sessionRowEl(sid);
  if (!row) return;
  row.classList.remove('is-naming');
  const spin = row.querySelector('.title-spinner');
  if (spin) spin.remove();
}

function _applySessionTitle(sid, title){
  _titleGenerating.delete(sid);
  const display = (title || '').trim() || '未命名';
  _titleOverrides[sid] = display;
  const s = allSessions.find(x => x.id === sid);
  if (s) s.title = display;
  const row = _sessionRowEl(sid);
  if (!row) return;
  row.classList.remove('is-naming');
  row.setAttribute('title', display);
  const textEl = row.querySelector('.sess-title-text');
  if (textEl) textEl.textContent = display;
  const spin = row.querySelector('.title-spinner');
  if (spin) spin.remove();
}

async function maybeGenerateSessionTitle(sessionId, opts){
  if (!sessionId) return;
  const force = !!(opts && opts.force);
  if (!force && getUserMsgCount() > TITLE_GENERATE_MAX_USER_MSGS) return;

  const seq = (_titleGenSeq[sessionId] || 0) + 1;
  _titleGenSeq[sessionId] = seq;
  _titleGenerating.add(sessionId);
  _markSessionNaming(sessionId);

  try {
    const res = await fetch('/api/sessions/' + encodeURIComponent(sessionId) + '/title', {
      method: 'POST',
    });
    if (_titleGenSeq[sessionId] !== seq) return;
    if (!res.ok) throw new Error('title http ' + res.status);
    const data = await res.json();
    _applySessionTitle(sessionId, data.title || '');
  } catch (e) {
    if (_titleGenSeq[sessionId] !== seq) return;
    _titleGenerating.delete(sessionId);
    _clearSessionNaming(sessionId);
  }
}

async function loadSession(sid){
  exitShareMode();
  // 如果有正在运行的 SSE 连接，先关闭
  _closeStreamConnection();

  currentSessionId = sid;
  _setActiveSession(sid);
  _showSpinner('messages', '加载会话中...');
  if (window.MdCharts) window.MdCharts.disposeDetached();

  // 检查是否是运行中的会话
  const sessionData = allSessions.find(s => s.id === sid);
  if (sessionData && sessionData.context_mode === 'full') {
    currentContextMode = 'full';
    updateContextModeChip();
  } else if (sessionData) {
    currentContextMode = 'chat';
    updateContextModeChip();
  }
  if (sessionData) _syncCollaborationMode(sessionData.collaboration_mode);
  if (sessionData && sessionData.status === 'running' && sessionData.current_task_id) {
    await _loadSessionPlanState(sid);
    await reconnectToTask(sid, sessionData.current_task_id);
    return;
  }

  try {
    const data = await fetch('/api/sessions/' + sid).then(r => r.json());
    if (data.session && data.session.agent_id && data.session.agent_id !== currentAgentId) {
      currentAgentId = data.session.agent_id;
      selectAgent(data.session.agent_id, true);
    }
    const c = document.getElementById('messages');
    c.innerHTML = '';
    if (window.MdCharts) window.MdCharts.disposeDetached();
    (data.messages || []).forEach(m => {
      if (m.role === 'user') {
        appendUserMsg(m.content, m.id, m.task_id);
      } else if (m.role === 'assistant') {
        if (m.speaker && m.speaker !== 'host') {
          _appendSpeakerBubble(_identityFor({
            speaker: m.speaker,
            speaker_name: m.speaker_name,
          }), m.content, m.id, m.task_id);
        } else if (m.speaker === 'host') {
          const identity = _identityFor({speaker: 'host', speaker_name: m.speaker_name || '主持人'});
          identity.color = '#1a73e8';
          _appendSpeakerBubble(identity, m.content, m.id, m.task_id);
        } else {
          appendAssistantMsg(m.content, m.id, m.task_id);
        }
      }
    });
    const sess = data.session || {};
    if (sess.conversation_type === 'group' && sess.group_id) {
      currentGroupId = sess.group_id;
      await _initGroupMode(sess.group_id);
      loadSessions();
    } else if (currentGroupId) {
      _exitGroupMode();
    }
    await _loadSessionPlanState(sid);
    currentContextMode = sess.context_mode === 'full' ? 'full' : 'chat';
    updateContextModeChip();
    _syncCollaborationMode(sess.collaboration_mode);
    totalInputTokens = sess.input_tokens || 0;
    totalOutputTokens = sess.output_tokens || 0;
    updateStats();
    setRunning(false);
    setUserMsgCount(_countUserMessages(data.messages));
    _scheduleChatFileFocusRefresh();
  } catch(e) {
    console.error('loadSession', e);
    setUserMsgCount(0);
  }
}

async function deleteSession(sid){
  if (!confirm('确认删除该会话？')) return;
  await fetch('/api/sessions/' + sid, {method:'DELETE'});
  if (currentSessionId === sid) {
    exitShareMode();
    currentSessionId = null;
    _renderWelcome();
    resetUsageStats();
    setUserMsgCount(0);
    _syncCollaborationMode('agent');
  }
  loadSessions();
}

function newSession(){
  exitShareMode();
  _closeStreamConnection();
  currentSessionId = null;
  currentContextMode = 'chat';
  updateContextModeChip();
  _syncCollaborationMode('agent');
  _renderWelcome();
  resetUsageStats();
  setUserMsgCount(0);
  setRunning(false);
  _setActiveSession(null);
  _scheduleChatFileFocusRefresh();
}

/* ====== Chat ====== */

function _append(html){
  const c = document.getElementById('messages');
  const d = document.createElement('div');
  d.innerHTML = html;
  const node = d.firstElementChild || d;
  c.appendChild(node);
  c.scrollTop = c.scrollHeight;
  return node;
}

function _appendShareRow(msgHtml){
  const row = _append('<div class="msg-row">' + _shareCheckHtml() + msgHtml + '</div>');
  return row.querySelector('.msg') || row;
}

function _fileExt(name){
  const i = String(name || '').lastIndexOf('.');
  return i >= 0 ? String(name).slice(i).toLowerCase() : '';
}

function triggerFileSelect(){
  const el = document.getElementById('fileInput');
  if (el) el.click();
}

function _validateAndSetFile(file){
  if (!file) return false;
  const ext = _fileExt(file.name);
  if (!ALLOWED_EXTS.has(ext)){
    showToast('不支持的文件类型，仅支持 txt/md/pdf/xlsx/xls/docx/doc', 'error');
    return false;
  }
  if (file.size > MAX_UPLOAD_BYTES){
    showToast('文件过大，最大支持 100MB', 'error');
    return false;
  }
  currentFile = file;
  const chip = document.getElementById('fileNameChip');
  const attachments = document.getElementById('composerAttachments');
  const sizeLabel = _formatSize(file.size);
  if (chip) chip.textContent = sizeLabel ? (file.name + ' (' + sizeLabel + ')') : file.name;
  if (attachments) attachments.hidden = false;
  return true;
}

function onFileSelected(e){
  const file = e?.target?.files?.[0] || null;
  if (!file){ clearFile(); return; }
  if (!_validateAndSetFile(file)) clearFile();
}

function clearFile(){
  currentFile = null;
  const el = document.getElementById('fileInput');
  if (el) el.value = '';
  const chip = document.getElementById('fileNameChip');
  const attachments = document.getElementById('composerAttachments');
  if (chip) chip.textContent = '';
  if (attachments) attachments.hidden = true;
}

function appendUserMsg(text, messageId, taskId){
  const w = document.getElementById('welcome'); if (w) w.remove();
  const idAttr = messageId ? ' data-message-id="' + escapeHtml(String(messageId)) + '"' : '';
  const taskAttr = taskId ? ' data-task-id="' + escapeHtml(String(taskId)) + '"' : '';
  const node = _appendShareRow(
    '<div class="msg user"' + idAttr + taskAttr + '>' +
      _msgIdentityHtml('user') +
      '<div class="msg-bubble">' + linkifyDataPaths(escapeHtml(text)) + '</div>' +
      _msgCopyBtnHtml(false, true) +
    '</div>'
  );
  _setMsgCopyText(node, text);
  if (messageId) node.dataset.messageId = String(messageId);
  if (taskId) node.dataset.taskId = String(taskId);
  return node;
}

function updateUserMsgBubble(node, text){
  if (!node) return;
  const bubble = node.querySelector('.msg-bubble');
  if (!bubble) return;
  bubble.innerHTML = linkifyDataPaths(escapeHtml(text));
  _setMsgCopyText(node, text);
}

function appendAssistantMsg(md, messageId, taskId){
  const idAttr = messageId ? ' data-message-id="' + escapeHtml(String(messageId)) + '"' : '';
  const taskAttr = taskId ? ' data-task-id="' + escapeHtml(String(taskId)) + '"' : '';
  const node = _appendShareRow(
    '<div class="msg assistant"' + idAttr + taskAttr + '>' +
      _msgIdentityHtml('assistant') +
      '<div class="msg-bubble">' + renderMarkdown(md) + '</div>' +
      _msgCopyBtnHtml(true) +
    '</div>'
  );
  _setMsgCopyText(node, md);
  if (messageId) node.dataset.messageId = String(messageId);
  if (taskId) node.dataset.taskId = String(taskId);
  if (window.MdCharts) window.MdCharts.enhance(node.querySelector('.msg-bubble') || node);
  return node;
}

function _createReplyBlock(identity, taskId){
  const isMember = !!identity;
  const meta = isMember ? _msgIdentityHtmlFor(identity) : _msgIdentityHtml('assistant');
  const colorStyle = isMember && identity.color
    ? ' style="--member-color:' + identity.color + '"'
    : '';
  const row = document.createElement('div');
  row.className = 'msg-row';
  row.innerHTML =
    _shareCheckHtml() +
    '<div class="msg assistant' + (isMember ? ' member' : '') + '"' + colorStyle + '>' +
    meta +
    '<div class="msg-bubble">' +
      '<div class="model-reasoning" style="display:none">' +
        '<button type="button" class="model-reasoning-toggle" onclick="toggleModelReasoning(this)">' +
          '<span class="model-reasoning-chevron">▶</span>' +
          '<span class="model-reasoning-label">思考过程</span>' +
        '</button>' +
        '<pre class="model-reasoning-body"></pre>' +
      '</div>' +
      '<div class="bubble-content">' +
        '<div class="thinking-inline"><span></span><span></span><span></span></div>' +
      '</div>' +
      '<div class="think-process" style="display:none">' +
        '<div class="think-header" style="display:none">' +
          '<span class="think-spinner"></span>' +
          '<span class="think-header-text"></span>' +
        '</div>' +
        '<div class="think-summary" style="display:none"></div>' +
        '<div class="think-steps"></div>' +
      '</div>' +
    '</div>' +
    _msgCopyBtnHtml(true) +
    '<div class="retry-area" style="display:none">' +
      '<button class="btn-retry" onclick="retryTask()">🔄 重试</button>' +
    '</div></div>';
  document.getElementById('messages').appendChild(row);
  const container = row.querySelector('.msg');
  const tid = taskId === undefined ? currentTaskId : taskId;
  if (tid) container.dataset.taskId = String(tid);
  return {
    container,
    bodyEl: container.querySelector('.bubble-content'),
    reasoningEl: container.querySelector('.model-reasoning'),
    reasoningBodyEl: container.querySelector('.model-reasoning-body'),
    reasoningLabelEl: container.querySelector('.model-reasoning-label'),
    thinkEl: container.querySelector('.think-process'),
    headerEl: container.querySelector('.think-header'),
    headerTextEl: container.querySelector('.think-header-text'),
    stepsEl: container.querySelector('.think-steps'),
    summaryEl: container.querySelector('.think-summary'),
    retryEl: container.querySelector('.retry-area'),
  };
}

function toggleModelReasoning(btn){
  const box = btn && btn.closest ? btn.closest('.model-reasoning') : null;
  if (!box) return;
  box.classList.toggle('is-open');
}

function _appendModelReasoning(block, s, content){
  if (!block || !block.reasoningEl || !content) return;
  const text = String(content);
  s.reasoningText = (s.reasoningText || '')
    + (s.reasoningText ? '\n\n---\n\n' : '')
    + text;
  block.reasoningEl.style.display = '';
  if (block.reasoningBodyEl) block.reasoningBodyEl.textContent = s.reasoningText;
  if (block.reasoningLabelEl) {
    const n = s.reasoningText.length;
    block.reasoningLabelEl.textContent = '思考过程（' + n + ' 字）';
  }
}

/* ---- Live Step Ledger ---- */

const _TOOL_LABELS = {
  get_stock_info: '查询股票信息',
  get_stock_price: '查询股价',
  get_income_statement: '获取利润表',
  get_balance_sheet: '获取资产负债表',
  get_cash_flow: '获取现金流量表',
  get_valuation: '获取估值数据',
  get_financial_indicators: '获取财务指标',
  get_stock_realtime: '查询实时行情',
  get_market_index: '查询市场指数',
  run_command: '执行命令',
  run_python_script: '运行 Python 脚本',
  read_file: '读取文件',
  write_file: '写入文件',
  list_files: '列出文件',
  search_text: '搜索文本',
  Skill: '运行技能',
  propose_plan: '提交计划',
};

const _THINK_DETAIL_TRUNCATE = 120;

function _parseToolInput(raw){
  if (raw == null) return null;
  if (typeof raw === 'object') return raw;
  const text = String(raw).trim();
  if (!text) return null;
  try {
    const parsed = JSON.parse(text);
    return (parsed && typeof parsed === 'object') ? parsed : { value: text };
  } catch (_) {
    return { value: text };
  }
}

function _toolLabel(toolName){
  const name = String(toolName || '');
  if (_TOOL_LABELS[name]) return _TOOL_LABELS[name];
  if (name.startsWith('retrieve_') || name.startsWith('http_')) return '检索: ' + name;
  return name || '工具调用';
}

function _pickInputField(obj, keys){
  if (!obj || typeof obj !== 'object') return '';
  for (let i = 0; i < keys.length; i++) {
    const v = obj[keys[i]];
    if (v == null || v === '') continue;
    if (Array.isArray(v)) return v.map(String).filter(Boolean).join(', ');
    return String(v);
  }
  return '';
}

function _summarizeToolInput(toolName, rawInput){
  const obj = _parseToolInput(rawInput);
  if (!obj) return '';
  const name = String(toolName || '');
  let summary = '';
  if (name === 'run_command') {
    summary = _pickInputField(obj, ['command', 'cmd', 'value']);
  } else if (name === 'run_python_script') {
    summary = _pickInputField(obj, ['script_path', 'path', 'script', 'value']);
  } else if (name === 'Skill') {
    summary = _pickInputField(obj, ['name', 'skill', 'skill_name', 'value']);
  } else if (name === 'read_file' || name === 'write_file' || name === 'list_files') {
    summary = _pickInputField(obj, ['path', 'file_path', 'directory', 'value']);
  } else if (name === 'search_text') {
    summary = _pickInputField(obj, ['queries', 'query', 'path', 'value']);
  } else if (name === 'propose_plan') {
    summary = _pickInputField(obj, ['overview', 'title', 'path', 'value']);
  } else {
    summary = _pickInputField(obj, [
      'symbol', 'stock_code', 'code', 'ts_code', 'name',
      'path', 'query', 'command', 'prompt', 'value',
    ]);
    if (!summary) {
      const keys = Object.keys(obj);
      if (keys.length === 1) summary = String(obj[keys[0]]);
    }
  }
  summary = String(summary || '').replace(/\s+/g, ' ').trim();
  if (summary.length > 80) summary = summary.slice(0, 80) + '…';
  return summary;
}

function _formatDuration(ms){
  if (ms == null || isNaN(ms) || ms < 0) return '';
  if (ms < 1000) return ms + 'ms';
  const sec = ms / 1000;
  if (sec < 60) return (sec < 10 ? sec.toFixed(1) : Math.round(sec)) + 's';
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return m + 'm' + (s ? s + 's' : '');
}

function _statusIcon(status, kind){
  if (kind === 'slow_think') return '💭';
  if (status === 'running') return '⏳';
  if (status === 'error') return '✗';
  return '✓';
}

function _detailHtml(detail, idx){
  if (!detail) return '';
  const text = String(detail);
  const isLong = text.length > _THINK_DETAIL_TRUNCATE;
  const shortText = escapeHtml(text.slice(0, _THINK_DETAIL_TRUNCATE));
  const fullText = escapeHtml(text);
  if (isLong) {
    return '<div class="step-detail-row">' +
      '<span class="step-detail step-detail-expandable" data-step="' + idx + '">' +
      '<span class="step-detail-short">' + shortText + '...</span>' +
      '<span class="step-detail-full" style="display:none">' + fullText + '</span>' +
      '</span>' +
      '<button type="button" class="step-toggle-btn" onclick="_toggleStepDetail(this)">展开</button>' +
      '</div>';
  }
  return '<div class="step-detail-row"><span class="step-detail">' + shortText + '</span></div>';
}

function _stepRowHtml(step, idx, isSub){
  const cls = 'think-step' +
    (isSub ? ' think-step-sub' : '') +
    ' is-' + (step.status || 'done');
  const icon = _statusIcon(step.status, step.kind);
  const spinner = step.status === 'running'
    ? '<span class="think-spinner think-spinner-sm"></span>'
    : '';
  const input = step.inputSummary
    ? '<span class="step-input">' + escapeHtml(step.inputSummary) + '</span>'
    : '';
  const dur = (step.status !== 'running' && step.durationMs != null)
    ? '<span class="step-duration">' + escapeHtml(_formatDuration(step.durationMs)) + '</span>'
    : '';
  const detail = step.status === 'running'
    ? ''
    : _detailHtml(step.detail, idx);
  let childrenHtml = '';
  if (step.children && step.children.length) {
    childrenHtml = '<div class="think-step-children">' +
      step.children.map(function(child, cIdx){
        return _stepRowHtml(child, idx + '-' + cIdx, true);
      }).join('') +
      '</div>';
  }
  return '<div class="' + cls + '" data-step-id="' + step.id + '">' +
    '<div class="think-step-main">' +
      spinner +
      '<span class="step-icon">' + icon + '</span>' +
      '<span class="step-label">' + escapeHtml(step.label) + '</span>' +
      input + dur +
    '</div>' +
    detail +
    childrenHtml +
    '</div>';
}

function _countThinkSteps(steps){
  let n = 0;
  (steps || []).forEach(function(s){
    n += 1;
    if (s.children) n += s.children.length;
  });
  return n;
}

function _sumThinkDuration(steps){
  let total = 0;
  (steps || []).forEach(function(s){
    if (s.durationMs != null) total += s.durationMs;
    (s.children || []).forEach(function(c){
      if (c.durationMs != null) total += c.durationMs;
    });
  });
  return total;
}

function _findRunningStep(steps, toolName, delegateId){
  const list = steps || [];
  if (delegateId) {
    for (let i = list.length - 1; i >= 0; i--) {
      const s = list[i];
      if (s.status === 'running' && s.delegateId === delegateId) return s;
    }
  }
  for (let i = list.length - 1; i >= 0; i--) {
    const s = list[i];
    if (s.status === 'running' && (!toolName || s.tool === toolName)) return s;
  }
  for (let i = list.length - 1; i >= 0; i--) {
    if (list[i].status === 'running') return list[i];
  }
  return null;
}

function _findDelegateParent(steps, delegateId){
  const list = steps || [];
  if (delegateId) {
    for (let i = list.length - 1; i >= 0; i--) {
      const s = list[i];
      if (s.delegateId === delegateId || s.kind === 'delegate') return s;
    }
  }
  for (let i = list.length - 1; i >= 0; i--) {
    if (list[i].status === 'running') return list[i];
  }
  return list.length ? list[list.length - 1] : null;
}

function _ensureThinkVisible(block){
  if (!block || !block.thinkEl) return;
  block.thinkEl.style.display = '';
  if (block.stepsEl) block.stepsEl.style.display = '';
}

function _updateThinkHeader(block, s){
  if (!block || !block.headerEl) return;
  if (!s.thinkLive) {
    block.headerEl.style.display = 'none';
    return;
  }
  const steps = s.thinkSteps || [];
  const n = _countThinkSteps(steps);
  const running = _findRunningStep(steps);
  let text = '执行中 · ' + n + ' 步';
  if (running) {
    text += ' · ' + running.label;
    if (running.inputSummary) text += ' ' + running.inputSummary;
  }
  block.headerEl.style.display = '';
  if (block.headerTextEl) block.headerTextEl.textContent = text;
}

function _renderThinkSteps(block, s){
  if (!block || !block.stepsEl) return;
  const steps = s.thinkSteps || [];
  block.stepsEl.innerHTML = steps.map(function(step, idx){
    return _stepRowHtml(step, idx, false);
  }).join('');
  block.stepsEl.scrollTop = block.stepsEl.scrollHeight;
}

function _renderThinkLive(block, s){
  if (!block) return;
  _ensureThinkVisible(block);
  if (block.summaryEl) block.summaryEl.style.display = 'none';
  block.thinkEl.classList.remove('collapsed');
  _updateThinkHeader(block, s);
  _renderThinkSteps(block, s);
  if (!userScrolledUp) scrollToBottom();
}

function _startThinkStep(block, s, opts){
  opts = opts || {};
  s.thinkStepSeq = (s.thinkStepSeq || 0) + 1;
  const step = {
    id: s.thinkStepSeq,
    status: 'running',
    kind: opts.kind || 'tool',
    tool: opts.tool || '',
    icon: opts.icon || '',
    label: opts.label || _toolLabel(opts.tool),
    inputSummary: opts.inputSummary || '',
    detail: opts.detail || '',
    durationMs: null,
    startedAt: Date.now(),
    delegateId: opts.delegateId || null,
    children: [],
  };
  s.thinkSteps.push(step);
  s.thinkLive = true;
  _renderThinkLive(block, s);
  return step;
}

function _finishThinkStep(block, s, opts){
  opts = opts || {};
  const step = _findRunningStep(s.thinkSteps, opts.tool, opts.delegateId);
  if (!step) {
    // 兜底：没有 running 步时补一条已完成记录
    s.thinkStepSeq = (s.thinkStepSeq || 0) + 1;
    s.thinkSteps.push({
      id: s.thinkStepSeq,
      status: opts.error ? 'error' : 'done',
      kind: opts.kind || 'tool',
      tool: opts.tool || '',
      label: opts.label || _toolLabel(opts.tool),
      inputSummary: opts.inputSummary || '',
      detail: opts.detail || '',
      durationMs: opts.durationMs != null ? opts.durationMs : null,
      startedAt: Date.now(),
      children: [],
    });
  } else {
    step.status = opts.error ? 'error' : 'done';
    if (opts.detail != null) step.detail = String(opts.detail);
    if (opts.durationMs != null) step.durationMs = opts.durationMs;
    else if (step.startedAt) step.durationMs = Date.now() - step.startedAt;
    if (opts.delegateId) step.delegateId = opts.delegateId;
  }
  _renderThinkLive(block, s);
}

function _startSubThinkStep(block, s, opts){
  opts = opts || {};
  const parent = _findDelegateParent(s.thinkSteps, opts.delegateId);
  if (!parent) {
    return _startThinkStep(block, s, {
      kind: 'sub_tool',
      tool: opts.tool,
      label: _toolLabel(opts.tool),
      inputSummary: opts.inputSummary || '',
      delegateId: opts.delegateId,
    });
  }
  if (opts.delegateId) parent.delegateId = opts.delegateId;
  if (!parent.children) parent.children = [];
  s.thinkStepSeq = (s.thinkStepSeq || 0) + 1;
  const child = {
    id: s.thinkStepSeq,
    status: 'running',
    kind: 'sub_tool',
    tool: opts.tool || '',
    label: _toolLabel(opts.tool),
    inputSummary: opts.inputSummary || '',
    detail: '',
    durationMs: null,
    startedAt: Date.now(),
    delegateId: opts.delegateId || null,
  };
  parent.children.push(child);
  s.thinkLive = true;
  _renderThinkLive(block, s);
  return child;
}

function _finishSubThinkStep(block, s, opts){
  opts = opts || {};
  const parent = _findDelegateParent(s.thinkSteps, opts.delegateId);
  let child = null;
  if (parent && parent.children && parent.children.length) {
    for (let i = parent.children.length - 1; i >= 0; i--) {
      const c = parent.children[i];
      if (c.status === 'running' && (!opts.tool || c.tool === opts.tool)) {
        child = c;
        break;
      }
    }
    if (!child) {
      for (let i = parent.children.length - 1; i >= 0; i--) {
        if (parent.children[i].status === 'running') {
          child = parent.children[i];
          break;
        }
      }
    }
  }
  if (!child) {
    _finishThinkStep(block, s, opts);
    return;
  }
  child.status = opts.error ? 'error' : 'done';
  if (opts.detail != null) child.detail = String(opts.detail);
  if (opts.durationMs != null) child.durationMs = opts.durationMs;
  else if (child.startedAt) child.durationMs = Date.now() - child.startedAt;
  _renderThinkLive(block, s);
}

function _collapseThink(block, thinkSteps){
  const steps = thinkSteps || [];
  const n = _countThinkSteps(steps);
  if (!n) { if (block.thinkEl) block.thinkEl.style.display = 'none'; return; }

  _ensureThinkVisible(block);
  if (block.headerEl) block.headerEl.style.display = 'none';
  if (block.summaryEl) block.summaryEl.style.display = '';

  // 将仍在 running 的步骤标记为中断态，避免结束后仍转圈
  steps.forEach(function(step){
    if (step.status === 'running') {
      step.status = 'done';
      if (step.startedAt && step.durationMs == null) {
        step.durationMs = Date.now() - step.startedAt;
      }
    }
    (step.children || []).forEach(function(child){
      if (child.status === 'running') {
        child.status = 'done';
        if (child.startedAt && child.durationMs == null) {
          child.durationMs = Date.now() - child.startedAt;
        }
      }
    });
  });

  block.stepsEl.innerHTML = steps.map(function(step, idx){
    return _stepRowHtml(step, idx, false);
  }).join('');

  const totalMs = _sumThinkDuration(steps);
  const durText = totalMs > 0 ? ' · ' + _formatDuration(totalMs) : '';
  block.summaryEl.innerHTML = '思考过程 (' + n + '步)' + durText + ' <span class="think-arrow">▼</span>';
  block.thinkEl.classList.add('collapsed');

  block.summaryEl.onclick = function(){
    block.thinkEl.classList.toggle('collapsed');
    var arr = block.summaryEl.querySelector('.think-arrow');
    if (arr) arr.textContent = block.thinkEl.classList.contains('collapsed') ? '▼' : '▲';
    scrollToBottom(true);
  };
}

function showThinking(){
  removeThinking();
  _append('<div id="thinking" class="thinking" role="status" aria-live="polite" aria-label="正在分析">' +
    '<span aria-hidden="true"></span><span aria-hidden="true"></span><span aria-hidden="true"></span>' +
    '<span class="sr-only">正在分析…</span></div>');
  _announceRunStatus('正在分析…');
}

function removeThinking(){ const el = document.getElementById('thinking'); if (el) el.remove(); }

function updateStats(){
  const inputEl = document.getElementById('statInput');
  const outputEl = document.getElementById('statOutput');
  if (inputEl) inputEl.textContent = totalInputTokens.toLocaleString();
  if (outputEl) outputEl.textContent = totalOutputTokens.toLocaleString();
}

function _isRunning(){
  const stop = document.getElementById('btnStop');
  return !!(stop && stop.style.display === 'flex');
}

function _syncCollaborationMode(mode){
  currentCollaborationMode = mode === 'plan' ? 'plan' : 'agent';
  updateCollabModeUI();
}

function updateCollabModeUI(){
  const running = _isRunning();
  const isPlan = currentCollaborationMode === 'plan';
  const label = document.getElementById('collabModeLabel');
  if (label) label.textContent = isPlan ? '规划' : '执行';
  const trigger = document.getElementById('collabModeTrigger');
  if (trigger) {
    trigger.disabled = running;
    trigger.classList.toggle('is-on', isPlan);
    trigger.setAttribute('aria-label', isPlan ? '协作模式：规划' : '协作模式：执行');
    trigger.title = (isPlan ? '规划模式：先出计划再确认' : '执行模式：直接调用工具') + ' · Shift+Tab 切换';
  }
  document.querySelectorAll('#collabMode .collab-mode-option').forEach(btn => {
    const active = btn.dataset.mode === currentCollaborationMode;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  if (running) closeCollabMenu();
  document.querySelectorAll('.plan-card-btn').forEach(btn => { btn.disabled = running; });
}

function toggleCollabMenu(event){
  if (event) event.stopPropagation();
  if (_isRunning()) return;
  const menu = document.getElementById('collabModeMenu');
  const trigger = document.getElementById('collabModeTrigger');
  if (!menu) return;
  const willOpen = menu.hidden;
  menu.hidden = !willOpen;
  if (trigger) trigger.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
}

function closeCollabMenu(){
  const menu = document.getElementById('collabModeMenu');
  const trigger = document.getElementById('collabModeTrigger');
  if (menu) menu.hidden = true;
  if (trigger) trigger.setAttribute('aria-expanded', 'false');
}

document.addEventListener('click', (event) => {
  const root = document.getElementById('collabMode');
  if (root && !root.contains(event.target)) closeCollabMenu();
});

function toggleCollaborationMode(){
  if (_isRunning()) return false;
  return setCollaborationMode(currentCollaborationMode === 'plan' ? 'agent' : 'plan');
}

function _isCollabShortcut(e){
  return !!e.shiftKey && (e.key === 'Tab' || e.code === 'Tab' || e.keyCode === 9);
}

async function setCollaborationMode(mode){
  closeCollabMenu();
  if (mode !== 'agent' && mode !== 'plan') return false;
  if (_isRunning() || mode === currentCollaborationMode) return false;
  currentCollaborationMode = mode;
  updateCollabModeUI();
  if (!currentSessionId) return true;
  try {
    await fetch('/api/sessions/' + encodeURIComponent(currentSessionId) + '/collaboration-mode', {
      method: 'PATCH',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({mode}),
    });
  } catch (e) {
    console.error('setCollaborationMode', e);
  }
  return true;
}

function setRunning(r){
  document.getElementById('btnSend').style.display = r ? 'none' : 'flex';
  document.getElementById('btnStop').style.display = r ? 'flex' : 'none';
  const messages = document.getElementById('messages');
  if (messages) messages.classList.toggle('is-running', !!r);
  document.querySelectorAll('.btn-edit-msg').forEach(btn => {
    btn.disabled = !!r;
  });
  updateCollabModeUI();
}

function _closeStreamConnection(){
  if (currentStreamState) {
    _resetStreamRenderState(currentStreamState);
    currentStreamState = null;
  }
  if (currentEventSource){ currentEventSource.close(); currentEventSource = null; }
}

function finishStream(){
  _closeStreamConnection();
  setRunning(false);
  if (currentSessionId) _clearSessionRunning(currentSessionId);
  _announceRunStatus('已完成');
}

function stopTask(){
  if (currentTaskId) fetch('/api/chat/' + currentTaskId + '/interrupt', {method:'POST'});
  _closeStreamConnection();
  removeThinking(); setRunning(false);
  if (currentSessionId) _clearSessionRunning(currentSessionId);
  _announceRunStatus('已停止');
}

/* ====== 共享 SSE 事件处理 ====== */

function _connectToStream(taskId, state){
  const es = new EventSource('/api/chat/' + taskId + '/stream');
  currentEventSource = es;

  es.onmessage = (e) => {
    const ev = JSON.parse(e.data);
    if (ev.type === '_ping') return;  // 心跳，忽略

    _handleStreamEvent(ev, state);
  };

  es.onerror = () => {
    removeThinking();
    finishStream();
  };

  return es;
}

function _isDelegatedEvent(ev){
  // depth >= 1 表示子Agent / 群成员内部事件；主引擎派发委派的
  // tool_call/tool_result 只带 delegate_id、不带 depth，仍属主层。
  return !!(ev && Number(ev.depth) > 0);
}

function _handleStreamEvent(ev, state){
  const { getState, setState } = state;
  const s = getState();

  // ── 群聊（多 Agent）事件 ─────────────────────────────────
  const _etype = String(ev.type || '');
  if (_etype === 'round_start'){
    removeThinking();
    if (ev.planning) document.querySelectorAll('.plan-failure-card').forEach(node => node.remove());
    _appendRoundDivider(ev);
    return;
  }
  if (_etype === 'group_notice'){
    removeThinking();
    _append('<div class="msg-info">' + escapeHtml(ev.message || '') + '</div>');
    return;
  }
  if (_etype === 'route'){
    removeThinking();
    _appendRouteHint(ev);
    return;
  }
  if (_etype === 'member_turn_start'){
    removeThinking();
    _startMemberBubble(s, ev);
    return;
  }
  if (_etype === 'member_turn_end'){
    _endMemberBubble(s, ev);
    return;
  }
  if (_etype === 'host_message'){
    removeThinking();
    const identity = _identityFor({speaker: 'host', speaker_name: ev.speaker_name || '主持人'});
    identity.color = '#1a73e8';
    _appendSpeakerBubble(identity, ev.content || '', null, currentTaskId);
    return;
  }
  // 成员事件：只在该 delegate_id 已有成员气泡时接管，避免影响单 Agent 的子 Agent 渲染
  const _ms = s.memberStates[ev.delegate_id];
  if (_ms){
    if (_etype === 'text_delta'){
      _handleMemberText(s, ev);
      return;
    }
    if (_etype === 'tool_call'){
      _handleMemberToolCall(s, ev);
      return;
    }
    if (_etype === 'tool_result'){
      _handleMemberToolResult(s, ev);
      return;
    }
    if (_etype === 'slow_think'){
      _handleMemberSlowThink(s, ev);
      return;
    }
    if (_etype === 'error'){
      _append('<div class="msg-error">' + escapeHtml(ev.message || '成员执行出错') + '</div>');
      return;
    }
    if (_etype === 'interrupted'){
      return;
    }
  }

  // 子Agent 内部事件：工具步骤挂到委派节点下，文本/推理只进链路日志
  if (_isDelegatedEvent(ev)){
    if (_etype === 'tool_call'){
      const b = _ensureBlock(s, setState);
      const spin = b.bodyEl.querySelector('.thinking-inline');
      if (spin) spin.remove();
      const toolName = ev.tool || '';
      _startSubThinkStep(b, s, {
        tool: toolName,
        inputSummary: _summarizeToolInput(toolName, ev.input),
        delegateId: ev.delegate_id || null,
      });
    } else if (_etype === 'tool_result'){
      const b = _ensureBlock(s, setState);
      const toolName = ev.tool || '';
      const output = ev.output != null ? String(ev.output) : '';
      const isError = ev.is_error === true ||
        /^(Tool error:|错误：|子任务执行错误:)/.test(output);
      _finishSubThinkStep(b, s, {
        tool: toolName,
        detail: output,
        durationMs: ev.duration_ms,
        error: isError,
        delegateId: ev.delegate_id || null,
      });
      _scheduleChatFileFocusRefresh();
    }
    return;
  }

  if (ev.type === 'reasoning'){
    const b = _ensureBlock(s, setState);
    const spin = b.bodyEl.querySelector('.thinking-inline');
    if (spin) spin.remove();
    if (b.retryEl) b.retryEl.style.display = 'none';
    _appendModelReasoning(b, s, ev.content || '');
    if (userScrolledUp) {
      hasNewContentSinceScroll = true;
      _updateScrollButton();
    } else {
      scrollToBottom();
    }
  } else if (ev.type === 'text_delta'){
    const b = _ensureBlock(s, setState);
    const spin = b.bodyEl.querySelector('.thinking-inline');
    if (spin) spin.remove();
    // 隐藏重试按钮（如果有）
    if (b.retryEl) b.retryEl.style.display = 'none';
    s.aText += ev.content;
    _setMsgCopyText(b.container, s.aText);
    _scheduleAssistantRender(s, b.bodyEl);
    if (userScrolledUp) {
      hasNewContentSinceScroll = true;
      _updateScrollButton();
    } else {
      scrollToBottom();
    }
  } else if (ev.type === 'tool_call'){
    const b = _ensureBlock(s, setState);
    const spin = b.bodyEl.querySelector('.thinking-inline');
    if (spin) spin.remove();
    s.pendingTool = ev;
    const toolName = ev.tool || '';
    const inputSummary = _summarizeToolInput(toolName, ev.input);
    let label = _toolLabel(toolName);
    if (toolName === 'Skill' && inputSummary) label = '运行技能: ' + inputSummary;
    _startThinkStep(b, s, {
      kind: 'tool',
      tool: toolName,
      label: label,
      inputSummary: toolName === 'Skill' ? '' : inputSummary,
      delegateId: ev.delegate_id || null,
    });
  } else if (ev.type === 'tool_result'){
    const b = _ensureBlock(s, setState);
    const toolName = ev.tool || (s.pendingTool && s.pendingTool.tool) || '';
    const output = ev.output != null ? String(ev.output) : '';
    const isError = /^(Tool error:|错误：|子任务执行错误:)/.test(output) ||
      output.indexOf("Tool '") === 0;
    _finishThinkStep(b, s, {
      tool: toolName,
      detail: output,
      durationMs: ev.duration_ms,
      error: isError,
      delegateId: ev.delegate_id || null,
    });
    s.pendingTool = null;
    _scheduleChatFileFocusRefresh();
  } else if (ev.type === 'slow_think'){
    const b = _ensureBlock(s, setState);
    const spin = b.bodyEl.querySelector('.thinking-inline');
    if (spin) spin.remove();
    _startThinkStep(b, s, {
      kind: 'slow_think',
      tool: 'slow_think',
      label: '策略复盘',
      detail: '',
    });
    _finishThinkStep(b, s, {
      tool: 'slow_think',
      detail: ev.content || '',
      kind: 'slow_think',
    });
  } else if (ev.type === 'plan_ready'){
    _renderPlanCard(_ensureBlock(s, setState), ev);
  } else if (ev.type === 'plan_progress'){
    _updatePlanProgress(ev);
  } else if (ev.type === 'done'){
    _finalizeAssistantRender(s);
    const b = s.replyBlock;
    if (b) {
      const spin = b.bodyEl.querySelector('.thinking-inline');
      if (spin) spin.remove();
      s.thinkLive = false;
      _collapseThink(b, s.thinkSteps);
      if (ev.message_id) b.container.dataset.messageId = String(ev.message_id);
      if (ev.task_id) b.container.dataset.taskId = String(ev.task_id);
    } else { removeThinking(); }
    totalInputTokens += (ev.usage?.input_tokens || 0);
    totalOutputTokens += (ev.usage?.output_tokens || 0);
    updateStats(); finishStream();
    void _loadSessionPlanState(currentSessionId);
    maybeGenerateSessionTitle(currentSessionId);
    _scheduleChatFileFocusRefresh();
  } else if (ev.type === 'interrupted'){
    _finalizeAssistantRender(s);
    removeThinking();
    if (ev.message) _append('<div class="msg-info">' + escapeHtml(ev.message) + '</div>');
    const b = s.replyBlock;
    s.thinkLive = false;
    if (b) _collapseThink(b, s.thinkSteps);
    finishStream();
    void _loadSessionPlanState(currentSessionId);
  } else if (ev.type === 'error'){
    _finalizeAssistantRender(s);
    removeThinking();
    const b = s.replyBlock;
    s.thinkLive = false;
    if (b) _collapseThink(b, s.thinkSteps);
    // 显示错误信息
    const errorEl = ev.code === 'plan_generation_failed'
      ? _renderPlanGenerationFailure(ev)
      : _append('<div class="stream-error msg-error">' + escapeHtml(ev.message || '执行出错') + '</div>');
    // 显示重试按钮（群聊会话不支持重试）
    if (!currentGroupId) _showRetryButton(b, errorEl);
    finishStream();
    void _loadSessionPlanState(currentSessionId);
  }
}

/* ---- 群聊成员气泡 ---- */

function _startMemberBubble(s, ev){
  const identity = _identityFor(ev);
  const block = _createReplyBlock(identity);
  const ms = _createStreamState(block);
  ms.identity = identity;
  ms.delegateId = ev.delegate_id;
  s.memberStates[ev.delegate_id] = ms;
  scrollToBottom();
}

function _appendMemberText(ms, ev){
  const content = String(ev.content || '');
  if (!content) return;
  const rawStep = ev.step == null || ev.step === '' ? null : Number(ev.step);
  const step = Number.isInteger(rawStep) ? rawStep : null;
  if (
    ms.aText &&
    step !== null &&
    ms.lastTextStep !== null &&
    step !== ms.lastTextStep
  ){
    if (!/\n\n$/.test(ms.aText)) {
      ms.aText = ms.aText.replace(/\n+$/, '') + '\n\n';
    }
  }
  ms.aText += content;
  if (step !== null) ms.lastTextStep = step;
}

function _handleMemberText(s, ev){
  const ms = s.memberStates[ev.delegate_id];
  if (!ms || !ms.replyBlock) return;
  const b = ms.replyBlock;
  const spin = b.bodyEl.querySelector('.thinking-inline');
  if (spin) spin.remove();
  _appendMemberText(ms, ev);
  _setMsgCopyText(b.container, ms.aText);
  _scheduleAssistantRender(ms, b.bodyEl);
  if (userScrolledUp) {
    hasNewContentSinceScroll = true;
    _updateScrollButton();
  } else {
    scrollToBottom();
  }
}

function _handleMemberToolCall(s, ev){
  const ms = s.memberStates[ev.delegate_id];
  if (!ms || !ms.replyBlock) return;
  const b = ms.replyBlock;
  const spin = b.bodyEl.querySelector('.thinking-inline');
  if (spin) spin.remove();
  ms.pendingTool = ev;
  const toolName = ev.tool || '';
  const inputSummary = _summarizeToolInput(toolName, ev.input);
  let label = _toolLabel(toolName);
  if (toolName === 'Skill' && inputSummary) label = '运行技能: ' + inputSummary;
  _startThinkStep(b, ms, {
    kind: 'tool',
    tool: toolName,
    label: label,
    inputSummary: toolName === 'Skill' ? '' : inputSummary,
  });
}

function _handleMemberToolResult(s, ev){
  const ms = s.memberStates[ev.delegate_id];
  if (!ms || !ms.replyBlock) return;
  const toolName = (ms.pendingTool && ms.pendingTool.tool) || ev.tool || '';
  const output = ev.output != null ? String(ev.output) : '';
  const isError = /^(Tool error:|错误：|子任务执行错误:)/.test(output) ||
    output.indexOf("Tool '") === 0;
  _finishThinkStep(ms.replyBlock, ms, {
    tool: toolName,
    detail: output,
    durationMs: ev.duration_ms,
    error: isError,
  });
  ms.pendingTool = null;
  _scheduleChatFileFocusRefresh();
}

function _handleMemberSlowThink(s, ev){
  const ms = s.memberStates[ev.delegate_id];
  if (!ms || !ms.replyBlock) return;
  const b = ms.replyBlock;
  _startThinkStep(b, ms, {
    kind: 'slow_think',
    tool: 'slow_think',
    label: '策略复盘',
    detail: '',
  });
  _finishThinkStep(b, ms, {
    tool: 'slow_think',
    detail: ev.content || '',
    kind: 'slow_think',
  });
}

function _endMemberBubble(s, ev){
  const ms = s.memberStates[ev.delegate_id];
  if (!ms) return;
  _finalizeAssistantRender(ms);
  if (ms.replyBlock){
    const spin = ms.replyBlock.bodyEl.querySelector('.thinking-inline');
    if (spin) spin.remove();
    ms.thinkLive = false;
    _collapseThink(ms.replyBlock, ms.thinkSteps);
  }
}

function _planStatusLabel(status){
  const labels = {
    pending_approval: '等待批准',
    running: '执行中',
    completed: '已完成',
    failed: '执行失败',
    interrupted: '已中断',
    cancelled: '已取消',
    superseded: '已替换',
    waiting: '等待',
    done: '完成',
    error: '失败',
    blocked: '依赖阻塞',
  };
  return labels[status] || status || '等待';
}

function _planStepsHtml(steps){
  if (!Array.isArray(steps) || !steps.length) return '';
  return '<div class="plan-step-list">' + steps.map((step, i) =>
    (() => {
      const req = step.requirements || {};
      const capabilities = Array.isArray(req.capabilities) ? req.capabilities : [];
      const inputs = Array.isArray(req.input_artifacts) ? req.input_artifacts : [];
      const produces = Array.isArray(step.produces) ? step.produces : [];
      const requirementText = [
        capabilities.length ? '能力 ' + capabilities.join('、') : '',
        inputs.length ? '输入 ' + inputs.join('、') : '',
        produces.length ? '产出 ' + produces.join('、') : '',
        req.large_context ? '大上下文' : '',
      ].filter(Boolean).join(' · ');
      return '<div class="plan-step-row" data-step-id="' + escapeHtml(step.id || '') + '">' +
        '<span class="plan-step-index">' + (i + 1) + '</span>' +
        '<span class="plan-step-title">' + escapeHtml(step.title || step.id || '步骤') + '</span>' +
        (step.depends_on && step.depends_on.length
          ? '<span class="plan-step-deps">依赖 ' + escapeHtml(step.depends_on.join('、')) + '</span>'
          : '') +
        (requirementText
          ? '<span class="plan-step-deps" title="' + escapeHtml(requirementText) + '">' +
              escapeHtml(requirementText) + '</span>'
          : '') +
        '<span class="plan-step-status is-' + escapeHtml(step.status || 'waiting') + '">' +
          escapeHtml(_planStatusLabel(step.status)) +
        '</span>' +
      '</div>';
    })()
  ).join('') + '</div>';
}

function _applyPlanCardState(card, ev){
  if (!card) return;
  if (ev.plan_id) card.dataset.planId = String(ev.plan_id);
  if (ev.version) card.dataset.planVersion = String(ev.version);
  const status = ev.status || (ev.steps && ev.steps.length ? 'pending_approval' : 'pending_approval');
  card.dataset.planStatus = status;
  const kicker = card.querySelector('.plan-card-kicker');
  if (kicker){
    const version = card.dataset.planVersion;
    kicker.textContent = '计划' + (version ? ' v' + version : '') + ' · ' + _planStatusLabel(status);
  }
  const stepsEl = card.querySelector('.plan-step-list');
  if (stepsEl && ev.steps) stepsEl.outerHTML = _planStepsHtml(ev.steps);
  const actions = card.querySelector('.plan-card-actions');
  if (actions){
    const canApprove = status === 'pending_approval' || status === 'interrupted';
    actions.hidden = !canApprove;
    const approve = actions.querySelector('.plan-card-approve');
    if (approve) approve.textContent = status === 'interrupted' ? '继续执行' : '批准并执行';
  }
}

function _renderPlanCard(block, ev){
  if (!block || !block.container) return;
  document.querySelectorAll('.plan-failure-card').forEach(node => node.remove());
  document.querySelectorAll('.plan-card[data-plan-id]').forEach(oldCard => {
    if (
      ev.plan_id &&
      oldCard.dataset.planId &&
      oldCard.dataset.planId !== String(ev.plan_id || '') &&
      ['pending_approval', 'interrupted'].includes(oldCard.dataset.planStatus)
    ){
      _applyPlanCardState(oldCard, {plan_id: oldCard.dataset.planId, status: 'superseded'});
    }
  });
  const old = block.container.querySelector('.plan-card');
  if (old) old.remove();
  const overview = ev.overview || '计划已提交';
  const path = ev.path || '';
  const card = document.createElement('div');
  card.className = 'plan-card';
  card.dataset.planId = ev.plan_id || '';
  card.dataset.planVersion = ev.version || '';
  card.dataset.planStatus = ev.status || 'pending_approval';
  card.innerHTML =
    '<div class="plan-card-kicker">计划' + (ev.version ? ' v' + escapeHtml(String(ev.version)) : '') +
      ' · ' + escapeHtml(_planStatusLabel(card.dataset.planStatus)) + '</div>' +
    '<div class="plan-card-overview">' + escapeHtml(overview) + '</div>' +
    _planStepsHtml(ev.steps || []) +
    (path
      ? '<button type="button" class="plan-card-preview" title="预览计划">' +
          '<svg class="plan-card-preview-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8"/><path d="M8 17h5"/></svg>' +
          '<span class="plan-card-preview-name">' + escapeHtml(path) + '</span>' +
          '<span class="plan-card-preview-hint">预览</span>' +
        '</button>'
      : '') +
    '<div class="plan-card-actions">' +
      '<button type="button" class="plan-card-btn plan-card-approve">批准并执行</button>' +
      '<button type="button" class="plan-card-btn plan-card-continue">继续规划</button>' +
    '</div>';
  const bubble = block.container.querySelector('.msg-bubble');
  (bubble || block.container).appendChild(card);
  const preview = card.querySelector('.plan-card-preview');
  if (preview) preview.addEventListener('click', () => previewPlan(path));
  card.querySelector('.plan-card-approve').addEventListener(
    'click', () => approvePlan(card.dataset.planId)
  );
  card.querySelector('.plan-card-continue').addEventListener('click', continuePlanning);
  _applyPlanCardState(card, ev);
  updateCollabModeUI();
  scrollToBottom(true);
}

function _renderPlanGenerationFailure(ev){
  const old = ev.draft_id
    ? document.querySelector('.plan-failure-card[data-draft-id="' + CSS.escape(String(ev.draft_id)) + '"]')
    : null;
  if (old) {
    const overview = old.querySelector('.plan-card-overview');
    if (overview) overview.textContent = ev.message || '成员调研已完成，但结构化计划提交失败。';
    return old;
  }
  const identity = _identityFor({speaker: 'host', speaker_name: '计划生成'});
  identity.color = '#c0392b';
  const block = _createReplyBlock(identity, currentTaskId);
  block.bodyEl.innerHTML = '';
  const card = document.createElement('div');
  card.className = 'plan-card plan-failure-card';
  if (ev.draft_id) card.dataset.draftId = String(ev.draft_id);
  const retryable = ev.retryable !== false && !!ev.draft_id;
  card.innerHTML =
    '<div class="plan-card-kicker">计划未生成</div>' +
    '<div class="plan-card-overview">' +
      escapeHtml(ev.message || '成员调研已完成，但结构化计划提交失败。') +
    '</div>' +
    '<div class="plan-failure-hint">成员调研结果已保存，重试不会再次运行成员。</div>' +
    (retryable
      ? '<div class="plan-card-actions">' +
          '<button type="button" class="plan-card-btn plan-card-approve plan-retry-btn">重试生成计划</button>' +
        '</div>'
      : '');
  block.bodyEl.appendChild(card);
  const retry = card.querySelector('.plan-retry-btn');
  if (retry) {
    retry.addEventListener('click', () => retryGroupPlan(card.dataset.draftId));
  }
  scrollToBottom(true);
  return card;
}

async function retryGroupPlan(draftId){
  if (!currentSessionId || !draftId || _isRunning()) return;
  setRunning(true);
  showThinking();
  let data;
  try {
    const res = await fetch('/api/sessions/' + encodeURIComponent(currentSessionId) + '/group-plan/retry', {
      method: 'POST',
    });
    data = await res.json();
    if (!res.ok || !data.task_id) {
      throw new Error(data && typeof data.detail === 'string' ? data.detail : '重试失败');
    }
  } catch (e) {
    removeThinking();
    setRunning(false);
    _append('<div class="msg-error">' + escapeHtml(e.message || '重试失败') + '</div>');
    return;
  }
  currentTaskId = data.task_id;
  currentSessionId = data.session_id || currentSessionId;
  currentStreamState = _createStreamState(null);
  _connectToStream(currentTaskId, {
    getState: () => currentStreamState,
    setState: (updates) => Object.assign(currentStreamState, updates),
  });
  loadSessions();
}

function _updatePlanProgress(ev){
  let card = ev.plan_id
    ? document.querySelector('.plan-card[data-plan-id="' + CSS.escape(String(ev.plan_id)) + '"]')
    : null;
  if (!card){
    const identity = _identityFor({speaker: 'host', speaker_name: '计划进度'});
    identity.color = '#1a73e8';
    const block = _createReplyBlock(identity, currentTaskId);
    block.bodyEl.innerHTML = '';
    _renderPlanCard(block, {
      overview: ev.overview || '计划执行进度',
      path: ev.path || '',
      plan_id: ev.plan_id,
      version: ev.version,
      status: ev.status,
      steps: ev.steps || [],
    });
    return;
  }
  _applyPlanCardState(card, ev);
  updateCollabModeUI();
  scrollToBottom(true);
}

async function _loadSessionPlanState(sessionId){
  if (!sessionId) return;
  try {
    const data = await fetch('/api/sessions/' + encodeURIComponent(sessionId) + '/plan')
      .then(r => r.json());
    if (!data || data.detail) return;
    if (data.plan){
      const plan = data.plan;
      const event = {
        type: 'plan_progress',
        plan_id: plan.id,
        status: plan.status,
        overview: plan.overview,
        path: plan.markdown_path,
        version: plan.version,
        steps: data.steps || [],
      };
      const existing = document.querySelector('.plan-card[data-plan-id="' + CSS.escape(String(plan.id)) + '"]');
      if (existing) _applyPlanCardState(existing, event);
      else _updatePlanProgress(event);
    }
    const draft = data.draft;
    if (draft && draft.status === 'retry_pending'){
      _renderPlanGenerationFailure({
        code: 'plan_generation_failed',
        draft_id: draft.id,
        retryable: true,
        reason_code: draft.error_code,
        message: draft.error_message || '成员调研已完成，但结构化计划提交失败。',
      });
    }
  } catch (e) {
    console.warn('load session plan', e);
  }
}

function previewPlan(path){
  const display = String(path || '').replace(/\\/g, '/').trim();
  if (!display) return;
  openPathInDrawer(_toApiPath(display), 'markdown', 'chat');
}

function continuePlanning(){
  const input = document.getElementById('inputBox');
  if (input) input.focus();
}

async function approvePlan(planId){
  if (!currentSessionId || !planId || _isRunning()) return;
  setRunning(true);
  showThinking();
  let data;
  try {
    const res = await fetch('/api/sessions/' + encodeURIComponent(currentSessionId) + '/approve-plan', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({plan_id: planId}),
    });
    data = await res.json();
    if (!res.ok || !data.task_id) {
      const detail = data && data.detail;
      throw new Error(typeof detail === 'string' ? detail : '批准失败');
    }
  } catch (e) {
    removeThinking();
    setRunning(false);
    _append('<div class="msg-error">' + escapeHtml(e.message || '批准失败') + '</div>');
    return;
  }
  _syncCollaborationMode('agent');
  const approvedCard = document.querySelector(
    '.plan-card[data-plan-id="' + CSS.escape(String(planId)) + '"]'
  );
  if (approvedCard) _applyPlanCardState(approvedCard, {plan_id: planId, status: 'running'});
  const message = data.message || '已批准计划，开始执行。';
  const approveUserNode = appendUserMsg(message, data.message_id);
  if (data.message_id && approveUserNode) approveUserNode.dataset.messageId = data.message_id;
  currentTaskId = data.task_id;
  currentSessionId = data.session_id || currentSessionId;
  incrementUserMsgCount();
  _activateSentSession(currentSessionId, message);
  loadSessions();
  currentStreamState = _createStreamState(null);
  _connectToStream(currentTaskId, {
    getState: () => currentStreamState,
    setState: (updates) => Object.assign(currentStreamState, updates),
  });
}

function _ensureBlock(s, setState){
  if (!s.replyBlock) {
    removeThinking();
    const block = _createReplyBlock();
    setState({ replyBlock: block });
    // 同时更新外层引用
    s.replyBlock = block;
  }
  return s.replyBlock;
}

function _showRetryButton(replyBlock, errorEl){
  if (replyBlock && replyBlock.retryEl) {
    replyBlock.retryEl.style.display = '';
    replyBlock._errorEl = errorEl;
  } else {
    // 没有 reply block（错误发生在第一个 text_delta 之前），追加一个重试区域
    const container = document.createElement('div');
    container.className = 'msg assistant';
    container.innerHTML =
      _msgIdentityHtml('assistant') +
      '<div class="retry-area">' +
        '<button class="btn-retry" onclick="retryTask()">🔄 重试</button>' +
      '</div>';
    document.getElementById('messages').appendChild(container);
    container._errorEl = errorEl;
    // 记录为当前 replyBlock 以便 retryTask 找到
    window._orphanRetryContainer = container;
  }
}

/* ====== 重试 / 编辑重跑 / Fork ====== */

function _startStreamFromTask(taskId){
  removeThinking();
  currentTaskId = taskId;
  const replyBlock = _createReplyBlock();
  currentStreamState = _createStreamState(replyBlock);
  _connectToStream(currentTaskId, {
    getState: () => currentStreamState,
    setState: (updates) => Object.assign(currentStreamState, updates),
  });
}

async function retryTask(){
  if (!currentSessionId) return;

  // 找到并隐藏所有重试按钮和错误信息
  document.querySelectorAll('.retry-area').forEach(el => el.style.display = 'none');
  document.querySelectorAll('.stream-error').forEach(el => el.remove());
  if (window._orphanRetryContainer) {
    window._orphanRetryContainer.remove();
    window._orphanRetryContainer = null;
  }

  // 重置状态
  showThinking(); setRunning(true);
  resetUsageStats();

  try {
    const retryBody = {session_id: currentSessionId};
    if (currentModelId) retryBody.model_id = currentModelId;
    _appendThinkMode(retryBody);
    const res = await fetch('/api/chat/retry', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(retryBody),
    });
    const data = await res.json();

    if (!data?.task_id){
      removeThinking();
      const msg = data?.detail || data?.error || '重试请求失败';
      _append('<div class="msg-error">' + escapeHtml(msg) + '</div>');
      setRunning(false);
      return;
    }

    _startStreamFromTask(data.task_id);

  } catch(e) {
    removeThinking();
    _append('<div class="msg-error">重试请求失败: ' + escapeHtml(e.message) + '</div>');
    setRunning(false);
  }
}

let _editingMsgNode = null;

function _exitMsgEdit(restore){
  if (!_editingMsgNode) return;
  const node = _editingMsgNode;
  _editingMsgNode = null;
  const editBox = node.querySelector('.msg-edit-box');
  if (!editBox) return;
  const original = editBox.dataset.originalText || '';
  editBox.remove();
  let bubble = node.querySelector('.msg-bubble');
  if (!bubble) {
    bubble = document.createElement('div');
    bubble.className = 'msg-bubble';
    const actions = node.querySelector('.msg-actions');
    if (actions) node.insertBefore(bubble, actions);
    else node.appendChild(bubble);
  } else {
    bubble.style.display = '';
  }
  const text = restore ? original : (node.dataset.copyText || original);
  bubble.innerHTML = linkifyDataPaths(escapeHtml(text));
  _setMsgCopyText(node, text);
  const actions = node.querySelector('.msg-actions');
  if (actions) actions.style.display = '';
}

function beginEditUserMsg(msgNode){
  if (!msgNode || !msgNode.classList.contains('user')) return;
  if (document.getElementById('messages')?.classList.contains('is-running')) return;
  if (!msgNode.dataset.messageId) {
    _append('<div class="msg-error">该消息缺少 ID，请刷新会话后再编辑</div>');
    return;
  }
  if (_editingMsgNode && _editingMsgNode !== msgNode) _exitMsgEdit(true);

  const bubble = msgNode.querySelector('.msg-bubble');
  if (!bubble || msgNode.querySelector('.msg-edit-box')) return;
  const original = msgNode.dataset.copyText || bubble.innerText || '';

  bubble.style.display = 'none';
  const actions = msgNode.querySelector('.msg-actions');
  if (actions) actions.style.display = 'none';

  const editBox = document.createElement('div');
  editBox.className = 'msg-edit-box';
  editBox.dataset.originalText = original;
  editBox.innerHTML =
    '<textarea class="msg-edit-textarea" rows="3"></textarea>' +
    '<div class="msg-edit-actions">' +
      '<button type="button" class="btn-edit-cancel">取消</button>' +
      '<button type="button" class="btn-edit-send">发送</button>' +
    '</div>';
  if (actions) msgNode.insertBefore(editBox, actions);
  else msgNode.appendChild(editBox);

  const ta = editBox.querySelector('.msg-edit-textarea');
  ta.value = original;
  ta.focus();
  ta.setSelectionRange(ta.value.length, ta.value.length);
  _editingMsgNode = msgNode;
}

function _removeMsgRowsAfter(msgNode){
  const row = msgNode.closest('.msg-row') || msgNode;
  let next = row.nextElementSibling;
  while (next) {
    const remove = next;
    next = next.nextElementSibling;
    if (remove.id === 'btnScrollDown' || remove.id === 'welcome') continue;
    remove.remove();
  }
}

async function confirmEditUserMsg(msgNode){
  if (!msgNode || !currentSessionId) return;
  const editBox = msgNode.querySelector('.msg-edit-box');
  const ta = editBox && editBox.querySelector('.msg-edit-textarea');
  const text = (ta && ta.value || '').trim();
  if (!text) {
    showToast('消息内容不能为空', 'error');
    return;
  }
  const messageId = msgNode.dataset.messageId;
  if (!messageId) {
    showToast('该消息缺少 ID，请刷新会话后再编辑', 'error');
    return;
  }

  _removeMsgRowsAfter(msgNode);
  if (editBox) editBox.remove();
  let bubble = msgNode.querySelector('.msg-bubble');
  if (!bubble) {
    bubble = document.createElement('div');
    bubble.className = 'msg-bubble';
    const actions = msgNode.querySelector('.msg-actions');
    if (actions) msgNode.insertBefore(bubble, actions);
    else msgNode.appendChild(bubble);
  }
  bubble.style.display = '';
  bubble.innerHTML = linkifyDataPaths(escapeHtml(text));
  _setMsgCopyText(msgNode, text);
  const actions = msgNode.querySelector('.msg-actions');
  if (actions) actions.style.display = '';
  _editingMsgNode = null;

  document.querySelectorAll('.retry-area').forEach(el => el.style.display = 'none');
  document.querySelectorAll('.stream-error').forEach(el => el.remove());

  showThinking(); setRunning(true);
  resetUsageStats();

  try {
    const body = {session_id: currentSessionId, message_id: messageId, message: text};
    if (currentModelId) body.model_id = currentModelId;
    _appendThinkMode(body);
    const res = await fetch('/api/chat/edit', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!data?.task_id){
      removeThinking();
      const msg = data?.detail || data?.error || '编辑重跑失败';
      _append('<div class="msg-error">' + escapeHtml(typeof msg === 'string' ? msg : JSON.stringify(msg)) + '</div>');
      setRunning(false);
      return;
    }
    setUserMsgCount(_countUserMessages(
      Array.from(document.querySelectorAll('#messages .msg.user')).map(() => ({role: 'user'}))
    ));
    _startStreamFromTask(data.task_id);
  } catch(e) {
    removeThinking();
    _append('<div class="msg-error">编辑重跑失败: ' + escapeHtml(e.message) + '</div>');
    setRunning(false);
  }
}

async function forkSessionAtMsg(msgNode){
  if (!msgNode || !currentSessionId) return;
  const messageId = msgNode.dataset.messageId;
  if (!messageId) {
    _append('<div class="msg-error">该消息缺少 ID，请刷新会话后再从此处开新会话</div>');
    return;
  }
  try {
    const res = await fetch('/api/sessions/' + encodeURIComponent(currentSessionId) + '/fork', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message_id: messageId}),
    });
    const data = await res.json();
    if (!res.ok || !data?.session_id) {
      const msg = data?.detail || data?.error || '开新会话失败';
      _append('<div class="msg-error">' + escapeHtml(typeof msg === 'string' ? msg : JSON.stringify(msg)) + '</div>');
      return;
    }
    _forceTitleSessions.add(data.session_id);
    await loadSessions();
    await loadSession(data.session_id);
  } catch(e) {
    _append('<div class="msg-error">开新会话失败: ' + escapeHtml(e.message) + '</div>');
  }
}

/* ====== 重连运行中的任务 ====== */

async function reconnectToTask(sessionId, taskId){
  exitShareMode();
  currentSessionId = sessionId;
  currentTaskId = taskId;
  _setActiveSession(sessionId);

  // 加载历史消息
  const c = document.getElementById('messages');
  c.innerHTML = '';
  if (window.MdCharts) window.MdCharts.disposeDetached();

  try {
    const data = await fetch('/api/sessions/' + sessionId).then(r => r.json());
    if (data.session && data.session.agent_id && data.session.agent_id !== currentAgentId) {
      currentAgentId = data.session.agent_id;
      selectAgent(data.session.agent_id, true);
    }
    if (data.session && data.session.conversation_type === 'group' && data.session.group_id) {
      currentGroupId = data.session.group_id;
      await _initGroupMode(data.session.group_id);
    } else if (currentGroupId) {
      _exitGroupMode();
    }
    (data.messages || []).forEach(m => {
      if (m.role === 'user') {
        appendUserMsg(m.content, m.id, m.task_id);
      } else if (m.role === 'assistant') {
        if (m.speaker && m.speaker !== 'host') {
          _appendSpeakerBubble(_identityFor({
            speaker: m.speaker,
            speaker_name: m.speaker_name,
          }), m.content, m.id, m.task_id);
        } else if (m.speaker === 'host') {
          const identity = _identityFor({speaker: 'host', speaker_name: m.speaker_name || '主持人'});
          identity.color = '#1a73e8';
          _appendSpeakerBubble(identity, m.content, m.id, m.task_id);
        } else {
          appendAssistantMsg(m.content, m.id, m.task_id);
        }
      }
    });
    setUserMsgCount(_countUserMessages(data.messages));
  } catch(e) {
    console.error('reconnectToTask: load messages failed', e);
    setUserMsgCount(0);
  }

  // 设置运行状态
  showThinking(); setRunning(true);

  // 创建回复块用于接收回放+实时事件（群聊由成员气泡自行创建）
  const replyBlock = currentGroupId ? null : _createReplyBlock();
  currentStreamState = _createStreamState(replyBlock);

  _connectToStream(taskId, {
    getState: () => currentStreamState,
    setState: (updates) => Object.assign(currentStreamState, updates),
  });

  _markSessionRunning(sessionId);
}

/* ====== 快捷命令 ====== */

const SLASH_COMMANDS = [
  { name: '/clear', desc: '新会话', run: () => newSession() },
  { name: '/agent', desc: '切换 Agent', run: () => openAgentPicker() },
  { name: '/model', desc: '切换模型', run: () => openModelPicker() },
  { name: '/context', desc: '切换上下文', run: () => openContextPicker() },
];

let _slashMatches = [];
let _slashIndex = 0;
let _slashOpen = false;
let _slashMode = 'commands'; // 'commands' | 'agents' | 'models' | 'context'
let _agentPickerItems = [];
let _modelPickerItems = [];
let _contextPickerItems = [];

function hideSlashMenu(){
  _slashOpen = false;
  _slashMatches = [];
  _slashIndex = 0;
  _slashMode = 'commands';
  _agentPickerItems = [];
  _modelPickerItems = [];
  _contextPickerItems = [];
  if (_atOpen) return;
  const menu = document.getElementById('slashMenu');
  if (menu){ menu.style.display = 'none'; menu.innerHTML = ''; }
}

function _slashQueryFromInput(value, cursorPos){
  if (!value || value[0] !== '/') return null;
  const spaceIdx = value.search(/\s/);
  if (spaceIdx >= 0) return null;
  if (typeof cursorPos === 'number' && cursorPos > value.length) return null;
  if (typeof cursorPos === 'number' && cursorPos < 1) return null;
  return value;
}

function _getSlashMatches(query){
  if (query == null) return [];
  return SLASH_COMMANDS.filter(c => c.name.startsWith(query));
}

function updateSlashMenu(){
  const input = document.getElementById('inputBox');
  const menu = document.getElementById('slashMenu');
  if (!input || !menu) return;

  if (_slashMode === 'agents' || _slashMode === 'models' || _slashMode === 'context') return;
  if (_atOpen) hideAtMenu();

  const query = _slashQueryFromInput(input.value, input.selectionStart);
  const matches = _getSlashMatches(query);
  if (!matches.length){
    hideSlashMenu();
    return;
  }

  if (_slashMatches.length !== matches.length ||
      _slashMatches.some((m, i) => m.name !== matches[i].name)) {
    _slashIndex = 0;
  } else {
    _slashIndex = Math.max(0, Math.min(_slashIndex, matches.length - 1));
  }
  _slashMatches = matches;
  _slashMode = 'commands';
  _slashOpen = true;

  menu.innerHTML = matches.map((c, i) =>
    `<div class="slash-item${i === _slashIndex ? ' active' : ''}" role="option" data-idx="${i}"` +
    ` onclick="selectSlashItem(${i})">` +
    `<span class="slash-item-name">${escapeHtml(c.name)}</span>` +
    `<span class="slash-item-desc">${escapeHtml(c.desc)}</span></div>`
  ).join('');
  menu.style.display = '';
}

function _renderAgentPicker(){
  const menu = document.getElementById('slashMenu');
  if (!menu) return;

  const hint = '<div class="slash-menu-hint">选择 Agent · ↑↓ 选择 · Enter 确认</div>';

  if (!_agentPickerItems.length) {
    menu.innerHTML = hint +
      '<div class="slash-item slash-item-empty">暂无 Agent，请先在 <a href="/agents">Agent 配置</a> 页创建</div>';
    menu.style.display = '';
    _slashOpen = true;
    return;
  }

  _slashIndex = Math.max(0, Math.min(_slashIndex, _agentPickerItems.length - 1));
  menu.innerHTML = hint + _agentPickerItems.map((a, i) => {
    const active = i === _slashIndex ? ' active' : '';
    const currentMark = a.id === currentAgentId
      ? '<span class="slash-item-current">(当前)</span>'
      : '';
    return `<div class="slash-item${active}" role="option" data-idx="${i}"` +
      ` onclick="selectSlashItem(${i})">` +
      `<span class="slash-item-name">${escapeHtml(a.name)}</span>${currentMark}</div>`;
  }).join('');
  menu.style.display = '';
  _slashOpen = true;
}

async function openAgentPicker(){
  const input = document.getElementById('inputBox');
  if (input){ input.value = ''; autoResize(input); }
  hideAtMenu();

  const agents = Object.values(agentMap);
  if (!agents.length) {
    await loadAgents();
  }
  const list = Object.values(agentMap);
  _slashMode = 'agents';
  _agentPickerItems = list;
  _slashMatches = [];
  _slashIndex = Math.max(0, list.findIndex(a => a.id === currentAgentId));
  if (_slashIndex < 0) _slashIndex = 0;
  _renderAgentPicker();
  if (input) input.focus();
}

function _renderModelPicker(){
  const menu = document.getElementById('slashMenu');
  if (!menu) return;

  const hint = '<div class="slash-menu-hint">选择模型 · ↑↓ 选择 · Enter 确认</div>';
  _slashIndex = Math.max(0, Math.min(_slashIndex, _modelPickerItems.length - 1));
  menu.innerHTML = hint + _modelPickerItems.map((item, i) => {
    const active = i === _slashIndex ? ' active' : '';
    const isCurrent = item.id === null
      ? currentModelId === null
      : item.id === currentModelId;
    const currentMark = isCurrent
      ? '<span class="slash-item-current">(当前)</span>'
      : '';
    const desc = item.desc
      ? `<span class="slash-item-desc">${escapeHtml(item.desc)}</span>`
      : '';
    return `<div class="slash-item${active}" role="option" data-idx="${i}"` +
      ` onclick="selectSlashItem(${i})">` +
      `<span class="slash-item-name">${escapeHtml(item.name)}</span>${currentMark}${desc}</div>`;
  }).join('');
  menu.style.display = '';
  _slashOpen = true;
}

async function openModelPicker(){
  const input = document.getElementById('inputBox');
  if (input){ input.value = ''; autoResize(input); }
  hideAtMenu();

  if (!modelList.length) {
    await loadModels();
  }
  const agent = currentAgentId ? agentMap[currentAgentId] : null;
  const boundLabel = _agentBoundModelLabel(agent);
  const items = [
    { id: null, name: '默认', desc: boundLabel },
    ...modelList.map(m => ({
      id: m.id,
      name: m.name || m.model || m.id,
      desc: '',
    })),
  ];
  _slashMode = 'models';
  _modelPickerItems = items;
  _slashMatches = [];
  if (currentModelId === null) {
    _slashIndex = 0;
  } else {
    const idx = items.findIndex(it => it.id === currentModelId);
    _slashIndex = idx >= 0 ? idx : 0;
  }
  _renderModelPicker();
  if (input) input.focus();
}

const CONTEXT_MODE_OPTIONS = [
  { id: 'chat', name: '问答', desc: '只带回问题和回复' },
  { id: 'full', name: '含工具轨迹', desc: '带回工具调用和结果' },
];

function updateContextModeChip(){
  const el = document.getElementById('contextModeLabel');
  if (!el) return;
  const opt = CONTEXT_MODE_OPTIONS.find(o => o.id === currentContextMode) || CONTEXT_MODE_OPTIONS[0];
  el.textContent = '上下文：' + opt.name;
}

function _renderContextPicker(){
  const menu = document.getElementById('slashMenu');
  if (!menu) return;
  const hint = '<div class="slash-menu-hint">选择上下文 · ↑↓ 选择 · Enter 确认</div>';
  _slashIndex = Math.max(0, Math.min(_slashIndex, _contextPickerItems.length - 1));
  menu.innerHTML = hint + _contextPickerItems.map((item, i) => {
    const active = i === _slashIndex ? ' active' : '';
    const currentMark = item.id === currentContextMode
      ? '<span class="slash-item-current">(当前)</span>'
      : '';
    const desc = item.desc
      ? `<span class="slash-item-desc">${escapeHtml(item.desc)}</span>`
      : '';
    return `<div class="slash-item${active}" role="option" data-idx="${i}"` +
      ` onclick="selectSlashItem(${i})">` +
      `<span class="slash-item-name">${escapeHtml(item.name)}</span>${currentMark}${desc}</div>`;
  }).join('');
  menu.style.display = '';
  _slashOpen = true;
}

function openContextPicker(){
  const input = document.getElementById('inputBox');
  if (input){ input.value = ''; autoResize(input); }
  hideAtMenu();
  _slashMode = 'context';
  _contextPickerItems = CONTEXT_MODE_OPTIONS.slice();
  _slashMatches = [];
  const idx = _contextPickerItems.findIndex(it => it.id === currentContextMode);
  _slashIndex = idx >= 0 ? idx : 0;
  _renderContextPicker();
  if (input) input.focus();
}

async function confirmContextPicker(){
  const item = _contextPickerItems[_slashIndex] || _contextPickerItems[0];
  const input = document.getElementById('inputBox');
  if (input){ input.value = ''; autoResize(input); }
  hideSlashMenu();
  if (!item || item.id === currentContextMode) return;
  await applyContextMode(item.id);
}

async function applyContextMode(mode){
  if (mode !== 'chat' && mode !== 'full') return;
  if (mode === currentContextMode) return;
  currentContextMode = mode;
  updateContextModeChip();
  if (currentSessionId) {
    try {
      const res = await fetch('/api/sessions/' + encodeURIComponent(currentSessionId) + '/context', {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: mode }),
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
    } catch (e) {
      _append('<div class="msg-error">切换上下文失败: ' + escapeHtml(e.message) + '</div>');
      return;
    }
  }
  const note = mode === 'full'
    ? '已切换为「含工具轨迹」，之后的提问会带上工具调用和结果'
    : '已切换为「问答」，之后的提问只带上问题和回复';
  _append('<div class="msg-info">' + escapeHtml(note) + '</div>');
}

function selectSlashItem(idx){
  if (_slashMode === 'agents') {
    if (idx < 0 || idx >= _agentPickerItems.length) return;
    _slashIndex = idx;
    confirmAgentPicker();
    return;
  }
  if (_slashMode === 'models') {
    if (idx < 0 || idx >= _modelPickerItems.length) return;
    _slashIndex = idx;
    confirmModelPicker();
    return;
  }
  if (_slashMode === 'context') {
    if (idx < 0 || idx >= _contextPickerItems.length) return;
    _slashIndex = idx;
    confirmContextPicker();
    return;
  }
  if (idx < 0 || idx >= _slashMatches.length) return;
  _slashIndex = idx;
  completeSlashCommand();
}

function completeSlashCommand(){
  const input = document.getElementById('inputBox');
  if (!input || !_slashMatches.length) return;
  const cmd = _slashMatches[_slashIndex] || _slashMatches[0];
  if (cmd.name === '/agent' || cmd.name === '/model' || cmd.name === '/context') {
    executeSlashCommand(cmd);
    return;
  }
  input.value = cmd.name;
  autoResize(input);
  hideSlashMenu();
  input.focus();
  const len = input.value.length;
  input.setSelectionRange(len, len);
}

function confirmAgentPicker(){
  const agent = _agentPickerItems[_slashIndex] || _agentPickerItems[0];
  const input = document.getElementById('inputBox');
  if (input){ input.value = ''; autoResize(input); }
  hideSlashMenu();
  if (agent) selectAgent(agent.id);
}

function confirmModelPicker(){
  const item = _modelPickerItems[_slashIndex] || _modelPickerItems[0];
  const input = document.getElementById('inputBox');
  if (input){ input.value = ''; autoResize(input); }
  hideSlashMenu();
  if (!item) return;
  currentModelId = item.id; // null = 默认
  _refreshAgentModelUI(); // 含按新模型重置 Think Mode 默认值
}

function executeSlashCommand(cmd){
  const input = document.getElementById('inputBox');
  if (input){ input.value = ''; autoResize(input); }
  if (cmd.name === '/agent') {
    openAgentPicker();
    return;
  }
  if (cmd.name === '/model') {
    openModelPicker();
    return;
  }
  if (cmd.name === '/context') {
    openContextPicker();
    return;
  }
  hideSlashMenu();
  cmd.run();
}

function onInputBoxInput(el){
  autoResize(el);
  // 输入框被清空时，丢弃已记录的 @ 提及（否则会残留到下一次提问）
  if (!String(el.value || '').trim() && _atSelectedMentions.length) {
    _atSelectedMentions = [];
  }
  if (_slashMode === 'agents' || _slashMode === 'models' || _slashMode === 'context') {
    const v = el.value;
    if (!v || v[0] !== '/') {
      hideSlashMenu();
      updateAtMenu();
      if (_atOpen) return;
      updateSlashMenu();
      return;
    }
    return;
  }
  const atToken = _atQueryFromInput(el.value, el.selectionStart);
  if (atToken) {
    updateAtMenu();
    return;
  }
  if (_atOpen || _atDismissed) hideAtMenu();
  else _clearAtDismissed();
  updateSlashMenu();
}

function _moveSlashSelection(delta){
  if (!_slashOpen) return;
  let count = _slashMatches.length;
  if (_slashMode === 'agents') count = _agentPickerItems.length;
  else if (_slashMode === 'models') count = _modelPickerItems.length;
  else if (_slashMode === 'context') count = _contextPickerItems.length;
  if (!count) return;
  _slashIndex = (_slashIndex + delta + count) % count;
  const menu = document.getElementById('slashMenu');
  if (!menu) return;
  menu.querySelectorAll('.slash-item').forEach((el, i) => {
    el.classList.toggle('active', i === _slashIndex);
  });
}

/* ====== @ 提及（群成员 / 文件） ====== */

const AT_MAX_RESULTS = 200;      // 单组候选上限，折叠时再按 N 截断
const AT_GROUP_VISIBLE = 4;      // N：每组 3 条匹配 + 第 4 条「...」
const AT_EXPANDED_MAX = 100;     // 展开态单组最大行数

let _atOpen = false;
let _atGroups = [];              // [{key:'agents'|'files', label, items:[...]}]
let _atRows = [];                // 扁平可见行 {kind:'header'|'item'|'more'|'collapse', group, item}
let _atIndex = 0;                // 指向 _atRows 中可选行（header 跳过）
let _atExpandedGroup = null;     // null | 'agents' | 'files'
let _atSelectedMentions = [];    // [{id, name}]：确认成员时写入，用于上报 mention_agent_ids
let _atToken = null;
let _atDismissed = false;
let _atDismissedTokenStart = -1;
let _atFileIndex = null;
let _atFileIndexPromise = null;
let _atUpdateSeq = 0;

function _clearAtDismissed(){
  _atDismissed = false;
  _atDismissedTokenStart = -1;
}

/* ---- 提及文本解析 ---- */

// @名称 的边界计数：名称右侧不能紧跟字母/数字/汉字，避免「@张三」命中「@张三丰」
function _countAtMentions(text, name){
  const needle = '@' + name;
  let count = 0, idx = text.indexOf(needle);
  while (idx >= 0){
    const tail = text.charAt(idx + needle.length);
    if (!tail || !/[0-9A-Za-z_\u4e00-\u9fff]/.test(tail)) count++;
    idx = text.indexOf(needle, idx + 1);
  }
  return count;
}

function _atGroupMemberAgents(){
  if (!currentGroupId || !currentGroup) return [];
  const out = [];
  (currentGroup.member_agent_ids || []).forEach(id => {
    const a = agentMap[id];
    if (a && a.name) out.push(a);
  });
  return out;
}

function _atResolveMentionIds(text){
  if (!currentGroupId || !currentGroup) return [];
  const byName = {};                       // name -> [member...]（含重名）
  _atGroupMemberAgents().forEach(a => {
    (byName[a.name] || (byName[a.name] = [])).push(a);
  });
  const ids = [];
  const push = (id) => { if (id && !ids.includes(id)) ids.push(id); };

  for (const name of Object.keys(byName)){
    const occ = _countAtMentions(text, name);
    if (!occ) continue;
    const tracked = _atSelectedMentions
      .filter(x => x && x.name === name).map(x => x.id);
    // 先按正文出现次数放入显式选择的成员（区分重名），
    // 剩余出现次数用群成员顺序补齐，等价于手打 @名称 的兜底
    tracked.slice(0, occ).forEach(push);
    let remain = occ - Math.min(occ, tracked.length);
    for (const m of byName[name]){
      if (remain <= 0) break;
      if (ids.includes(m.id)) continue;
      push(m.id);
      remain -= 1;
    }
  }
  return ids;
}

/* ---- 输入框 token 识别 ---- */

function _atQueryFromInput(value, cursorPos){
  if (!value) return null;
  const cursor = typeof cursorPos === 'number' ? cursorPos : value.length;
  if (cursor < 1) return null;

  let start = cursor;
  while (start > 0 && !/\s/.test(value[start - 1])) start--;
  if (value[start] !== '@') return null;
  if (start > 0 && !/\s/.test(value[start - 1])) return null;

  let end = start + 1;
  while (end < value.length && !/\s/.test(value[end])) end++;

  const query = value.slice(start + 1, cursor);
  return { start, end, query, cursor };
}

function _flattenFileTree(nodes, out){
  const list = out || [];
  if (!Array.isArray(nodes)) return list;
  for (const n of nodes) {
    if (!n || !n.path) continue;
    const path = String(n.path).replace(/\\/g, '/');
    const type = n.type === 'dir' ? 'dir' : 'file';
    list.push({
      name: n.name || path.split('/').pop() || path,
      path,
      type,
    });
    if (type === 'dir' && Array.isArray(n.children) && n.children.length) {
      _flattenFileTree(n.children, list);
    }
  }
  return list;
}

async function _ensureAtFileIndex(){
  if (_atFileIndex) return _atFileIndex;
  if (_atFileIndexPromise) return _atFileIndexPromise;
  _atFileIndexPromise = fetch('/api/files/tree')
    .then(res => {
      if (!res.ok) throw new Error('load failed');
      return res.json();
    })
    .then(tree => {
      _atFileIndex = _flattenFileTree(tree);
      return _atFileIndex;
    })
    .catch(err => {
      _atFileIndexPromise = null;
      throw err;
    });
  return _atFileIndexPromise;
}

function _scoreAtMatch(entry, query){
  const q = String(query || '').toLowerCase();
  if (!q) return 0;
  const name = String(entry.name || '').toLowerCase();
  const path = String(entry.path || '').toLowerCase();
  if (name === q) return 1000;
  if (name.startsWith(q)) return 800;
  if (name.includes(q)) return 500;
  if (path.startsWith(q)) return 350;
  if (path.includes(q)) return 200;
  return 0;
}

function _getAtMatches(index, query){
  const q = String(query || '').replace(/\\/g, '/');
  if (!index || !index.length) return [];

  if (!q) {
    return index
      .filter(e => e.path && !e.path.includes('/'))
      .slice()
      .sort((a, b) => {
        if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;
        return a.name.localeCompare(b.name, 'zh');
      })
      .slice(0, AT_MAX_RESULTS);
  }

  if (q.includes('/')) {
    const qLower = q.toLowerCase();
    const scored = [];
    for (const e of index) {
      const path = e.path.toLowerCase();
      const withSlash = e.type === 'dir' ? path + '/' : path;
      if (!path.startsWith(qLower) && !withSlash.startsWith(qLower)) continue;
      scored.push(e);
    }
    scored.sort((a, b) => {
      const da = a.path.split('/').length;
      const db = b.path.split('/').length;
      if (da !== db) return da - db;
      if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;
      return a.path.localeCompare(b.path, 'zh');
    });
    return scored.slice(0, AT_MAX_RESULTS);
  }

  const scored = [];
  for (const e of index) {
    const score = _scoreAtMatch(e, q);
    if (score > 0) scored.push({ entry: e, score });
  }
  scored.sort((a, b) => {
    if (b.score !== a.score) return b.score - a.score;
    if (a.entry.path.length !== b.entry.path.length) {
      return a.entry.path.length - b.entry.path.length;
    }
    return a.entry.path.localeCompare(b.entry.path, 'zh');
  });
  return scored.slice(0, AT_MAX_RESULTS).map(s => s.entry);
}

function hideAtMenu(opts){
  const dismiss = !!(opts && opts.dismiss);
  if (dismiss) {
    const input = document.getElementById('inputBox');
    const token = _atToken || (input && _atQueryFromInput(input.value, input.selectionStart));
    if (token) {
      _atDismissed = true;
      _atDismissedTokenStart = token.start;
    }
  } else {
    _clearAtDismissed();
  }
  _atOpen = false;
  _atGroups = [];
  _atRows = [];
  _atIndex = 0;
  _atExpandedGroup = null;
  _atToken = null;
  if (_slashOpen) return;
  const menu = document.getElementById('slashMenu');
  if (menu){ menu.style.display = 'none'; menu.innerHTML = ''; }
}

function _atDisplayPath(entry){
  const p = 'data/' + entry.path.replace(/\\/g, '/');
  return entry.type === 'dir' ? p + '/' : p;
}

/* ---- 分组构建 ---- */

function _atAgentMatches(query){
  const members = _atGroupMemberAgents();
  if (!members.length) return [];
  const q = String(query || '').trim().toLowerCase();
  const scored = [];
  members.forEach((agent, index) => {
    const name = String(agent.name || '');
    const desc = String(agent.description || '');
    let score = 0;
    if (q) {
      const lname = name.toLowerCase();
      const ldesc = desc.toLowerCase();
      if (lname === q) score = 1000;
      else if (lname.startsWith(q)) score = 800;
      else if (lname.includes(q)) score = 500;
      else if (ldesc.includes(q)) score = 200;
      if (!score) return;
    }
    scored.push({ agent, index, score });
  });
  if (q) {
    scored.sort((a, b) => {
      if (b.score !== a.score) return b.score - a.score;
      return a.index - b.index;
    });
  }
  return scored.slice(0, AT_MAX_RESULTS).map(s => ({
    kind: 'agent',
    id: s.agent.id,
    name: s.agent.name,
    description: s.agent.description || '',
    avatar: s.agent.avatar || '',
    agent: s.agent,
  }));
}

async function _atBuildGroups(query){
  const groups = [];
  const agentItems = _atAgentMatches(query);
  if (agentItems.length) {
    groups.push({ key: 'agents', label: '成员', items: agentItems });
  }
  let index = null;
  try {
    index = await _ensureAtFileIndex();
  } catch (_) {
    index = null;
  }
  if (index) {
    const files = _getAtMatches(index, query).map(e => ({
      kind: 'file',
      name: e.name,
      path: e.path,
      type: e.type,
    }));
    if (files.length) {
      groups.push({ key: 'files', label: '文件', items: files });
    }
  }
  return groups;
}

function _atBuildRows(){
  const rows = [];
  const expanded = _atExpandedGroup;
  _atGroups.forEach(group => {
    if (expanded && expanded !== group.key) return;   // 展开态只显示该组
    const isExpanded = expanded === group.key;
    rows.push({ kind: 'header', group: group.key, label: group.label, count: group.items.length });
    if (isExpanded) {
      group.items.slice(0, AT_EXPANDED_MAX).forEach(item => {
        rows.push({ kind: 'item', group: group.key, item });
      });
      if (group.items.length > 1) rows.push({ kind: 'collapse', group: group.key });
      return;
    }
    const visible = group.items.slice(0, AT_GROUP_VISIBLE - 1);
    visible.forEach(item => rows.push({ kind: 'item', group: group.key, item }));
    if (group.items.length > visible.length) {
      rows.push({ kind: 'more', group: group.key, remaining: group.items.length - visible.length });
    }
  });
  return rows;
}

function _atSelectableIndexes(){
  const out = [];
  _atRows.forEach((row, i) => { if (row.kind !== 'header') out.push(i); });
  return out;
}

/* ---- 渲染 ---- */

function _renderAtMenu(opts){
  const menu = document.getElementById('slashMenu');
  if (!menu) return;
  const options = opts || {};
  if (options.loading || options.error) {
    const hint = '<div class="slash-menu-hint">↑↓ 选择 · Enter 确认 · Esc 取消</div>';
    const body = options.loading
      ? '<div class="slash-item slash-item-empty">加载文件列表…</div>'
      : '<div class="slash-item slash-item-empty">无法加载文件列表</div>';
    menu.innerHTML = hint + body;
    menu.style.display = '';
    _atOpen = true;
    _slashOpen = false;
    return;
  }

  const rows = _atBuildRows();
  if (!rows.length) {
    hideAtMenu();
    return;
  }
  const selectable = [];
  rows.forEach((row, i) => { if (row.kind !== 'header') selectable.push(i); });
  if (!selectable.length) {
    hideAtMenu();
    return;
  }
  if (_atIndex < 0 || !selectable.includes(_atIndex)) _atIndex = selectable[0];

  _atRows = rows;
  _atOpen = true;
  _slashOpen = false;

  const hintText = _atExpandedGroup
    ? '↑↓ 选择 · Enter 确认 · Esc 收起'
    : '↑↓ 选择 · Enter 确认 · 选中「…」展开更多';
  let html = '<div class="slash-menu-hint">' + escapeHtml(hintText) + '</div>';

  rows.forEach((row, i) => {
    if (row.kind === 'header') {
      html += '<div class="at-group-header"><span>' + escapeHtml(row.label) +
        '</span><span class="at-group-count">' + escapeHtml(String(row.count)) + '</span></div>';
      return;
    }
    if (row.kind === 'more') {
      const active = i === _atIndex ? ' active' : '';
      html += '<div class="slash-item at-item at-item-more' + active + '" role="option" data-idx="' + i +
        '" onclick="selectAtRow(' + i + ')">… 还有 ' + escapeHtml(String(row.remaining)) + ' 项</div>';
      return;
    }
    if (row.kind === 'collapse') {
      html += '<div class="slash-item at-item at-item-collapse" role="option" data-idx="' + i +
        '" onclick="selectAtRow(' + i + ')">收起（Esc）</div>';
      return;
    }
    const item = row.item;
    const active = i === _atIndex ? ' active' : '';
    if (item.kind === 'agent') {
      const avatar = _agentAvatarSrc(item.agent);
      const desc = item.description || '群成员';
      html += '<div class="slash-item at-item at-item-agent' + active + '" role="option" data-idx="' + i +
        '" onclick="selectAtRow(' + i + ')">' +
        '<img class="at-item-avatar" alt="" src="' + escapeHtml(avatar) +
        '" onerror="this.onerror=null;this.src=\'' + DEFAULT_AGENT_AVATAR + '\'">' +
        '<span class="slash-item-name at-item-name">@' + escapeHtml(item.name) + '</span>' +
        '<span class="slash-item-desc at-item-desc" title="' + escapeHtml(desc) + '">' +
        escapeHtml(desc) + '</span>' +
        '<span class="at-item-kind">成员</span></div>';
      return;
    }
    const kind = item.type === 'dir' ? '文件夹' : '文件';
    const display = _atDisplayPath(item);
    const base = item.name + (item.type === 'dir' ? '/' : '');
    const parent = item.path.includes('/')
      ? 'data/' + item.path.slice(0, item.path.lastIndexOf('/') + 1)
      : 'data/';
    html += '<div class="slash-item at-item' + active + '" role="option" data-idx="' + i +
      '" onclick="selectAtRow(' + i + ')">' +
      '<span class="slash-item-name at-item-name">' + escapeHtml(base) + '</span>' +
      '<span class="slash-item-desc at-item-path" title="' + escapeHtml(display) + '">' +
      escapeHtml(parent) + '</span>' +
      '<span class="at-item-kind">' + kind + '</span></div>';
  });

  menu.innerHTML = html;
  menu.style.display = '';

  const activeEl = menu.querySelector('.slash-item.active');
  if (activeEl && typeof activeEl.scrollIntoView === 'function') {
    activeEl.scrollIntoView({ block: 'nearest' });
  }
}

/* ---- 更新 / 选择 ---- */

async function updateAtMenu(){
  const input = document.getElementById('inputBox');
  const menu = document.getElementById('slashMenu');
  if (!input || !menu) return;

  const token = _atQueryFromInput(input.value, input.selectionStart);
  if (!token) {
    if (_atOpen) hideAtMenu();
    else _clearAtDismissed();
    return;
  }

  if (_atDismissed && token.start === _atDismissedTokenStart) {
    if (_atOpen) hideAtMenu({ dismiss: true });
    return;
  }
  if (_atDismissed && token.start !== _atDismissedTokenStart) {
    _clearAtDismissed();
  }

  _atToken = token;
  hideSlashMenu();

  const seq = ++_atUpdateSeq;
  const hasAgents = !!currentGroupId && _atGroupMemberAgents().length > 0;
  if (!_atFileIndex && !hasAgents) {
    _renderAtMenu({ loading: true });
  }

  const groups = await _atBuildGroups(token.query);
  if (seq !== _atUpdateSeq) return;

  const still = _atQueryFromInput(input.value, input.selectionStart);
  if (!still || still.start !== token.start) return;
  if (_atDismissed && still.start === _atDismissedTokenStart) return;

  _atToken = still;
  _atGroups = groups;
  if (!groups.length) {
    // 无匹配：隐藏面板，不抑制，方便回退字符后再次出现
    hideAtMenu();
    return;
  }
  // 展开的组已无匹配 → 自动收起，回到多组折叠态
  if (_atExpandedGroup && !groups.some(g => g.key === _atExpandedGroup)) {
    _atExpandedGroup = null;
  }
  _renderAtMenu();
}

function selectAtRow(idx){
  const row = _atRows[idx];
  if (!row) return;
  if (row.kind === 'more') {
    _atExpandedGroup = row.group;
    _atIndex = -1;
    _renderAtMenu();
    _atFocusInput();
    return;
  }
  if (row.kind === 'collapse') {
    _atExpandedGroup = null;
    _atIndex = -1;
    _renderAtMenu();
    _atFocusInput();
    return;
  }
  if (row.kind !== 'item') return;
  _atIndex = idx;
  confirmAtItem();
}

function _atFocusInput(){
  const input = document.getElementById('inputBox');
  if (input) input.focus();
}

function _atInsertText(input, token, insert){
  const before = input.value.slice(0, token.start);
  const after = input.value.slice(token.end);
  input.value = before + insert + after;
  const caret = before.length + insert.length;
  autoResize(input);
  hideAtMenu();
  input.focus();
  input.setSelectionRange(caret, caret);
}

function confirmAtItem(){
  const input = document.getElementById('inputBox');
  if (!input) return;
  const row = _atRows[_atIndex];
  if (!row || row.kind !== 'item') return;
  const item = row.item;
  const token = _atToken || _atQueryFromInput(input.value, input.selectionStart);
  if (!token || !item) return;

  if (item.kind === 'agent') {
    // 成员：插入 @名称 + 空格（空格用于结束 token），id 另行记录
    const name = String(item.name || '').trim();
    if (!name) return;
    if (item.id) {
      const exists = _atSelectedMentions.some(m => m && m.id === item.id && m.name === name);
      if (!exists) _atSelectedMentions.push({ id: item.id, name });
    }
    _atInsertText(input, token, '@' + name + ' ');
    return;
  }

  _atInsertText(input, token, '`' + _atDisplayPath(item) + '`');
}

function _moveAtSelection(delta){
  if (!_atOpen) return;
  const selectable = _atSelectableIndexes();
  if (!selectable.length) return;
  const pos = selectable.indexOf(_atIndex);
  const next = pos < 0
    ? 0
    : selectable[(pos + delta + selectable.length) % selectable.length];
  _atIndex = next;
  const menu = document.getElementById('slashMenu');
  if (!menu) return;
  const rows = menu.querySelectorAll('.slash-item');
  rows.forEach(el => {
    const idx = Number(el.getAttribute('data-idx'));
    el.classList.toggle('active', idx === _atIndex);
  });
  const activeEl = menu.querySelector('.slash-item.active');
  if (activeEl && typeof activeEl.scrollIntoView === 'function') {
    activeEl.scrollIntoView({ block: 'nearest' });
  }
}

/* ====== 发送消息 ====== */

async function sendMessage(){
  const input = document.getElementById('inputBox');
  const text = input.value.trim();
  if (!text && !currentFile) return;

  const contextDirect = text.match(/^\/context(?:\s+(chat|full))?$/);
  if (contextDirect) {
    const inputBox = document.getElementById('inputBox');
    if (inputBox) { inputBox.value = ''; autoResize(inputBox); }
    hideSlashMenu();
    if (contextDirect[1]) applyContextMode(contextDirect[1]);
    else openContextPicker();
    return;
  }

  const slashCmd = SLASH_COMMANDS.find(c => c.name === text);
  if (slashCmd){
    executeSlashCommand(slashCmd);
    return;
  }

  if (!currentAgentId && !currentGroupId) {
    showToast('请先选择 Agent', 'error');
    return;
  }

  userScrolledUp = false;
  hasNewContentSinceScroll = false;
  _updateScrollButton();

  // @ 指定群成员：只在群聊生效，且以正文中仍保留的 @名称 为准
  const mentionIds = _atResolveMentionIds(text);

  const hadFile = !!currentFile;
  const displayText = hadFile
    ? (text || '(无文本问题)') + '\n\n[已上传文件] ' + currentFile.name
    : text;
  input.value = ''; autoResize(input);
  hideAtMenu();
  hideSlashMenu();
  _atSelectedMentions = [];
  const userMsgNode = appendUserMsg(displayText);
  showThinking(); setRunning(true);

  let data;
  if (hadFile){
    const fd = new FormData();
    if (currentSessionId) fd.append('session_id', currentSessionId);
    if (currentGroupId) fd.append('group_id', currentGroupId);
    else if (currentAgentId) fd.append('agent_id', currentAgentId);
    if (currentModelId) fd.append('model_id', currentModelId);
    fd.append('context_mode', currentContextMode);
    fd.append('collaboration_mode', currentCollaborationMode);
    fd.append('message', text);
    if (mentionIds.length) fd.append('mention_agent_ids', JSON.stringify(mentionIds));
    if (!currentGroupId) {
      const thinkPayload = {};
      _appendThinkMode(thinkPayload);
      if (Object.prototype.hasOwnProperty.call(thinkPayload, 'think_mode')) {
        fd.append('think_mode', thinkPayload.think_mode ? 'true' : 'false');
      }
    }
    fd.append('file', currentFile);
    const res = await fetch('/api/chat',{ method:'POST', body:fd });
    data = await res.json();
  } else {
    const payload = {session_id: currentSessionId, message: text, context_mode: currentContextMode, collaboration_mode: currentCollaborationMode};
    if (currentGroupId) payload.group_id = currentGroupId;
    else payload.agent_id = currentAgentId;
    if (currentModelId) payload.model_id = currentModelId;
    if (mentionIds.length) payload.mention_agent_ids = mentionIds;
    _appendThinkMode(payload);
    const res = await fetch('/api/chat',{
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(payload),
    });
    data = await res.json();
  }

  if (!data?.task_id){
    removeThinking();
    const msg = data?.detail || data?.error || '请求失败';
    _append('<div class="msg-error">' + escapeHtml(msg) + '</div>');
    setRunning(false);
    return;
  }

  if (data.uploaded_path){
    const finalText = text
      ? text + '\n\n`' + data.uploaded_path + '`'
      : '`' + data.uploaded_path + '`';
    updateUserMsgBubble(userMsgNode, finalText);
  }
  if (data.message_id && userMsgNode) {
    userMsgNode.dataset.messageId = data.message_id;
  }

  clearFile();
  currentTaskId = data.task_id;
  currentSessionId = data.session_id;
  incrementUserMsgCount();
  _activateSentSession(data.session_id, text);
  loadSessions();

  if (_forceTitleSessions.has(data.session_id)) {
    _forceTitleSessions.delete(data.session_id);
    maybeGenerateSessionTitle(data.session_id, { force: true });
  }

  currentStreamState = _createStreamState(null);

  _connectToStream(currentTaskId, {
    getState: () => currentStreamState,
    setState: (updates) => Object.assign(currentStreamState, updates),
  });
}

function handleKey(e){
  // Shift+Tab：在输入框切换 执行/规划（@ 与 / 菜单打开时让出给菜单）
  if (_isCollabShortcut(e) && !_atOpen && !_slashOpen) {
    e.preventDefault();
    e.stopPropagation();
    toggleCollaborationMode();
    return;
  }
  if (_atOpen){
    if (e.key === 'ArrowDown'){ e.preventDefault(); _moveAtSelection(1); return; }
    if (e.key === 'ArrowUp'){ e.preventDefault(); _moveAtSelection(-1); return; }
    if (e.key === 'Escape'){
      e.preventDefault();
      if (_atExpandedGroup) {
        // 展开态：先收回多组折叠态，再按一次才关闭面板
        _atExpandedGroup = null;
        _atIndex = -1;
        _renderAtMenu();
      } else {
        hideAtMenu({ dismiss: true });
      }
      return;
    }
    if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)){
      e.preventDefault();
      const row = _atRows[_atIndex];
      if (row && (row.kind === 'more' || row.kind === 'collapse')) selectAtRow(_atIndex);
      else confirmAtItem();
      return;
    }
    if (e.key === ' ' || e.code === 'Space'){
      // 插入空格并结束提及，保留已输入的 @… 原文
      hideAtMenu();
      return;
    }
  }
  if (_slashOpen){
    if (e.key === 'ArrowDown'){ e.preventDefault(); _moveSlashSelection(1); return; }
    if (e.key === 'ArrowUp'){ e.preventDefault(); _moveSlashSelection(-1); return; }
    if (e.key === 'Escape'){ e.preventDefault(); hideSlashMenu(); return; }
    if (_slashMode === 'agents'){
      if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)){
        e.preventDefault();
        confirmAgentPicker();
        return;
      }
    } else if (_slashMode === 'models'){
      if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)){
        e.preventDefault();
        confirmModelPicker();
        return;
      }
    } else if (_slashMode === 'context'){
      if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)){
        e.preventDefault();
        confirmContextPicker();
        return;
      }
    } else {
      if (e.key === 'Tab'){ e.preventDefault(); completeSlashCommand(); return; }
      if (e.key === 'Enter' && !e.shiftKey){
        e.preventDefault();
        const cmd = _slashMatches[_slashIndex] || _slashMatches[0];
        if (cmd){ executeSlashCommand(cmd); }
        return;
      }
    }
  }
  if (e.key === 'Enter' && !e.shiftKey){ e.preventDefault(); sendMessage(); }
}
function autoResize(el){ el.style.height='auto'; el.style.height=Math.min(el.scrollHeight, 120) + 'px'; }

function fillExample(text){
  const input = document.getElementById('inputBox');
  if (input){ input.value = text; autoResize(input); hideAtMenu(); hideSlashMenu(); input.focus(); }
}

/* ====== 自动滚动控制 ====== */

function _isNearBottom(el, threshold){
  return el.scrollHeight - el.scrollTop - el.clientHeight < (threshold || 50);
}

function scrollToBottom(force){
  const el = document.getElementById('messages');
  if (!el) return;
  if (force || !userScrolledUp){
    el.scrollTop = el.scrollHeight;
    userScrolledUp = false;
    hasNewContentSinceScroll = false;
    _updateScrollButton();
  }
}

function _updateScrollButton(){
  let btn = document.getElementById('btnScrollDown');
  if (!btn) return;
  btn.style.display = (userScrolledUp && hasNewContentSinceScroll) ? 'flex' : 'none';
}

/* ====== 文件拖拽上传 / 文件树路径拖入输入框 ====== */

let _dragCounter = 0;
let _treePathDragging = false;
let _treeDragPath = '';
let _treeDragGhost = null;

function _treeNodeDisplayPath(node){
  const path = String((node && node.path) || '').replace(/\\/g, '/');
  if (!path) return node && node.type === 'dir' ? 'data/' : 'data';
  return _atDisplayPath({ path: path, type: node.type === 'dir' ? 'dir' : 'file' });
}

function _isPathDropTarget(el){
  if (!el || !el.closest) return false;
  return !!(el.closest('#inputBox') || el.closest('.composer') || el.closest('.input-area'));
}

function _setComposerPathDragOver(on){
  const composer = document.querySelector('.composer');
  if (!composer) return;
  composer.classList.toggle('drag-path-over', !!on);
}

function _clearTreePathDrag(){
  _treePathDragging = false;
  _treeDragPath = '';
  document.body.classList.remove('tree-path-dragging');
  _setComposerPathDragOver(false);
  if (_treeDragGhost) {
    _treeDragGhost.remove();
    _treeDragGhost = null;
  }
}

function _ensureTreeDragGhost(displayPath){
  if (_treeDragGhost) return _treeDragGhost;
  const ghost = document.createElement('div');
  ghost.className = 'tree-path-drag-ghost';
  ghost.textContent = displayPath;
  ghost.setAttribute('aria-hidden', 'true');
  document.body.appendChild(ghost);
  _treeDragGhost = ghost;
  return ghost;
}

function _moveTreeDragGhost(clientX, clientY){
  const ghost = _treeDragGhost;
  if (!ghost) return;
  ghost.style.transform = 'translate(' + (clientX + 12) + 'px, ' + (clientY + 12) + 'px)';
}

function _insertPathIntoInput(displayPath){
  const input = document.getElementById('inputBox');
  if (!input || !displayPath) return;
  const insertBare = String(displayPath).replace(/\\/g, '/');
  const insert = '`' + insertBare + '`';
  const start = typeof input.selectionStart === 'number' ? input.selectionStart : input.value.length;
  const end = typeof input.selectionEnd === 'number' ? input.selectionEnd : start;
  const before = input.value.slice(0, start);
  const after = input.value.slice(end);
  let text = insert;
  if (before && !/\s$/.test(before)) text = ' ' + text;
  if (after && !/^\s/.test(after)) text = text + ' ';
  input.value = before + text + after;
  const caret = before.length + text.length;
  autoResize(input);
  input.focus();
  input.setSelectionRange(caret, caret);
}

function _suppressNextClick(el){
  const suppress = function(e){
    e.preventDefault();
    e.stopImmediatePropagation();
    el.removeEventListener('click', suppress, true);
  };
  el.addEventListener('click', suppress, true);
}

function _bindTreePathDrag(el, node){
  if (!el || !node || !node.path || el._pathDragBound) return;
  el._pathDragBound = true;
  el.classList.add('tree-path-draggable');

  el.addEventListener('pointerdown', function(e){
    if (e.button !== 0 || e.target.closest('.arrow')) return;
    if (_treePathDragging) _clearTreePathDrag();

    const display = _treeNodeDisplayPath(node);
    const startX = e.clientX;
    const startY = e.clientY;
    const pointerId = e.pointerId;
    let dragging = false;
    let moved = false;

    function onMove(ev){
      if (ev.pointerId !== pointerId) return;
      const dx = ev.clientX - startX;
      const dy = ev.clientY - startY;
      if (!dragging) {
        if ((dx * dx + dy * dy) < 25) return;
        dragging = true;
        moved = true;
        _treePathDragging = true;
        _treeDragPath = display;
        document.body.classList.add('tree-path-dragging');
        el.classList.add('dragging');
        _ensureTreeDragGhost(display);
        _moveTreeDragGhost(ev.clientX, ev.clientY);
      }
      if (!dragging) return;
      _moveTreeDragGhost(ev.clientX, ev.clientY);
      // 临时隐藏幽灵，避免挡住 elementFromPoint
      if (_treeDragGhost) _treeDragGhost.style.visibility = 'hidden';
      const under = document.elementFromPoint(ev.clientX, ev.clientY);
      if (_treeDragGhost) _treeDragGhost.style.visibility = '';
      _setComposerPathDragOver(_isPathDropTarget(under));
    }

    function onUp(ev){
      if (ev.pointerId !== pointerId) return;
      window.removeEventListener('pointermove', onMove, true);
      window.removeEventListener('pointerup', onUp, true);
      window.removeEventListener('pointercancel', onUp, true);
      el.classList.remove('dragging');

      if (!dragging) {
        _clearTreePathDrag();
        return;
      }

      if (_treeDragGhost) _treeDragGhost.style.visibility = 'hidden';
      const under = document.elementFromPoint(ev.clientX, ev.clientY);
      const dropOk = _isPathDropTarget(under);
      const path = _treeDragPath || display;
      _clearTreePathDrag();
      if (moved) _suppressNextClick(el);
      if (dropOk && path) _insertPathIntoInput(path);
    }

    window.addEventListener('pointermove', onMove, true);
    window.addEventListener('pointerup', onUp, true);
    window.addEventListener('pointercancel', onUp, true);
  });
}

function _initPathDropToInput(){
  // 路径拖入由 pointer 拖拽在 pointerup 时直接插入；此处无需 HTML5 drop。
}

function _initDragDrop(){
  const main = document.querySelector('.main');
  if (!main || main._dragBound) return;
  main._dragBound = true;

  main.addEventListener('dragenter', function(e){
    e.preventDefault();
    if (_treePathDragging) return;
    _dragCounter++;
    main.classList.add('drag-over');
  });

  main.addEventListener('dragleave', function(e){
    e.preventDefault();
    if (_treePathDragging) {
      _dragCounter = 0;
      main.classList.remove('drag-over');
      return;
    }
    _dragCounter--;
    if (_dragCounter <= 0){
      _dragCounter = 0;
      main.classList.remove('drag-over');
    }
  });

  main.addEventListener('dragover', function(e){
    e.preventDefault();
    if (_treePathDragging) {
      main.classList.remove('drag-over');
    }
  });

  main.addEventListener('drop', function(e){
    e.preventDefault();
    _dragCounter = 0;
    main.classList.remove('drag-over');
    if (_treePathDragging) return;
    const file = e.dataTransfer?.files?.[0];
    if (file) _validateAndSetFile(file);
  });
}

function _initScrollListener(){
  const el = document.getElementById('messages');
  if (!el || el._scrollBound) return;
  el._scrollBound = true;
  el.addEventListener('scroll', function(){
    const nearBottom = _isNearBottom(el, 50);
    if (nearBottom){
      userScrolledUp = false;
      hasNewContentSinceScroll = false;
    } else {
      userScrolledUp = true;
    }
    _updateScrollButton();
  });
}

function _toggleStepDetail(btn){
  const row = btn.closest('.step-detail-row') || btn.parentElement;
  const shortEl = row.querySelector('.step-detail-short');
  const fullEl = row.querySelector('.step-detail-full');
  if (!shortEl || !fullEl) return;
  const expanded = btn.textContent === '收起';
  if (expanded) {
    shortEl.style.display = '';
    fullEl.style.display = 'none';
    btn.textContent = '展开';
  } else {
    shortEl.style.display = 'none';
    fullEl.style.display = '';
    btn.textContent = '收起';
  }
}

function _welcomeHtml(){
  const sub = (!currentAgentId && !currentGroupId)
    ? '请先在输入框上方选择 Agent，或输入 /agent'
    : '输入股票代码或公司名称；可用 / 快捷命令、@ 引用文件或指定成员';
  return '<div id="welcome" class="welcome">' +
    '<div class="welcome-title">开始投研分析</div>' +
    '<div class="welcome-sub">' + escapeHtml(sub) + '</div>' +
    '<div class="welcome-examples">' +
      '<button type="button" class="example-card" onclick="fillExample(\'分析贵州茅台（600519）的基本面\')">分析贵州茅台（600519）的基本面</button>' +
      '<button type="button" class="example-card" onclick="fillExample(\'对比宁德时代和比亚迪的财务数据\')">对比宁德时代和比亚迪的财务数据</button>' +
      '<button type="button" class="example-card" onclick="fillExample(\'查看招商银行最新估值水平\')">查看招商银行最新估值水平</button>' +
    '</div></div>';
}

function _renderWelcome(){
  const messages = document.getElementById('messages');
  if (!messages) return;
  messages.innerHTML = _welcomeHtml() +
    '<button id="btnScrollDown" class="btn-scroll-down" onclick="scrollToBottom(true)" style="display:none">↓ 回到底部</button>';
  if (window.MdCharts) window.MdCharts.disposeDetached();
}

/* ====== 文件路径抽屉预览 ====== */

function _formatSize(bytes){
  if (bytes == null || isNaN(bytes)) return '';
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
}

function _drawerEls(){
  return {
    overlay: document.getElementById('fileDrawerOverlay'),
    drawer: document.getElementById('fileDrawer'),
    title: document.getElementById('fileDrawerTitle'),
    path: document.getElementById('fileDrawerPath'),
    body: document.getElementById('fileDrawerBody'),
    back: document.getElementById('fileDrawerBack'),
    close: document.getElementById('fileDrawerClose'),
    resizer: document.getElementById('fileDrawerResizer'),
    toolbar: document.getElementById('fileDrawerToolbar'),
  };
}

function _dataFileUrl(apiPath){
  return '/data-files/' + String(apiPath || '').split('/').filter(Boolean).map(encodeURIComponent).join('/');
}

function _clearDrawerToolbar(){
  const els = _drawerEls();
  _drawerCurrentFile = null;
  if (!els.toolbar) return;
  els.toolbar.innerHTML = '';
  els.toolbar.style.display = 'none';
}

function _triggerBlobDownload(blob, filename){
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename || 'download';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(function(){ URL.revokeObjectURL(url); }, 1000);
}

function _downloadDrawerSource(){
  const file = _drawerCurrentFile;
  if (!file) return;
  if (file.type === 'text' && file.content != null) {
    const mime = file.ext === '.json' ? 'application/json'
      : (file.ext === '.html' || file.ext === '.htm') ? 'text/html'
      : (file.ext === '.md' || file.ext === '.markdown') ? 'text/markdown;charset=utf-8'
      : 'text/plain;charset=utf-8';
    _triggerBlobDownload(new Blob([file.content], { type: mime }), file.name || 'download.txt');
    return;
  }
  const a = document.createElement('a');
  a.href = file.url || _dataFileUrl(file.path);
  a.download = file.name || 'download';
  a.target = '_blank';
  a.rel = 'noopener';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}

async function _downloadDrawerMarkdownPdf(){
  const file = _drawerCurrentFile;
  const els = _drawerEls();
  const source = els.body && els.body.querySelector('.drawer-content');
  if (!file || !window.html2pdf || !source) {
    showToast('PDF 导出组件未加载，请刷新后重试', 'error');
    return;
  }
  const replacements = [];
  try {
    const charts = Array.from(source.querySelectorAll('.md-chart'));
    for (const chartEl of charts) {
      const canvas = chartEl.querySelector('.md-chart-canvas');
      if (!canvas || !window.MdCharts) continue;
      let dataUrl = '';
      try {
        dataUrl = await window.MdCharts.chartToDataUrl(chartEl);
      } catch (_) {
        dataUrl = '';
      }
      if (!dataUrl) continue;
      const img = document.createElement('img');
      img.src = dataUrl;
      img.className = 'md-chart-export-img';
      img.alt = (chartEl.querySelector('.md-chart-title') || {}).textContent || '图表';
      canvas.replaceWith(img);
      replacements.push({ img: img, canvas: canvas });
    }
    await _waitForImages(source);
    await new Promise(function(resolve){
      requestAnimationFrame(function(){ requestAnimationFrame(resolve); });
    });
    const pdfName = String(file.name || 'document').replace(/\.md$/i, '').replace(/\.markdown$/i, '') + '.pdf';
    const worker = window.html2pdf().set({
      margin: [12, 12, 12, 12],
      filename: pdfName,
      image: { type: 'jpeg', quality: 0.95 },
      html2canvas: { scale: 2, logging: false, useCORS: true, backgroundColor: '#ffffff' },
      jsPDF: { unit: 'mm', format: 'a4', orientation: 'portrait' },
      pagebreak: { mode: ['css', 'legacy'], avoid: ['.md-chart', 'pre', 'table', 'blockquote'] },
    }).from(source).save();
    if (worker && typeof worker.then === 'function') await worker;
  } catch (err) {
    console.error('drawer pdf export', err);
    showToast('PDF 导出失败，请重试', 'error');
  } finally {
    replacements.forEach(function(item){
      if (item.img.isConnected) item.img.replaceWith(item.canvas);
    });
  }
}

function _buildDrawerDownloadToolbar(file){
  const els = _drawerEls();
  if (!els.toolbar || !file) {
    _clearDrawerToolbar();
    return;
  }
  _drawerCurrentFile = file;
  els.toolbar.innerHTML = '';
  els.toolbar.style.display = 'flex';

  const isMd = file.ext === '.md' || file.ext === '.markdown';
  const wrap = document.createElement('div');
  wrap.className = 'drawer-download-wrap';

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'drawer-download-btn';
  btn.title = '下载';
  btn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';

  if (!isMd) {
    btn.addEventListener('click', function(e){
      e.preventDefault();
      e.stopPropagation();
      _downloadDrawerSource();
    });
    wrap.appendChild(btn);
    els.toolbar.appendChild(wrap);
    return;
  }

  const dropdown = document.createElement('div');
  dropdown.className = 'drawer-download-dropdown';

  const mdItem = document.createElement('button');
  mdItem.type = 'button';
  mdItem.className = 'drawer-download-item';
  mdItem.innerHTML = 'Markdown<span class="desc">下载源文件 (.md)</span>';
  mdItem.addEventListener('click', function(e){
    e.preventDefault();
    e.stopPropagation();
    dropdown.classList.remove('show');
    _downloadDrawerSource();
  });

  const pdfItem = document.createElement('button');
  pdfItem.type = 'button';
  pdfItem.className = 'drawer-download-item';
  pdfItem.innerHTML = 'PDF<span class="desc">渲染后转换 (.pdf)</span>';
  pdfItem.addEventListener('click', function(e){
    e.preventDefault();
    e.stopPropagation();
    dropdown.classList.remove('show');
    _downloadDrawerMarkdownPdf();
  });

  dropdown.appendChild(mdItem);
  dropdown.appendChild(pdfItem);
  btn.addEventListener('click', function(e){
    e.preventDefault();
    e.stopPropagation();
    dropdown.classList.toggle('show');
  });
  wrap.appendChild(btn);
  wrap.appendChild(dropdown);
  els.toolbar.appendChild(wrap);
}

function _drawerMaxWidth(){
  return Math.max(DRAWER_MIN_WIDTH, Math.floor(window.innerWidth * DRAWER_MAX_WIDTH_RATIO));
}

function _clampDrawerWidth(px){
  const n = Math.round(Number(px) || 0);
  return Math.min(_drawerMaxWidth(), Math.max(DRAWER_MIN_WIDTH, n));
}

function _readStoredDrawerWidth(){
  try {
    const v = localStorage.getItem(DRAWER_WIDTH_KEY);
    if (!v) return null;
    const n = parseInt(v, 10);
    return isNaN(n) ? null : n;
  } catch (_) {
    return null;
  }
}

function _saveDrawerWidth(px){
  try { localStorage.setItem(DRAWER_WIDTH_KEY, String(px)); } catch (_) {}
}

function _applyDrawerWidth(px){
  const els = _drawerEls();
  if (!els.drawer) return;
  const w = _clampDrawerWidth(px != null ? px : (_readStoredDrawerWidth() || 560));
  els.drawer.style.width = w + 'px';
  return w;
}

function _setDrawerHeader(name, apiPath){
  const els = _drawerEls();
  if (els.title) els.title.textContent = name || '文件预览';
  if (els.path) els.path.textContent = _displayDataPath(apiPath);
  if (els.back) els.back.style.display = _drawerNavStack.length > 1 ? '' : 'none';
}

function _setDrawerOpenSource(source){
  _drawerOpenSource = source === 'tree' ? 'tree' : 'chat';
  document.body.classList.toggle('file-drawer-from-tree', _drawerOpenSource === 'tree');
}

function _onDrawerOutsideClick(e){
  if (_drawerOpenSource !== 'tree') return;
  const els = _drawerEls();
  if (!els.drawer || !els.drawer.classList.contains('open')) return;
  if (e.target.closest('#fileDrawer')) return;
  if (e.target.closest('#filesPanel')) return;
  closeFileDrawer();
}

function _bindDrawerOutsideClick(){
  if (_drawerOutsideBound) return;
  _drawerOutsideBound = true;
  // 延后绑定，避免打开抽屉的同一次点击立刻触发关闭
  window.setTimeout(function(){
    if (!_drawerOutsideBound) return;
    document.addEventListener('click', _onDrawerOutsideClick);
  }, 0);
}

function _unbindDrawerOutsideClick(){
  if (!_drawerOutsideBound) return;
  document.removeEventListener('click', _onDrawerOutsideClick);
  _drawerOutsideBound = false;
}

function openFileDrawer(){
  const els = _drawerEls();
  if (!els.drawer || !els.overlay) return;
  _applyDrawerWidth();
  document.body.classList.add('file-drawer-open');
  document.body.classList.toggle('file-drawer-from-tree', _drawerOpenSource === 'tree');
  els.overlay.hidden = false;
  requestAnimationFrame(function(){
    els.overlay.classList.add('open');
    els.drawer.classList.add('open');
    els.drawer.setAttribute('aria-hidden', 'false');
  });
  if (!_drawerEscBound) {
    _drawerEscBound = true;
    document.addEventListener('keydown', _onDrawerKeydown);
  }
  if (_drawerOpenSource === 'tree') _bindDrawerOutsideClick();
  else _unbindDrawerOutsideClick();
}

function closeFileDrawer(){
  const els = _drawerEls();
  if (!els.drawer || !els.overlay) return;
  els.overlay.classList.remove('open');
  els.drawer.classList.remove('open');
  els.drawer.setAttribute('aria-hidden', 'true');
  document.body.classList.remove('file-drawer-open', 'file-drawer-from-tree');
  _drawerOpenSource = 'chat';
  _unbindDrawerOutsideClick();
  window.setTimeout(function(){
    if (!els.drawer.classList.contains('open')) els.overlay.hidden = true;
  }, 220);
  _drawerNavStack = [];
  _clearDrawerToolbar();
  _clearChatFileTreeActive();
  if (_drawerEscBound) {
    document.removeEventListener('keydown', _onDrawerKeydown);
    _drawerEscBound = false;
  }
}

function _onDrawerKeydown(e){
  if (e.key === 'Escape') closeFileDrawer();
}

function _drawerShowLoading(){
  const els = _drawerEls();
  _clearDrawerToolbar();
  if (els.body && window.MdCharts) window.MdCharts.dispose(els.body);
  if (els.body) els.body.innerHTML = '<div class="loading">加载中...</div>';
}

function _drawerShowError(msg){
  const els = _drawerEls();
  _clearDrawerToolbar();
  if (els.body) els.body.innerHTML = '<div class="drawer-error">' + escapeHtml(msg || '加载失败') + '</div>';
}

function _ftypeFromEntry(entry){
  if (!entry) return 'text';
  if (entry.type === 'dir') return 'folder';
  return _inferPathFtype(entry.name || entry.path || '');
}

function _renderDirListing(entries, apiPath){
  const els = _drawerEls();
  _clearDrawerToolbar();
  const name = (apiPath || '').split('/').filter(Boolean).pop() || 'data';
  _setDrawerHeader(name, apiPath || '');
  if (!entries || !entries.length) {
    els.body.innerHTML = '<div class="drawer-empty">该目录为空</div>';
    return;
  }
  let html = '<ul class="drawer-dir-list">';
  for (const entry of entries) {
    const ftype = _ftypeFromEntry(entry);
    const meta = entry.type === 'dir'
      ? (entry.hasChildren ? '文件夹' : '空文件夹')
      : _formatSize(entry.size);
    html +=
      '<li><button type="button" class="drawer-dir-item" data-path="' + escapeHtml(entry.path) +
      '" data-ftype="' + ftype + '">' +
      '<span class="path-icon path-icon-' + ftype + '" aria-hidden="true"></span>' +
      '<span class="dir-name">' + escapeHtml(entry.name) + '</span>' +
      '<span class="dir-meta">' + escapeHtml(meta) + '</span>' +
      '</button></li>';
  }
  html += '</ul>';
  els.body.innerHTML = html;
}

function _renderFilePreview(data, apiPath){
  const els = _drawerEls();
  const title = (data.name || apiPath) + (data.size != null ? ' (' + _formatSize(data.size) + ')' : '');
  _setDrawerHeader(title, apiPath);
  const fileMeta = {
    path: apiPath,
    name: data.name || (apiPath || '').split('/').pop() || 'download',
    type: data.type,
    ext: data.ext || _pathExt(data.name || apiPath),
    content: data.content,
    url: data.url || _dataFileUrl(apiPath),
  };
  _buildDrawerDownloadToolbar(fileMeta);
  if (data.type === 'pdf' || data.type === 'binary') {
    els.body.innerHTML = '<iframe src="' + escapeHtml(data.url) + '" title="' + escapeHtml(data.name || '') + '"></iframe>';
    return;
  }
  if (data.type === 'text') {
    let inner;
    if (data.ext === '.md' || data.ext === '.markdown') {
      try {
        inner = renderMarkdown(data.content || '');
      } catch (_) {
        inner = '<pre>' + escapeHtml(data.content || '') + '</pre>';
      }
    } else if (data.ext === '.json') {
      let pretty = data.content || '';
      try { pretty = JSON.stringify(JSON.parse(pretty), null, 2); } catch (_) {}
      inner = '<pre>' + escapeHtml(pretty) + '</pre>';
    } else if (data.ext === '.html' || data.ext === '.htm') {
      inner =
        '<div style="margin-bottom:12px;padding:8px 12px;background:var(--c-warning-bg);border-radius:4px;font-size:12px;color:var(--c-warning);">HTML 源文件预览</div>' +
        '<pre>' + escapeHtml(data.content || '') + '</pre>';
    } else {
      inner = '<pre>' + escapeHtml(data.content || '') + '</pre>';
    }
    els.body.innerHTML = '<div class="drawer-content">' + inner + '</div>';
    if (window.MdCharts) window.MdCharts.enhance(els.body);
    return;
  }
  _clearDrawerToolbar();
  _drawerShowError('不支持的文件类型');
}

async function _fetchChildren(apiPath){
  const q = apiPath ? ('?path=' + encodeURIComponent(apiPath)) : '';
  const res = await fetch('/api/files/children' + q);
  if (!res.ok) throw new Error('目录不存在或无法访问');
  return res.json();
}

async function _fetchView(apiPath){
  const res = await fetch('/api/files/view?path=' + encodeURIComponent(apiPath));
  if (!res.ok) throw new Error('文件不存在或无法访问');
  return res.json();
}

async function _loadDrawerTarget(apiPath, ftype, pushStack){
  const path = String(apiPath || '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
  const kind = ftype || _inferPathFtype(path);
  if (pushStack !== false) {
    _drawerNavStack.push({ path: path, ftype: kind });
  }
  _drawerShowLoading();
  openFileDrawer();
  _syncChatFileTreeActive(path, kind);
  try {
    if (kind === 'folder') {
      const entries = await _fetchChildren(path);
      _renderDirListing(entries, path);
      return;
    }
    try {
      const data = await _fetchView(path);
      _renderFilePreview(data, path);
    } catch (fileErr) {
      // 可能是无扩展名目录被误判为文件
      const entries = await _fetchChildren(path);
      if (_drawerNavStack.length) _drawerNavStack[_drawerNavStack.length - 1].ftype = 'folder';
      _renderDirListing(entries, path);
      _syncChatFileTreeActive(path, 'folder');
    }
  } catch (err) {
    _setDrawerHeader(path.split('/').pop() || '预览', path);
    _drawerShowError(err.message || '加载失败');
  }
}

function openPathInDrawer(apiPath, ftype, source){
  _drawerNavStack = [];
  _setDrawerOpenSource(source || 'chat');
  _syncChatFileTreeActive(apiPath, ftype);
  _loadDrawerTarget(apiPath, ftype, true);
}

function _drawerGoBack(){
  if (_drawerNavStack.length <= 1) {
    closeFileDrawer();
    return;
  }
  _drawerNavStack.pop();
  const prev = _drawerNavStack[_drawerNavStack.length - 1];
  _loadDrawerTarget(prev.path, prev.ftype, false);
}

function _initDrawerResize(){
  const els = _drawerEls();
  if (!els.drawer || !els.resizer) return;
  _applyDrawerWidth();

  function onMove(e){
    if (!_drawerResizing) return;
    const clientX = e.touches ? e.touches[0].clientX : e.clientX;
    const width = _clampDrawerWidth(window.innerWidth - clientX);
    els.drawer.style.width = width + 'px';
    if (e.cancelable) e.preventDefault();
  }

  function onUp(){
    if (!_drawerResizing) return;
    _drawerResizing = false;
    els.drawer.classList.remove('is-resizing');
    document.body.classList.remove('file-drawer-resizing');
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('mouseup', onUp);
    document.removeEventListener('touchmove', onMove);
    document.removeEventListener('touchend', onUp);
    const w = _clampDrawerWidth(els.drawer.getBoundingClientRect().width);
    els.drawer.style.width = w + 'px';
    _saveDrawerWidth(w);
  }

  function onDown(e){
    if (e.button != null && e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    _drawerResizing = true;
    els.drawer.classList.add('is-resizing');
    document.body.classList.add('file-drawer-resizing');
    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
    document.addEventListener('touchmove', onMove, { passive: false });
    document.addEventListener('touchend', onUp);
  }

  els.resizer.addEventListener('mousedown', onDown);
  els.resizer.addEventListener('touchstart', onDown, { passive: false });

  window.addEventListener('resize', function(){
    if (!els.drawer.classList.contains('open')) return;
    _applyDrawerWidth(els.drawer.getBoundingClientRect().width);
  });
}

function _initFileDrawer(){
  const els = _drawerEls();
  if (!els.drawer) return;
  _initDrawerResize();
  document.addEventListener('click', function(e){
    if (!els.toolbar) return;
    const open = els.toolbar.querySelector('.drawer-download-dropdown.show');
    if (!open) return;
    if (e.target.closest('.drawer-download-wrap')) return;
    open.classList.remove('show');
  });
  if (els.overlay) {
    els.overlay.addEventListener('click', function(){ closeFileDrawer(); });
  }
  if (els.close) {
    els.close.addEventListener('click', function(){ closeFileDrawer(); });
  }
  if (els.back) {
    els.back.addEventListener('click', function(){ _drawerGoBack(); });
  }
  if (els.body) {
    els.body.addEventListener('click', function(e){
      const chip = e.target.closest('.path-chip');
      if (chip && els.body.contains(chip)) {
        e.preventDefault();
        _loadDrawerTarget(chip.dataset.path || '', chip.dataset.ftype || '', true);
        return;
      }
      const row = e.target.closest('.drawer-dir-item');
      if (!row) return;
      e.preventDefault();
      _loadDrawerTarget(row.dataset.path || '', row.dataset.ftype || '', true);
    });
  }
  const messages = document.getElementById('messages');
  if (messages) {
    messages.addEventListener('click', function(e){
      const shareBtn = e.target.closest('.btn-share-msg');
      if (shareBtn && messages.contains(shareBtn)) {
        e.preventDefault();
        e.stopPropagation();
        enterShareMode(shareBtn.closest('.msg'));
        return;
      }
      if (_shareMode) {
        const bubble = e.target.closest('.msg-bubble');
        if (bubble && messages.contains(bubble)) {
          e.preventDefault();
          e.stopPropagation();
          const row = bubble.closest('.msg-row');
          const input = row && row.querySelector('.share-check-input');
          if (input) {
            input.checked = !input.checked;
            _updateShareCount();
          }
        }
        return;
      }
      const copyBtn = e.target.closest('.btn-copy-msg');
      if (copyBtn && messages.contains(copyBtn)) {
        e.preventDefault();
        e.stopPropagation();
        copyMessage(copyBtn);
        return;
      }
      const downloadBtn = e.target.closest('.btn-download-log');
      if (downloadBtn && messages.contains(downloadBtn)) {
        e.preventDefault();
        e.stopPropagation();
        downloadTraceLog(downloadBtn);
        return;
      }
      const editBtn = e.target.closest('.btn-edit-msg');
      if (editBtn && messages.contains(editBtn)) {
        e.preventDefault();
        e.stopPropagation();
        if (editBtn.disabled) return;
        beginEditUserMsg(editBtn.closest('.msg.user'));
        return;
      }
      const forkBtn = e.target.closest('.btn-fork-msg');
      if (forkBtn && messages.contains(forkBtn)) {
        e.preventDefault();
        e.stopPropagation();
        forkSessionAtMsg(forkBtn.closest('.msg.assistant'));
        return;
      }
      const editCancel = e.target.closest('.btn-edit-cancel');
      if (editCancel && messages.contains(editCancel)) {
        e.preventDefault();
        e.stopPropagation();
        _exitMsgEdit(true);
        return;
      }
      const editSend = e.target.closest('.btn-edit-send');
      if (editSend && messages.contains(editSend)) {
        e.preventDefault();
        e.stopPropagation();
        confirmEditUserMsg(editSend.closest('.msg.user'));
        return;
      }
      const chip = e.target.closest('.path-chip');
      if (!chip || !messages.contains(chip)) return;
      e.preventDefault();
      e.stopPropagation();
      openPathInDrawer(chip.dataset.path || '', chip.dataset.ftype || '', 'chat');
    });
  }
}

/* ====== 左栏：历史 / 文件 分割与文件树 ====== */

const FOLDER_ICON_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/></svg>';

function _mountChatFileGlyph(el, entry){
  if (entry && entry.type === 'dir') {
    el.classList.add('icon-folder');
    el.innerHTML = FOLDER_ICON_SVG;
    return;
  }
  el.textContent = _chatFileIcon(entry);
}

function _chatFileIcon(entry){
  const ext = entry.ext || _pathExt(entry.name || '');
  if (ext === '.pdf') return '📄';
  if (ext === '.md' || ext === '.markdown') return '📝';
  if (ext === '.html' || ext === '.htm') return '🌐';
  if (ext === '.json') return '{ }';
  if (ext === '.py') return '🐍';
  if (ext === '.log') return '📋';
  return '📃';
}

function _updateChatFileCount(){
  const el = document.getElementById('chatFileCount');
  if (!el) return;
  el.textContent = _chatFileCount > 0 ? (_chatFileCount + ' 个') : '';
}

function _clearChatFileTreeActive(){
  if (_chatFileActiveRow) {
    _chatFileActiveRow.classList.remove('active');
    _chatFileActiveRow = null;
  }
  _chatFileActivePath = '';
}

function _setChatFileTreeActiveRow(row){
  if (_chatFileActiveRow) _chatFileActiveRow.classList.remove('active');
  _chatFileActiveRow = row || null;
  if (_chatFileActiveRow) {
    _chatFileActiveRow.classList.add('active');
    _chatFileActivePath = _chatFileActiveRow.dataset.path || '';
  } else {
    _chatFileActivePath = '';
  }
}

function _syncChatFileTreeActive(apiPath, ftype){
  const tree = document.getElementById('chatFileTree');
  if (!tree) return;
  const path = String(apiPath || '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
  if (!path || ftype === 'folder') {
    _clearChatFileTreeActive();
    return;
  }
  _chatFileActivePath = path;
  const selector = _chatFileViewMode === 'icons'
    ? '.file-icon-item[data-type="file"]'
    : '.tree-row[data-type="file"]';
  let found = null;
  tree.querySelectorAll(selector).forEach(function(row){
    if (row.dataset.path === path) found = row;
  });
  if (found) _setChatFileTreeActiveRow(found);
  else {
    if (_chatFileActiveRow) _chatFileActiveRow.classList.remove('active');
    _chatFileActiveRow = null;
  }
}

function _readFileViewMode(){
  try {
    const v = localStorage.getItem(FILE_VIEW_KEY);
    return v === 'icons' ? 'icons' : 'list';
  } catch (_) {
    return 'list';
  }
}

function _saveFileViewMode(mode){
  try { localStorage.setItem(FILE_VIEW_KEY, mode); } catch (_) {}
}

function _readFileFocusMode(){
  try {
    return localStorage.getItem(FILE_FOCUS_KEY) === '1';
  } catch (_) {
    return false;
  }
}

function _saveFileFocusMode(on){
  try { localStorage.setItem(FILE_FOCUS_KEY, on ? '1' : '0'); } catch (_) {}
}

function _extractRecentStockCodes(maxCodes){
  const max = Math.max(1, Number(maxCodes) || 2);
  const root = document.getElementById('messages');
  const text = root ? (root.innerText || root.textContent || '') : '';
  if (!text || !/data[/\\]/i.test(text)) return [];
  const lastAt = Object.create(null);
  DATA_PATH_RE.lastIndex = 0;
  let match;
  while ((match = DATA_PATH_RE.exec(text)) !== null) {
    let raw = match[0].replace(/[.,;:!?，。；：！？、）)】》」』]+$/u, '');
    raw = raw.replace(/\\/g, '/');
    const parts = raw.split('/').filter(Boolean);
    for (let i = 0; i < parts.length; i++) {
      if (!STOCK_CODE_SEG_RE.test(parts[i])) continue;
      lastAt[parts[i]] = match.index + match[0].length;
    }
  }
  return Object.keys(lastAt)
    .sort(function(a, b){ return lastAt[b] - lastAt[a]; })
    .slice(0, max);
}

function _scheduleChatFileFocusRefresh(){
  if (!_chatFileFocusMode) return;
  if (_chatFileFocusTimer) clearTimeout(_chatFileFocusTimer);
  _chatFileFocusTimer = setTimeout(function(){
    _chatFileFocusTimer = null;
    _refreshChatFileFocusView();
  }, 400);
}

function _focusFolderPaths(groups){
  const paths = Object.create(null);
  (groups || []).forEach(function(g){
    (g.folders || []).forEach(function(f){
      if (f && f.path) paths[f.path] = true;
    });
  });
  return paths;
}

function _createChatFileFocusDirRow(folder, code){
  const path = folder.path || '';
  const parent = folder.parent || '';
  const labelPath = parent ? (parent + '/' + (folder.name || '')) : (folder.name || path);
  const node = {
    name: labelPath,
    path: path,
    type: 'dir',
    hasChildren: !!(folder.hasChildren || (folder.children && folder.children.length)),
    ext: '',
  };
  const div = _createChatFileRow(node, 0);
  const row = div.querySelector('.tree-row');
  if (row) {
    row.classList.add('tree-focus-row');
    const nameEl = row.querySelector('.name');
    if (nameEl) {
      nameEl.textContent = '';
      const badge = document.createElement('span');
      badge.className = 'tree-focus-code';
      badge.textContent = code || folder.name || '';
      nameEl.appendChild(badge);
      nameEl.appendChild(document.createTextNode(labelPath));
      nameEl.title = 'data/' + path;
    }
  }
  const childrenEl = div.querySelector('.tree-children');
  const arrow = div.querySelector('.arrow');
  const loadingEl = div.querySelector('.tree-loading');
  const kids = folder.children || [];
  if (childrenEl && kids.length) {
    if (loadingEl) loadingEl.style.display = 'none';
    kids.forEach(function(child){
      childrenEl.appendChild(_createChatFileRow(child, 1));
      if (child.type === 'file') _chatFileCount += 1;
    });
    _chatFileLoadedPaths[path] = true;
    childrenEl.classList.add('open');
    if (arrow) arrow.classList.add('open');
  } else if (childrenEl && arrow && node.hasChildren) {
    // keep collapsed until user opens; mark not loaded
  } else if (arrow && kids.length === 0) {
    arrow.textContent = '';
  }
  return div;
}

function _createChatFileFocusIconItem(folder, code){
  const path = folder.path || '';
  const parent = folder.parent || '';
  const labelPath = parent ? (parent + '/' + (folder.name || '')) : (folder.name || path);
  const node = {
    name: labelPath,
    path: path,
    type: 'dir',
    hasChildren: !!(folder.hasChildren || (folder.children && folder.children.length)),
  };
  const btn = _createChatFileIconItem(node);
  btn.classList.add('file-focus-item');
  btn.title = 'data/' + path;
  const badge = document.createElement('span');
  badge.className = 'file-focus-badge';
  badge.textContent = code || folder.name || '';
  btn.insertBefore(badge, btn.firstChild);
  return btn;
}

function _renderChatFileFocusListView(groups, rootNodes){
  const tree = document.getElementById('chatFileTree');
  if (!tree) return;
  tree.innerHTML = '';
  _chatFileActiveRow = null;
  _chatFileCount = 0;
  const focusPaths = _focusFolderPaths(groups);
  let focusCount = 0;
  (groups || []).forEach(function(g){
    (g.folders || []).forEach(function(folder){
      tree.appendChild(_createChatFileFocusDirRow(folder, g.code));
      focusCount += 1;
    });
  });
  const others = (rootNodes || []).filter(function(n){
    return !(n && n.path && focusPaths[n.path]);
  });
  if (focusCount && others.length) {
    const sep = document.createElement('div');
    sep.className = 'files-focus-sep';
    sep.textContent = '其他';
    tree.appendChild(sep);
  }
  others.forEach(function(node){
    tree.appendChild(_createChatFileRow(node, 0));
    if (node.type === 'file') _chatFileCount += 1;
  });
  if (!focusCount && !others.length) {
    tree.innerHTML = '<div class="files-empty">暂无文件</div>';
  }
  _updateChatFileCount();
  _updateFilesViewChrome();
  if (_chatFileActivePath) _syncChatFileTreeActive(_chatFileActivePath, 'file');
}

function _renderChatFileFocusIconRoot(groups, rootNodes){
  const tree = document.getElementById('chatFileTree');
  if (!tree) return;
  tree.innerHTML = '';
  _chatFileActiveRow = null;
  _chatFileIconPath = '';
  const focusPaths = _focusFolderPaths(groups);
  const items = [];
  (groups || []).forEach(function(g){
    (g.folders || []).forEach(function(folder){
      items.push({ kind: 'focus', folder: folder, code: g.code });
    });
  });
  const others = (rootNodes || []).filter(function(n){
    return !(n && n.path && focusPaths[n.path]);
  });
  if (!items.length && !others.length) {
    tree.innerHTML = '<div class="files-empty">该目录为空</div>';
    _recountVisibleFiles([]);
    _updateFilesViewChrome();
    return;
  }
  items.forEach(function(it){
    tree.appendChild(_createChatFileFocusIconItem(it.folder, it.code));
  });
  if (items.length && others.length) {
    const sep = document.createElement('div');
    sep.className = 'files-focus-sep';
    sep.style.gridColumn = '1 / -1';
    sep.textContent = '其他';
    tree.appendChild(sep);
  }
  others.forEach(function(node){
    tree.appendChild(_createChatFileIconItem(node));
  });
  _chatFileIconNodes = items.map(function(it){
    return {
      name: (it.folder.parent ? it.folder.parent + '/' : '') + (it.folder.name || ''),
      path: it.folder.path,
      type: 'dir',
      hasChildren: !!(it.folder.hasChildren || (it.folder.children && it.folder.children.length)),
    };
  }).concat(others);
  let count = 0;
  items.forEach(function(it){
    (it.folder.children || []).forEach(function(c){
      if (c.type === 'file') count += 1;
    });
  });
  others.forEach(function(n){
    if (n.type === 'file') count += 1;
  });
  _chatFileCount = count;
  _updateChatFileCount();
  _updateFilesViewChrome();
  if (_chatFileActivePath) _syncChatFileTreeActive(_chatFileActivePath, 'file');
}

function _applyChatFileFocusRender(){
  if (_chatFileViewMode === 'icons') {
    if (_chatFileIconPath) {
      // deep navigation stays on current icon path; only refresh root when at focus root
      _updateFilesViewChrome();
      return;
    }
    _renderChatFileFocusIconRoot(_chatFileFocusGroups, _chatFileRootNodes);
  } else {
    _renderChatFileFocusListView(_chatFileFocusGroups, _chatFileRootNodes);
  }
}

function _refreshChatFileFocusView(){
  if (!_chatFileFocusMode) return;
  const tree = document.getElementById('chatFileTree');
  if (!tree) return;
  const codes = _extractRecentStockCodes(2);
  _chatFileFocusCodes = codes;
  const seq = ++_chatFileFocusSeq;

  if (!codes.length) {
    fetch('/api/files/children')
      .then(function(res){
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      })
      .then(function(data){
        if (seq !== _chatFileFocusSeq || !_chatFileFocusMode) return;
        _chatFileFocusGroups = [];
        _chatFileRootNodes = data || [];
        _chatFileLoadedPaths = Object.create(null);
        if (_chatFileViewMode === 'icons' && _chatFileIconPath) {
          _openChatFileIconDir(_chatFileIconPath, '');
        } else {
          _renderChatFileTree(_chatFileRootNodes);
        }
      })
      .catch(function(err){
        if (seq !== _chatFileFocusSeq) return;
        tree.innerHTML = '<div class="files-empty">加载失败: ' + escapeHtml(err.message || '') + '</div>';
      });
    return;
  }

  Promise.all([
    fetch('/api/files/by-codes?codes=' + encodeURIComponent(codes.join(',')))
      .then(function(res){
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      }),
    fetch('/api/files/children')
      .then(function(res){
        if (!res.ok) throw new Error('HTTP ' + res.status);
        return res.json();
      }),
  ]).then(function(parts){
    if (seq !== _chatFileFocusSeq || !_chatFileFocusMode) return;
    _chatFileFocusGroups = parts[0] || [];
    _chatFileRootNodes = parts[1] || [];
    _chatFileLoadedPaths = Object.create(null);
    if (_chatFileViewMode === 'icons' && _chatFileIconPath) {
      _openChatFileIconDir(_chatFileIconPath, '');
      return;
    }
    _applyChatFileFocusRender();
  }).catch(function(err){
    if (seq !== _chatFileFocusSeq) return;
    tree.innerHTML = '<div class="files-empty">加载失败: ' + escapeHtml(err.message || '') + '</div>';
  });
}

function setChatFileFocusMode(on){
  const next = !!on;
  if (next === _chatFileFocusMode) {
    if (next) _refreshChatFileFocusView();
    return;
  }
  _chatFileFocusMode = next;
  _saveFileFocusMode(next);
  _updateFilesFocusChrome();
  _chatFileLoadedPaths = Object.create(null);
  _chatFileIconPath = '';
  if (_chatFileFocusMode) {
    _refreshChatFileFocusView();
  } else {
    _chatFileFocusCodes = [];
    _chatFileFocusGroups = [];
    initChatFileTree(true);
  }
}

function _updateFilesFocusChrome(){
  const btn = document.getElementById('filesContextFocus');
  if (!btn) return;
  const on = !!_chatFileFocusMode;
  btn.classList.toggle('active', on);
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  const label = btn.querySelector('.files-focus-label');
  if (label) {
    const off = label.getAttribute('data-off') || '跟随对话';
    const onText = label.getAttribute('data-on') || '跟随中';
    label.textContent = on ? onText : off;
  }
}

function _updateFilesViewChrome(){
  const tree = document.getElementById('chatFileTree');
  const nav = document.getElementById('filesIconNav');
  const back = document.getElementById('filesIconBack');
  const pathEl = document.getElementById('filesIconPath');
  const listBtn = document.getElementById('filesViewList');
  const iconsBtn = document.getElementById('filesViewIcons');
  if (tree) {
    tree.classList.toggle('view-list', _chatFileViewMode === 'list');
    tree.classList.toggle('view-icons', _chatFileViewMode === 'icons');
  }
  if (listBtn) {
    listBtn.classList.toggle('active', _chatFileViewMode === 'list');
    listBtn.setAttribute('aria-pressed', _chatFileViewMode === 'list' ? 'true' : 'false');
  }
  if (iconsBtn) {
    iconsBtn.classList.toggle('active', _chatFileViewMode === 'icons');
    iconsBtn.setAttribute('aria-pressed', _chatFileViewMode === 'icons' ? 'true' : 'false');
  }
  if (nav) {
    if (_chatFileViewMode === 'icons') {
      nav.hidden = false;
      if (pathEl) pathEl.textContent = _chatFileIconPath ? ('data/' + _chatFileIconPath) : 'data/';
      if (back) back.disabled = !_chatFileIconPath;
    } else {
      nav.hidden = true;
    }
  }
}

function _createChatFileRow(node, level){
  const div = document.createElement('div');
  div.className = 'tree-item';

  const row = document.createElement('div');
  row.className = 'tree-row';
  row.style.paddingLeft = (10 + level * 14) + 'px';
  row.dataset.path = node.path || '';
  row.dataset.type = node.type || '';
  if (_chatFileActivePath && node.type === 'file' && node.path === _chatFileActivePath) {
    row.classList.add('active');
    _chatFileActiveRow = row;
  }

  const arrow = document.createElement('span');
  arrow.className = 'arrow';

  const icon = document.createElement('span');
  icon.className = 'icon';
  _mountChatFileGlyph(icon, node);

  const name = document.createElement('span');
  name.className = 'name';
  name.textContent = node.name || '';
  name.title = node.name || '';

  const size = document.createElement('span');
  size.className = 'size';

  row.appendChild(arrow);
  row.appendChild(icon);
  row.appendChild(name);
  row.appendChild(size);
  div.appendChild(row);
  _bindTreePathDrag(row, node);

  if (node.type === 'dir') {
    arrow.textContent = '▶';
    const childrenEl = document.createElement('div');
    childrenEl.className = 'tree-children';
    div.appendChild(childrenEl);

    const loadingEl = document.createElement('div');
    loadingEl.className = 'tree-loading';
    loadingEl.textContent = '加载中...';
    loadingEl.style.display = 'none';
    loadingEl.style.paddingLeft = (10 + (level + 1) * 14) + 'px';
    childrenEl.appendChild(loadingEl);

    row.addEventListener('click', function(e){
      e.stopPropagation();
      const isOpen = childrenEl.classList.contains('open');
      if (isOpen) {
        childrenEl.classList.remove('open');
        arrow.classList.remove('open');
        loadingEl.style.display = 'none';
        return;
      }
      if (_chatFileLoadedPaths[node.path]) {
        childrenEl.classList.add('open');
        arrow.classList.add('open');
        return;
      }
      if (node.hasChildren) {
        arrow.classList.add('open');
        loadingEl.style.display = 'block';
        _loadChatFileChildren(node.path, childrenEl, loadingEl, level + 1);
        return;
      }
      _chatFileLoadedPaths[node.path] = true;
      childrenEl.classList.add('open');
      arrow.classList.add('open');
    });
  }

  if (node.type === 'file') {
    size.textContent = _formatSize(node.size);
    row.addEventListener('click', function(e){
      e.stopPropagation();
      _setChatFileTreeActiveRow(row);
      openPathInDrawer(node.path, _inferPathFtype(node.name || node.path || ''), 'tree');
    });
  }

  return div;
}

function _createChatFileIconItem(node){
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'file-icon-item';
  btn.dataset.path = node.path || '';
  btn.dataset.type = node.type || '';
  btn.title = node.name || '';
  if (_chatFileActivePath && node.type === 'file' && node.path === _chatFileActivePath) {
    btn.classList.add('active');
    _chatFileActiveRow = btn;
  }

  const glyph = document.createElement('span');
  glyph.className = 'file-icon-glyph';
  _mountChatFileGlyph(glyph, node);

  const name = document.createElement('span');
  name.className = 'file-icon-name';
  name.textContent = node.name || '';

  btn.appendChild(glyph);
  btn.appendChild(name);
  _bindTreePathDrag(btn, node);

  btn.addEventListener('click', function(e){
    e.stopPropagation();
    if (node.type === 'dir') {
      _openChatFileIconDir(node.path || '', node.name || '');
      return;
    }
    _setChatFileTreeActiveRow(btn);
    openPathInDrawer(node.path, _inferPathFtype(node.name || node.path || ''), 'tree');
  });

  return btn;
}

function _loadChatFileChildren(dirPath, childrenEl, loadingEl, level){
  fetch('/api/files/children?path=' + encodeURIComponent(dirPath || ''))
    .then(function(res){
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    })
    .then(function(nodes){
      _chatFileLoadedPaths[dirPath] = true;
      loadingEl.style.display = 'none';
      (nodes || []).forEach(function(n){
        if (n.type === 'file') _chatFileCount += 1;
      });
      _updateChatFileCount();
      (nodes || []).forEach(function(node){
        childrenEl.appendChild(_createChatFileRow(node, level));
      });
      childrenEl.classList.add('open');
    })
    .catch(function(err){
      loadingEl.style.display = 'block';
      loadingEl.textContent = '加载失败: ' + (err.message || '未知错误');
      loadingEl.style.color = 'var(--c-danger)';
    });
}

function _renderChatFileListView(nodes){
  const tree = document.getElementById('chatFileTree');
  if (!tree) return;
  tree.innerHTML = '';
  _chatFileActiveRow = null;
  if (!nodes || !nodes.length) {
    tree.innerHTML = '<div class="files-empty">暂无文件</div>';
    return;
  }
  nodes.forEach(function(node){
    tree.appendChild(_createChatFileRow(node, 0));
  });
}

function _renderChatFileIconView(nodes){
  const tree = document.getElementById('chatFileTree');
  if (!tree) return;
  tree.innerHTML = '';
  _chatFileActiveRow = null;
  _chatFileIconNodes = nodes || [];
  if (!_chatFileIconNodes.length) {
    tree.innerHTML = '<div class="files-empty">该目录为空</div>';
    _updateFilesViewChrome();
    return;
  }
  _chatFileIconNodes.forEach(function(node){
    tree.appendChild(_createChatFileIconItem(node));
  });
  _updateFilesViewChrome();
}

function _recountVisibleFiles(nodes){
  _chatFileCount = 0;
  (nodes || []).forEach(function(n){
    if (n.type === 'file') _chatFileCount += 1;
  });
  _updateChatFileCount();
}

function _renderChatFileTree(nodes){
  _chatFileRootNodes = nodes || [];
  _recountVisibleFiles(_chatFileRootNodes);
  if (_chatFileViewMode === 'icons') {
    _chatFileIconPath = '';
    _renderChatFileIconView(_chatFileRootNodes);
  } else {
    _renderChatFileListView(_chatFileRootNodes);
  }
  _updateFilesViewChrome();
}

function _openChatFileIconDir(dirPath, dirName){
  const tree = document.getElementById('chatFileTree');
  if (!tree) return;
  tree.innerHTML = '<div class="files-empty">加载中...</div>';
  _updateFilesViewChrome();
  fetch('/api/files/children?path=' + encodeURIComponent(dirPath || ''))
    .then(function(res){
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    })
    .then(function(nodes){
      _chatFileIconPath = String(dirPath || '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
      _recountVisibleFiles(nodes);
      _renderChatFileIconView(nodes);
    })
    .catch(function(err){
      tree.innerHTML = '<div class="files-empty">加载失败: ' + escapeHtml(err.message || '') + '</div>';
    });
}

function _chatFileIconGoBack(){
  if (!_chatFileIconPath) return;
  const parts = _chatFileIconPath.split('/').filter(Boolean);
  parts.pop();
  const parent = parts.join('/');
  if (!parent) {
    _chatFileIconPath = '';
    if (_chatFileFocusMode && _chatFileFocusCodes.length) {
      _applyChatFileFocusRender();
      return;
    }
    _recountVisibleFiles(_chatFileRootNodes);
    _renderChatFileIconView(_chatFileRootNodes);
    return;
  }
  _openChatFileIconDir(parent, parts[parts.length - 1] || '');
}

function setChatFileViewMode(mode){
  const next = mode === 'icons' ? 'icons' : 'list';
  if (next === _chatFileViewMode) return;
  _chatFileViewMode = next;
  _saveFileViewMode(next);
  _chatFileLoadedPaths = Object.create(null);
  _chatFileIconPath = '';
  if (_chatFileFocusMode && _chatFileFocusCodes.length) {
    _applyChatFileFocusRender();
  } else if (_chatFileViewMode === 'icons') {
    _renderChatFileIconView(_chatFileRootNodes);
  } else {
    _renderChatFileListView(_chatFileRootNodes);
  }
  _updateFilesViewChrome();
  if (_chatFileActivePath) _syncChatFileTreeActive(_chatFileActivePath, 'file');
}

function _initFilesViewToggle(){
  _chatFileViewMode = _readFileViewMode();
  _chatFileFocusMode = _readFileFocusMode();
  _updateFilesViewChrome();
  _updateFilesFocusChrome();
  const listBtn = document.getElementById('filesViewList');
  const iconsBtn = document.getElementById('filesViewIcons');
  const back = document.getElementById('filesIconBack');
  const focusBtn = document.getElementById('filesContextFocus');
  if (listBtn) listBtn.addEventListener('click', function(){ setChatFileViewMode('list'); });
  if (iconsBtn) iconsBtn.addEventListener('click', function(){ setChatFileViewMode('icons'); });
  if (back) back.addEventListener('click', function(){ _chatFileIconGoBack(); });
  if (focusBtn && !focusBtn.dataset.bound) {
    focusBtn.dataset.bound = '1';
    focusBtn.addEventListener('click', function(){
      setChatFileFocusMode(!_chatFileFocusMode);
    });
  }
}

function initChatFileTree(skipToggleInit){
  const tree = document.getElementById('chatFileTree');
  if (!tree) return;
  if (!skipToggleInit) _initFilesViewToggle();
  _chatFileLoadedPaths = Object.create(null);
  _chatFileIconPath = '';
  if (_chatFileFocusMode) {
    tree.innerHTML = '<div class="files-empty">加载中...</div>';
    _refreshChatFileFocusView();
    return;
  }
  tree.innerHTML = '<div class="files-empty">加载中...</div>';
  fetch('/api/files/children')
    .then(function(res){
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    })
    .then(function(data){ _renderChatFileTree(data); })
    .catch(function(err){
      tree.innerHTML = '<div class="files-empty">加载失败: ' + escapeHtml(err.message || '') + '</div>';
    });
}

function _clampHistoryRatio(ratio, panelHeight){
  let r = Number(ratio);
  if (!isFinite(r)) r = LEFT_SPLIT_DEFAULT;
  const h = panelHeight || 0;
  if (h > LEFT_SPLIT_MIN_PX * 2 + 4) {
    const minR = LEFT_SPLIT_MIN_PX / h;
    const maxR = 1 - (LEFT_SPLIT_MIN_PX + 4) / h;
    r = Math.min(maxR, Math.max(minR, r));
  } else {
    r = Math.min(0.8, Math.max(0.2, r));
  }
  return r;
}

function _readHistoryRatio(){
  try {
    const raw = localStorage.getItem(LEFT_SPLIT_KEY);
    if (raw == null) return LEFT_SPLIT_DEFAULT;
    return _clampHistoryRatio(parseFloat(raw));
  } catch (_) {
    return LEFT_SPLIT_DEFAULT;
  }
}

function _applyLeftSplitRatio(ratio){
  const panel = document.querySelector('.left-panel');
  const history = document.getElementById('historyPanel');
  const files = document.getElementById('filesPanel');
  const resizer = document.getElementById('leftSplitResizer');
  if (!panel || !history || !files) return;
  const panelH = panel.getBoundingClientRect().height;
  const resizerH = resizer ? (resizer.offsetHeight || 4) : 4;
  const usable = Math.max(0, panelH - resizerH);
  const r = _clampHistoryRatio(ratio, usable || panelH);
  const historyH = Math.round(r * usable);
  history.style.flex = '0 0 ' + historyH + 'px';
  files.style.flex = '1 1 auto';
  return r;
}

function _initLeftSplitResize(){
  const panel = document.querySelector('.left-panel');
  const history = document.getElementById('historyPanel');
  const resizer = document.getElementById('leftSplitResizer');
  if (!panel || !history || !resizer) return;

  _applyLeftSplitRatio(_readHistoryRatio());

  function onMove(e){
    if (!_leftSplitResizing) return;
    const clientY = e.touches ? e.touches[0].clientY : e.clientY;
    const rect = panel.getBoundingClientRect();
    const resizerH = resizer.offsetHeight || 4;
    const usable = Math.max(1, rect.height - resizerH);
    const ratio = (clientY - rect.top) / usable;
    _applyLeftSplitRatio(ratio);
    if (e.cancelable) e.preventDefault();
  }

  function onUp(){
    if (!_leftSplitResizing) return;
    _leftSplitResizing = false;
    panel.classList.remove('is-split-resizing');
    document.body.classList.remove('left-split-resizing');
    document.removeEventListener('mousemove', onMove);
    document.removeEventListener('mouseup', onUp);
    document.removeEventListener('touchmove', onMove);
    document.removeEventListener('touchend', onUp);
    const rect = panel.getBoundingClientRect();
    const hRect = history.getBoundingClientRect();
    const resizerH = resizer.offsetHeight || 4;
    const usable = Math.max(1, rect.height - resizerH);
    const ratio = _clampHistoryRatio(hRect.height / usable, usable);
    _applyLeftSplitRatio(ratio);
    try { localStorage.setItem(LEFT_SPLIT_KEY, String(ratio)); } catch (_) {}
  }

  function onDown(e){
    if (e.button != null && e.button !== 0) return;
    e.preventDefault();
    e.stopPropagation();
    _leftSplitResizing = true;
    panel.classList.add('is-split-resizing');
    document.body.classList.add('left-split-resizing');
    document.addEventListener('mousemove', onMove);
    document.addEventListener('mouseup', onUp);
    document.addEventListener('touchmove', onMove, { passive: false });
    document.addEventListener('touchend', onUp);
  }

  resizer.addEventListener('mousedown', onDown);
  resizer.addEventListener('touchstart', onDown, { passive: false });

  window.addEventListener('resize', function(){
    _applyLeftSplitRatio(_readHistoryRatio());
  });
}

/* ====== 页面初始化 ====== */

function _initComposerShortcuts(){
  const composer = document.querySelector('.composer');
  if (!composer || composer.dataset.collabShortcutBound) return;
  composer.dataset.collabShortcutBound = '1';
  composer.addEventListener('keydown', function(e){
    if (e.target && e.target.id === 'inputBox') return; // textarea 走 handleKey
    if (!_isCollabShortcut(e) || _atOpen || _slashOpen) return;
    e.preventDefault();
    e.stopPropagation();
    toggleCollaborationMode();
  });
}

window.addEventListener('DOMContentLoaded', () => {
  _renderWelcome();
  _initScrollListener();
  _initDragDrop();
  _initPathDropToInput();
  _initFileDrawer();
  _initShareMode();
  _initLeftSplitResize();
  _initComposerAgents();
  _initComposerShortcuts();
  _initGroupMembers();
  initChatFileTree();
  const params = new URLSearchParams(location.search);
  const sid = params.get('session');
  const aid = params.get('agent');
  const gid = params.get('group');
  if (aid) currentAgentId = aid;
  if (gid) currentGroupId = gid;
  Promise.all([loadAgents(), loadGroups(), loadModels()]).then(async () => {
    if (currentGroupId) {
      const ok = await _initGroupMode(currentGroupId);
      if (!ok) {
        currentGroupId = null;
        currentGroup = null;
      }
    }
    // 无明确指定（URL 参数缺失或无效）时，默认激活胶囊中第一个成员
    if (!currentGroupId && (!currentAgentId || !agentMap[currentAgentId])) {
      currentAgentId = null;
      await _selectFirstComposerEntry();
    }
    if (!currentGroupId) _refreshAgentModelUI();
    if (sid) {
      await loadSession(sid);
    } else {
      _renderWelcome();
      await loadSessions();
      // 检查是否有运行中的会话，自动重连
      _autoReconnectRunning();
    }
  });
});

function _autoReconnectRunning(){
  if (!currentAgentId && !currentGroupId) return;
  const running = allSessions.find(s =>
    s.status === 'running' && s.current_task_id &&
    (currentGroupId ? s.group_id === currentGroupId : s.agent_id === currentAgentId)
  );
  if (running) {
    reconnectToTask(running.id, running.current_task_id);
  }
}
