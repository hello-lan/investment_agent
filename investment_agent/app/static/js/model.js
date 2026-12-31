const BADGE = {
  anthropic: '<span class="badge badge-anthropic">Claude</span>',
  deepseek: '<span class="badge badge-deepseek">DeepSeek</span>',
  qwen: '<span class="badge badge-qwen">Qwen</span>',
  openai_compat: '<span class="badge badge-openai">OpenAI 兼容</span>',
};

let modelList = [];
let defaultModelId = '';
let utilityModelId = '';

function esc(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }

function formatTestModelError(model, data) {
  const lines = [
    `模型：${model.name || model.id}`,
    `Provider：${model.type}`,
    `主错误：${data.error || '未知错误'}`,
  ];
  if (data.root_error && data.root_error !== data.error) lines.push(`根因：${data.root_error}`);
  if (data.hint) lines.push(`建议：${data.hint}`);
  if (data.detail) lines.push('', `错误链：\n${data.detail}`);
  return lines.join('\n');
}

async function loadAll() {
  const models = await fetch('/api/settings/models').then(r => r.json());
  modelList = models.list || [];
  defaultModelId = models.default || '';
  utilityModelId = models.utility || '';

  renderModelList();
}

function renderModelList() {
  const container = document.getElementById('modelListContainer');
  if (!modelList.length) {
    container.innerHTML = '<div style="text-align:center;color:#999;padding:20px;font-size:13px;">暂无模型，点击右上角添加</div>';
    return;
  }
  container.innerHTML = modelList.map(m => `
    <div class="model-item ${m.id === defaultModelId ? 'is-default' : ''}">
      ${BADGE[m.type] || BADGE.openai_compat}
      <div class="model-info">
        <div class="model-name">
          ${esc(m.name)}
          ${m.id === defaultModelId ? '<span class="default-tag">默认</span>' : ''}
          ${m.id === utilityModelId ? '<span class="utility-tag">辅助</span>' : ''}
        </div>
        <div class="model-meta">
          ${m.base_url ? esc(m.base_url) + ' · ' : ''}model: ${esc(m.model)}
          ${m.input_price != null || m.output_price != null
            ? ' · 价格: ' + (m.currency === 'CNY' ? '¥' : '$') + (m.input_price != null ? m.input_price : '?') + ' / ' + (m.currency === 'CNY' ? '¥' : '$') + (m.output_price != null ? m.output_price : '?') + ' /M'
            : ''}
          ${(m.type === 'anthropic' && (m.cache_read_price != null || m.cache_creation_price != null))
            ? ' · 缓存: ' + (m.currency === 'CNY' ? '¥' : '$') + (m.cache_read_price != null ? m.cache_read_price : '?') + ' / ' + (m.currency === 'CNY' ? '¥' : '$') + (m.cache_creation_price != null ? m.cache_creation_price : '?') + ' /M'
            : ''}
          ${(m.type === 'deepseek' || m.type === 'qwen') && m.cache_read_price != null
            ? ' · 缓存命中: ' + (m.currency === 'CNY' ? '¥' : '$') + m.cache_read_price + ' /M'
            : ''}
          ${m.enable_cache !== false ? ' · 🗜️缓存' : ''}
          ${m.supports_thinking ? (m.enable_thinking !== false ? ' · 💭思考默认开' : ' · 💭思考默认关') : ''}
        </div>
      </div>
      <div class="model-actions">
        <label class="utility-switch" title="用于会话标题、内容压缩、财报解析等平台辅助任务">
          <input type="checkbox" ${m.id === utilityModelId ? 'checked' : ''} onchange="setUtility('${esc(m.id)}', this)">
          <span class="utility-slider"></span>
          <span class="utility-switch-label">辅助</span>
        </label>
        ${m.id !== defaultModelId ? `<button class="btn btn-ghost btn-sm" onclick="setDefault('${esc(m.id)}')">设为默认</button>` : ''}
        <button class="btn btn-test btn-sm" onclick="testModel('${esc(m.id)}')">测试</button>
        <button class="btn btn-ghost btn-sm" onclick="openModal('${esc(m.id)}')">编辑</button>
        <button class="btn btn-danger btn-sm" onclick="deleteModel('${esc(m.id)}')">删除</button>
      </div>
    </div>
  `).join('');
}

async function setDefault(id) {
  await fetch('/api/settings/models/default', {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({model_id: id}),
  });
  defaultModelId = id;
  renderModelList();
}

async function setUtility(id, input) {
  if (id === utilityModelId) {
    input.checked = true;
    return;
  }
  input.disabled = true;
  try {
    const res = await fetch('/api/settings/models/utility', {
      method: 'PUT',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({model_id: id}),
    });
    if (!res.ok) {
      input.checked = false;
      const data = await res.json().catch(() => ({}));
      alert(data.detail || '设置辅助模型失败');
      return;
    }
    utilityModelId = id;
    renderModelList();
  } catch (e) {
    input.checked = false;
    alert('设置辅助模型失败');
  } finally {
    input.disabled = false;
  }
}

function openModal(id) {
  const m = id ? modelList.find(x => x.id === id) : null;
  document.getElementById('modalTitle').textContent = m ? '编辑模型' : '添加模型';
  document.getElementById('mEditId').value = m?.id || '';
  document.getElementById('mId').value = m?.id || '';
  document.getElementById('mId').disabled = !!m;
  document.getElementById('mName').value = m?.name || '';
  document.getElementById('mType').value = m?.type || 'openai_compat';
  document.getElementById('mModel').value = m?.model || '';
  document.getElementById('mKey').value = '';
  document.getElementById('mKey').placeholder = m?.api_key ? '已设置（输入新值覆盖）' : 'sk-...';
  document.getElementById('mBaseUrl').value = m?.base_url || '';
  document.getElementById('mInputPrice').value = m?.input_price != null ? m.input_price : '';
  document.getElementById('mOutputPrice').value = m?.output_price != null ? m.output_price : '';
  document.getElementById('mCacheReadPrice').value = m?.cache_read_price != null ? m.cache_read_price : '';
  document.getElementById('mCacheCreationPrice').value = m?.cache_creation_price != null ? m.cache_creation_price : '';
  document.getElementById('mEnableCache').checked = m?.enable_cache !== false;  // 默认true
  const supportsThinking = m
    ? !!m.supports_thinking
    : (document.getElementById('mType').value === 'deepseek');
  document.getElementById('mSupportsThinking').checked = supportsThinking;
  document.getElementById('mEnableThinking').checked = m?.enable_thinking !== false;
  document.getElementById('mReasoningEffort').value = m?.reasoning_effort || '';
  var cur = m?.currency || 'CNY';
  document.querySelector('input[name=mCurrency][value=' + cur + ']').checked = true;
  toggleBaseUrl();
  toggleCacheTip();
  togglePricingFields();
  toggleThinkingDefaults();
  document.getElementById('modalOverlay').classList.add('open');
}

function toggleThinkingDefaults() {
  const supports = document.getElementById('mSupportsThinking').checked;
  const defaults = document.getElementById('thinkingDefaults');
  if (defaults) defaults.style.display = supports ? '' : 'none';
}

function onProviderTypeChange() {
  // 新建模型时切换到 deepseek 建议默认勾选支持 Think Mode
  const editId = document.getElementById('mEditId').value;
  if (!editId && document.getElementById('mType').value === 'deepseek') {
    document.getElementById('mSupportsThinking').checked = true;
    document.getElementById('mEnableThinking').checked = true;
  }
  toggleThinkingDefaults();
}

function closeModal() {
  document.getElementById('modalOverlay').classList.remove('open');
}

function toggleBaseUrl() {
  const type = document.getElementById('mType').value;
  document.getElementById('baseUrlRow').classList.toggle('hidden', type === 'anthropic');
}

async function saveModel() {
  const editId = document.getElementById('mEditId').value;
  const inputPriceVal = document.getElementById('mInputPrice').value.trim();
  const outputPriceVal = document.getElementById('mOutputPrice').value.trim();
  const cacheReadPriceVal = document.getElementById('mCacheReadPrice').value.trim();
  const cacheCreationPriceVal = document.getElementById('mCacheCreationPrice').value.trim();
  const body = {
    id: document.getElementById('mId').value.trim(),
    name: document.getElementById('mName').value.trim(),
    type: document.getElementById('mType').value,
    model: document.getElementById('mModel').value.trim(),
    api_key: document.getElementById('mKey').value || '***',
    base_url: document.getElementById('mBaseUrl').value.trim(),
    input_price: inputPriceVal !== '' ? parseFloat(inputPriceVal) : null,
    output_price: outputPriceVal !== '' ? parseFloat(outputPriceVal) : null,
    cache_read_price: cacheReadPriceVal !== '' ? parseFloat(cacheReadPriceVal) : null,
    cache_creation_price: cacheCreationPriceVal !== '' ? parseFloat(cacheCreationPriceVal) : null,
    enable_cache: document.getElementById('mEnableCache').checked,
    currency: document.querySelector('input[name=mCurrency]:checked').value,
    supports_thinking: document.getElementById('mSupportsThinking').checked,
    enable_thinking: document.getElementById('mEnableThinking').checked,
    reasoning_effort: document.getElementById('mReasoningEffort').value || null,
  };
  if (!body.name || !body.model) { alert('请填写名称和模型名'); return; }

  let res;
  if (editId) {
    res = await fetch(`/api/settings/models/${editId}`, {
      method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
  } else {
    res = await fetch('/api/settings/models', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
  }
  const data = await res.json();
  if (data.error) { alert(data.error); return; }
  closeModal();
  loadAll();
}

async function deleteModel(id) {
  if (!confirm('确认删除该模型？')) return;
  await fetch(`/api/settings/models/${id}`, {method: 'DELETE'});
  loadAll();
}

async function testModel(id) {
  const m = modelList.find(x => x.id === id);
  if (!m) return;
  const btn = event.target;
  btn.textContent = '测试中...'; btn.disabled = true;
  try {
    const res = await fetch('/api/settings/models/test', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({model_id: id}),
    });
    const data = await res.json();
    btn.textContent = data.ok ? '✓ 连通' : '✗ 失败';
    btn.style.background = data.ok ? '#e8f5e9' : '#ffebee';
    btn.style.color = data.ok ? '#2e7d32' : '#c62828';
    if (!data.ok) {
      alert(formatTestModelError(m, data));
    }
  } catch(e) {
    btn.textContent = '✗ 失败';
    alert(`模型：${m.name || m.id}\n主错误：${e?.message || '请求失败'}\n建议：请检查服务端日志或稍后重试。`);
  }
  setTimeout(() => { btn.textContent = '测试'; btn.disabled = false; btn.style = ''; }, 3000);
}

window.addEventListener('DOMContentLoaded', loadAll);
