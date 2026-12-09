function esc(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}

let availableModels = [];
let availableSkills = [];
let availableTools = [];
let availableSubagents = [];
let availableAgents = [];

const FORBIDDEN_SUBAGENT_TOOLS = new Set(['Subagent']);
const DEFAULT_AGENT_AVATAR = '/static/img/avatar-agent.svg';
const AVATAR_MAX_BYTES = 2 * 1024 * 1024;
const AVATAR_TYPES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);

let pendingAvatarFile = null;
let pendingAvatarClear = false;
let currentAvatarPath = '';
let avatarObjectUrl = null;

function agentAvatarSrc(agent) {
  const path = agent && agent.avatar ? String(agent.avatar).replace(/^\/+/, '') : '';
  if (!path) return DEFAULT_AGENT_AVATAR;
  const version = agent.updated_at ? ('?v=' + encodeURIComponent(agent.updated_at)) : '';
  return '/data-files/' + path + version;
}

function revokeAvatarPreview() {
  if (avatarObjectUrl) {
    URL.revokeObjectURL(avatarObjectUrl);
    avatarObjectUrl = null;
  }
}

function showAvatarPreview(src) {
  const img = document.getElementById('agentAvatarPreview');
  if (img) img.src = src || DEFAULT_AGENT_AVATAR;
}

function pickAvatar() {
  const input = document.getElementById('agentAvatarInput');
  if (input) input.click();
}

function onAvatarSelected(e) {
  const file = e?.target?.files?.[0] || null;
  if (e?.target) e.target.value = '';
  if (!file) return;
  if (!AVATAR_TYPES.has(file.type)) {
    alert('仅支持 PNG、JPEG、WebP、GIF');
    return;
  }
  if (file.size > AVATAR_MAX_BYTES) {
    alert('头像不能超过 2MB');
    return;
  }
  pendingAvatarFile = file;
  pendingAvatarClear = false;
  revokeAvatarPreview();
  avatarObjectUrl = URL.createObjectURL(file);
  showAvatarPreview(avatarObjectUrl);
}

function resetAvatar() {
  pendingAvatarFile = null;
  pendingAvatarClear = true;
  revokeAvatarPreview();
  const input = document.getElementById('agentAvatarInput');
  if (input) input.value = '';
  showAvatarPreview(DEFAULT_AGENT_AVATAR);
}

// ── 群聊头像（与 Agent 头像逻辑一致，文件加 group- 前缀） ──────────

const DEFAULT_GROUP_AVATAR = '/static/img/avatar-group.svg';

let pendingGroupAvatarFile = null;
let pendingGroupAvatarClear = false;
let currentGroupAvatarPath = '';
let groupAvatarObjectUrl = null;

function groupAvatarSrc(group) {
  const path = group && group.avatar ? String(group.avatar).replace(/^\/+/, '') : '';
  if (!path) return DEFAULT_GROUP_AVATAR;
  const version = group.updated_at ? ('?v=' + encodeURIComponent(group.updated_at)) : '';
  return '/data-files/' + path + version;
}

function revokeGroupAvatarPreview() {
  if (groupAvatarObjectUrl) {
    URL.revokeObjectURL(groupAvatarObjectUrl);
    groupAvatarObjectUrl = null;
  }
}

function showGroupAvatarPreview(src) {
  const img = document.getElementById('groupAvatarPreview');
  if (img) img.src = src || DEFAULT_GROUP_AVATAR;
}

function pickGroupAvatar() {
  const input = document.getElementById('groupAvatarInput');
  if (input) input.click();
}

function onGroupAvatarSelected(e) {
  const file = e?.target?.files?.[0] || null;
  if (e?.target) e.target.value = '';
  if (!file) return;
  if (!AVATAR_TYPES.has(file.type)) {
    alert('仅支持 PNG、JPEG、WebP、GIF');
    return;
  }
  if (file.size > AVATAR_MAX_BYTES) {
    alert('头像不能超过 2MB');
    return;
  }
  pendingGroupAvatarFile = file;
  pendingGroupAvatarClear = false;
  revokeGroupAvatarPreview();
  groupAvatarObjectUrl = URL.createObjectURL(file);
  showGroupAvatarPreview(groupAvatarObjectUrl);
}

function resetGroupAvatar() {
  pendingGroupAvatarFile = null;
  pendingGroupAvatarClear = true;
  revokeGroupAvatarPreview();
  const input = document.getElementById('groupAvatarInput');
  if (input) input.value = '';
  showGroupAvatarPreview(DEFAULT_GROUP_AVATAR);
}

function modelNameById(id) {
  if (!id) return '继承主 Agent';
  const m = availableModels.find(x => x.id === id);
  return m ? m.name : (id || '未设置模型');
}

function normalizeList(value) {
  if (Array.isArray(value)) return value;
  if (typeof value === 'string') {
    try {
      const parsed = JSON.parse(value || '[]');
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }
  return [];
}

async function loadModels() {
  const data = await fetch('/api/settings/models').then(r => r.json());
  availableModels = data.list || [];
  return availableModels;
}

async function loadSkillsCatalog() {
  availableSkills = await fetch('/api/skills').then(r => r.json());
  return availableSkills;
}

async function loadToolsCatalog() {
  availableTools = await fetch('/api/tools').then(r => r.json());
  return availableTools;
}

async function loadSubagentsCatalog() {
  try {
    availableSubagents = await fetch('/api/subagents').then(r => r.json());
  } catch {
    availableSubagents = [];
  }
  return availableSubagents;
}

async function loadAgentsCatalog() {
  try {
    availableAgents = await fetch('/api/agents').then(r => r.json());
  } catch {
    availableAgents = [];
  }
  return availableAgents;
}

function switchPage(page, {updateHash = true} = {}) {
  const allowed = new Set(['agents', 'subagents', 'groups']);
  if (!allowed.has(page)) page = 'agents';
  document.querySelectorAll('.page-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.page === page);
  });
  document.getElementById('pageAgents').classList.toggle('active', page === 'agents');
  document.getElementById('pageSubagents').classList.toggle('active', page === 'subagents');
  document.getElementById('pageGroups').classList.toggle('active', page === 'groups');
  if (page === 'subagents') loadSubagentGrid();
  if (page === 'groups') loadGroupGrid();
  if (updateHash) {
    const url = new URL(location.href);
    if (page === 'agents') url.hash = '';
    else url.hash = page;
    history.replaceState(null, '', url.pathname + url.search + url.hash);
  }
}

function pageFromHash() {
  const h = (location.hash || '').replace(/^#/, '');
  if (h === 'subagents' || h === 'groups') return h;
  return 'agents';
}

function emptyState(title, desc, actionLabel, actionFn) {
  return `<div class="empty">
    <div class="empty-title">${esc(title)}</div>
    <div class="empty-desc">${esc(desc)}</div>
    <button type="button" class="btn btn-primary" onclick="${actionFn}()">${esc(actionLabel)}</button>
  </div>`;
}

function clearFieldError(rowId, errorId) {
  const row = document.getElementById(rowId);
  const err = document.getElementById(errorId);
  if (row) row.classList.remove('has-error');
  if (err) err.classList.add('hidden');
}

function showFieldError(rowId, errorId, message, focusId) {
  const row = document.getElementById(rowId);
  const err = document.getElementById(errorId);
  if (row) row.classList.add('has-error');
  if (err) {
    if (message) err.textContent = message;
    err.classList.remove('hidden');
  }
  const focusEl = focusId ? document.getElementById(focusId) : null;
  if (focusEl) focusEl.focus();
}

function isAnyModalOpen() {
  return !!document.querySelector('.modal-overlay.open');
}

function closeTopModal() {
  if (document.getElementById('groupModalOverlay')?.classList.contains('open')) {
    closeGroupModal();
    return;
  }
  if (document.getElementById('subagentModalOverlay')?.classList.contains('open')) {
    closeSubagentModal();
    return;
  }
  if (document.getElementById('modalOverlay')?.classList.contains('open')) {
    closeModal();
  }
}

function bindModalChrome() {
  document.querySelectorAll('.modal-overlay').forEach(overlay => {
    overlay.addEventListener('click', (e) => {
      if (e.target !== overlay) return;
      if (overlay.id === 'modalOverlay') closeModal();
      else if (overlay.id === 'subagentModalOverlay') closeSubagentModal();
      else if (overlay.id === 'groupModalOverlay') closeGroupModal();
    });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && isAnyModalOpen()) {
      e.preventDefault();
      closeTopModal();
    }
  });
}

async function loadAgents(){
  await Promise.all([
    loadModels(), loadSkillsCatalog(), loadToolsCatalog(),
    loadSubagentsCatalog(),
  ]);
  const agents = await fetch('/api/agents').then(r => r.json());
  availableAgents = agents;
  const grid = document.getElementById('agentGrid');
  if(!agents.length){
    grid.innerHTML = emptyState('暂无 Agent', '创建后可在聊天中选择使用', '+ 新建 Agent', 'openModal');
    return;
  }
  grid.innerHTML = agents.map(a => {
    const desc = a.description || '暂无描述';
    const id = esc(a.id);
    return `
    <div class="sa-row" role="button" tabindex="0" onclick="editAgent('${id}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();editAgent('${id}')}">
      <div class="sa-row-main">
        <div class="sa-row-head">
          <img class="sa-row-avatar" src="${esc(agentAvatarSrc(a))}" alt="" onerror="this.onerror=null;this.src='${DEFAULT_AGENT_AVATAR}'">
          <div class="sa-row-title">${esc(a.name)}${a.show_in_composer ? '<span class="agent-shortcut-tag">快捷</span>' : ''}</div>
        </div>
        <div class="sa-row-desc" title="${esc(desc)}">${esc(desc)}</div>
        <div class="sa-row-meta">
          <span>模型 ${esc(modelNameById(a.model_id))}</span>
          <span>Subagent ${normalizeList(a.subagents).length}</span>
        </div>
      </div>
      <div class="actions" onclick="event.stopPropagation()">
        <button type="button" class="btn btn-primary btn-sm" onclick="editAgent('${id}')">编辑</button>
        <button type="button" class="btn btn-danger btn-sm" onclick="deleteAgent('${id}')">删除</button>
        <button type="button" class="btn btn-success btn-sm" onclick="location.href='/?agent=${id}'">对话</button>
      </div>
    </div>`;
  }).join('');
}

async function loadSubagentGrid() {
  await Promise.all([loadModels(), loadSkillsCatalog(), loadToolsCatalog(), loadSubagentsCatalog()]);
  const grid = document.getElementById('subagentGrid');
  if (!availableSubagents.length) {
    grid.innerHTML = emptyState('暂无 Subagent', '创建后可挂载到 Agent，由主模型按需委派', '+ 新建 Subagent', 'openSubagentModal');
    return;
  }
  grid.innerHTML = availableSubagents.map(s => {
    const tools = normalizeList(s.tools);
    const skills = normalizeList(s.skills);
    const toolPreview = tools.slice(0, 4).map(t => `<code>${esc(toolLabel(t))}</code>`).join('')
      + (tools.length > 4 ? `<code>+${tools.length - 4}</code>` : '');
    const idAttr = esc(s.id);
    const builtinTag = s.builtin
      ? '<span class="skill-type-tag builtin">内置</span>'
      : '';
    const rowOpen = s.builtin ? `viewSubagentMarkdown('${idAttr}')` : `editSubagent('${idAttr}')`;
    const actions = s.builtin
      ? `<button type="button" class="btn-ghost" onclick="viewSubagentMarkdown('${idAttr}')">查看</button>`
      : `<button type="button" class="btn-ghost" onclick="viewSubagentMarkdown('${idAttr}')">Markdown</button>
         <button type="button" class="btn btn-primary btn-sm" onclick="editSubagent('${idAttr}')">编辑</button>
         <button type="button" class="btn btn-danger btn-sm" onclick="deleteSubagent('${idAttr}')">删除</button>`;
    return `
    <div class="sa-row" role="button" tabindex="0" onclick="${rowOpen}" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();${rowOpen}}">
      <div class="sa-row-main">
        <div class="sa-row-title">${builtinTag}${esc(s.name)}</div>
        <div class="sa-row-desc" title="${esc(s.description || '')}">${esc(s.description || '暂无描述')}</div>
        <div class="sa-row-meta">
          <span>模型 ${esc(modelNameById(s.model_id))}</span>
          <span>Tools ${tools.length}</span>
          <span>Skills ${skills.length}</span>
          ${toolPreview}
        </div>
      </div>
      <div class="actions" onclick="event.stopPropagation()">${actions}</div>
    </div>`;
  }).join('');
}

function buildModelOptions(selectedId, {allowInherit = false} = {}) {
  const options = [];
  if (allowInherit) {
    options.push(`<option value="" ${!selectedId ? 'selected' : ''}>（继承主 Agent）</option>`);
  }
  if (!availableModels.length && !allowInherit) {
    return '<option value="">（请先在设置页添加模型）</option>';
  }
  availableModels.forEach(m => {
    options.push(`<option value="${esc(m.id)}" ${m.id === selectedId ? 'selected' : ''}>${esc(m.name)}</option>`);
  });
  return options.join('');
}

function renderSkillOptions(selected = [], boxId = 'agentSkills') {
  const box = document.getElementById(boxId);
  if (!availableSkills.length) {
    box.innerHTML = '<div style="padding:12px;text-align:center;"><span class="hint">暂无可挂载 Skill</span></div>';
    return;
  }
  const selectedSet = new Set(selected || []);
  box.innerHTML = availableSkills.map(s => {
    const cls = selectedSet.has(s.name) ? 'skill-item selected' : 'skill-item';
    const typeTag = s.type === 'orch'
      ? '<span class="skill-type-tag orch">orch</span>'
      : '';
    const depInfo = (s.depends_on && s.depends_on.length)
      ? `<span class="skill-deps">含 ${s.depends_on.length} 个子流程: ${esc(s.depends_on.join(', '))}</span>`
      : '';
    return `<div class="${cls}" data-skill="${esc(s.name)}" data-type="${esc(s.type||'atomic')}">
      <span class="skill-mark">&#10003;</span>
      <div class="skill-item-text">
        <span>${typeTag}${esc(s.name)}</span>
        ${depInfo}
      </div>
    </div>`;
  }).join('');
}

function toolLabel(name) {
  const found = (availableTools || []).find(t => t.name === name);
  return found && found.label ? found.label : name;
}

function initialToolSelection(agent) {
  if (agent && agent.id) return normalizeList(agent.tools);
  return (availableTools || []).filter(t => t.auto_bound).map(t => t.name);
}

function renderToolOptions(selected = [], boxId = 'agentTools', {forSubagent = false} = {}) {
  const box = document.getElementById(boxId);
  let tools = availableTools || [];
  if (forSubagent) {
    tools = tools.filter(t => !FORBIDDEN_SUBAGENT_TOOLS.has(t.name));
  }
  if (!tools.length) {
    box.innerHTML = '<div style="padding:12px;text-align:center;"><span class="hint">暂无可用工具</span></div>';
    return;
  }
  const selectedSet = new Set(selected || []);
  box.innerHTML = tools.map(t => {
    const cls = selectedSet.has(t.name) ? 'skill-item selected' : 'skill-item';
    const title = t.label || t.name;
    const sub = t.label
      ? `${t.name}${t.description ? ' · ' + t.description : ''}`
      : (t.description || '');
    return `<div class="${cls}" data-skill="${esc(t.name)}">
      <span class="skill-mark">&#10003;</span>
      <div class="skill-item-text">
        <span>${esc(title)}</span>
        <span class="skill-deps">${esc(sub)}</span>
      </div>
    </div>`;
  }).join('');
}

function renderMountedSubagentOptions(selected = []) {
  const box = document.getElementById('agentSubagents');
  if (!availableSubagents.length) {
    box.innerHTML = '<div style="padding:12px;text-align:center;"><span class="hint">暂无 Subagent 定义，请先在「Subagent 定义」页创建</span></div>';
    return;
  }
  const selectedSet = new Set(selected || []);
  box.innerHTML = availableSubagents.map(s => {
    const cls = selectedSet.has(s.id) ? 'skill-item selected' : 'skill-item';
    const builtinTag = s.builtin
      ? '<span class="skill-type-tag builtin">内置</span>'
      : '';
    return `<div class="${cls}" data-skill="${esc(s.id)}">
      <span class="skill-mark">&#10003;</span>
      <div class="skill-item-text">
        <span>${builtinTag}${esc(s.name)}</span>
        <span class="skill-deps">${esc(s.description || '')}</span>
      </div>
    </div>`;
  }).join('');
}

function switchTab(tabName) {
  const map = { skills: 'agentSkills', tools: 'agentTools', subagents: 'agentSubagents' };
  document.querySelectorAll('#modalOverlay .tab-btn[data-tab]').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === tabName);
  });
  Object.entries(map).forEach(([key, id]) => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle('active', key === tabName);
  });
}

function switchSaTab(tabName) {
  document.querySelectorAll('#subagentModalOverlay .tab-btn[data-sa-tab]').forEach(b => {
    b.classList.toggle('active', b.dataset.saTab === tabName);
  });
  document.getElementById('subagentTools').classList.toggle('active', tabName === 'tools');
  document.getElementById('subagentSkills').classList.toggle('active', tabName === 'skills');
}

function switchCtxTab(tabName) {
  document.querySelectorAll('.ctx-tab-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.ctxTab === tabName);
  });
  document.querySelectorAll('.ctx-tab-panel').forEach(p => {
    p.classList.toggle('active', p.dataset.ctxTab === tabName);
  });
}

document.addEventListener('click', function(e) {
  const item = e.target.closest('.skill-item');
  if (!item) return;
  if (item.classList.contains('disabled')) return;
  item.classList.toggle('selected');
});

function selectedIn(boxId) {
  return Array.from(document.querySelectorAll(`#${boxId} .skill-item.selected:not(.disabled)`))
    .map(el => el.dataset.skill);
}

function selectedSkills() { return selectedIn('agentSkills'); }
function selectedTools() { return selectedIn('agentTools'); }
function selectedMountedSubagents() { return selectedIn('agentSubagents'); }
function selectedSaTools() { return selectedIn('subagentTools'); }
function selectedSaSkills() { return selectedIn('subagentSkills'); }

function toNullableInt(value) {
  if (value === '' || value == null) return null;
  const n = parseInt(value, 10);
  return Number.isFinite(n) ? n : null;
}

function toNullableBoolSelect(value) {
  if (value === '' || value == null) return null;
  if (value === true || value === 'true') return true;
  if (value === false || value === 'false') return false;
  return null;
}

function boolSelectValue(value) {
  if (value === true) return 'true';
  if (value === false) return 'false';
  return '';
}

function collectSubagentBlockFromAgentForm() {
  const block = {};
  const tokenBudget = toNullableInt(document.getElementById('agentSubagentTokenBudget')?.value);
  const maxSingleTurn = toNullableInt(document.getElementById('agentSubagentMaxSingleTurnOutputTokens')?.value);
  const compression = toNullableBoolSelect(document.getElementById('agentSubagentCompression')?.value);
  const trimThreshold = toNullableInt(document.getElementById('agentSubagentTrimThreshold')?.value);
  if (tokenBudget !== null) block.token_budget = tokenBudget;
  if (maxSingleTurn !== null) block.max_single_turn_output_tokens = maxSingleTurn;
  if (compression !== null) block.runtime_context_compression_enabled = compression;
  if (trimThreshold !== null) block.context_trim_token_threshold = trimThreshold;
  return block;
}

function fillAgentSubagentBlock(cfg) {
  const sub = (cfg && typeof cfg.subagent === 'object' && cfg.subagent) ? cfg.subagent : {};
  const tokenEl = document.getElementById('agentSubagentTokenBudget');
  const maxSingleTurnEl = document.getElementById('agentSubagentMaxSingleTurnOutputTokens');
  const compressionEl = document.getElementById('agentSubagentCompression');
  const trimEl = document.getElementById('agentSubagentTrimThreshold');
  if (tokenEl) {
    tokenEl.value = sub.token_budget ?? cfg?.subagent_token_budget ?? '';
  }
  if (maxSingleTurnEl) {
    maxSingleTurnEl.value = sub.max_single_turn_output_tokens ?? '';
  }
  if (compressionEl) {
    compressionEl.value = boolSelectValue(sub.runtime_context_compression_enabled);
  }
  if (trimEl) trimEl.value = sub.context_trim_token_threshold ?? '';
  updateAgentSubagentCompressionUI();
}

function collectSaRuntimeConfig() {
  const cfg = {};
  const tokenBudget = toNullableInt(document.getElementById('saRuntimeTokenBudget')?.value);
  const maxSingleTurn = toNullableInt(document.getElementById('saRuntimeMaxSingleTurnOutputTokens')?.value);
  const compression = toNullableBoolSelect(document.getElementById('saRuntimeCompression')?.value);
  const trimThreshold = toNullableInt(document.getElementById('saRuntimeTrimThreshold')?.value);
  const offloadThreshold = toNullableInt(document.getElementById('saRuntimeOffloadThreshold')?.value);
  const offloadStrategy = (document.getElementById('saRuntimeOffloadStrategy')?.value || '').trim();
  const offloadSummaryChars = toNullableInt(document.getElementById('saRuntimeOffloadSummaryChars')?.value);
  if (tokenBudget !== null) cfg.token_budget = tokenBudget;
  if (maxSingleTurn !== null) cfg.max_single_turn_output_tokens = maxSingleTurn;
  if (compression !== null) cfg.runtime_context_compression_enabled = compression;
  if (trimThreshold !== null) cfg.context_trim_token_threshold = trimThreshold;
  if (offloadThreshold !== null) cfg.offload_threshold = offloadThreshold;
  if (offloadStrategy) cfg.offload_summary_strategy = offloadStrategy;
  if (offloadSummaryChars !== null) cfg.offload_summary_chars = offloadSummaryChars;
  return cfg;
}

function fillSaRuntimeConfig(runtimeConfig) {
  const cfg = runtimeConfig && typeof runtimeConfig === 'object' ? runtimeConfig : {};
  const set = (id, value) => {
    const el = document.getElementById(id);
    if (el) el.value = value ?? '';
  };
  set('saRuntimeTokenBudget', cfg.token_budget);
  set(
    'saRuntimeMaxSingleTurnOutputTokens',
    cfg.max_single_turn_output_tokens,
  );
  const compressionEl = document.getElementById('saRuntimeCompression');
  if (compressionEl) compressionEl.value = boolSelectValue(cfg.runtime_context_compression_enabled);
  set('saRuntimeTrimThreshold', cfg.context_trim_token_threshold);
  set('saRuntimeOffloadThreshold', cfg.offload_threshold);
  set('saRuntimeOffloadStrategy', cfg.offload_summary_strategy || '');
  set('saRuntimeOffloadSummaryChars', cfg.offload_summary_chars);
  updateSaRuntimeCompressionUI();
}

function extractRuntimeConfigFromFields(fields) {
  const cfg = {};
  const tokenBudget = toNullableInt(fields.token_budget ?? fields.subagent_token_budget);
  const maxSingleTurn = toNullableInt(
    fields.max_single_turn_output_tokens,
  );
  const compression = toNullableBoolSelect(fields.runtime_context_compression_enabled);
  const trimThreshold = toNullableInt(fields.context_trim_token_threshold);
  const offloadThreshold = toNullableInt(fields.offload_threshold);
  const offloadStrategy = String(fields.offload_summary_strategy || '').trim();
  const offloadSummaryChars = toNullableInt(fields.offload_summary_chars);
  if (tokenBudget !== null) cfg.token_budget = tokenBudget;
  if (maxSingleTurn !== null) cfg.max_single_turn_output_tokens = maxSingleTurn;
  if (compression !== null) cfg.runtime_context_compression_enabled = compression;
  if (trimThreshold !== null) cfg.context_trim_token_threshold = trimThreshold;
  if (offloadThreshold !== null) cfg.offload_threshold = offloadThreshold;
  if (offloadStrategy) cfg.offload_summary_strategy = offloadStrategy;
  if (offloadSummaryChars !== null) cfg.offload_summary_chars = offloadSummaryChars;
  return cfg;
}

function normalizeCompressConfig(raw) {
  if (!raw) return null;
  if (typeof raw === 'string') {
    try { return JSON.parse(raw); } catch { return null; }
  }
  return raw;
}

function normalizeEngineConfig(raw) {
  if (!raw) return null;
  if (typeof raw === 'string') {
    try { return JSON.parse(raw); } catch { return null; }
  }
  return raw;
}

function fillContextFields(cfg) {
  const elCtxSysBudget = document.getElementById('agentCtxSystemBudget');
  if (!cfg) {
    elCtxSysBudget.value = '';
    return;
  }
  const budget = cfg.budget || {};
  elCtxSysBudget.value = budget.system_max_tokens ?? '';
}

function updateRuntimeCompressionUI() {
  const toggle = document.getElementById('agentRuntimeCompressionEnabled');
  const fields = document.getElementById('runtimeCompressionFields');
  const offload = document.getElementById('offloadOptions');
  if (!toggle || !fields) return;
  const compressionOn = !!toggle.checked;
  fields.classList.toggle('hidden', !compressionOn);
  if (offload) {
    // trim=0 时压缩实际不生效，卸载配置无意义
    const trimVal = toNullableInt(document.getElementById('agentTrimTokenThreshold')?.value);
    const offloadUseful = compressionOn && trimVal !== 0;
    offload.classList.toggle('hidden', !offloadUseful);
  }
}

function updateAgentSubagentCompressionUI() {
  const compressionEl = document.getElementById('agentSubagentCompression');
  const trimRow = document.getElementById('agentSubagentTrimRow');
  if (!compressionEl || !trimRow) return;
  // 强制关闭压缩时，安全阈值无效
  trimRow.classList.toggle('hidden', compressionEl.value === 'false');
}

function updateAgentSubagentDepthUI() {
  const depthEl = document.getElementById('agentMaxSubagentDepth');
  const activeFields = document.getElementById('agentSubagentActiveFields');
  if (!depthEl || !activeFields) return;
  const depth = parseInt(depthEl.value, 10) || 0;
  activeFields.classList.toggle('hidden', depth <= 0);
  if (depth > 0) updateAgentSubagentCompressionUI();
}

function updateSaRuntimeCompressionUI() {
  const compressionEl = document.getElementById('saRuntimeCompression');
  const dependent = document.getElementById('saCompressionDependentFields');
  const offload = document.getElementById('saOffloadFields');
  if (!compressionEl || !dependent) return;
  const compressionOff = compressionEl.value === 'false';
  dependent.classList.toggle('hidden', compressionOff);
  if (offload && !compressionOff) {
    const trimVal = toNullableInt(document.getElementById('saRuntimeTrimThreshold')?.value);
    offload.classList.toggle('hidden', trimVal === 0);
  } else if (offload) {
    offload.classList.add('hidden');
  }
}

function updateLoopModeUI() {
  const mode = document.getElementById('agentLoopMode').value || 'dual_loop';
  const slowThinkRow = document.getElementById('agentSlowThinkRow');
  const slowThink = document.getElementById('agentSlowThink');
  const slowThinkUseful = mode === 'dual_loop';
  if (slowThink) slowThink.disabled = !slowThinkUseful;
  if (slowThinkRow) {
    slowThinkRow.classList.toggle('hidden', !slowThinkUseful);
    slowThinkRow.style.opacity = '1';
  }
}

function fillEngineFields(cfg) {
  const maxSteps = document.getElementById('agentMaxSteps');
  const slowThink = document.getElementById('agentSlowThink');
  const loopMode = document.getElementById('agentLoopMode');
  const tokenBudget = document.getElementById('agentTokenBudget');
  const loopThreshold = document.getElementById('agentLoopThreshold');
  const maxSubagentDepth = document.getElementById('agentMaxSubagentDepth');
  const maxParallel = document.getElementById('agentMaxParallelSubagents');
  const runtimeCompressionToggle = document.getElementById('agentRuntimeCompressionEnabled');

  if (!cfg) {
    maxSteps.value = 30;
    document.getElementById('agentMaxStepsVal').textContent = '30';
    slowThink.value = 3;
    loopMode.value = 'dual_loop';
    document.getElementById('agentSlowThinkVal').textContent = '3';
    tokenBudget.value = '';
    fillAgentSubagentBlock(null);
    loopThreshold.value = 3;
    document.getElementById('agentLoopVal').textContent = '3';
    maxSubagentDepth.value = 3;
    document.getElementById('agentMaxSubagentDepthVal').textContent = '3';
    if (maxParallel) {
      maxParallel.value = 3;
      document.getElementById('agentMaxParallelSubagentsVal').textContent = '3';
    }
    document.getElementById('agentOffloadThreshold').value = '';
    document.getElementById('agentOffloadStrategy').value = 'truncate';
    document.getElementById('agentOffloadSummaryChars').value = '';
    document.getElementById('agentTrimTokenThreshold').value = '';
    if (runtimeCompressionToggle) runtimeCompressionToggle.checked = false;
    updateRuntimeCompressionUI();
    updateLoopModeUI();
    updateAgentSubagentDepthUI();
    return;
  }

  maxSteps.value = cfg.max_steps ?? 30;
  document.getElementById('agentMaxStepsVal').textContent = cfg.max_steps ?? 30;
  slowThink.value = cfg.slow_think_interval ?? 3;
  // 旧 react_subagent 映射为 react
  let mode = cfg.loop_mode || 'dual_loop';
  if (mode === 'react_subagent') mode = 'react';
  if (mode === 'workflow' || mode === 'plan_execute') mode = 'dual_loop';
  loopMode.value = mode;
  document.getElementById('agentSlowThinkVal').textContent = cfg.slow_think_interval ?? 3;
  tokenBudget.value = cfg.token_budget ?? '';
  fillAgentSubagentBlock(cfg);
  loopThreshold.value = cfg.loop_detection_threshold ?? 3;
  document.getElementById('agentLoopVal').textContent = cfg.loop_detection_threshold ?? 3;
  maxSubagentDepth.value = cfg.max_subagent_depth ?? 3;
  document.getElementById('agentMaxSubagentDepthVal').textContent = cfg.max_subagent_depth ?? 3;
  if (maxParallel) {
    maxParallel.value = cfg.max_parallel_subagents ?? 5;
    document.getElementById('agentMaxParallelSubagentsVal').textContent = cfg.max_parallel_subagents ?? 5;
  }
  document.getElementById('agentOffloadThreshold').value = cfg.offload_threshold ?? '';
  document.getElementById('agentOffloadStrategy').value = cfg.offload_summary_strategy || 'truncate';
  document.getElementById('agentOffloadSummaryChars').value = cfg.offload_summary_chars ?? '';
  document.getElementById('agentTrimTokenThreshold').value = cfg.context_trim_token_threshold ?? '';
  if (runtimeCompressionToggle) {
    runtimeCompressionToggle.checked = cfg.runtime_context_compression_enabled !== false;
  }
  updateRuntimeCompressionUI();
  updateLoopModeUI();
  updateAgentSubagentDepthUI();
}

function openModal(agent){
  const compressConfig = normalizeCompressConfig(agent?.compress_config);
  const engineConfig = normalizeEngineConfig(agent?.engine_config);
  document.getElementById('modalTitle').textContent = agent ? '编辑 Agent' : '新建 Agent';
  document.getElementById('agentId').value = agent?.id || '';
  pendingAvatarFile = null;
  pendingAvatarClear = false;
  currentAvatarPath = agent?.avatar || '';
  revokeAvatarPreview();
  const avatarInput = document.getElementById('agentAvatarInput');
  if (avatarInput) avatarInput.value = '';
  showAvatarPreview(agentAvatarSrc(agent));
  document.getElementById('agentName').value = agent?.name || '';
  clearFieldError('agentNameRow', 'agentNameError');
  document.getElementById('agentDesc').value = agent?.description || '';
  document.getElementById('agentShowInComposer').checked = !!agent?.show_in_composer;
  document.getElementById('agentComposerSort').value = agent?.composer_sort ?? 0;
  toggleComposerSort();
  document.getElementById('agentPrompt').value = agent?.system_prompt || '';
  document.getElementById('agentModel').innerHTML = buildModelOptions(agent?.model_id || '');
  document.getElementById('agentTemp').value = agent?.temperature ?? 0.7;
  document.getElementById('agentMaxSingleTurnOutputTokens').value =
    agent?.max_single_turn_output_tokens || 4096;
  fillContextFields(compressConfig);
  fillEngineFields(engineConfig);
  renderSkillOptions(normalizeList(agent?.skills));
  renderToolOptions(initialToolSelection(agent));
  renderMountedSubagentOptions(normalizeList(agent?.subagents));
  switchTab('skills');
  switchCtxTab('preflight');
  const advanced = document.getElementById('agentAdvancedConfig');
  if (advanced) advanced.open = false;
  document.getElementById('modalOverlay').classList.add('open');
}

function toggleComposerSort(){
  const on = document.getElementById('agentShowInComposer').checked;
  document.getElementById('agentComposerSortRow').classList.toggle('hidden', !on);
}

function closeModal(){
  revokeAvatarPreview();
  document.getElementById('modalOverlay').classList.remove('open');
}

async function editAgent(id){
  const agent = await fetch(`/api/agents/${id}`).then(r => r.json());
  agent.skills = normalizeList(agent.skills);
  agent.tools = normalizeList(agent.tools);
  agent.subagents = normalizeList(agent.subagents);
  openModal(agent);
}

async function deleteAgent(id){
  if(!confirm('确认删除该 Agent？删除后不可恢复。')) return;
  await fetch(`/api/agents/${id}`, {method:'DELETE'});
  loadAgents();
}

async function saveAgent(){
  const id = document.getElementById('agentId').value;
  const name = document.getElementById('agentName').value.trim();
  clearFieldError('agentNameRow', 'agentNameError');
  if (!name) {
    showFieldError('agentNameRow', 'agentNameError', '请输入名称', 'agentName');
    return;
  }

  const ctxSysBudget = toNullableInt(document.getElementById('agentCtxSystemBudget').value);

  let compressConfig = null;
  if (ctxSysBudget !== null) {
    compressConfig = { budget: { system_max_tokens: ctxSysBudget } };
  }

  const engineMaxSteps = parseInt(document.getElementById('agentMaxSteps').value) || 30;
  const engineSlowThink = parseInt(document.getElementById('agentSlowThink').value) || 3;
  const engineLoopMode = document.getElementById('agentLoopMode').value || 'dual_loop';
  const engineTokenBudget = toNullableInt(document.getElementById('agentTokenBudget').value);
  const subagentBlock = collectSubagentBlockFromAgentForm();
  const engineSubagentTokenBudget = subagentBlock.token_budget ?? null;
  const engineLoopThreshold = parseInt(document.getElementById('agentLoopThreshold').value) || 3;
  const maxSubagentDepth = parseInt(document.getElementById('agentMaxSubagentDepth').value) || 3;
  const maxParallelSubagents = parseInt(document.getElementById('agentMaxParallelSubagents').value) || 5;

  const offloadThreshold = toNullableInt(document.getElementById('agentOffloadThreshold').value);
  const offloadStrategy = document.getElementById('agentOffloadStrategy').value;
  const offloadSummaryChars = toNullableInt(document.getElementById('agentOffloadSummaryChars').value);
  const trimTokenThreshold = toNullableInt(document.getElementById('agentTrimTokenThreshold').value);
  const runtimeCompressionEnabled = document.getElementById('agentRuntimeCompressionEnabled').checked;

  const engineConfig = {
    max_steps: engineMaxSteps,
    slow_think_interval: engineSlowThink,
    loop_mode: engineLoopMode,
    token_budget: engineTokenBudget,
    subagent_token_budget: engineSubagentTokenBudget,
    subagent: Object.keys(subagentBlock).length ? subagentBlock : null,
    loop_detection_threshold: engineLoopThreshold,
    runtime_context_compression_enabled: runtimeCompressionEnabled,
    context_trim_token_threshold: trimTokenThreshold,
    max_subagent_depth: maxSubagentDepth,
    max_parallel_subagents: maxParallelSubagents,
    offload_threshold: offloadThreshold,
    offload_summary_strategy: offloadStrategy,
    offload_summary_chars: offloadSummaryChars,
  };

  const body = {
    name,
    description: document.getElementById('agentDesc').value,
    system_prompt: document.getElementById('agentPrompt').value,
    model_id: document.getElementById('agentModel').value,
    temperature: parseFloat(document.getElementById('agentTemp').value),
    max_single_turn_output_tokens: parseInt(document.getElementById('agentMaxSingleTurnOutputTokens').value),
    skills: selectedSkills(),
    tools: selectedTools(),
    subagents: selectedMountedSubagents(),
    compress_config: compressConfig,
    engine_config: engineConfig,
    avatar: pendingAvatarClear ? '' : currentAvatarPath,
    show_in_composer: document.getElementById('agentShowInComposer').checked,
    composer_sort: parseInt(document.getElementById('agentComposerSort').value, 10) || 0,
  };

  const url = id ? `/api/agents/${id}` : '/api/agents';
  const method = id ? 'PUT' : 'POST';
  const res = await fetch(url, {method, headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
  if (!res.ok) {
    let detail = '保存失败';
    try {
      const err = await res.json();
      if (err && typeof err.detail === 'string') detail = err.detail;
    } catch (_) {}
    alert(detail);
    return;
  }
  const data = await res.json();
  const savedId = id || data.id;
  if (pendingAvatarFile && savedId) {
    const fd = new FormData();
    fd.append('file', pendingAvatarFile);
    const up = await fetch(`/api/agents/${savedId}/avatar`, {method: 'POST', body: fd});
    if (!up.ok) {
      let detail = '头像上传失败';
      try {
        const err = await up.json();
        if (err && typeof err.detail === 'string') detail = err.detail;
      } catch (_) {}
      alert(detail);
    }
  }
  closeModal();
  loadAgents();
}

// ── Subagent CRUD / Markdown ─────────────────────────────────────

let saCurrentView = 'form';
let saReadonly = false;

function setSaModalReadonly(readonly) {
  saReadonly = !!readonly;
  const overlay = document.getElementById('subagentModalOverlay');
  const fields = [
    'subagentName', 'subagentDesc', 'subagentPrompt', 'subagentModel',
    'subagentMarkdown', 'subagentMeta',
    'saRuntimeTokenBudget', 'saRuntimeMaxSingleTurnOutputTokens',
    'saRuntimeCompression', 'saRuntimeTrimThreshold',
    'saRuntimeOffloadThreshold', 'saRuntimeOffloadSummaryChars',
    'saRuntimeOffloadStrategy',
  ];
  fields.forEach(id => {
    const el = document.getElementById(id);
    if (el) el.disabled = saReadonly;
  });
  overlay.querySelectorAll('#subagentTools .skill-item, #subagentSkills .skill-item')
    .forEach(el => {
      if (saReadonly) el.classList.add('disabled');
      else el.classList.remove('disabled');
    });
  const saveBtn = document.getElementById('subagentSaveBtn');
  if (saveBtn) saveBtn.style.display = saReadonly ? 'none' : '';
  const cancelBtn = overlay.querySelector('.modal-footer .btn-cancel');
  if (cancelBtn) cancelBtn.textContent = saReadonly ? '关闭' : '取消';
}

function yamlEscape(value) {
  const text = String(value ?? '');
  if (!text) return '';
  if (/[:#\[\]{},&*!|>'"%@`]/.test(text) || /^\s|\s$/.test(text) || text.includes('\n')) {
    return JSON.stringify(text);
  }
  return text;
}

function modelIdToMarkdownValue(modelId) {
  if (!modelId) return '';
  const m = availableModels.find(x => x.id === modelId);
  // 优先写可读模型名；解析时再映射回 id
  return m ? m.name : modelId;
}

function resolveModelIdFromMarkdown(raw) {
  const value = String(raw || '').trim();
  if (!value) return '';
  const byId = availableModels.find(x => x.id === value);
  if (byId) return byId.id;
  const byName = availableModels.find(x => x.name === value);
  return byName ? byName.id : value;
}

function collectSubagentForm() {
  return {
    id: document.getElementById('subagentId').value || '',
    name: document.getElementById('subagentName').value.trim(),
    description: document.getElementById('subagentDesc').value.trim(),
    system_prompt: document.getElementById('subagentPrompt').value,
    model_id: document.getElementById('subagentModel').value || '',
    tools: selectedSaTools(),
    skills: selectedSaSkills(),
    runtime_config: collectSaRuntimeConfig(),
    meta: !!document.getElementById('subagentMeta')?.checked,
  };
}

function formatSubagentMarkdown(item) {
  const tools = normalizeList(item?.tools).join(', ');
  const skills = normalizeList(item?.skills).join(', ');
  const model = modelIdToMarkdownValue(item?.model_id || '');
  const body = (item?.system_prompt || '').replace(/^\n+/, '');
  const lines = [
    '---',
    `name: ${yamlEscape(item?.name || '')}`,
    `description: ${yamlEscape(item?.description || '')}`,
    `tools: ${tools}`,
    `skills: ${skills}`,
    `model: ${model}`,
  ];
  if (item?.dynamic) lines.push('dynamic: true');
  if (item?.meta) lines.push('meta: true');
  const rc = item?.runtime_config && typeof item.runtime_config === 'object' ? item.runtime_config : {};
  if (rc.token_budget != null) lines.push(`token_budget: ${rc.token_budget}`);
  if (rc.max_single_turn_output_tokens != null) {
    lines.push(`max_single_turn_output_tokens: ${rc.max_single_turn_output_tokens}`);
  }
  if (rc.runtime_context_compression_enabled != null) {
    lines.push(`runtime_context_compression_enabled: ${rc.runtime_context_compression_enabled}`);
  }
  if (rc.context_trim_token_threshold != null) {
    lines.push(`context_trim_token_threshold: ${rc.context_trim_token_threshold}`);
  }
  if (rc.offload_threshold != null) lines.push(`offload_threshold: ${rc.offload_threshold}`);
  if (rc.offload_summary_strategy) {
    lines.push(`offload_summary_strategy: ${rc.offload_summary_strategy}`);
  }
  if (rc.offload_summary_chars != null) {
    lines.push(`offload_summary_chars: ${rc.offload_summary_chars}`);
  }
  lines.push('---', body);
  return lines.join('\n');
}

function parseCsvList(raw) {
  if (!raw) return [];
  // 支持 [a, b] 或 a, b
  let text = String(raw).trim();
  if (text.startsWith('[') && text.endsWith(']')) {
    text = text.slice(1, -1);
  }
  return text.split(',').map(s => s.trim().replace(/^['"]|['"]$/g, '')).filter(Boolean);
}

function unquoteYamlScalar(raw) {
  let text = String(raw ?? '').trim();
  if ((text.startsWith('"') && text.endsWith('"')) || (text.startsWith("'") && text.endsWith("'"))) {
    try {
      if (text.startsWith('"')) return JSON.parse(text);
    } catch {}
    return text.slice(1, -1);
  }
  return text;
}

function parseSubagentMarkdown(md) {
  const text = String(md || '').replace(/^\uFEFF/, '');
  const match = text.match(/^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/);
  if (!match) {
    throw new Error('Markdown 需包含 YAML frontmatter（以 --- 包裹）');
  }
  const front = match[1];
  const body = (match[2] || '').replace(/^\r?\n/, '');
  const fields = {};
  front.split(/\r?\n/).forEach(line => {
    const m = line.match(/^([A-Za-z_][\w-]*)\s*:\s*(.*)$/);
    if (!m) return;
    fields[m[1].toLowerCase()] = unquoteYamlScalar(m[2]);
  });
  return {
    name: fields.name || '',
    description: fields.description || '',
    tools: parseCsvList(fields.tools),
    skills: parseCsvList(fields.skills),
    model_id: resolveModelIdFromMarkdown(fields.model || fields.model_id || ''),
    runtime_config: extractRuntimeConfigFromFields(fields),
    meta: String(fields.meta || '').toLowerCase() === 'true',
    system_prompt: body,
  };
}

function applySubagentForm(item) {
  document.getElementById('subagentId').value = item?.id || '';
  document.getElementById('subagentName').value = item?.name || '';
  document.getElementById('subagentDesc').value = item?.description || '';
  document.getElementById('subagentPrompt').value = item?.system_prompt || '';
  document.getElementById('subagentModel').innerHTML = buildModelOptions(item?.model_id || '', {allowInherit: true});
  renderToolOptions(normalizeList(item?.tools), 'subagentTools', {forSubagent: true});
  renderSkillOptions(normalizeList(item?.skills), 'subagentSkills');
  fillSaRuntimeConfig(item?.runtime_config || {});
  const metaEl = document.getElementById('subagentMeta');
  if (metaEl) metaEl.checked = !!item?.meta;
  switchSaTab('tools');
}

function syncFormToMarkdown() {
  const data = collectSubagentForm();
  document.getElementById('subagentMarkdown').value = formatSubagentMarkdown(data);
}

function syncMarkdownToForm() {
  const parsed = parseSubagentMarkdown(document.getElementById('subagentMarkdown').value);
  const id = document.getElementById('subagentId').value;
  applySubagentForm({ ...parsed, id });
}

function switchSaView(view) {
  if (view === saCurrentView) return;
  try {
    if (view === 'markdown') {
      syncFormToMarkdown();
    } else if (!saReadonly) {
      syncMarkdownToForm();
    }
  } catch (e) {
    alert(e.message || 'Markdown 解析失败');
    return;
  }
  saCurrentView = view;
  document.querySelectorAll('.sa-view-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.saView === view);
  });
  document.getElementById('saPanelForm').classList.toggle('active', view === 'form');
  document.getElementById('saPanelMarkdown').classList.toggle('active', view === 'markdown');
}

function openSubagentModal(item, {view = 'form'} = {}) {
  const isBuiltin = !!item?.builtin;
  if (isBuiltin) {
    document.getElementById('subagentModalTitle').textContent = '查看内置 Subagent';
  } else {
    document.getElementById('subagentModalTitle').textContent = item?.id ? '编辑 Subagent' : '新建 Subagent';
  }
  applySubagentForm(item || {});
  clearFieldError('subagentNameRow', 'subagentNameError');
  clearFieldError('subagentDescRow', 'subagentDescError');
  clearFieldError('subagentPromptRow', 'subagentPromptError');
  document.getElementById('subagentMarkdown').value = formatSubagentMarkdown(item || {});
  setSaModalReadonly(isBuiltin);
  saCurrentView = view === 'markdown' ? 'markdown' : 'form';
  document.querySelectorAll('.sa-view-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.saView === saCurrentView);
  });
  document.getElementById('saPanelForm').classList.toggle('active', saCurrentView === 'form');
  document.getElementById('saPanelMarkdown').classList.toggle('active', saCurrentView === 'markdown');
  document.getElementById('subagentModalOverlay').classList.add('open');
}

function closeSubagentModal() {
  document.getElementById('subagentModalOverlay').classList.remove('open');
  setSaModalReadonly(false);
  saCurrentView = 'form';
}

function subagentApiPath(id) {
  return `/api/subagents/${encodeURIComponent(id)}`;
}

async function editSubagent(id) {
  const item = await fetch(subagentApiPath(id)).then(r => r.json());
  if (item?.builtin) {
    openSubagentModal(item, {view: 'form'});
    return;
  }
  openSubagentModal(item, {view: 'form'});
}

async function viewSubagentMarkdown(id) {
  const item = await fetch(subagentApiPath(id)).then(r => r.json());
  openSubagentModal(item, {view: item?.builtin ? 'form' : 'markdown'});
}

async function deleteSubagent(id) {
  if (!confirm('确认删除该 Subagent？删除后不可恢复。')) return;
  const resp = await fetch(subagentApiPath(id), {method: 'DELETE'});
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    alert(err.detail || '删除失败');
    return;
  }
  loadSubagentGrid();
  loadSubagentsCatalog();
}

async function saveSubagent() {
  if (saReadonly) return;
  // Markdown 模式下先同步回表单
  if (saCurrentView === 'markdown') {
    try {
      syncMarkdownToForm();
      saCurrentView = 'form';
      document.querySelectorAll('.sa-view-tab').forEach(b => {
        b.classList.toggle('active', b.dataset.saView === 'form');
      });
      document.getElementById('saPanelForm').classList.add('active');
      document.getElementById('saPanelMarkdown').classList.remove('active');
    } catch (e) {
      alert(e.message || 'Markdown 解析失败');
      return;
    }
  }

  const data = collectSubagentForm();
  if (data.id && String(data.id).startsWith('builtin:')) {
    alert('内置 Subagent 不可保存');
    return;
  }
  clearFieldError('subagentNameRow', 'subagentNameError');
  clearFieldError('subagentDescRow', 'subagentDescError');
  clearFieldError('subagentPromptRow', 'subagentPromptError');
  if (!data.name) {
    showFieldError('subagentNameRow', 'subagentNameError', '请输入名称', 'subagentName');
    return;
  }
  if (!data.description) {
    showFieldError('subagentDescRow', 'subagentDescError', '请输入描述（父 Agent 靠它判断何时委派）', 'subagentDesc');
    return;
  }
  if (!data.system_prompt.trim()) {
    showFieldError('subagentPromptRow', 'subagentPromptError', '请输入系统提示词', 'subagentPrompt');
    return;
  }

  const body = {
    name: data.name,
    description: data.description,
    system_prompt: data.system_prompt.trim(),
    model_id: data.model_id || '',
    tools: data.tools,
    skills: data.skills,
    runtime_config: data.runtime_config || {},
    meta: !!data.meta,
  };

  const url = data.id ? subagentApiPath(data.id) : '/api/subagents';
  const method = data.id ? 'PUT' : 'POST';
  const resp = await fetch(url, {
    method,
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    alert(err.detail || '保存失败');
    return;
  }
  closeSubagentModal();
  loadSubagentGrid();
  await loadSubagentsCatalog();
}

// ── 群聊（多 Agent）CRUD ──────────────────────────────────────────

let groupMemberOrder = [];

function groupApiPath(id) {
  return `/api/groups/${encodeURIComponent(id)}`;
}

function renderGroupHostModelOptions(selectedId) {
  const el = document.getElementById('groupHostModel');
  if (!el) return;
  const options = [`<option value="" ${!selectedId ? 'selected' : ''}>（默认模型）</option>`];
  availableModels.forEach(m => {
    options.push(`<option value="${esc(m.id)}" ${m.id === selectedId ? 'selected' : ''}>${esc(m.name)}</option>`);
  });
  el.innerHTML = options.join('');
}

// 主持人依靠成员的 description 判断派发给谁，缺描述的成员无法被路由
function agentHasDesc(agent) {
  return !!String((agent && agent.description) || '').trim();
}

function showGroupMemberWarning(html) {
  const el = document.getElementById('groupMemberWarning');
  if (!el) return;
  el.innerHTML = `<span class="member-warning-text">${html}</span>`
    + '<button type="button" class="member-warning-close" onclick="hideGroupMemberWarning()" aria-label="关闭">&times;</button>';
  el.classList.remove('hidden');
}

function hideGroupMemberWarning() {
  const el = document.getElementById('groupMemberWarning');
  if (!el) return;
  el.classList.add('hidden');
  el.innerHTML = '';
}

// 已勾选成员里存在缺描述的（历史群聊），提示用户补全或取消勾选
function syncGroupMemberWarning() {
  const missing = selectedIn('groupMembers')
    .map(id => availableAgents.find(a => a.id === id))
    .filter(a => a && !agentHasDesc(a));
  if (!missing.length) {
    hideGroupMemberWarning();
    return;
  }
  showGroupMemberWarning(`<b>${missing.map(a => esc(a.name)).join('、')}</b> 未填写描述，主持人无法按描述路由到它们。请补全描述，或取消勾选后再保存。`);
}

function flashGroupMemberMissing(item) {
  item.classList.remove('member-flash');
  void item.offsetWidth;
  item.classList.add('member-flash');
}

function renderGroupMemberOptions(selected = []) {
  const box = document.getElementById('groupMembers');
  if (!box) return;
  groupMemberOrder = (selected || []).slice();
  hideGroupMemberWarning();
  if (!availableAgents.length) {
    box.innerHTML = '<div style="padding:12px;text-align:center;"><span class="hint">暂无主 Agent，请先在「主 Agent」页创建</span></div>';
    return;
  }
  const selectedSet = new Set(groupMemberOrder);
  box.innerHTML = availableAgents.map(a => {
    const hasDesc = agentHasDesc(a);
    const cls = ['skill-item'];
    if (selectedSet.has(a.id)) cls.push('selected');
    if (!hasDesc) cls.push('missing-desc');
    const descHtml = hasDesc
      ? esc(a.description)
      : '<span class="member-desc-warn">未填写描述 · 主持人无法路由到它</span>';
    const title = hasDesc ? String(a.description) : '该 Agent 未填写描述，主持人无法通过描述判断是否派发给它';
    return `<div class="${cls.join(' ')}" data-skill="${esc(a.id)}" title="${esc(title)}">
      <span class="skill-mark">&#10003;</span>
      <div class="skill-item-text">
        <span>${esc(a.name)}${hasDesc ? '' : '<span class="member-desc-tag">缺少描述</span>'}</span>
        <span class="skill-deps">${descHtml}</span>
      </div>
    </div>`;
  }).join('');
  // 历史群聊里已存在缺描述的成员时，打开即提示
  syncGroupMemberWarning();
}

function selectedGroupMembers() {
  // 保留点击顺序，仅取仍被勾选的项
  const selectedNow = new Set(selectedIn('groupMembers'));
  const ordered = groupMemberOrder.filter(id => selectedNow.has(id));
  // 兼容：若存在未记录到顺序的勾选项（极端情况），补到末尾
  selectedNow.forEach(id => {
    if (!ordered.includes(id)) ordered.push(id);
  });
  return ordered;
}

function onGroupMemberClick(e) {
  const item = e.target.closest('#groupMembers .skill-item');
  if (!item) return;
  if (item.classList.contains('disabled')) return;
  const id = item.dataset.skill;
  const isSelected = item.classList.contains('selected');
  // 勾选前校验：缺描述的成员主持人无法路由，禁止选中
  if (!isSelected) {
    const agent = availableAgents.find(a => a.id === id);
    if (agent && !agentHasDesc(agent)) {
      // 阻止 document 级监听把该项切换为 selected
      e.stopPropagation();
      showGroupMemberWarning(`<b>${esc(agent.name)}</b> 还没有填写描述。主持人依靠每个成员的描述判断该把问题派发给谁，缺描述会导致路由不到它，因此无法加入群聊。请先到「主 Agent」页补全该 Agent 的描述，再回来勾选。`);
      flashGroupMemberMissing(item);
      return;
    }
  }
  // 注意：document 级监听会在冒泡到 document 时才切换 selected 类，
  // 此处为容器级监听，先于 document 执行，因此需按“即将切换后的状态”更新顺序。
  if (isSelected) {
    groupMemberOrder = groupMemberOrder.filter(x => x !== id);
  } else if (!groupMemberOrder.includes(id)) {
    groupMemberOrder.push(id);
  }
  // document 级监听同步切换 selected 后再刷新提示
  setTimeout(syncGroupMemberWarning, 0);
}

async function loadGroupGrid() {
  await Promise.all([loadModels(), loadAgentsCatalog()]);
  const grid = document.getElementById('groupGrid');
  if (!grid) return;
  let groups = [];
  try {
    groups = await fetch('/api/groups').then(r => r.json());
  } catch {
    groups = [];
  }
  if (!groups.length) {
    grid.innerHTML = emptyState('暂无群聊', '把多个 Agent 组成圆桌，由主持人按描述路由', '+ 新建群聊', 'openGroupModal');
    return;
  }
  const agentName = (id) => {
    const a = availableAgents.find(x => x.id === id);
    return a ? a.name : id;
  };
  grid.innerHTML = groups.map(g => {
    const members = (g.member_agent_ids || []).map(agentName);
    const memberPreview = members.slice(0, 4).map(n => `<code>${esc(n)}</code>`).join('')
      + (members.length > 4 ? `<code>+${members.length - 4}</code>` : '');
    const summarizeTag = g.summarize
      ? '<span class="skill-type-tag orch">总结</span>'
      : '<span class="skill-type-tag builtin">只转发</span>';
    const loopTag = g.host_loop_mode === 'react'
      ? '<span class="skill-type-tag orch">ReAct</span>'
      : '';
    const shortcutTag = g.show_in_composer
      ? '<span class="agent-shortcut-tag">快捷</span>'
      : '';
    const gid = esc(g.id);
    return `
    <div class="sa-row" role="button" tabindex="0" onclick="editGroup('${gid}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();editGroup('${gid}')}">
      <div class="sa-row-main">
        <div class="sa-row-head">
          <img class="sa-row-avatar" alt="" src="${esc(groupAvatarSrc(g))}" onerror="this.onerror=null;this.src='${DEFAULT_GROUP_AVATAR}'">
          <div class="sa-row-title">${summarizeTag}${loopTag}${esc(g.name)}${shortcutTag}</div>
        </div>
        <div class="sa-row-desc" title="${esc(g.description || '')}">${esc(g.description || '暂无描述')}</div>
        <div class="sa-row-meta">
          <span>主持人 ${esc(g.host_name || '主持人')}</span>
          <span>模型 ${esc(g.host_model_id ? modelNameById(g.host_model_id) : '默认')}</span>
          <span>成员 ${members.length}</span>
          <span>轮数 ${esc(String(g.max_rounds || 3))}</span>
          <span>每轮 ${esc(String(g.max_members_per_round || 1))} 人</span>
          <span>阈值 ${esc(Number(g.route_score_threshold ?? 0.6).toFixed(2))}</span>
          ${memberPreview}
        </div>
      </div>
      <div class="actions" onclick="event.stopPropagation()">
        <button type="button" class="btn btn-primary btn-sm" onclick="editGroup('${gid}')">编辑</button>
        <button type="button" class="btn btn-danger btn-sm" onclick="deleteGroup('${gid}')">删除</button>
        <button type="button" class="btn btn-success btn-sm" onclick="location.href='/?group=${gid}'">对话</button>
      </div>
    </div>`;
  }).join('');
}

function openGroupModal(item) {
  document.getElementById('groupModalTitle').textContent = item?.id ? '编辑群聊' : '新建群聊';
  document.getElementById('groupId').value = item?.id || '';
  pendingGroupAvatarFile = null;
  pendingGroupAvatarClear = false;
  currentGroupAvatarPath = item?.avatar || '';
  revokeGroupAvatarPreview();
  const groupAvatarInput = document.getElementById('groupAvatarInput');
  if (groupAvatarInput) groupAvatarInput.value = '';
  showGroupAvatarPreview(groupAvatarSrc(item));
  document.getElementById('groupName').value = item?.name || '';
  clearFieldError('groupNameRow', 'groupNameError');
  document.getElementById('groupDescription').value = item?.description || '';
  document.getElementById('groupHostName').value = item?.host_name || '主持人';
  renderGroupHostModelOptions(item?.host_model_id || '');
  document.getElementById('groupHostPrompt').value = item?.host_prompt || '';
  document.getElementById('groupHostLoopMode').value = item?.host_loop_mode === 'react' ? 'react' : 'simple';
  document.getElementById('groupHostMaxSteps').value = item?.host_max_steps ?? 8;
  document.getElementById('groupRouteScoreThreshold').value = item?.route_score_threshold ?? 0.6;
  document.getElementById('groupSummarize').checked = !!item?.summarize;
  document.getElementById('groupMaxRounds').value = item?.max_rounds ?? 1;
  document.getElementById('groupMaxMembersPerRound').value = item?.max_members_per_round ?? 1;
  document.getElementById('groupShowInComposer').checked = !!item?.show_in_composer;
  document.getElementById('groupComposerSort').value = item?.composer_sort ?? 0;
  toggleGroupHostLoopMode();
  toggleGroupComposerSort();
  renderGroupMemberOptions(item?.member_agent_ids || []);
  document.getElementById('groupModalOverlay').classList.add('open');
}

function toggleGroupComposerSort() {
  const on = document.getElementById('groupShowInComposer').checked;
  document.getElementById('groupComposerSortRow').classList.toggle('hidden', !on);
}

function toggleGroupHostLoopMode() {
  const mode = document.getElementById('groupHostLoopMode').value;
  document.getElementById('groupHostMaxStepsRow').classList.toggle('hidden', mode !== 'react');
}

function closeGroupModal() {
  revokeGroupAvatarPreview();
  hideGroupMemberWarning();
  document.getElementById('groupModalOverlay').classList.remove('open');
}

async function editGroup(id) {
  await loadAgentsCatalog();
  const item = await fetch(groupApiPath(id)).then(r => r.json());
  openGroupModal(item);
}

async function deleteGroup(id) {
  if (!confirm('确认删除该群聊？删除后不可恢复。')) return;
  const resp = await fetch(groupApiPath(id), {method: 'DELETE'});
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    alert(err.detail || '删除失败');
    return;
  }
  loadGroupGrid();
}

async function saveGroup() {
  const id = document.getElementById('groupId').value;
  const name = document.getElementById('groupName').value.trim();
  clearFieldError('groupNameRow', 'groupNameError');
  if (!name) {
    showFieldError('groupNameRow', 'groupNameError', '请输入群聊名称', 'groupName');
    return;
  }
  const members = selectedGroupMembers();
  if (!members.length) {
    showGroupMemberWarning('请至少选择一个成员。');
    return;
  }
  const missingDesc = members
    .map(mid => availableAgents.find(a => a.id === mid))
    .filter(a => a && !agentHasDesc(a));
  if (missingDesc.length) {
    showGroupMemberWarning(`<b>${missingDesc.map(a => esc(a.name)).join('、')}</b> 未填写描述，主持人无法按描述路由。请补全描述，或取消勾选后再保存。`);
    return;
  }

  const body = {
    name,
    description: document.getElementById('groupDescription').value.trim(),
    host_name: document.getElementById('groupHostName').value.trim() || '主持人',
    host_model_id: document.getElementById('groupHostModel').value || '',
    host_prompt: document.getElementById('groupHostPrompt').value,
    host_loop_mode: document.getElementById('groupHostLoopMode').value || 'simple',
    host_max_steps: (() => {
      const value = parseInt(document.getElementById('groupHostMaxSteps').value, 10);
      return Number.isFinite(value) ? Math.min(30, Math.max(1, value)) : 8;
    })(),
    route_score_threshold: (() => {
      const v = parseFloat(document.getElementById('groupRouteScoreThreshold').value);
      return Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 0.6;
    })(),
    member_agent_ids: members,
    summarize: document.getElementById('groupSummarize').checked,
    max_rounds: parseInt(document.getElementById('groupMaxRounds').value, 10) || 1,
    max_members_per_round: parseInt(document.getElementById('groupMaxMembersPerRound').value, 10) || 1,
    show_in_composer: document.getElementById('groupShowInComposer').checked,
    composer_sort: parseInt(document.getElementById('groupComposerSort').value, 10) || 0,
    avatar: pendingGroupAvatarClear ? '' : currentGroupAvatarPath,
  };

  const url = id ? groupApiPath(id) : '/api/groups';
  const method = id ? 'PUT' : 'POST';
  const resp = await fetch(url, {
    method,
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    alert(err.detail || '保存失败');
    return;
  }
  const data = await resp.json().catch(() => ({}));
  const savedId = id || data.id;
  if (pendingGroupAvatarFile && savedId) {
    const fd = new FormData();
    fd.append('file', pendingGroupAvatarFile);
    const up = await fetch(`${groupApiPath(savedId)}/avatar`, {method: 'POST', body: fd});
    if (!up.ok) {
      let detail = '头像上传失败';
      try {
        const err = await up.json();
        if (err && typeof err.detail === 'string') detail = err.detail;
      } catch (_) {}
      alert(detail);
    }
  }
  closeGroupModal();
  loadGroupGrid();
}

window.addEventListener('DOMContentLoaded', () => {
  const loopMode = document.getElementById('agentLoopMode');
  if (loopMode) {
    loopMode.addEventListener('change', updateLoopModeUI);
  }
  const runtimeCompressionToggle = document.getElementById('agentRuntimeCompressionEnabled');
  if (runtimeCompressionToggle) {
    runtimeCompressionToggle.addEventListener('change', updateRuntimeCompressionUI);
  }
  const trimThreshold = document.getElementById('agentTrimTokenThreshold');
  if (trimThreshold) {
    trimThreshold.addEventListener('input', updateRuntimeCompressionUI);
  }
  const subagentCompression = document.getElementById('agentSubagentCompression');
  if (subagentCompression) {
    subagentCompression.addEventListener('change', updateAgentSubagentCompressionUI);
  }
  const maxSubagentDepth = document.getElementById('agentMaxSubagentDepth');
  if (maxSubagentDepth) {
    maxSubagentDepth.addEventListener('input', updateAgentSubagentDepthUI);
  }
  updateRuntimeCompressionUI();
  updateAgentSubagentDepthUI();
  updateSaRuntimeCompressionUI();
  const groupMembersBox = document.getElementById('groupMembers');
  if (groupMembersBox) groupMembersBox.addEventListener('click', onGroupMemberClick);
  bindModalChrome();
  const nameInputs = [
    ['agentName', 'agentNameRow', 'agentNameError'],
    ['subagentName', 'subagentNameRow', 'subagentNameError'],
    ['subagentDesc', 'subagentDescRow', 'subagentDescError'],
    ['subagentPrompt', 'subagentPromptRow', 'subagentPromptError'],
    ['groupName', 'groupNameRow', 'groupNameError'],
  ];
  nameInputs.forEach(([inputId, rowId, errorId]) => {
    const el = document.getElementById(inputId);
    if (el) el.addEventListener('input', () => clearFieldError(rowId, errorId));
  });
  switchPage(pageFromHash(), {updateHash: false});
  loadAgents();
});
