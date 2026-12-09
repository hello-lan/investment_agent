let instances = [];
let builtins = [];
let templateDefaults = null;
let builtinFilter = '';
let expandedBuiltin = null;

function esc(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function errorText(data) {
  if (!data) return '请求失败';
  if (typeof data.detail === 'string') return data.detail;
  if (Array.isArray(data.detail)) {
    return data.detail.map(item => item.msg || JSON.stringify(item)).join('；');
  }
  return data.error || '请求失败';
}

function riskLabel(level) {
  const n = Number(level) || 0;
  if (n <= 0) return { text: 'L0 只读', cls: 'risk-l0' };
  if (n === 1) return { text: 'L1 可写', cls: 'risk-l1' };
  return { text: `L${n} 可执行`, cls: 'risk-l2' };
}

function showToast(message, kind) {
  const host = document.getElementById('toastHost');
  if (!host) return;
  const el = document.createElement('div');
  el.className = `tools-toast${kind ? ` is-${kind}` : ''}`;
  el.textContent = message;
  host.appendChild(el);
  requestAnimationFrame(() => el.classList.add('is-show'));
  setTimeout(() => {
    el.classList.remove('is-show');
    setTimeout(() => el.remove(), 200);
  }, 2800);
}

function setNotice(message) {
  const notice = document.getElementById('toolsNotice');
  const text = document.getElementById('toolsNoticeText');
  if (!notice || !text) return;
  if (!message) {
    notice.classList.remove('is-visible');
    text.textContent = '';
    return;
  }
  text.textContent = message;
  notice.classList.add('is-visible');
}

function setListLoading() {
  const loading = '<div class="tools-loading">加载中…</div>';
  document.getElementById('instanceList').innerHTML = loading;
  document.getElementById('builtinList').innerHTML = loading;
}

async function loadAll() {
  setNotice('');
  setListLoading();
  try {
    const [toolRes, instanceRes, templateRes] = await Promise.all([
      fetch('/api/tools'),
      fetch('/api/tools/instances'),
      fetch('/api/tools/templates'),
    ]);
    if (!toolRes.ok || !instanceRes.ok || !templateRes.ok) {
      throw new Error('部分接口返回失败');
    }
    const [toolList, instanceList, templates] = await Promise.all([
      toolRes.json(),
      instanceRes.json(),
      templateRes.json(),
    ]);
    builtins = (toolList || []).filter(item => item.kind !== 'instance');
    instances = instanceList || [];
    templateDefaults = (templates.templates || [])[0] || null;
    renderInstances();
    renderBuiltins();
  } catch (err) {
    const msg = err && err.message ? err.message : '加载失败';
    setNotice(`无法加载工具列表：${msg}`);
    document.getElementById('instanceList').innerHTML = '<div class="tools-empty">加载失败</div>';
    document.getElementById('builtinList').innerHTML = '<div class="tools-empty">加载失败</div>';
  }
}

function paramCount(item) {
  return Array.isArray(item.params) ? item.params.length : 0;
}

function renderInstances() {
  const box = document.getElementById('instanceList');
  if (!instances.length) {
    box.innerHTML = '<div class="tools-empty">还没有检索配置。新建一份后，Agent 就能调用该检索服务。</div>';
    return;
  }
  box.innerHTML = instances.map(item => {
    const desc = (item.description || '').trim();
    const count = paramCount(item);
    return `
    <div class="tool-row">
      <div class="tool-row-main">
        <div class="tool-row-title">
          ${esc(item.display_name)}
          <span class="badge badge-openai">${esc(item.tool_name)}</span>
        </div>
        ${desc ? `<div class="tool-row-desc" title="${esc(desc)}">${esc(desc)}</div>` : ''}
        <div class="tool-row-meta">${esc(item.base_url)}${esc(item.path)} · 超时 ${esc(item.timeout_seconds)} 秒 · ${count} 个参数</div>
      </div>
      <div class="tool-row-actions">
        <button class="btn btn-test btn-sm" data-test="${esc(item.id)}">测试</button>
        <button class="btn btn-ghost btn-sm" data-edit="${esc(item.id)}">编辑</button>
        <button class="btn btn-danger btn-sm" data-delete="${esc(item.id)}">删除</button>
      </div>
    </div>`;
  }).join('');
}

function filteredBuiltins() {
  const q = builtinFilter.trim().toLowerCase();
  if (!q) return builtins;
  return builtins.filter(item => {
    const name = String(item.name || '').toLowerCase();
    const desc = String(item.description || '').toLowerCase();
    return name.includes(q) || desc.includes(q);
  });
}

function renderBuiltins() {
  const box = document.getElementById('builtinList');
  const rows = filteredBuiltins();
  if (!builtins.length) {
    box.innerHTML = '<div class="tools-empty">没有内置工具</div>';
    return;
  }
  if (!rows.length) {
    box.innerHTML = '<div class="tools-empty">没有匹配的内置工具</div>';
    return;
  }
  box.innerHTML = rows.map(item => {
    const risk = riskLabel(item.risk_level);
    const open = expandedBuiltin === item.name;
    const tags = Array.isArray(item.capability_tags) ? item.capability_tags : [];
    const bind = item.auto_bound
      ? '<span class="bind-tag bind-auto">默认启用</span>'
      : '<span class="bind-tag bind-manual">需手动勾选</span>';
    const tagsHtml = tags.length
      ? `<div class="tool-tags">${tags.map(t => `<span class="tool-tag">${esc(t)}</span>`).join('')}</div>`
      : '';
    return `
    <div class="tool-row is-expandable${open ? ' is-open' : ''}" data-builtin="${esc(item.name)}">
      <svg class="tool-chevron" viewBox="0 0 16 16" aria-hidden="true"><path fill="currentColor" d="M6 3l5 5-5 5z"/></svg>
      <div class="tool-row-main">
        <div class="tool-row-title">
          ${esc(item.name)}
          <span class="risk-badge ${risk.cls}">${risk.text}</span>
          ${bind}
        </div>
        <div class="tool-row-desc">${esc(item.description || '')}</div>
        <div class="tool-row-detail">
          ${esc(item.description || '暂无说明')}
          ${tagsHtml}
        </div>
      </div>
    </div>`;
  }).join('');
}

function blankParam() {
  return { key: '', source: 'llm', type: 'string', required: true, description: '', value: '' };
}

function renderParams(params) {
  const box = document.getElementById('paramList');
  const rows = params && params.length ? params : [blankParam()];
  box.innerHTML = rows.map(param => paramCard(param)).join('');
}

function paramCard(param) {
  const source = param.source === 'fixed' ? 'fixed' : 'llm';
  const type = param.type || 'string';
  const types = ['string', 'integer', 'number', 'boolean', 'array'].map(item => (
    `<option value="${item}" ${item === type ? 'selected' : ''}>${item}</option>`
  )).join('');
  const valuePlaceholder = type === 'array' ? '逗号分隔，如 a,b' : '固定值';
  return `
    <div class="param-card" data-source="${source}">
      <div class="param-cell-key">
        <div class="param-field-label">参数名</div>
        <input type="text" class="p-key" placeholder="参数名" value="${esc(param.key)}">
      </div>
      <div class="param-cell-source">
        <div class="param-field-label">来源</div>
        <select class="p-source">
          <option value="llm" ${source === 'llm' ? 'selected' : ''}>模型填写</option>
          <option value="fixed" ${source === 'fixed' ? 'selected' : ''}>固定值</option>
        </select>
      </div>
      <div class="param-cell-type">
        <div class="param-field-label">类型</div>
        <select class="p-type">${types}</select>
      </div>
      <div class="param-detail">
        <div class="param-field-label">说明 / 固定值</div>
        <input type="text" class="p-desc llm-only" placeholder="写明含义；有取值范围或枚举请列出" title="写明含义；有取值范围或枚举请列出。模型可见" value="${esc(param.description || '')}" ${source === 'fixed' ? 'hidden' : ''}>
        <input type="text" class="p-value fixed-only" placeholder="${valuePlaceholder}" value="${esc(param.value || '')}" ${source === 'llm' ? 'hidden' : ''}>
      </div>
      <label class="check-label llm-only" ${source === 'fixed' ? 'hidden' : ''}>
        <input type="checkbox" class="p-required" ${param.required ? 'checked' : ''}>必填
      </label>
      <button class="btn btn-danger btn-sm" type="button" data-remove="1">删除</button>
    </div>
  `;
}

function addParam() {
  document.getElementById('paramList').insertAdjacentHTML('beforeend', paramCard(blankParam()));
}

function readParams() {
  return Array.from(document.querySelectorAll('#paramList .param-card')).map(card => ({
    key: card.querySelector('.p-key').value.trim(),
    source: card.querySelector('.p-source').value,
    type: card.querySelector('.p-type').value,
    required: card.querySelector('.p-required').checked,
    description: card.querySelector('.p-desc').value.trim(),
    value: card.querySelector('.p-value').value,
  }));
}

function setTestResult(text, state) {
  const target = document.getElementById('testResult');
  if (!target) return;
  target.textContent = text || '';
  target.classList.remove('is-ok', 'is-fail', 'is-pending');
  if (state) target.classList.add(`is-${state}`);
}

function openModal(id) {
  const overlay = document.getElementById('modalOverlay');
  setTestResult('', '');
  if (!id) {
    document.getElementById('modalTitle').textContent = '新建检索';
    document.getElementById('editId').value = '';
    document.getElementById('displayName').value = '';
    document.getElementById('toolName').value = '';
    document.getElementById('description').value = '';
    document.getElementById('baseUrl').value = 'http://127.0.0.1:8100';
    const defaults = templateDefaults && templateDefaults.defaults;
    document.getElementById('path').value = (defaults && defaults.path) || '/retrieve';
    document.getElementById('timeout').value = (defaults && defaults.timeout_seconds) || 90;
    renderParams((defaults && defaults.params) || []);
  } else {
    const item = instances.find(row => row.id === id);
    if (!item) return;
    document.getElementById('modalTitle').textContent = '编辑检索';
    document.getElementById('editId').value = item.id;
    document.getElementById('displayName').value = item.display_name;
    document.getElementById('toolName').value = item.tool_name;
    document.getElementById('description').value = item.description || '';
    document.getElementById('baseUrl').value = item.base_url;
    document.getElementById('path').value = item.path || '/retrieve';
    document.getElementById('timeout').value = item.timeout_seconds || 90;
    renderParams(item.params || []);
  }
  overlay.classList.add('open');
  requestAnimationFrame(() => {
    const input = document.getElementById('displayName');
    if (input) input.focus();
  });
}

function closeModal() {
  document.getElementById('modalOverlay').classList.remove('open');
}

function payloadFromForm() {
  return {
    display_name: document.getElementById('displayName').value.trim(),
    tool_name: document.getElementById('toolName').value.trim(),
    description: document.getElementById('description').value.trim(),
    base_url: document.getElementById('baseUrl').value.trim(),
    path: document.getElementById('path').value.trim() || '/retrieve',
    timeout_seconds: Number(document.getElementById('timeout').value || 90),
    params: readParams(),
  };
}

async function saveInstance() {
  const id = document.getElementById('editId').value;
  const res = await fetch(id ? `/api/tools/instances/${id}` : '/api/tools/instances', {
    method: id ? 'PUT' : 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payloadFromForm()),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    showToast(errorText(data), 'fail');
    return;
  }
  closeModal();
  showToast(id ? '已保存' : '已创建', 'ok');
  await loadAll();
}

async function testConnection(baseUrl, button) {
  const url = baseUrl || document.getElementById('baseUrl').value.trim();
  const fromModal = !baseUrl;
  const btn = button || (fromModal ? document.getElementById('modalTestBtn') : null);
  const prevLabel = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = '测试中…';
  }
  if (fromModal) setTestResult('正在连接…', 'pending');

  try {
    const res = await fetch('/api/tools/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ base_url: url }),
    });
    const data = await res.json().catch(() => ({}));
    let text = '连接失败';
    let ok = false;
    if (data.ok) {
      ok = true;
      text = `连接成功（${data.status_code}）${data.body ? ' ' + data.body : ''}`;
    } else if (data.error) {
      text = data.error;
    } else if (data.status_code) {
      text = `服务返回 ${data.status_code}${data.body ? ' ' + data.body : ''}`;
    }
    if (fromModal) {
      setTestResult(text, ok ? 'ok' : 'fail');
    } else {
      showToast(text, ok ? 'ok' : 'fail');
    }
  } catch (err) {
    const text = err && err.message ? err.message : '连接失败';
    if (fromModal) setTestResult(text, 'fail');
    else showToast(text, 'fail');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevLabel || '测试';
    }
  }
}

async function deleteInstance(id) {
  const item = instances.find(row => row.id === id);
  const name = item ? item.display_name : id;
  if (!confirm(`删除「${name}」？已勾选它的 Agent 在下次保存时会去掉这个工具。`)) return;
  const res = await fetch(`/api/tools/instances/${id}`, { method: 'DELETE' });
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    showToast(errorText(data), 'fail');
    return;
  }
  showToast('已删除', 'ok');
  await loadAll();
}

document.getElementById('paramList').addEventListener('change', event => {
  const card = event.target.closest('.param-card');
  if (!card) return;
  const sourceSelect = event.target.closest('.p-source');
  if (sourceSelect) {
    const fixed = sourceSelect.value === 'fixed';
    card.dataset.source = sourceSelect.value;
    card.querySelectorAll('.llm-only').forEach(el => { el.hidden = fixed; });
    card.querySelectorAll('.fixed-only').forEach(el => { el.hidden = !fixed; });
  }
  if (event.target.closest('.p-type') || sourceSelect) {
    const valueInput = card.querySelector('.p-value');
    valueInput.placeholder = card.querySelector('.p-type').value === 'array' ? '逗号分隔，如 a,b' : '固定值';
  }
});

document.getElementById('paramList').addEventListener('click', event => {
  const button = event.target.closest('[data-remove]');
  if (!button) return;
  const cards = document.querySelectorAll('#paramList .param-card');
  if (cards.length <= 1) {
    showToast('至少保留一个请求参数', 'fail');
    return;
  }
  button.closest('.param-card').remove();
});

document.getElementById('instanceList').addEventListener('click', event => {
  const edit = event.target.closest('[data-edit]');
  if (edit) {
    openModal(edit.dataset.edit);
    return;
  }
  const remove = event.target.closest('[data-delete]');
  if (remove) {
    deleteInstance(remove.dataset.delete);
    return;
  }
  const test = event.target.closest('[data-test]');
  if (test) {
    const item = instances.find(row => row.id === test.dataset.test);
    if (item) testConnection(item.base_url, test);
  }
});

document.getElementById('builtinList').addEventListener('click', event => {
  const row = event.target.closest('[data-builtin]');
  if (!row) return;
  const name = row.dataset.builtin;
  expandedBuiltin = expandedBuiltin === name ? null : name;
  renderBuiltins();
});

document.getElementById('builtinFilter').addEventListener('input', event => {
  builtinFilter = event.target.value || '';
  renderBuiltins();
});

document.getElementById('toolsRetry').addEventListener('click', () => {
  loadAll();
});

document.getElementById('modalOverlay').addEventListener('click', event => {
  if (event.target.id === 'modalOverlay') closeModal();
});

document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  const overlay = document.getElementById('modalOverlay');
  if (overlay && overlay.classList.contains('open')) closeModal();
});

loadAll();
