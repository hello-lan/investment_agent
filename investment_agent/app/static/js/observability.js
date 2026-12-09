// ── observability.js ──

// ── Global error handler ──
window.addEventListener('error', function(e) {
  console.error('[DEBUG] Global error:', e.message, e.filename, e.lineno, e.colno, e.error);
});

// ── Utils ──

function esc(s) {
  return String(s != null ? s : '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function formatNum(n) {
  if (n == null) return '-';
  return Number(n).toLocaleString();
}

function formatCost(c, currency) {
  if (c == null) return '-';
  var symbol = currency === 'CNY' ? '¥' : '$';
  return symbol + Number(c).toFixed(4);
}

function formatTime(t) {
  if (!t) return '-';
  var s = String(t).replace('T', ' ').slice(0, 19);
  if (s.length >= 16) s = s.slice(5, 16); // MM-DD HH:mm
  return s;
}

function formatFullTime(t) {
  if (!t) return '-';
  return String(t).replace('T', ' ').slice(0, 19);
}

function formatRelativeTime(t) {
  if (!t) return '—';
  var d = new Date(t);
  if (isNaN(d.getTime())) return formatTime(t);
  var diff = Math.max(0, Date.now() - d.getTime());
  var sec = Math.floor(diff / 1000);
  if (sec < 45) return '刚刚';
  if (sec < 3600) return Math.floor(sec / 60) + ' 分钟前';
  if (sec < 86400) return Math.floor(sec / 3600) + ' 小时前';
  if (sec < 86400 * 7) return Math.floor(sec / 86400) + ' 天前';
  return formatTime(t);
}

function formatCacheHit(ratio) {
  if (ratio == null || ratio === '') return '-';
  var n = Number(ratio);
  if (isNaN(n)) return '-';
  if (n <= 1) n = n * 100;
  return n.toFixed(1) + '%';
}

function sessionDisplayTitle(s) {
  if (!s) return '-';
  var title = (s.title || '').trim();
  return title || shortId(s.session_id);
}

function showNotice(msg, kind) {
  var el = document.getElementById('obsNotice');
  if (!el) return;
  el.textContent = msg;
  el.className = 'obs-notice' + (kind ? ' ' + kind : '');
  el.style.display = '';
  clearTimeout(showNotice._timer);
  showNotice._timer = setTimeout(function() {
    el.style.display = 'none';
  }, 5000);
}

function setLastUpdated() {
  var el = document.getElementById('lastUpdated');
  if (!el) return;
  el.textContent = '最后更新 · ' + new Date().toLocaleTimeString();
  el.title = new Date().toLocaleString();
}

function isAutoRefreshOn() {
  var el = document.getElementById('autoRefresh');
  if (!el) return true;
  return !!el.checked;
}

function shortId(id) {
  if (!id) return '-';
  return id.length > 8 ? id.slice(0, 8) + '…' : id;
}

function shortDelegateId(id) {
  if (!id || id === '__unknown_sub__') return '未命名';
  var idx = id.lastIndexOf('_');
  var tail = idx >= 0 ? id.slice(idx + 1) : id;
  return tail.length > 8 ? tail.slice(0, 8) : tail;
}

function isSubEvent(step) {
  if (!step) return false;
  var d = stepField(step, 'depth');
  return d != null && d !== '' && Number(d) > 0;
}

// 兼容历史 trace：旧数据曾用 sub_sub_agent_start 这类前缀编码层级
function evtBase(type) {
  return String(type || '').replace(/^(sub_)+/, '');
}

function isLlmRequest(eventType) {
  return eventType === 'llm_request' || (eventType && eventType.indexOf('llm_request') !== -1);
}

function stepField(step, key) {
  if (step && step[key] != null && step[key] !== '') return step[key];
  var d = parseDetail(step && step.detail);
  if (d[key] != null && d[key] !== '') return d[key];
  return null;
}

function llmRequestSummary(step, detailObj) {
  var total = step.message_count != null ? step.message_count
    : (detailObj.message_count != null ? detailObj.message_count
      : (detailObj.messages ? detailObj.messages.length : 0));
  var text = '📤 → 上下文 ' + total + ' 条';
  var added = step.added_count != null ? step.added_count : detailObj.added_count;
  if (detailObj.kind === 'delta' && added != null) text += '，本步新增 ' + added + ' 条';
  else if (detailObj.kind === 'snapshot') text += '（快照）';
  return { text: text, total: total };
}

function messageNote(detailObj) {
  var total = detailObj.message_count != null ? detailObj.message_count
    : (detailObj.messages ? detailObj.messages.length : 0);
  var html = '<div class="obs-msg-note">上下文共 ' + total + ' 条';
  if (detailObj.kind === 'delta' && detailObj.added_count != null) {
    html += '，本步新增 ' + detailObj.added_count + ' 条';
  } else if (detailObj.kind === 'snapshot') {
    html += '（快照）';
  } else if (detailObj.added_count != null && detailObj.kind !== 'snapshot') {
    html += '，本步新增 ' + detailObj.added_count + ' 条';
  }
  html += '</div>';
  return html;
}

function parseDetail(d) {
  if (!d) return {};
  try { return JSON.parse(d); } catch (e) { return {}; }
}

function agentTypeBadge(type) {
  if (!type) return '';
  var colors = {
    member: 'background:#fce7f3;color:#9d174d;',
    delegate: 'background:#fef3c7;color:#92400e;',
    subagent: 'background:#e0e7ff;color:#3730a3;',
    clone: 'background:#fef3c7;color:#92400e;',
    serial: 'background:#dbeafe;color:#1e40af;',
    concurrent: 'background:#e0e7ff;color:#3730a3;',
  };
  var style = colors[type] || 'background:#f3f4f6;color:#374151;';
  var label = { member: '成员', delegate: '委派', subagent: '子Agent', clone: '分身', serial: '串行', concurrent: '并发' };
  return '<span class="obs-agent-type" style="' + style + '">' + esc(label[type] || type) + '</span>';
}

// ── Event type → badge class ──

var EVT_CATEGORY = {
  tool_call: 'tool', tool_result: 'tool',
  text_delta: 'engine', reasoning: 'engine', slow_think: 'engine', done: 'engine',
  error: 'engine', interrupted: 'engine',
  llm_request: 'llm', llm_response: 'llm',
  context_budget: 'system', cache_metrics: 'system',
  budget_status: 'system',
  round_start: 'member', route: 'member', group_notice: 'member',
  member_turn_start: 'member', member_turn_end: 'member',
  host_message: 'member'
};

function evtCategory(type) {
  return EVT_CATEGORY[type] || 'system';
}

// ── Constants ──

var _DETAIL_TRUNCATE_LIMIT = 1000;  // 与后端保持一致

// ── State ──

var _timer = null;
var _isLoading = false;
var _activeTab = 'traces';
var _cachedSessions = [];
var _lastTraceTime = null;
var _lastCostTime = null;
var _prevSessionId = '';
var _prevTaskId = '';

// 会话列表分页状态
var _sessionListPage = 1;
var _sessionListTotalPages = 1;
var _selectedSessionId = '';
var _sessionListData = [];
var _sessionPageSize = 10;

// 轮询退避状态
var _refreshInterval = 5000;
var _noDataCount = 0;

function updateLastTraceTime(rows) {
  var maxT = null;
  for (var i = 0; i < rows.length; i++) {
    var t = rows[i].created_at;
    if (t && (!maxT || t > maxT)) maxT = t;
  }
  if (maxT) _lastTraceTime = maxT;
}

function updateLastCostTime(rows) {
  var maxT = null;
  for (var i = 0; i < rows.length; i++) {
    var t = rows[i].created_at;
    if (t && (!maxT || t > maxT)) maxT = t;
  }
  if (maxT) _lastCostTime = maxT;
}

// ── Filters ──

function getFilters() {
  return {
    session_id: document.getElementById('sessionId').value.trim(),
    task_id: document.getElementById('taskId').value.trim(),
  };
}

function buildQuery(filters) {
  var p = new URLSearchParams();
  if (filters.session_id) p.set('session_id', filters.session_id);
  if (filters.task_id) p.set('task_id', filters.task_id);
  if (filters.limit) p.set('limit', String(filters.limit));
  if (filters.since) p.set('since', filters.since);
  return p.toString();
}

// ── Tab switching ──

function switchTab(name, opts) {
  opts = opts || {};
  _activeTab = name;
  document.querySelectorAll('.obs-tab').forEach(function(el) {
    var on = el.dataset.tab === name;
    if (on) el.classList.add('active');
    else el.classList.remove('active');
    el.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  document.querySelectorAll('.obs-tab-panel').forEach(function(el) {
    if (el.id === 'tab-' + name) el.classList.add('active');
    else el.classList.remove('active');
  });
  if (!opts.skipReload) {
    resetTimer();
    loadData();
  }
}

function jumpToSessionTraces(sessionId) {
  if (!sessionId) return;
  document.getElementById('sessionId').value = sessionId;
  _selectedSessionId = sessionId;
  _lastTraceTime = null;
  _prevSessionId = '';
  switchTab('traces', { skipReload: true });
  highlightSessionItem(sessionId);
  resetBackoff();
  loadSessionList(true);
}

// ── Data loading router ──

async function loadData(isManual) {
  if (_isLoading || document.visibilityState !== 'visible') {
    // 被跳过的自动刷新稍后重试
    if (!isManual) scheduleRefresh();
    return;
  }
  _isLoading = true;

  // 刷新按钮 loading 状态
  var btn = document.getElementById('btnRefresh');
  if (isManual && btn) { btn.disabled = true; btn.textContent = '刷新中…'; }

  var gotNewData = false;
  try {
    if (_activeTab === 'traces') gotNewData = await loadSessionList(isManual);
    else if (_activeTab === 'tokens') gotNewData = await loadTokens();
    else if (_activeTab === 'cost') gotNewData = await loadCost();
    setLastUpdated();
  } finally {
    _isLoading = false;
    if (isManual && btn) { btn.disabled = false; btn.textContent = '刷新'; }
  }

  // 退避：无新数据 → 间隔翻倍（上限 30s），有新数据 → 重置为 5s
  if (!isManual) {
    if (gotNewData) {
      _noDataCount = 0;
      _refreshInterval = 5000;
    } else {
      _noDataCount++;
      _refreshInterval = Math.min(30000, 5000 * Math.pow(2, _noDataCount));
    }
    scheduleRefresh();
  }
}

// ── Session List (paginated sidebar) ──

async function loadSessionList(isManual) {
  var elList = document.getElementById('sessionList');
  var elEmpty = document.getElementById('sessionListEmpty');
  var elBadge = document.getElementById('sessionTotalBadge');

  try {
    var url = '/api/observability/trace-sessions?page=' + _sessionListPage + '&page_size=' + _sessionPageSize;
    var data = await fetch(url).then(function(r) { return r.json(); });

    _sessionListData = data.items || [];
    _sessionListTotalPages = data.total_pages || 1;

    // 更新总数徽章
    if (elBadge) {
      elBadge.textContent = data.total || 0;
      elBadge.style.display = data.total > 0 ? '' : 'none';
    }

    if (!_sessionListData.length) {
      elList.innerHTML = '';
      elEmpty.style.display = '';
      renderPagination();
      return false;
    }
    elEmpty.style.display = 'none';
    renderSessionList();
    renderPagination();

    // 自动选择：当前无选中 → 选第一个
    if (!_selectedSessionId && _sessionListData.length > 0) {
      _selectedSessionId = _sessionListData[0].session_id;
      document.getElementById('sessionId').value = _selectedSessionId;
      highlightSessionItem(_selectedSessionId);
      _lastTraceTime = null;
      await loadTraces();
      return true;
    }

    // 选中的会话仍在列表中 → 刷新侧边栏高亮 + 更新日志
    if (_selectedSessionId) {
      highlightSessionItem(_selectedSessionId);
      await loadTraces();
    }

    return true;
  } catch (e) {
    elList.innerHTML = '<div style="padding:12px;color:#c62828;font-size:12px;">加载失败：' + esc(e.message) + '</div>';
    return false;
  }
}

function selectSession(sessionId) {
  if (_selectedSessionId === sessionId) return;
  _selectedSessionId = sessionId;
  _lastTraceTime = null;  // 切换会话 → 全量加载
  document.getElementById('sessionId').value = sessionId;
  highlightSessionItem(sessionId);
  loadTraces();
}

function highlightSessionItem(sessionId) {
  document.querySelectorAll('.obs-session-item').forEach(function(el) {
    if (el.dataset.sid === sessionId) el.classList.add('active');
    else el.classList.remove('active');
  });
}

function goToPage(page) {
  if (page < 1 || page > _sessionListTotalPages || page === _sessionListPage) return;
  _sessionListPage = page;
  loadSessionList();
}

function renderSessionList() {
  var elList = document.getElementById('sessionList');
  var html = '';
  _sessionListData.forEach(function(s) {
    var isActive = s.session_id === _selectedSessionId;
    var title = sessionDisplayTitle(s);
    html += '<div class="obs-session-item' + (isActive ? ' active' : '') + '" data-sid="' + esc(s.session_id) + '">';
    html += '<div class="obs-si-top">';
    html += '<div style="flex:1;min-width:0">';
    html += '<span class="obs-si-title" title="' + esc(s.title || s.session_id) + '">' + esc(title) + '</span>';
    html += '<span class="obs-si-id" title="' + esc(s.session_id) + '">' + esc(shortId(s.session_id)) + '</span>';
    html += '</div>';
    html += '<button type="button" class="obs-si-export" title="导出该会话链路 JSON" data-export-sid="' + esc(s.session_id) + '">导出</button>';
    html += '</div>';
    html += '<div class="obs-si-meta">';
    if (s.agent_name) html += '<span class="obs-badge obs-badge-agent">' + esc(s.agent_name) + '</span>';
    html += '<span>' + s.task_count + ' 任务</span>';
    html += '<span>' + s.event_count + ' 事件</span>';
    html += '<span title="' + esc(formatFullTime(s.last_seen)) + '">' + esc(formatRelativeTime(s.last_seen)) + '</span>';
    html += '</div></div>';
  });
  elList.innerHTML = html;
}

async function exportSessionTraces(sessionId, btn) {
  if (!sessionId) return;
  if (btn) {
    btn.disabled = true;
    btn.classList.add('loading');
  }
  try {
    var url = '/api/observability/export/traces?session_id=' + encodeURIComponent(sessionId);
    var resp = await fetch(url);
    if (!resp.ok) {
      var errBody = {};
      try { errBody = await resp.json(); } catch (e) {}
      throw new Error(errBody.detail || ('HTTP ' + resp.status));
    }
    var blob = await resp.blob();
    var disposition = resp.headers.get('Content-Disposition') || '';
    var filename = 'trace_' + sessionId.slice(0, 8) + '.json';
    var m = /filename="?([^";]+)"?/i.exec(disposition);
    if (m) filename = m[1];

    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function() { URL.revokeObjectURL(a.href); }, 1000);
  } catch (e) {
    alert('导出失败：' + (e.message || e));
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.classList.remove('loading');
    }
  }
}

function renderPagination() {
  var el = document.getElementById('sessionPagination');
  if (_sessionListTotalPages <= 1) { el.innerHTML = ''; return; }

  var html = '';
  html += '<button class="obs-page-btn"' + (_sessionListPage <= 1 ? ' disabled' : '') + ' onclick="goToPage(' + (_sessionListPage - 1) + ')">‹</button>';

  var pages = computePageNumbers(_sessionListPage, _sessionListTotalPages);
  pages.forEach(function(p) {
    if (p === '...') {
      html += '<span class="obs-page-info">…</span>';
    } else {
      html += '<button class="obs-page-btn' + (p === _sessionListPage ? ' active' : '') + '" onclick="goToPage(' + p + ')">' + p + '</button>';
    }
  });

  html += '<button class="obs-page-btn"' + (_sessionListPage >= _sessionListTotalPages ? ' disabled' : '') + ' onclick="goToPage(' + (_sessionListPage + 1) + ')">›</button>';
  el.innerHTML = html;
}

function computePageNumbers(current, total) {
  if (total <= 7) {
    var arr = [];
    for (var i = 1; i <= total; i++) arr.push(i);
    return arr;
  }
  var pages = [1];
  if (current > 3) pages.push('...');
  for (var j = Math.max(2, current - 1); j <= Math.min(total - 1, current + 1); j++) pages.push(j);
  if (current < total - 2) pages.push('...');
  pages.push(total);
  return pages;
}

// ── Traces (loads ALL for selected session) ──

async function loadTraces() {
  var elError = document.getElementById('traceError');
  var elEmpty = document.getElementById('traceEmpty');
  var elContent = document.getElementById('traceContent');
  var elPlaceholder = document.getElementById('tracePlaceholder');
  var elDetail = document.querySelector('.obs-trace-detail');
  elError.style.display = 'none';
  elEmpty.style.display = 'none';

  if (!_selectedSessionId) {
    if (elPlaceholder) elPlaceholder.style.display = '';
    elContent.innerHTML = '';
    if (elDetail) elDetail.classList.remove('has-session');
    return false;
  }

  if (elPlaceholder) elPlaceholder.style.display = 'none';
  if (elDetail) elDetail.classList.add('has-session');

  var filters = { session_id: _selectedSessionId };
  var isIncremental = false;

  // task_id 过滤
  var taskIdFilter = document.getElementById('taskId').value.trim();
  if (taskIdFilter) filters.task_id = taskIdFilter;

  // 增量刷新：已选中会话且有上次时间戳
  if (_lastTraceTime && _selectedSessionId === _prevSessionId) {
    filters.since = _lastTraceTime;
    isIncremental = true;
  } else {
    _lastTraceTime = null;
    _prevSessionId = _selectedSessionId;
    filters.limit = 10000;
  }

  try {
    var q = buildQuery(filters);
    var rows = await fetch('/api/observability/traces?' + q).then(function(r) { return r.json(); });

    if (isIncremental) {
      // 增量模式：按 id 去重
      var newRows = [];
      if (rows.length) {
        var existingIds = {};
        elContent.querySelectorAll('.obs-step-row[data-trace-id]').forEach(function(el) {
          if (el.dataset.traceId) existingIds[el.dataset.traceId] = true;
        });
        newRows = rows.filter(function(r) { return !existingIds[r.id]; });
      }
      if (!newRows.length) return false;
      mergeNewTraces(newRows);
      updateLastTraceTime(rows);
      return true;
    } else {
      // 全量模式
      if (!rows.length) { elEmpty.style.display = ''; return false; }
      elContent.innerHTML = buildAllTracesHtml(rows);
      updateLastTraceTime(rows);
      return true;
    }
  } catch (e) {
    elError.textContent = '加载失败：' + e.message;
    elError.style.display = '';
    return false;
  }
}

async function loadTokens() {
  var elError = document.getElementById('tokenError');
  var elEmpty = document.getElementById('tokenEmpty');
  elError.style.display = 'none';
  elEmpty.style.display = 'none';

  try {
    var sessions = await fetch('/api/observability/sessions?limit=200').then(function(r) { return r.json(); });
    if (!sessions.length) { elEmpty.style.display = ''; return false; }

    // 通过比较 last_seen 判断是否有新数据
    var prevLastSeen = _cachedSessions.length ? _cachedSessions[0].last_seen : null;
    var newLastSeen = sessions.length ? sessions[0].last_seen : null;
    var gotNew = prevLastSeen !== newLastSeen || _cachedSessions.length !== sessions.length;

    _cachedSessions = sessions;
    updateSummaryStats(sessions);
    renderSessionTable(sessions);
    populateComparisonDropdowns(sessions);
    return gotNew;
  } catch (e) {
    elError.textContent = '加载失败：' + e.message;
    elError.style.display = '';
    return false;
  }
}

async function loadCost() {
  var elError = document.getElementById('costError');
  var elEmpty = document.getElementById('costEmpty');
  var tbody = document.querySelector('#costTable tbody');
  elError.style.display = 'none';

  var filters = getFilters();
  if (filters.session_id !== _prevSessionId || filters.task_id !== _prevTaskId) {
    _lastCostTime = null;
    _prevSessionId = filters.session_id;
    _prevTaskId = filters.task_id;
  }
  if (_lastCostTime && !filters.session_id && !filters.task_id) {
    filters.since = _lastCostTime;
  }

  try {
    var q = buildQuery(filters);
    var rows = await fetch('/api/observability/cost?' + q).then(function(r) { return r.json(); });

    if (_lastCostTime) {
      // 后端用 >= 会返回边界记录，按 id 去重
      var existingIds = {};
      tbody.querySelectorAll('tr[data-cost-id]').forEach(function(el) {
        if (el.dataset.costId) existingIds[el.dataset.costId] = true;
      });
      var newRows = rows.filter(function(r) { return !existingIds[r.id]; });
      if (!newRows.length) return false;
      tbody.insertAdjacentHTML('afterbegin', buildCostRows(newRows));
      updateLastCostTime(rows);
      return true;
    } else {
      elEmpty.style.display = 'none';
      if (!rows.length) { elEmpty.style.display = ''; return false; }
      tbody.innerHTML = buildCostRows(rows);
      updateLastCostTime(rows);
      return true;
    }
  } catch (e) {
    elError.textContent = '加载失败：' + e.message;
    elError.style.display = '';
    return false;
  }
}

// ── Hierarchical Trace Rendering ──

function buildAllTracesHtml(rows) {
  var grouped = groupTraces(rows);
  var html = '';
  var sessionCount = grouped.size;
  grouped.forEach(function(session) {
    html += buildSessionAccordion(session.id, session.tasks, sessionCount === 1);
  });
  return html;
}

function buildSessionAccordion(sessionId, taskMap, autoOpen) {
  var tasks = Array.from(taskMap.values());

  // sort tasks by first step time descending
  tasks.sort(function(a, b) {
    var ta = a[0] ? a[0].created_at : '';
    var tb = b[0] ? b[0].created_at : '';
    return String(tb).localeCompare(String(ta));
  });

  var firstWithTokens = tasks.reduce(function(found, steps) {
    if (found) return found;
    for (var i = 0; i < steps.length; i++) {
      if (steps[i].input_tokens != null || steps[i].output_tokens != null) return steps[i];
    }
    return null;
  }, null);
  var totalIn = firstWithTokens ? firstWithTokens.input_tokens : null;
  var totalOut = firstWithTokens ? firstWithTokens.output_tokens : null;
  var model = firstWithTokens ? firstWithTokens.model : null;
  var agentName = tasks.reduce(function(found, steps) {
    if (found) return found;
    for (var i = 0; i < steps.length; i++) {
      if (steps[i].agent_name) return steps[i].agent_name;
    }
    return null;
  }, null);

  var times = tasks.map(function(steps) { return steps[0] && steps[0].created_at; }).filter(Boolean).sort();
  var tFirst = times[0], tLast = times[times.length - 1];

  var html = '<div class="obs-accordion' + (autoOpen ? ' open' : '') + '" data-sid="' + esc(sessionId) + '">';
  html += '<div class="obs-acc-header">';
  html += '<span class="obs-arrow">▸</span>';
  html += '<span class="obs-session-id" title="' + esc(sessionId) + '">' + esc(shortId(sessionId)) + '</span>';
  html += '<div class="obs-session-meta">';
  if (agentName) html += '<span class="obs-badge" style="background:#f0fdf4;color:#166534;">' + esc(agentName) + '</span>';
  if (model) html += '<span class="obs-badge obs-badge-model">' + esc(model) + '</span>';
  html += '<span class="obs-meta-tasks">📋 <b>' + tasks.length + '</b> 个任务</span>';
  if (totalIn != null) html += '<span class="obs-meta-in">🔤 输入 <b>' + formatNum(totalIn) + '</b></span>';
  if (totalOut != null) html += '<span class="obs-meta-out">🔤 输出 <b>' + formatNum(totalOut) + '</b></span>';
  html += '<span class="obs-meta-spacer"></span>';
  html += '<span class="obs-meta-time">📅 ' + formatTime(tFirst) + ' ~ ' + formatTime(tLast) + '</span>';
  html += '</div></div>';

  html += '<div class="obs-acc-body">';
  tasks.forEach(function(steps, idx) { html += renderTaskAccordion(steps, autoOpen && idx === 0); });
  html += '</div></div>';
  return html;
}

function groupTraces(rows) {
  var sessions = new Map();
  rows.forEach(function(r) {
    var sid = r.session_id || '__unknown__';
    var tid = r.task_id || '__unknown__';
    if (!sessions.has(sid)) sessions.set(sid, { id: sid, tasks: new Map() });
    var session = sessions.get(sid);
    if (!session.tasks.has(tid)) session.tasks.set(tid, []);
    session.tasks.get(tid).push(r);
  });
  // Sort steps within each task by created_at descending (newest first)
  sessions.forEach(function(session) {
    session.tasks.forEach(function(steps) {
      steps.sort(function(a, b) {
        return String(b.created_at || '').localeCompare(String(a.created_at || ''));
      });
    });
  });
  return sessions;
}

function renderTaskAccordion(steps, autoOpen) {
  if (!steps.length) return '';
  var first = steps[0];
  var taskId = first.task_id || '';
  var model = first.model;
  var inTok = first.input_tokens;
  var outTok = first.output_tokens;

  // Extract context_budget and cache_metrics
  var ctxBudgetIdx = -1;
  var ctxSteps = [];
  for (var i = 0; i < steps.length; i++) {
    if (steps[i].event_type === 'context_budget') ctxBudgetIdx = i;
    if (steps[i].event_type === 'cache_metrics') ctxSteps.push(steps[i]);
  }
  var ctxCard = '';
  if (ctxBudgetIdx !== -1) {
    ctxCard = renderContextBudget(steps[ctxBudgetIdx].detail);
  }

  // Time range
  var times = steps.map(function(s) { return s.created_at; }).filter(Boolean).sort();
  var tFirst = times[0];

  var html = '<div class="obs-accordion' + (autoOpen ? ' open' : '') + '" data-tid="' + esc(taskId) + '">';
  html += '<div class="obs-acc-header task-level">';
  html += '<span class="obs-arrow">▸</span>';
  html += '<span class="obs-task-id" title="' + esc(taskId) + '">' + esc(shortId(taskId)) + '</span>';
  html += '<div class="obs-task-meta">';
  if (model) html += '<span style="color:#777;">模型 <b style="color:#555;">' + esc(model) + '</b></span>';
  if (inTok != null) html += '<span style="color:#777;">输入 <b style="color:#555;">' + formatNum(inTok) + '</b></span>';
  if (outTok != null) html += '<span style="color:#777;">输出 <b style="color:#555;">' + formatNum(outTok) + '</b></span>';
  html += '<span style="color:#777;">' + steps.length + ' 个事件</span>';
  html += '<span class="obs-meta-spacer"></span>';
  html += '<span style="font-size:11px;color:#aaa;">📅 ' + formatFullTime(tFirst) + '</span>';
  html += '</div></div>';

  html += '<div class="obs-acc-body">';
  html += ctxCard;

  // Also show cache_metrics as system cards
  ctxSteps.forEach(function(cs) {
    var detail = parseDetail(cs.detail);
    html += '<div class="obs-ctx-card">';
    html += '<div class="obs-ctx-title">🗂️ Cache Metrics</div>';
    html += '<div style="font-size:11px;color:#555;">';
    if (detail.cache_read_tokens) html += 'cache_read: ' + formatNum(detail.cache_read_tokens) + ' &nbsp; ';
    if (detail.cache_creation_tokens) html += 'cache_creation: ' + formatNum(detail.cache_creation_tokens);
    html += '</div></div>';
  });

  // Step rows (exclude context_budget, it's already shown as a card)
  html += renderTaskSteps(steps);

  html += '</div></div>';
  return html;
}

// ── 成员 / 子Agent 分组 ──

function isMemberLifecycle(step) {
  var et = step && step.event_type;
  return et === 'member_turn_start' || et === 'member_turn_end';
}

function isMemberBudgetEvent(step) {
  return !!step && step.event_type === 'budget_status'
    && !!stepField(step, 'delegate_id')
    && stepField(step, 'round') != null;
}

function isGroupLifecycleEvent(step) {
  var et = evtBase(step && step.event_type);
  return et === 'member_turn_start' || et === 'member_turn_end'
    || et === 'budget_status'
    || et === 'agent_start'
    || et === 'agent_end';
}

function isGroupTracked(step, memberIds) {
  if (!step) return false;
  var id = stepField(step, 'delegate_id');
  if (!id) return false;
  if (isSubEvent(step) || isMemberLifecycle(step)) return true;
  return step.event_type === 'budget_status' && !!memberIds[id];
}

function groupParentId(events) {
  var list = events || [];
  for (var i = 0; i < list.length; i++) {
    var parent = stepField(list[i], 'parent_delegate_id');
    if (parent) return parent;
  }
  return null;
}

function collectGroupContext(steps) {
  var memberIds = {};
  steps.forEach(function(s) {
    if (s.event_type !== 'member_turn_start') return;
    var id = stepField(s, 'delegate_id');
    if (id) memberIds[id] = true;
  });

  var groups = new Map();
  steps.forEach(function(s) {
    if (!isGroupTracked(s, memberIds)) return;
    var id = stepField(s, 'delegate_id');
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(s);
  });

  var children = new Map();
  groups.forEach(function(events, id) {
    var parent = groupParentId(events);
    if (parent && parent !== id && groups.has(parent)) {
      if (!children.has(parent)) children.set(parent, []);
      children.get(parent).push(id);
    }
  });
  return { groups: groups, memberIds: memberIds, children: children };
}

function groupTime(events) {
  var t = '';
  (events || []).forEach(function(s) {
    var ct = s.created_at || '';
    if (!t || String(ct) > String(t)) t = ct;
  });
  return t;
}

function formatDuration(ms) {
  ms = Number(ms) || 0;
  if (ms < 1000) return ms + 'ms';
  if (ms < 60000) return (ms / 1000).toFixed(1) + 's';
  var m = Math.floor(ms / 60000);
  var s = Math.round((ms % 60000) / 1000);
  return m + 'm' + (s ? s + 's' : '');
}

function summarizeGroup(delegateId, events, ctx, depth) {
  var isMember = !!ctx.memberIds[delegateId];
  var startEvent = null, endEvent = null, agentStart = null, agentEnd = null;
  var budget = null, errorMessage = '';

  (events || []).forEach(function(s) {
    var et = evtBase(s.event_type);
    if (et === 'member_turn_start' && !startEvent) startEvent = s;
    if (et === 'member_turn_end') endEvent = s;
    if (et === 'agent_start' && !agentStart) agentStart = s;
    if (et === 'agent_end') agentEnd = s;
    if (et === 'budget_status' && isMember) {
      if (!budget || String(s.created_at || '') > String(budget.created_at || '')) budget = s;
    }
    if (et === 'error' && !errorMessage) {
      var ed = parseDetail(s.detail);
      if (ed.message) errorMessage = ed.message;
    }
  });

  var anchor = agentStart || startEvent || (events && events[0]) || {};
  var detail = parseDetail(anchor.detail);
  var label = isMember
    ? (stepField(startEvent || {}, 'speaker_name') || '成员')
    : (stepField(agentStart || {}, 'label') || detail.label || '子Agent');
  var preview = isMember ? (detail.instruction || '') : (detail.task_preview || '');
  var agentType = isMember
    ? 'member'
    : (stepField(agentStart || {}, 'agent_type') || detail.agent_type || '');
  var round = stepField(startEvent || {}, 'round');
  var depthNum = parseInt(stepField(anchor, 'depth'), 10);
  if (isNaN(depthNum) || depthNum < 1) depthNum = depth || 1;

  var status = 'running';
  var durationMs = null;
  if (isMember) {
    if (endEvent) {
      status = parseDetail(endEvent.detail).error ? 'error' : 'ok';
    }
  } else if (agentEnd) {
    var ad = parseDetail(agentEnd.detail);
    status = ad.status === 'error' ? 'error' : 'ok';
    if (ad.duration_ms != null) durationMs = ad.duration_ms;
    if (ad.error) errorMessage = ad.error;
  } else if (errorMessage) {
    status = 'error';
  }
  if (durationMs == null && startEvent && endEvent) {
    var t0 = Date.parse(startEvent.created_at);
    var t1 = Date.parse(endEvent.created_at);
    if (!isNaN(t0) && !isNaN(t1) && t1 >= t0) durationMs = t1 - t0;
  }

  var budgetText = '';
  if (budget) {
    var bd = parseDetail(budget.detail);
    if (bd.budget != null) {
      var ownUsed = bd.own_used != null ? bd.own_used
        : (bd.total_used != null ? bd.total_used : 0);
      var totalUsed = bd.total_used != null ? bd.total_used : ownUsed;
      budgetText = ownUsed > 0 || totalUsed > 0
        ? '🔤 自身 ' + formatNum(ownUsed) + ' / ' + formatNum(bd.budget)
          + (totalUsed !== ownUsed ? ' · 合计 ' + formatNum(totalUsed) : '')
        : '🔤 预算上限 ' + formatNum(bd.budget);
    }
  }

  return {
    isMember: isMember, label: label, preview: preview, agentType: agentType,
    round: round, depth: depthNum, status: status, durationMs: durationMs,
    budgetText: budgetText, errorMessage: errorMessage
  };
}

function statusChip(status, durationMs) {
  var html = '';
  if (status === 'error') html += '<span class="obs-sub-status obs-sub-status-err">失败</span>';
  else if (status === 'ok') html += '<span class="obs-sub-status obs-sub-status-ok">完成</span>';
  else html += '<span class="obs-sub-status obs-sub-status-run">进行中</span>';
  if (durationMs != null) html += '<span class="obs-sub-duration">⏱ ' + formatDuration(durationMs) + '</span>';
  return html;
}

function countGroupRows(events) {
  return (events || []).filter(function(s) { return !isGroupLifecycleEvent(s); }).length;
}

function renderGroupCard(delegateId, ctx, depth) {
  var events = ctx.groups.get(delegateId) || [];
  var info = summarizeGroup(delegateId, events, ctx, depth);
  var typeClass = info.isMember
    ? ' obs-sub-member'
    : (info.agentType === 'subagent' ? ' obs-sub-defined' : ' obs-sub-delegate');
  var depthNum = info.depth || depth || 1;
  var depthClass = ' depth-' + Math.min(depthNum, 4);

  var html = '<div class="obs-sub-card open' + typeClass + depthClass
    + (info.status === 'error' ? ' obs-sub-error' : '')
    + '" data-delegate="' + esc(delegateId) + '">';
  html += '<div class="obs-sub-header">';
  html += '<span class="obs-sub-arrow">▸</span>';
  html += agentTypeBadge(info.agentType);
  html += '<span class="obs-sub-label" title="' + esc(info.label) + '">' + esc(info.label) + '</span>';
  if (info.round != null && info.round !== '') {
    html += '<span class="obs-sub-round">第 ' + esc(String(info.round)) + ' 轮</span>';
  }
  html += statusChip(info.status, info.durationMs);
  if (info.budgetText) html += '<span class="obs-sub-budget">' + esc(info.budgetText) + '</span>';
  html += '<span class="obs-sub-id" title="' + esc(delegateId) + '">' + esc(shortDelegateId(delegateId)) + '</span>';
  html += '<span class="obs-sub-count">' + countGroupRows(events) + ' 个事件</span>';
  html += '</div>';
  if (info.errorMessage) {
    html += '<div class="obs-sub-preview obs-sub-err-msg">⚠ ' + esc(info.errorMessage) + '</div>';
  } else if (info.preview) {
    html += '<div class="obs-sub-preview" title="' + esc(info.preview) + '">' + esc(info.preview) + '</div>';
  }
  html += '<div class="obs-sub-body">' + renderGroupBody(delegateId, ctx, depthNum) + '</div>';
  html += '</div>';
  return html;
}

function renderGroupBody(delegateId, ctx, depth) {
  var events = (ctx.groups.get(delegateId) || []).filter(function(s) {
    return !isGroupLifecycleEvent(s);
  });
  var entries = events.map(function(s) {
    return { t: s.created_at || '', kind: 'row', step: s };
  });
  (ctx.children.get(delegateId) || []).forEach(function(childId) {
    entries.push({ t: groupTime(ctx.groups.get(childId)), kind: 'child', id: childId });
  });
  entries.sort(function(a, b) { return String(b.t).localeCompare(String(a.t)); });

  var html = '';
  entries.forEach(function(entry) {
    if (entry.kind === 'row') html += buildStepRow(entry.step, true);
    else html += renderGroupCard(entry.id, ctx, depth + 1);
  });
  return html;
}

function renderTaskSteps(steps) {
  var ctx = collectGroupContext(steps);
  var placed = {};
  var html = '';
  steps.forEach(function(s) {
    if (s.event_type === 'context_budget') return;
    var id = stepField(s, 'delegate_id');
    if (id && ctx.groups.has(id)) {
      if (placed[id]) return;
      var parent = groupParentId(ctx.groups.get(id));
      if (parent && parent !== id && ctx.groups.has(parent)) return; // 由父卡片内部渲染
      placed[id] = true;
      html += renderGroupCard(id, ctx, 1);
      return;
    }
    html += buildStepRow(s);
  });
  return html;
}

function renderContextBudget(detailJson) {
  var d = parseDetail(detailJson);
  var sys = d.system_tokens != null ? formatNum(d.system_tokens) : '-';
  var tools = d.tools_tokens != null ? formatNum(d.tools_tokens) : '-';
  var msgs = d.messages_tokens != null ? formatNum(d.messages_tokens) : '-';
  var total = d.total_tokens != null ? formatNum(d.total_tokens) : '-';
  var maxT = d.model_max != null ? formatNum(d.model_max) : '-';
  var warnings = Array.isArray(d.warnings) ? d.warnings : [];

  var html = '<div class="obs-ctx-card">';
  html += '<div class="obs-ctx-title">上下文预算</div>';
  html += '<div class="obs-ctx-grid">';
  html += '<div class="obs-ctx-item"><div class="obs-ctx-value">' + sys + '</div><div class="obs-ctx-label">System</div></div>';
  html += '<div class="obs-ctx-divider"></div>';
  html += '<div class="obs-ctx-item"><div class="obs-ctx-value">' + tools + '</div><div class="obs-ctx-label">Tools</div></div>';
  html += '<div class="obs-ctx-divider"></div>';
  html += '<div class="obs-ctx-item"><div class="obs-ctx-value">' + msgs + '</div><div class="obs-ctx-label">Messages</div></div>';
  html += '<div class="obs-ctx-divider"></div>';
  html += '<div class="obs-ctx-item"><div class="obs-ctx-value">' + total + ' / ' + maxT + '</div><div class="obs-ctx-label">总计 / 上限</div></div>';
  html += '</div>';
  if (warnings.length) {
    html += '<div class="obs-ctx-warn">⚠ ' + warnings.map(esc).join(', ') + '</div>';
  }
  html += '</div>';
  return html;
}

function handleTraceClick(e) {
  var subHeader = e.target.closest('.obs-sub-header');
  if (subHeader) {
    var subCard = subHeader.parentElement;
    if (subCard && subCard.classList.contains('obs-sub-card')) {
      subCard.classList.toggle('open');
    }
    return;
  }

  // Accordion header click (session or task level)
  var header = e.target.closest('.obs-acc-header');
  if (header) {
    var card = header.parentElement;
    if (!card || !card.classList.contains('obs-accordion')) return;
    card.classList.toggle('open');
    header.style.transition = 'background 0.15s';
    header.style.background = '#e8f0fe';
    setTimeout(function() { header.style.background = ''; }, 300);
    return;
  }

  // Expandable step row click
  var stepMain = e.target.closest('.obs-step-main');
  if (stepMain) {
    var row = stepMain.parentElement;
    if (!row || !row.classList.contains('obs-expandable')) return;

    // 懒加载：detail 被截断的行，首次展开时从 API 获取完整数据
    if (row.dataset.lazy === '1' && !row._fullDetailLoaded) {
      fetchAndExpandRow(row);
      row.classList.add('open');
      return;
    }

    row.classList.toggle('open');
  }
}

async function fetchAndExpandRow(row) {
  var traceId = row.dataset.traceId;
  if (!traceId) return;

  var expandInner = row.querySelector('.obs-step-expand-inner');
  if (!expandInner) return;
  expandInner.innerHTML = '<div style="color:#aaa;font-size:11px;">加载中…</div>';

  try {
    var data = await fetch('/api/observability/traces/' + encodeURIComponent(traceId))
      .then(function(r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      });

    // 用完整 detail 重新解析
    var detailObj = parseDetail(data.detail);
    var expandHtml = '';

    if (isLlmRequest(data.event_type)) {
      if (detailObj.messages && detailObj.messages.length) {
        expandHtml = buildMessagesExpand(detailObj.messages, messageNote(detailObj));
      }
    } else if (data.event_type === 'llm_response') {
      expandHtml = buildResponseExpand(detailObj);
    } else if (data.event_type === 'tool_call') {
      expandHtml = buildSubToolExpand(detailObj, 'input');
    } else if (data.event_type === 'tool_result') {
      expandHtml = buildSubToolExpand(detailObj, 'output');
    } else if (data.event_type.indexOf('tool_call') !== -1) {
      expandHtml = buildSubToolExpand(detailObj, 'input');
    } else if (data.event_type.indexOf('tool_result') !== -1) {
      expandHtml = buildSubToolExpand(detailObj, 'output');
    } else if (data.event_type.indexOf('llm_response') !== -1) {
      expandHtml = buildSubLlmExpand(detailObj, 'response');
    }

    if (expandHtml) {
      // 从完整的 expandHtml 中提取 inner 内容替换
      var temp = document.createElement('div');
      temp.innerHTML = expandHtml;
      var newInner = temp.querySelector('.obs-step-expand-inner');
      if (newInner) {
        expandInner.innerHTML = newInner.innerHTML;
      }
    } else {
      expandInner.innerHTML = '<div style="color:#aaa;font-size:11px;">无展开内容</div>';
    }

    // 标记已加载，缓存完整数据
    row._fullDetailLoaded = true;
    row._fullDetail = data;
    row.dataset.lazy = '0';
  } catch (e) {
    expandInner.innerHTML = '<div style="color:#c62828;font-size:11px;">加载失败：' + esc(e.message) + '</div>';
  }
}

function buildStepRow(step, inSubcard) {
  var shownType = step.event_type || '';
  if (inSubcard) shownType = shownType.replace(/^(sub_)+/, '');
  var cat = evtCategory(inSubcard ? shownType : step.event_type);
  var timeStr = formatFullTime(step.created_at);
  var stepNum = step.step != null ? step.step : '—';
  var detailText = '';
  var expandHtml = '';
  var detailObj = parseDetail(step.detail);
  var rowClass = 'obs-step-row';
  var hasDuration = false;
  if (step.event_type === 'tool_call' && detailObj.tool) {
    detailText = detailObj.tool;
    if (detailObj.input) {
      var inputStr = typeof detailObj.input === 'string' ? detailObj.input : JSON.stringify(detailObj.input);
      detailText += ' (' + inputStr.slice(0, 80) + (inputStr.length > 80 ? '...' : '') + ')';
    }
    if (!inSubcard && detailObj.depth != null) detailText += ' | depth=' + detailObj.depth;
    if (!inSubcard && detailObj.agent_type) detailText += ' ' + agentTypeBadge(detailObj.agent_type);
    rowClass += ' obs-expandable';
    expandHtml = buildSubToolExpand(detailObj, 'input');
  } else if (step.event_type === 'tool_result' && detailObj.tool) {
    detailText = detailObj.tool + ' → ' + esc(String(detailObj.output || '').slice(0, 100));
    if (detailObj.duration_ms != null) {
      hasDuration = true;
    }
    if (!inSubcard && detailObj.depth != null) detailText += ' | depth=' + detailObj.depth;
    if (!inSubcard && detailObj.agent_type) detailText += ' ' + agentTypeBadge(detailObj.agent_type);
    rowClass += ' obs-expandable';
    expandHtml = buildSubToolExpand(detailObj, 'output');
  } else if (step.event_type.indexOf('tool_call') !== -1 && detailObj.tool) {
    var subPrefix = step.event_type.replace(/tool_call.*$/, '');
    detailText = detailObj.tool;
    if (!inSubcard) {
      detailText = '[' + (subPrefix || 'sub_').replace(/_/g, ' ').trim() + '] ' + detailText;
    }
    if (detailObj.input) {
      var subInputStr = typeof detailObj.input === 'string' ? detailObj.input : JSON.stringify(detailObj.input);
      detailText += ' (' + subInputStr.slice(0, 80) + (subInputStr.length > 80 ? '...' : '') + ')';
    }
    if (!inSubcard && detailObj.depth != null) detailText += ' | depth=' + detailObj.depth;
    if (!inSubcard && detailObj.agent_type) detailText += ' ' + agentTypeBadge(detailObj.agent_type);
    rowClass += ' obs-expandable';
    expandHtml = buildSubToolExpand(detailObj, 'input');
  } else if (step.event_type.indexOf('tool_result') !== -1 && detailObj.tool) {
    var subPrefix2 = step.event_type.replace(/tool_result.*$/, '');
    detailText = detailObj.tool + ' → ' + esc(String(detailObj.output || '').slice(0, 100));
    if (!inSubcard) {
      detailText = '[' + (subPrefix2 || 'sub_').replace(/_/g, ' ').trim() + '] ' + detailText;
    }
    if (detailObj.duration_ms != null) {
      hasDuration = true;
    }
    if (!inSubcard && detailObj.depth != null) detailText += ' | depth=' + detailObj.depth;
    if (!inSubcard && detailObj.agent_type) detailText += ' ' + agentTypeBadge(detailObj.agent_type);
    rowClass += ' obs-expandable';
    expandHtml = buildSubToolExpand(detailObj, 'output');
  } else if (step.event_type === 'route') {
    var picked = detailObj.speaker_name || detailObj.speaker || '-';
    detailText = '主持人路由 → ' + esc(picked);
    var routedMembers = Array.isArray(detailObj.members) ? detailObj.members : [];
    if (routedMembers.length) {
      detailText += '（' + routedMembers.map(function(m) {
        var score = m.score != null ? ' ' + Number(m.score).toFixed(2) : '';
        return esc(m.name || m.id) + score;
      }).join('、') + '）';
    }
    var instructions = Array.isArray(detailObj.instructions) ? detailObj.instructions : [];
    if (instructions.length) {
      var ins = String(instructions[0] || '');
      detailText += ' · ' + esc(ins.slice(0, 60)) + (ins.length > 60 ? '…' : '');
    }
  } else if (step.event_type === 'round_start') {
    detailText = '第 ' + (detailObj.round != null ? detailObj.round : '?') + ' 轮开始'
      + (detailObj.max_rounds != null ? '（上限 ' + detailObj.max_rounds + ' 轮）' : '');
  } else if (step.event_type === 'group_notice') {
    detailText = esc(detailObj.message || '');
  } else if (step.event_type === 'member_turn_start' || step.event_type === 'member_turn_end') {
    var who = detailObj.speaker_name || detailObj.speaker || '成员';
    detailText = (step.event_type === 'member_turn_start' ? '成员上场 → ' : '成员结束 ← ') + esc(who);
    if (detailObj.round != null) detailText += ' · 第 ' + detailObj.round + ' 轮';
    if (detailObj.error) detailText += ' <span class="obs-step-error-tag">失败</span>';
  } else if (step.event_type === 'budget_status') {
    var ownUsed3 = detailObj.own_used != null ? detailObj.own_used
      : (detailObj.total_used != null ? detailObj.total_used : 0);
    var totalUsed3 = detailObj.total_used != null ? detailObj.total_used : ownUsed3;
    detailText = '自身 ' + formatNum(ownUsed3) + ' / ' + formatNum(detailObj.budget);
    if (totalUsed3 !== ownUsed3) detailText += ' · 合计 ' + formatNum(totalUsed3);
    if (detailObj.remaining != null) detailText += ' · 自身剩余 ' + formatNum(detailObj.remaining);
  } else if (step.event_type === 'error') {
    detailText = esc(detailObj.message || '执行失败');
    var errorBudget = detailObj.budget_status;
    if (errorBudget) {
      var errorOwn = errorBudget.own_used != null ? errorBudget.own_used : 0;
      var errorTotal = errorBudget.total_used != null ? errorBudget.total_used : errorOwn;
      detailText += ' · 自身 ' + formatNum(errorOwn) + ' / ' + formatNum(errorBudget.budget);
      if (errorTotal !== errorOwn) detailText += ' · 合计 ' + formatNum(errorTotal);
    }
  } else if (step.event_type.indexOf('slow_think') !== -1) {
    detailText = '🤔 ' + esc(String(detailObj.message || detailObj.content || '').slice(0, 120));
  } else if (step.event_type === 'cache_metrics') {
    detailText = 'cache_read: ' + (detailObj.cache_read_tokens || 0) + ' / cache_creation: ' + (detailObj.cache_creation_tokens || 0);
  } else if (step.event_type === 'done' && detailObj.usage) {
    var u = detailObj.usage;
    detailText = '完成 — 输入 ' + formatNum(u.input_tokens) + ' / 输出 ' + formatNum(u.output_tokens);
    if (u.cache_read_tokens) detailText += ' / cache读 ' + formatNum(u.cache_read_tokens);
    if (u.cache_creation_tokens) detailText += ' / cache写 ' + formatNum(u.cache_creation_tokens);
  } else if (isLlmRequest(step.event_type)) {
    var summary = llmRequestSummary(step, detailObj);
    detailText = summary.text;
    if (!inSubcard && step.event_type !== 'llm_request') {
      var subPrefix3 = step.event_type.replace(/llm_request.*$/, '');
      detailText = '[' + (subPrefix3 || 'sub_').replace(/_/g, ' ').trim() + '] ' + detailText;
      if (detailObj.agent_type) detailText += ' ' + agentTypeBadge(detailObj.agent_type);
    }
    if (summary.total > 0 || (detailObj.messages && detailObj.messages.length)) {
      rowClass += ' obs-expandable';
      var incremental = detailObj.kind === 'snapshot' || detailObj.kind === 'delta';
      if (!incremental && detailObj.messages && detailObj.messages.length && (step.detail_size || 0) <= _DETAIL_TRUNCATE_LIMIT) {
        expandHtml = buildMessagesExpand(detailObj.messages, messageNote(detailObj));
      }
    }
  } else if (step.event_type === 'llm_response') {
    detailText = '📥 ← 输入 ' + formatNum(detailObj.input_tokens) + ' / 输出 ' + formatNum(detailObj.output_tokens);
    if (detailObj.cache_read_tokens) detailText += ' / cache读 ' + formatNum(detailObj.cache_read_tokens);
    if (detailObj.cache_creation_tokens) detailText += ' / cache写 ' + formatNum(detailObj.cache_creation_tokens);
    if (detailObj.tool_calls && detailObj.tool_calls.length) {
      detailText += ' / 调用 ' + detailObj.tool_calls.map(function(tc) { return tc.name; }).join(', ');
    }
    if (detailObj.content || detailObj.reasoning) {
      rowClass += ' obs-expandable';
      expandHtml = buildResponseExpand(detailObj);
    }
  } else if (step.event_type.indexOf('llm_response') !== -1) {
    var subPrefix4 = step.event_type.replace(/llm_response.*$/, '');
    detailText = '📥 ← 输入 ' + formatNum(detailObj.input_tokens) + ' / 输出 ' + formatNum(detailObj.output_tokens);
    if (!inSubcard) {
      detailText = '[' + (subPrefix4 || 'sub_').replace(/_/g, ' ').trim() + '] ' + detailText;
    }
    if (detailObj.cache_read_tokens) detailText += ' / cache读 ' + formatNum(detailObj.cache_read_tokens);
    if (detailObj.cache_creation_tokens) detailText += ' / cache写 ' + formatNum(detailObj.cache_creation_tokens);
    if (!inSubcard && detailObj.depth != null) detailText += ' | depth=' + detailObj.depth;
    if (!inSubcard && detailObj.agent_type) detailText += ' ' + agentTypeBadge(detailObj.agent_type);
    if (detailObj.tool_calls && detailObj.tool_calls.length) {
      detailText += ' / 调用 ' + detailObj.tool_calls.map(function(tc) { return tc.name; }).join(', ');
    }
    rowClass += ' obs-expandable';
    expandHtml = buildSubLlmExpand(detailObj, 'response');
  } else {
    detailText = esc(String(step.detail || '').slice(0, 120));
  }

  // 委派调用：展示任务摘要与目标文件，失败标红
  var rowTool = detailObj.tool || step.tool;
  if (rowTool === 'delegate_task') {
    rowClass += ' obs-step-delegate';
    if (step.event_type.indexOf('tool_call') !== -1) {
      var taskText = (detailObj.input && detailObj.input.task)
        ? String(detailObj.input.task)
        : String(step.tool_task || '');
      var firstLine = taskText.split('\n')[0].slice(0, 90);
      if (firstLine) detailText = '委派子任务 → ' + esc(firstLine) + (taskText.length > 90 ? '…' : '');
      if (detailObj.input && detailObj.input.output_path) {
        detailText += ' <span class="obs-step-hint">' + esc(detailObj.input.output_path) + '</span>';
      }
    }
  }
  if (step.event_type.indexOf('tool_result') !== -1
      && /^(子任务执行错误:|错误：)/.test(String(detailObj.output || ''))) {
    rowClass += ' obs-step-error';
  }

  var expandIcon = '';

  var durationHtml = '';
  if (hasDuration) {
    durationHtml = ' <span class="obs-step-duration">⏱ ' + detailObj.duration_ms + 'ms</span>';
  }

  var detailSize = step.detail_size || 0;
  var isTruncated = detailSize > _DETAIL_TRUNCATE_LIMIT;
  var wantsFoldedMessages = isLlmRequest(step.event_type)
    && rowClass.indexOf('obs-expandable') !== -1
    && !expandHtml;

  // detail 被截断导致 detailObj 为空 → 对可展开的事件类型强制标记 expandable
  if (!expandHtml && isTruncated) {
    var et = step.event_type;
    if (et === 'llm_request' || et === 'llm_response' ||
        et.indexOf('tool_call') !== -1 || et.indexOf('tool_result') !== -1 ||
        et.indexOf('llm_request') !== -1 || et.indexOf('llm_response') !== -1) {
      rowClass += ' obs-expandable';
    }
  }

  // 截断的 detail，或增量 llm_request，点击时向接口要折叠后的完整消息
  var isLazy = false;
  if (rowClass.indexOf('obs-expandable') !== -1 && !expandHtml && (isTruncated || wantsFoldedMessages)) {
    var lazyHint = wantsFoldedMessages && !isTruncated
      ? '点击展开查看截至本步的完整上下文'
      : '点击展开加载完整数据 (' + formatNum(detailSize) + ' chars)';
    expandHtml = '<div class="obs-step-expand"><div class="obs-step-expand-inner">' +
      '<div style="color:#aaa;font-size:11px;padding:4px 0;">' + lazyHint + '</div>' +
      '</div></div>';
    isLazy = true;
  }

  if (rowClass.indexOf('obs-expandable') !== -1) {
    expandIcon = '<span class="obs-step-expand-icon">▸</span>';
  }

  var dataSizeAttr = isLazy ? ' data-lazy="1"' : '';

  return '<div class="' + rowClass + '" data-trace-id="' + esc(step.id) +
    '" data-detail-size="' + detailSize + '"' + dataSizeAttr + '>' +
    '<div class="obs-step-main">' +
    '<span class="obs-step-num">' + stepNum + '</span>' +
    '<span class="obs-step-time">' + esc(timeStr) + '</span>' +
    '<span class="obs-step-badge-wrap"><span class="obs-evt-badge obs-evt-' + cat + '">' + esc(shownType) + '</span></span>' +
    '<span class="obs-step-detail">' + detailText + durationHtml + '</span>' +
    expandIcon +
    '</div>' +
    expandHtml +
    '</div>';
}

function buildMessagesExpand(messages, note) {
  var html = '<div class="obs-step-expand"><div class="obs-step-expand-inner">';
  if (note) html += note;
  if (!messages || !messages.length) {
    html += '<div style="color:#aaa;font-size:11px;">无消息</div></div></div>';
    return html;
  }
  messages.forEach(function(msg, i) {
    var role = msg.role || 'unknown';
    var content = msg.content;
    var text = '';
    var toolResultNote = '';
    if (Array.isArray(content)) {
      if (content.every(function(block) { return typeof block === 'object' && block.type === 'tool_result'; })) {
        toolResultNote = ' <span style="color:#aaa;">(tool_result)</span>';
      }
      text = content.map(function(block) {
        if (typeof block === 'string') return block;
        var t = block.type || '';
        if (t === 'text') return block.text || '';
        if (t === 'tool_use') return '[调用: ' + (block.name || '?') + ' ' + JSON.stringify(block.input || {}).slice(0, 200) + ']';
        if (t === 'tool_result') return '[结果: ' + String(block.content || '').slice(0, 300) + ']';
        if (t === 'reasoning') return '[思考: ' + String(block.content || '').slice(0, 300) + ']';
        return JSON.stringify(block).slice(0, 200);
      }).join('\n');
    } else {
      text = String(content || '');
    }
    html += '<div class="obs-msg-item">' +
      '<span class="obs-msg-role obs-role-' + esc(role) + '">' + esc(role) + ' (' + text.length + ' chars)' + toolResultNote + '</span>' +
      '<pre class="obs-msg-content">' + esc(text) + '</pre>' +
      '</div>';
  });
  html += '</div></div>';
  return html;
}

function buildResponseExpand(detailObj) {
  var html = '<div class="obs-step-expand"><div class="obs-step-expand-inner">';
  if (detailObj.content) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">content</div>' +
      '<pre class="obs-msg-content">' + esc(detailObj.content) + '</pre>' +
      '</div>';
  }
  if (detailObj.reasoning) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">reasoning</div>' +
      '<pre class="obs-msg-content">' + esc(detailObj.reasoning) + '</pre>' +
      '</div>';
  }
  if (detailObj.tool_calls && detailObj.tool_calls.length) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">tool_calls</div>' +
      '<pre class="obs-msg-content">' + esc(JSON.stringify(detailObj.tool_calls, null, 2)) + '</pre>' +
      '</div>';
  }
  html += '</div></div>';
  return html;
}

function buildSubToolExpand(detailObj, mode) {
  var html = '<div class="obs-step-expand"><div class="obs-step-expand-inner">';
  if (detailObj.delegate_id) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">delegate_id</div>' +
      '<pre class="obs-msg-content">' + esc(detailObj.delegate_id) + '</pre>' +
      '</div>';
  }
  if (detailObj.agent_type) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">agent_type</div>' +
      '<pre class="obs-msg-content">' + agentTypeBadge(detailObj.agent_type) + ' ' + esc(detailObj.agent_type) + '</pre>' +
      '</div>';
  }
  if (detailObj.depth != null) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">depth</div>' +
      '<pre class="obs-msg-content">' + detailObj.depth + '</pre>' +
      '</div>';
  }
  if (mode === 'input' && detailObj.input) {
    var inputStr = typeof detailObj.input === 'string' ? detailObj.input : JSON.stringify(detailObj.input, null, 2);
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">input</div>' +
      '<pre class="obs-msg-content">' + esc(inputStr) + '</pre>' +
      '</div>';
  }
  if (mode === 'output' && detailObj.output != null) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">output</div>' +
      '<pre class="obs-msg-content">' + esc(String(detailObj.output)) + '</pre>' +
      '</div>';
  }
  html += '</div></div>';
  return html;
}

function buildSubLlmExpand(detailObj, mode) {
  var html = '<div class="obs-step-expand"><div class="obs-step-expand-inner">';
  if (detailObj.delegate_id) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">delegate_id</div>' +
      '<pre class="obs-msg-content">' + esc(detailObj.delegate_id) + '</pre>' +
      '</div>';
  }
  if (detailObj.agent_type) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">agent_type</div>' +
      '<pre class="obs-msg-content">' + agentTypeBadge(detailObj.agent_type) + ' ' + esc(detailObj.agent_type) + '</pre>' +
      '</div>';
  }
  if (detailObj.depth != null) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">depth</div>' +
      '<pre class="obs-msg-content">' + detailObj.depth + '</pre>' +
      '</div>';
  }
  if (detailObj.step != null) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">step</div>' +
      '<pre class="obs-msg-content">' + detailObj.step + '</pre>' +
      '</div>';
  }
  if (mode === 'messages' && detailObj.messages && detailObj.messages.length) {
    html += '<div class="obs-rsp-section">' +
      '<div class="obs-rsp-label">messages (' + detailObj.messages.length + ')</div>' +
      '<pre class="obs-msg-content">' + esc(JSON.stringify(detailObj.messages, null, 2)) + '</pre>' +
      '</div>';
  }
  if (mode === 'response') {
    if (detailObj.content) {
      html += '<div class="obs-rsp-section">' +
        '<div class="obs-rsp-label">content</div>' +
        '<pre class="obs-msg-content">' + esc(detailObj.content) + '</pre>' +
        '</div>';
    }
    if (detailObj.reasoning) {
      html += '<div class="obs-rsp-section">' +
        '<div class="obs-rsp-label">reasoning</div>' +
        '<pre class="obs-msg-content">' + esc(detailObj.reasoning) + '</pre>' +
        '</div>';
    }
    if (detailObj.tool_calls && detailObj.tool_calls.length) {
      html += '<div class="obs-rsp-section">' +
        '<div class="obs-rsp-label">tool_calls</div>' +
        '<pre class="obs-msg-content">' + esc(JSON.stringify(detailObj.tool_calls, null, 2)) + '</pre>' +
        '</div>';
    }
  }
  html += '</div></div>';
  return html;
}

function updateSessionHeader(sessionEl, taskMap) {
  var header = sessionEl.querySelector(':scope > .obs-acc-header');
  if (!header) return;
  var tasks = Array.from(taskMap.values());
  var metaEl = header.querySelector('.obs-session-meta');
  if (!metaEl) return;

  // Update task count
  var tasksSpan = metaEl.querySelector('.obs-meta-tasks');
  if (tasksSpan) tasksSpan.innerHTML = '📋 <b>' + tasks.length + '</b> 个任务';

  // Update token count from first task with tokens
  var firstWithTokens = null;
  tasks.forEach(function(steps) {
    if (firstWithTokens) return;
    for (var i = 0; i < steps.length; i++) {
      if (steps[i].input_tokens != null || steps[i].output_tokens != null) {
        firstWithTokens = steps[i];
        return;
      }
    }
  });
  var inSpan = metaEl.querySelector('.obs-meta-in');
  var outSpan = metaEl.querySelector('.obs-meta-out');
  if (firstWithTokens) {
    if (inSpan) inSpan.innerHTML = '🔤 输入 <b>' + formatNum(firstWithTokens.input_tokens) + '</b>';
    else if (firstWithTokens.input_tokens != null) {
      inSpan = document.createElement('span');
      inSpan.className = 'obs-meta-in';
      inSpan.innerHTML = '🔤 输入 <b>' + formatNum(firstWithTokens.input_tokens) + '</b>';
      metaEl.insertBefore(inSpan, metaEl.querySelector('.obs-meta-time'));
    }
    if (outSpan) outSpan.innerHTML = '🔤 输出 <b>' + formatNum(firstWithTokens.output_tokens) + '</b>';
    else if (firstWithTokens.output_tokens != null) {
      outSpan = document.createElement('span');
      outSpan.className = 'obs-meta-out';
      outSpan.innerHTML = '🔤 输出 <b>' + formatNum(firstWithTokens.output_tokens) + '</b>';
      metaEl.insertBefore(outSpan, metaEl.querySelector('.obs-meta-time'));
    }
  }

  // Update time range
  var times = [];
  tasks.forEach(function(steps) {
    steps.forEach(function(s) { if (s.created_at) times.push(s.created_at); });
  });
  times.sort();
  var timeSpan = metaEl.querySelector('.obs-meta-time');
  if (timeSpan && times.length) {
    timeSpan.textContent = '📅 ' + formatTime(times[0]) + ' ~ ' + formatTime(times[times.length - 1]);
  }
}

function _findSubCard(taskBody, delegateId) {
  if (!delegateId) return null;
  return taskBody.querySelector('.obs-sub-card[data-delegate="' + CSS.escape(delegateId) + '"]');
}

function _setStatusChip(card, status, durationMs, errorMessage) {
  var header = card.querySelector(':scope > .obs-sub-header');
  if (!header) return;
  var old = header.querySelector('.obs-sub-status');
  var html = statusChip(status, durationMs);
  if (old) old.outerHTML = html;
  else header.insertAdjacentHTML('beforeend', html);
  if (status === 'error') card.classList.add('obs-sub-error');
  if (errorMessage) {
    var prev = card.querySelector(':scope > .obs-sub-preview');
    var msg = '<div class="obs-sub-preview obs-sub-err-msg">⚠ ' + esc(errorMessage) + '</div>';
    if (prev) prev.outerHTML = msg;
    else header.insertAdjacentHTML('afterend', msg);
  }
}

function _updateGroupHeader(card, step) {
  var detail = parseDetail(step.detail);
  var et = evtBase(step.event_type);
  if (et === 'budget_status') {
    if (detail.budget == null) return;
    var ownUsed2 = detail.own_used != null ? detail.own_used
      : (detail.total_used != null ? detail.total_used : 0);
    var totalUsed2 = detail.total_used != null ? detail.total_used : ownUsed2;
    var text = ownUsed2 > 0 || totalUsed2 > 0
      ? '🔤 自身 ' + formatNum(ownUsed2) + ' / ' + formatNum(detail.budget)
        + (totalUsed2 !== ownUsed2 ? ' · 合计 ' + formatNum(totalUsed2) : '')
      : '🔤 预算上限 ' + formatNum(detail.budget);
    var budgetEl = card.querySelector('.obs-sub-budget');
    if (budgetEl) budgetEl.textContent = text;
    else {
      var countEl = card.querySelector('.obs-sub-count');
      if (countEl) countEl.insertAdjacentHTML('beforebegin', '<span class="obs-sub-budget">' + esc(text) + '</span>');
    }
    return;
  }
  if (et === 'agent_start') {
    if (detail.label) {
      var labelEl = card.querySelector('.obs-sub-label');
      if (labelEl) { labelEl.textContent = detail.label; labelEl.title = detail.label; }
    }
    if (detail.task_preview && !card.querySelector(':scope > .obs-sub-preview')) {
      var header = card.querySelector(':scope > .obs-sub-header');
      if (header) {
        header.insertAdjacentHTML('afterend', '<div class="obs-sub-preview">' + esc(detail.task_preview) + '</div>');
      }
    }
    return;
  }
  if (et === 'member_turn_start') {
    if (detail.speaker_name) {
      var memberLabel = card.querySelector('.obs-sub-label');
      if (memberLabel) { memberLabel.textContent = detail.speaker_name; memberLabel.title = detail.speaker_name; }
    }
    if (detail.round != null && !card.querySelector('.obs-sub-round')) {
      var memberHeader = card.querySelector(':scope > .obs-sub-header');
      if (memberHeader) {
        memberHeader.insertAdjacentHTML(
          'beforeend', '<span class="obs-sub-round">第 ' + esc(String(detail.round)) + ' 轮</span>'
        );
      }
    }
    if (detail.instruction && !card.querySelector(':scope > .obs-sub-preview')) {
      var memberHead = card.querySelector(':scope > .obs-sub-header');
      if (memberHead) {
        memberHead.insertAdjacentHTML(
          'afterend', '<div class="obs-sub-preview">' + esc(detail.instruction) + '</div>'
        );
      }
    }
    return;
  }
  if (et === 'member_turn_end') {
    _setStatusChip(card, detail.error ? 'error' : 'ok', null, '');
    return;
  }
  if (et === 'agent_end') {
    var status = detail.status === 'error' ? 'error' : 'ok';
    var duration = detail.duration_ms != null ? detail.duration_ms : null;
    _setStatusChip(card, status, duration, detail.error || '');
  }
}

function insertSubStep(taskBody, step) {
  var id = stepField(step, 'delegate_id');
  if (!id) return false;
  var card = _findSubCard(taskBody, id);

  if (!card) {
    // 只有确认属于委派层（depth>=1）/ 成员轮次 / 成员预算时才建卡，
    // 否则交回调用方当普通行渲染。
    if (!isSubEvent(step) && !isMemberLifecycle(step) && !isMemberBudgetEvent(step)) return false;
    var ctx = {
      groups: new Map([[id, [step]]]),
      memberIds: {},
      children: new Map(),
    };
    if (step.event_type === 'member_turn_start' || isMemberBudgetEvent(step)) ctx.memberIds[id] = true;
    var parentId = stepField(step, 'parent_delegate_id');
    var parentCard = _findSubCard(taskBody, parentId);
    var html = renderGroupCard(id, ctx, parentCard ? 2 : 1);
    if (parentCard) {
      var parentBody = parentCard.querySelector(':scope > .obs-sub-body');
      if (parentBody) parentBody.insertAdjacentHTML('afterbegin', html);
      else taskBody.insertAdjacentHTML('afterbegin', html);
    } else {
      taskBody.insertAdjacentHTML('afterbegin', html);
    }
    return true;
  }

  if (isGroupLifecycleEvent(step)) {
    _updateGroupHeader(card, step);
    return true;
  }

  var body = card.querySelector(':scope > .obs-sub-body');
  if (body) body.insertAdjacentHTML('afterbegin', buildStepRow(step, true));
  var countEl = card.querySelector('.obs-sub-count');
  if (countEl && body) {
    countEl.textContent = body.querySelectorAll(':scope > .obs-step-row').length + ' 个事件';
  }
  return true;
}

function mergeNewTraces(newRows) {
  var elContent = document.getElementById('traceContent');
  var grouped = groupTraces(newRows);

  grouped.forEach(function(session) {
    var sessionEl = elContent.querySelector('[data-sid="' + CSS.escape(session.id) + '"]');
    if (!sessionEl) {
      // New session — prepend to top
      elContent.insertAdjacentHTML('afterbegin', buildSessionAccordion(session.id, session.tasks));
      return;
    }
    // Existing session — merge tasks (direct children of .obs-acc-body)
    var sessionBody = sessionEl.querySelector(':scope > .obs-acc-body');
    if (!sessionBody) return;

    session.tasks.forEach(function(steps, taskId) {
      var taskEl = sessionBody.querySelector('[data-tid="' + CSS.escape(taskId) + '"]');
      if (!taskEl) {
        // New task — prepend to session body
        sessionBody.insertAdjacentHTML('afterbegin', renderTaskAccordion(steps));
        return;
      }
      // Existing task — append new step rows
      var taskBody = taskEl.querySelector(':scope > .obs-acc-body');
      if (!taskBody) return;
      var existingIds = {};
      taskBody.querySelectorAll('.obs-step-row').forEach(function(el) {
        var tid = el.dataset.traceId;
        if (tid) existingIds[tid] = true;
      });
      steps.forEach(function(s) {
        if (s.event_type === 'context_budget') return;
        if (existingIds[s.id]) return;
        if (insertSubStep(taskBody, s)) return;
        taskBody.insertAdjacentHTML('afterbegin', buildStepRow(s));
      });
    });

    // Rebuild taskMap from merged data to update header
    var mergedTaskMap = new Map();
    // Collect existing tasks (by data-tid)
    sessionBody.querySelectorAll(':scope > .obs-accordion[data-tid]').forEach(function(el) {
      var tid = el.dataset.tid;
      var timeEl = el.querySelector('.obs-step-time');
      mergedTaskMap.set(tid, [{ created_at: timeEl ? timeEl.textContent : '' }]);
    });
    // Add/overwrite with new tasks
    session.tasks.forEach(function(steps, taskId) {
      mergedTaskMap.set(taskId, steps);
    });
    updateSessionHeader(sessionEl, mergedTaskMap);
  });

  // Remove empty/loading placeholders
  var emptyEl = document.getElementById('traceEmpty');
  if (emptyEl) emptyEl.style.display = 'none';
}

// ── Token Analysis Rendering ──

function updateSummaryStats(sessions) {
  var totalInput = 0, totalOutput = 0, totalCost = 0, totalTasks = 0, totalCacheRead = 0;
  var currency = null;
  sessions.forEach(function(s) {
    totalInput += s.total_input_tokens || 0;
    totalOutput += s.total_output_tokens || 0;
    totalCost += s.total_cost_usd || 0;
    totalTasks += s.task_count || 0;
    totalCacheRead += s.total_cache_read_tokens || 0;
    if (!currency && s.currency) currency = s.currency;
  });
  document.getElementById('sumSessions').textContent = formatNum(sessions.length);
  document.getElementById('sumInputTokens').textContent = formatNum(totalInput);
  document.getElementById('sumOutputTokens').textContent = formatNum(totalOutput);
  var elCache = document.getElementById('sumCacheRead');
  if (elCache) elCache.textContent = formatNum(totalCacheRead);
  document.getElementById('sumCost').textContent = formatCost(totalCost, currency);
  document.getElementById('sumAvgTokens').textContent = totalTasks > 0 ? formatNum(Math.round((totalInput + totalOutput) / totalTasks)) : '-';
}

function renderSessionTable(sessions) {
  var tbody = document.querySelector('#sessionTable tbody');
  tbody.innerHTML = sessions.map(function(s) {
    return '<tr class="obs-row-link" data-jump-sid="' + esc(s.session_id) + '">' +
      '<td title="' + esc(s.session_id) + '">' +
        '<span class="obs-cell-title">' + esc(sessionDisplayTitle(s)) + '</span>' +
        '<span class="obs-cell-id">' + esc(shortId(s.session_id)) + '</span>' +
      '</td>' +
      '<td>' + esc(s.agent_name || '-') + '</td>' +
      '<td>' + s.task_count + '</td>' +
      '<td class="num">' + formatNum(s.total_input_tokens) + '</td>' +
      '<td class="num">' + formatNum(s.total_output_tokens) + '</td>' +
      '<td class="num">' + formatNum(s.total_cache_read_tokens || 0) + '</td>' +
      '<td class="num">' + formatNum(s.total_cache_creation_tokens || 0) + '</td>' +
      '<td class="num">' + formatCacheHit(s.cache_hit_ratio) + '</td>' +
      '<td class="num">' + formatCost(s.total_cost_usd, s.currency) + '</td>' +
      '<td style="font-size:11px;">' + formatTime(s.first_seen) + ' ~ ' + formatTime(s.last_seen) + '</td>' +
      '<td>' + esc(s.models || '') + '</td>' +
      '</tr>';
  }).join('');
}

function populateComparisonDropdowns(sessions) {
  var html = '<option value="">选择会话 A</option>';
  sessions.forEach(function(s) {
    var parts = [sessionDisplayTitle(s)];
    if (s.agent_name) parts.push(s.agent_name);
    parts.push(s.task_count + ' 任务');
    if (s.models) parts.push(s.models);
    var label = parts.join(' · ');
    html += '<option value="' + esc(s.session_id) + '">' + esc(label) + '</option>';
  });
  var selA = document.getElementById('compareSessionA');
  var selB = document.getElementById('compareSessionB');
  var curA = selA.value;
  var curB = selB.value;
  selA.innerHTML = html;
  selB.innerHTML = html.replace(/选择会话 A/g, '选择会话 B');
  if (curA) selA.value = curA;
  if (curB) selB.value = curB;
}

// ── Comparison ──

async function loadComparison() {
  var idA = document.getElementById('compareSessionA').value;
  var idB = document.getElementById('compareSessionB').value;
  var container = document.getElementById('comparisonResult');
  if (!idA || !idB) { container.innerHTML = ''; return; }
  if (idA === idB) {
    container.innerHTML = '<div class="obs-empty" style="padding:20px 0;">请选择两个不同的会话再对比</div>';
    return;
  }

  try {
    var qA = 'session_id=' + encodeURIComponent(idA) + '&limit=200';
    var qB = 'session_id=' + encodeURIComponent(idB) + '&limit=200';
    var _a = await fetch('/api/observability/sessions?' + qA).then(function(r) { return r.json(); });
    var _b = await fetch('/api/observability/sessions?' + qB).then(function(r) { return r.json(); });
    var tasksA = Array.isArray(_a) ? _a : [];
    var tasksB = Array.isArray(_b) ? _b : [];
    renderComparison(tasksA, tasksB);

    // Find matching session metadata from cache
    var metaA = _cachedSessions.find(function(s) { return s.session_id === idA; });
    var metaB = _cachedSessions.find(function(s) { return s.session_id === idB; });
    if (metaA && metaB) {
      renderTokenBars(metaA, metaB, tasksA, tasksB);
    }
  } catch (e) {
    container.innerHTML = '<div class="obs-error" style="display:block;">对比加载失败：' + esc(e.message) + '，可稍后重试</div>';
  }
}

function renderComparison(tasksA, tasksB) {
  var totalInA = 0, totalOutA = 0, totalCostA = 0;
  var totalInB = 0, totalOutB = 0, totalCostB = 0;
  tasksA.forEach(function(t) { totalInA += t.input_tokens || 0; totalOutA += t.output_tokens || 0; totalCostA += t.cost_usd || 0; });
  tasksB.forEach(function(t) { totalInB += t.input_tokens || 0; totalOutB += t.output_tokens || 0; totalCostB += t.cost_usd || 0; });

  var cacheReadA = 0, cacheReadB = 0, cacheCreateA = 0, cacheCreateB = 0;
  tasksA.forEach(function(t) {
    cacheReadA += t.cache_read_tokens || 0;
    cacheCreateA += t.cache_creation_tokens || 0;
  });
  tasksB.forEach(function(t) {
    cacheReadB += t.cache_read_tokens || 0;
    cacheCreateB += t.cache_creation_tokens || 0;
  });
  var hitA = (cacheReadA + cacheCreateA) > 0 ? cacheReadA / (cacheReadA + cacheCreateA) : 0;
  var hitB = (cacheReadB + cacheCreateB) > 0 ? cacheReadB / (cacheReadB + cacheCreateB) : 0;

  var rows = [
    { label: '任务数', valA: tasksA.length, valB: tasksB.length, fmt: 'num' },
    { label: '输入 Token', valA: totalInA, valB: totalInB, fmt: 'num' },
    { label: '输出 Token', valA: totalOutA, valB: totalOutB, fmt: 'num' },
    { label: '总 Token', valA: totalInA + totalOutA, valB: totalInB + totalOutB, fmt: 'num' },
    { label: 'Cache 读取', valA: cacheReadA, valB: cacheReadB, fmt: 'num' },
    { label: 'Cache 写入', valA: cacheCreateA, valB: cacheCreateB, fmt: 'num' },
    { label: '命中率', valA: hitA * 100, valB: hitB * 100, fmt: 'pct' },
    { label: '平均输入 / 任务', valA: tasksA.length ? totalInA / tasksA.length : 0, valB: tasksB.length ? totalInB / tasksB.length : 0, fmt: 'num' },
    { label: '平均输出 / 任务', valA: tasksA.length ? totalOutA / tasksA.length : 0, valB: tasksB.length ? totalOutB / tasksB.length : 0, fmt: 'num' },
    { label: '总费用', valA: totalCostA, valB: totalCostB, fmt: 'cost' },
    { label: '平均费用 / 任务', valA: tasksA.length ? totalCostA / tasksA.length : 0, valB: tasksB.length ? totalCostB / tasksB.length : 0, fmt: 'cost' },
  ];

  var html = '<table class="obs-cmp-table"><thead><tr>' +
    '<th>指标</th><th>会话 A</th><th>会话 B</th><th>差异</th></tr></thead><tbody>';
  rows.forEach(function(r) {
    var aStr, bStr;
    if (r.fmt === 'cost') {
      aStr = formatCost(r.valA);
      bStr = formatCost(r.valB);
    } else if (r.fmt === 'pct') {
      aStr = Number(r.valA).toFixed(1) + '%';
      bStr = Number(r.valB).toFixed(1) + '%';
    } else {
      aStr = formatNum(Math.round(r.valA));
      bStr = formatNum(Math.round(r.valB));
    }
    var delta = calcDelta(r.valA, r.valB, r.fmt);
    html += '<tr><td class="obs-cmp-label">' + esc(r.label) + '</td>' +
      '<td class="obs-cmp-col-a">' + aStr + '</td>' +
      '<td class="obs-cmp-col-b">' + bStr + '</td>' +
      '<td class="obs-cmp-col-delta">' + delta + '</td></tr>';
  });
  html += '</tbody></table>';

  document.getElementById('comparisonResult').innerHTML = html;
}

function calcDelta(valA, valB, fmt) {
  if (valA == null || valB == null) return '<span class="obs-delta" style="color:var(--c-text-4);">--</span>';
  var diff = valB - valA;
  if (Math.abs(diff) < 0.0001 && valA === 0) return '<span class="obs-delta" style="color:var(--c-text-4);">--</span>';
  var pct = valA !== 0 ? (diff / valA) * 100 : (diff > 0 ? 100 : -100);
  var absPct = Math.abs(pct);
  var diffStr;
  if (fmt === 'cost') diffStr = formatCost(diff);
  else if (fmt === 'pct') diffStr = Number(diff).toFixed(1) + '%';
  else diffStr = formatNum(Math.round(diff));
  var sign = diff > 0 ? '+' : '';
  // For tokens/cost: decrease (diff < 0) is good (green), increase is bad (red)
  var cls = diff < 0 ? 'pos' : (diff > 0 ? 'neg' : '');
  if (!cls) return '<span class="obs-delta" style="color:var(--c-text-4);">--</span>';
  return '<span class="obs-delta ' + cls + '">' + sign + diffStr + '</span>' +
    '<span class="obs-delta-pct ' + cls + '">(' + sign + absPct.toFixed(1) + '%)</span>';
}

function renderTokenBars(metaA, metaB, tasksA, tasksB) {
  var container = document.getElementById('comparisonResult');
  var html = container.innerHTML;

  html += '<div style="margin-top:18px;"><h4 style="font-size:13px;margin-bottom:10px;">Token 分布对比</h4>';
  html += '<div class="obs-legend">';
  html += '<span><span class="obs-swatch" style="background:var(--c-primary);"></span> 输入</span>';
  html += '<span><span class="obs-swatch" style="background:var(--c-accent);"></span> 输出</span>';
  html += '</div>';

  // Session A bars
  html += '<div style="font-size:12px;font-weight:500;margin-bottom:6px;color:var(--c-text-2);">会话 A · ' + esc(sessionDisplayTitle(metaA)) + '</div>';
  var maxVal = 0;
  var allTasks = tasksA.concat(tasksB);
  allTasks.forEach(function(t) {
    var v = (t.input_tokens || 0) + (t.output_tokens || 0);
    if (v > maxVal) maxVal = v;
  });
  if (maxVal === 0) maxVal = 1;

  tasksA.forEach(function(t, i) {
    html += renderBarRow('任务 ' + (i + 1), t.input_tokens || 0, t.output_tokens || 0, maxVal);
  });

  html += '<div style="font-size:12px;font-weight:500;margin:14px 0 6px;color:var(--c-text-2);">会话 B · ' + esc(sessionDisplayTitle(metaB)) + '</div>';
  tasksB.forEach(function(t, i) {
    html += renderBarRow('任务 ' + (i + 1), t.input_tokens || 0, t.output_tokens || 0, maxVal);
  });

  html += '</div>';
  container.innerHTML = html;
}

function renderBarRow(label, inTok, outTok, maxVal) {
  var inPct = Math.round((inTok / maxVal) * 80);
  var outPct = Math.round((outTok / maxVal) * 80);
  return '<div class="obs-bar-row">' +
    '<span class="obs-bar-label">' + esc(label) + '</span>' +
    '<div class="obs-bar-track">' +
    '<div class="obs-bar-in" style="width:' + Math.max(1, inPct) + 'px;"></div>' +
    '<div class="obs-bar-out" style="width:' + Math.max(1, outPct) + 'px;"></div>' +
    '</div>' +
    '<span class="obs-bar-val">' + formatNum(inTok) + ' / ' + formatNum(outTok) + '</span>' +
    '</div>';
}

// ── Cost Table Rendering ──

function buildCostRows(rows) {
  return rows.map(function(r) {
    return '<tr class="obs-row-link" data-cost-id="' + esc(r.id) + '" data-jump-sid="' + esc(r.session_id) + '">' +
      '<td style="font-size:11px;">' + esc(formatFullTime(r.created_at)) + '</td>' +
      '<td title="' + esc(r.session_id) + '">' +
        '<span class="obs-cell-id" style="margin:0;color:var(--c-text-1);">' + esc(shortId(r.session_id)) + '</span>' +
      '</td>' +
      '<td>' + esc(r.agent_name || '-') + '</td>' +
      '<td style="font-family:var(--ff-mono);" title="' + esc(r.task_id) + '">' + esc(shortId(r.task_id)) + '</td>' +
      '<td>' + esc(r.model) + '</td>' +
      '<td class="num">' + formatNum(r.input_tokens) + '</td>' +
      '<td class="num">' + formatNum(r.output_tokens) + '</td>' +
      '<td class="num">' + formatNum(r.cache_read_tokens || 0) + '</td>' +
      '<td class="num">' + formatNum(r.cache_creation_tokens || 0) + '</td>' +
      '<td class="num">' + formatCacheHit(r.cache_hit_ratio) + '</td>' +
      '<td class="num">' + formatCost(r.cost_usd, r.currency) + '</td>' +
      '</tr>';
  }).join('');
}

function renderCostTable(rows) {
  var tbody = document.querySelector('#costTable tbody');
  tbody.innerHTML = buildCostRows(rows);
}

// ── Autorefresh（指数退避：5s → 10s → 20s → 30s cap） ──

function scheduleRefresh() {
  if (_timer) { clearTimeout(_timer); _timer = null; }
  if (isAutoRefreshOn()) {
    _timer = setTimeout(function() { loadData(false); }, _refreshInterval);
  }
}

function resetBackoff() {
  _noDataCount = 0;
  _refreshInterval = 5000;
}

// 向后兼容：switchTab / init / autoRefresh change 都通过此函数调度
function resetTimer() {
  resetBackoff();
  scheduleRefresh();
}

async function runCleanup() {
  var btn = document.getElementById('btnCleanupConfirm');
  if (btn) { btn.disabled = true; btn.textContent = '清理中…'; }
  try {
    var resp = await fetch('/api/observability/cleanup?trace_days=30&cost_days=90', { method: 'POST' });
    if (!resp.ok) {
      var errBody = {};
      try { errBody = await resp.json(); } catch (e) {}
      throw new Error(errBody.detail || ('HTTP ' + resp.status));
    }
    var result = await resp.json();
    var msg = '已清理：链路 ' + (result.trace_deleted || 0) + ' 条，费用 ' + (result.cost_deleted || 0) + ' 条';
    showNotice(msg, 'ok');
    _lastTraceTime = null;
    _lastCostTime = null;
    _selectedSessionId = '';
    resetBackoff();
    await loadData(true);
  } catch (e) {
    showNotice('清理失败：' + (e.message || e) + '，可稍后重试', 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '确认清理'; }
  }
}

function locateSessionFromInput() {
  var val = document.getElementById('sessionId').value.trim();
  if (!val) return;
  _selectedSessionId = val;
  _lastTraceTime = null;
  if (_activeTab !== 'traces') switchTab('traces', { skipReload: true });
  highlightSessionItem(val);
  resetBackoff();
  loadTraces();
}

// ── Init ──

function init() {
  try {
    document.querySelectorAll('.obs-tab').forEach(function(el) {
      el.addEventListener('click', function() { switchTab(this.dataset.tab); });
    });
    document.getElementById('btnRefresh').addEventListener('click', function() {
      resetBackoff();
      loadData(true);
    });
    document.getElementById('autoRefresh').addEventListener('change', resetTimer);

    var cleanupDialog = document.getElementById('cleanupDialog');
    var btnCleanup = document.getElementById('btnCleanup');
    if (btnCleanup && cleanupDialog) {
      btnCleanup.addEventListener('click', function() {
        if (typeof cleanupDialog.showModal === 'function') cleanupDialog.showModal();
        else if (window.confirm('将删除超过保留期的链路（30 天）与费用（90 天）记录，不可恢复。继续？')) {
          runCleanup();
        }
      });
      cleanupDialog.addEventListener('close', function() {
        if (cleanupDialog.returnValue === 'confirm') runCleanup();
      });
    }

    var sessionInput = document.getElementById('sessionId');
    sessionInput.addEventListener('keydown', function(e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        locateSessionFromInput();
      }
    });
    sessionInput.addEventListener('change', locateSessionFromInput);

    document.getElementById('taskId').addEventListener('change', function() {
      resetBackoff();
      if (_selectedSessionId) { _lastTraceTime = null; loadTraces(); }
    });
    document.getElementById('traceContent').addEventListener('click', handleTraceClick);
    // 会话列表点击事件（委托）
    document.getElementById('sessionList').addEventListener('click', function(e) {
      var exportBtn = e.target.closest('.obs-si-export');
      if (exportBtn) {
        e.preventDefault();
        e.stopPropagation();
        exportSessionTraces(exportBtn.dataset.exportSid, exportBtn);
        return;
      }
      var item = e.target.closest('.obs-session-item');
      if (item && item.dataset.sid) {
        selectSession(item.dataset.sid);
      }
    });

    // Token / 费用表：点击会话跳到链路
    var sessionTable = document.getElementById('sessionTable');
    if (sessionTable) {
      sessionTable.addEventListener('click', function(e) {
        var row = e.target.closest('tr[data-jump-sid]');
        if (row && row.dataset.jumpSid) jumpToSessionTraces(row.dataset.jumpSid);
      });
    }
    var costTable = document.getElementById('costTable');
    if (costTable) {
      costTable.addEventListener('click', function(e) {
        var row = e.target.closest('tr[data-jump-sid]');
        if (row && row.dataset.jumpSid) jumpToSessionTraces(row.dataset.jumpSid);
      });
    }

    var selA = document.getElementById('compareSessionA');
    var selB = document.getElementById('compareSessionB');
    if (selA) selA.addEventListener('change', loadComparison);
    if (selB) selB.addEventListener('change', loadComparison);
    resetBackoff();
    loadData(false);  // 首次加载，同时启动自动刷新循环
  } catch (e) {
    document.getElementById('traceContent').innerHTML = '<div class="obs-error" style="display:block;">初始化失败：' + esc(e.message) + '</div>';
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}

document.addEventListener('visibilitychange', function() {
  if (document.visibilityState === 'visible') {
    resetBackoff();
    loadData(false);
  }
});
