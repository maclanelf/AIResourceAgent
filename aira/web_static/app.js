const $ = (selector) => document.querySelector(selector);
const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const toast = (text) => { const element = $('#toast'); element.textContent = text; element.classList.add('show'); clearTimeout(toast.timer); toast.timer = setTimeout(() => element.classList.remove('show'), 2800); };
async function api(url, options = {}) {
  const response = await fetch(url, {headers: {'Content-Type':'application/json'}, ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `请求失败 (${response.status})`);
  return data;
}
document.querySelectorAll('.tab').forEach((button) => button.addEventListener('click', () => {
  document.querySelectorAll('.tab,.view').forEach((node) => node.classList.remove('active'));
  button.classList.add('active'); $(`#view-${button.dataset.view}`).classList.add('active');
  if (button.dataset.view === 'config') loadConfig();
  if (button.dataset.view === 'resources') loadResources();
}));
let logCursor = 0;
async function refreshStatus() {
  try {
    const status = await api('/api/status');
    $('#model').textContent = `模型: ${status.model || '未设置模型'}`;
    $('#system-status').textContent = `${status.api_configured ? '已配置 API Key' : '未配置 API Key'} · ${status.sevenzip} · v${status.version}`;
    $('#version').textContent = `· v${status.version}`;
    $('#monitor-state').textContent = status.running ? '监控中' : '已停止';
    $('#monitor-state').style.color = status.running ? '#15966a' : '';
    $('#detected').textContent = status.detected;
    $('#dir-count').textContent = status.watch_dirs.length;
    $('#watch-count').textContent = status.watch_dirs.length ? status.watch_dirs.join(' · ') : '尚未配置监控目录';
    $('#toggle').textContent = status.running ? '停止监控' : '开始监控';
    const indicator = $('.live-indicator');
    indicator.classList.toggle('running', status.running);
    indicator.classList.toggle('busy', Boolean(status.extracting));
    indicator.classList.toggle('stopped', !status.running);
  } catch (error) { $('#system-status').textContent = error.message; }
}
async function refreshLogs() {
  try {
    const result = await api(`/api/logs?after=${logCursor}`);
    const target = $('#logs');
    for (const item of result.logs) {
      const line = document.createElement('div'); line.className = 'log-line';
      line.innerHTML = `<span class="log-time">[${escapeHtml(item.time)}]</span> <span class="log-level" data-level="${escapeHtml(item.level)}">[${escapeHtml(item.level)}]</span> ${escapeHtml(item.message)}`;
      target.append(line);
    }
    logCursor = result.next;
    if (!target.children.length) target.innerHTML = '<div class="empty">等待运行日志...</div>';
    else if (result.logs.length) { target.querySelector('.empty')?.remove(); target.scrollTop = target.scrollHeight; }
  } catch (_) { /* Service may still be starting. */ }
}
$('#toggle').addEventListener('click', async () => {
  try { await api($('#toggle').textContent === '开始监控' ? '/api/monitor/start' : '/api/monitor/stop', {method:'POST'}); await refreshStatus(); }
  catch (error) { toast(error.message); }
});
$('#scan').addEventListener('click', async () => { try { await api('/api/monitor/scan', {method:'POST'}); toast('已开始扫描现有文件'); } catch (error) { toast(error.message); } });

const sections = [
  {title:'大模型', fields:[['OPENAI_API_KEY','API Key','password'],['OPENAI_BASE_URL','Base URL'],['MODEL','模型名称','model'],['LLM_TIMEOUT','请求超时秒数','number'],['LLM_MAX_RETRIES','最大重试次数','number']]},
  {title:'监控设置', fields:[['WATCH_DIRS','监控目录（每行一个）','textarea'],['WATCH_STABLE_SECONDS','文件稳定秒数','number'],['WATCH_EXCLUDE_KEYWORDS','排除关键字（每行一个）','textarea']]},
  {title:'启动与清理', fields:[['AUTO_MONITOR','启动后自动开始监控','checkbox'],['RECYCLE_EXTRACTED_SOURCES','解压成功后回收源压缩包','checkbox'],['AUTO_CLEAN_JUNK','自动清理杂乱资源','checkbox'],['JUNK_FILE_SIZE_KB','杂乱文件大小阈值（KB）','number']]},
  {title:'密码本与 7-Zip', fields:[['PASSWORD_BOOK_PATH','密码本路径'],['SEVEN_ZIP_PATH','7z 可执行文件']]},
  {title:'解压信息接口（GET）', fields:[['UNPACK_INFO_API_URL','接口地址'],['UNPACK_INFO_API_TIMEOUT','超时秒数','number'],['UNPACK_INFO_API_AUTO','自动使用接口密码','checkbox']]},
  {title:'WebDAV（上传 Agent）', fields:[['WEBDAV_URL','WebDAV 地址'],['WEBDAV_USERNAME','用户名'],['WEBDAV_PASSWORD','密码','password'],['WEBDAV_ROOT','远端根目录'],['WEBDAV_VERIFY_SSL','校验 SSL 证书','checkbox'],['WEBDAV_TIMEOUT','超时秒数','number'],['WEBDAV_MAX_WORKERS','并发上传数','number'],['WEBDAV_SKIP_EXISTING','跳过同大小文件','checkbox']]},
];
function renderConfig(values) {
  $('#config-sections').innerHTML = sections.map((section) => `<section class="config-group"><h2>${escapeHtml(section.title)}</h2><div class="field-grid">${section.fields.map(([key,label,type='text']) => {
    const full = type === 'textarea' ? ' full' : '';
    if (type === 'checkbox') return `<div class="field check-field"><input id="field-${key}" data-key="${key}" type="checkbox" ${values[key] ? 'checked' : ''}><label for="field-${key}">${escapeHtml(label)}</label></div>`;
    const value = escapeHtml(values[key] ?? '');
    if (type === 'model') return `<div class="field${full}"><label for="field-${key}">${escapeHtml(label)}</label><div class="model-control"><select id="model-select">${modelOptions.map((item) => `<option value="${escapeHtml(item)}" ${item === values[key] ? 'selected' : ''}>${escapeHtml(item)}</option>`).join('')}${values[key] && !modelOptions.includes(values[key]) ? `<option value="${value}" selected>${value}</option>` : ''}</select><input id="field-${key}" data-key="${key}" type="text" value="${value}" aria-label="自定义模型名称"><button class="button secondary" type="button" id="refresh-models">刷新模型</button></div><span class="muted">可从预设或历史模型选择，也可直接填写自定义模型。</span></div>`;
    return `<div class="field${full}"><label for="field-${key}">${escapeHtml(label)}</label>${type === 'textarea' ? `<textarea id="field-${key}" data-key="${key}">${value}</textarea>` : `<input id="field-${key}" data-key="${key}" type="${type}" value="${value}" ${type === 'number' ? 'step="any"' : ''}>`}</div>`;
  }).join('')}</div></section>`).join('');
}
async function loadConfig() {
  try { const data = await api('/api/config'); modelOptions = [...new Set([...(data.model_presets || []), ...(data.model_history || []), data.values.MODEL].filter(Boolean))]; renderConfig(data.values); $('#model-select').addEventListener('change', (event) => { $('#field-MODEL').value = event.target.value; }); $('#refresh-models').addEventListener('click', refreshModels); $('#env-file').textContent = data.env_file; $('#config-message').textContent = `配置文件: ${data.env_file}`; }
  catch (error) { toast(error.message); }
}
let modelOptions = [];
async function refreshModels() {
  const button = $('#refresh-models'); button.disabled = true; button.textContent = '获取中...';
  try {
    const result = await api('/api/models', {method:'POST', body:JSON.stringify({base_url:$('#field-OPENAI_BASE_URL').value, api_key:$('#field-OPENAI_API_KEY').value})});
    const selected = $('#field-MODEL').value;
    modelOptions = [...new Set([...result.models, ...modelOptions, selected].filter(Boolean))];
    const select = $('#model-select'); select.innerHTML = modelOptions.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join('');
    select.value = selected; toast(`已获取 ${result.models.length} 个模型`);
  } catch (error) { toast(error.message); }
  finally { button.disabled = false; button.textContent = '刷新模型'; }
}
$('#reload-config').addEventListener('click', loadConfig);
$('#config-form').addEventListener('submit', async (event) => {
  event.preventDefault(); const values = {};
  document.querySelectorAll('#config-sections [data-key]').forEach((field) => { values[field.dataset.key] = field.type === 'checkbox' ? field.checked : field.value; });
  try { await api('/api/config', {method:'PUT', body:JSON.stringify({values})}); toast('配置已保存'); $('#config-message').textContent = '配置已保存'; await refreshStatus(); }
  catch (error) { toast(error.message); $('#config-message').textContent = error.message; }
});

const resourcePageSize = 5;
const resourcePages = {all: 0, failed: 0};
let resourceFilter = 'all';
let resourceRows = [];
let resourceRequest = 0;
const resourceDetailPlaceholder = '<span class="muted">选择一条资源查看处理日志</span>';

function renderResources() {
  const rows = resourceFilter === 'failed' ? resourceRows.filter((row) => row.status === '失败') : resourceRows;
  const pageCount = Math.max(1, Math.ceil(rows.length / resourcePageSize));
  const page = Math.max(0, Math.min(resourcePages[resourceFilter], pageCount - 1));
  resourcePages[resourceFilter] = page;
  const start = page * resourcePageSize;
  const emptyMessage = resourceFilter === 'failed' ? '没有找到失败记录' : '没有找到资源记录';
  $('#resource-rows').innerHTML = rows.slice(start, start + resourcePageSize).map((row, index) => `<tr data-name="${escapeHtml(row.resource_name)}" data-directory="${escapeHtml(row.monitor_directory)}"><td class="resource-index">${start + index + 1}</td><td>${escapeHtml(row.monitor_directory)}</td><td>${escapeHtml(row.resource_name)}</td><td>${escapeHtml(row.status)}</td><td>${escapeHtml(row.updated_at)}</td></tr>`).join('') || `<tr><td colspan="5" class="muted">${emptyMessage}</td></tr>`;
  $('#resource-detail').innerHTML = resourceDetailPlaceholder;
  $('#resource-page').textContent = `第 ${page + 1} / ${pageCount} 页，共 ${rows.length} 条`;
  $('#resource-prev').disabled = page === 0;
  $('#resource-next').disabled = page === pageCount - 1;
}

async function loadResources(resetPages = false) {
  const request = ++resourceRequest;
  try {
    const rows = await api(`/api/resources?q=${encodeURIComponent($('#resource-query').value.trim())}`);
    if (request !== resourceRequest) return;
    resourceRows = rows;
    if (resetPages) resourcePages.all = resourcePages.failed = 0;
    renderResources();
  } catch (error) { if (request === resourceRequest) toast(error.message); }
}
document.querySelectorAll('[data-resource-filter]').forEach((button, _, buttons) => button.addEventListener('click', () => {
  if (resourceFilter === button.dataset.resourceFilter) return;
  resourceFilter = button.dataset.resourceFilter;
  buttons.forEach((item) => item.setAttribute('aria-pressed', String(item === button)));
  renderResources();
}));
$('#resource-prev').addEventListener('click', () => { resourcePages[resourceFilter]--; renderResources(); });
$('#resource-next').addEventListener('click', () => { resourcePages[resourceFilter]++; renderResources(); });
$('#resource-search').addEventListener('submit', (event) => { event.preventDefault(); loadResources(true); });
$('#resource-refresh').addEventListener('click', () => loadResources());
$('#resource-rows').addEventListener('click', async (event) => {
  const row = event.target.closest('tr[data-name]'); if (!row) return;
  document.querySelectorAll('#resource-rows tr').forEach((item) => item.classList.remove('selected')); row.classList.add('selected');
  $('#resource-detail').innerHTML = '<span class="muted">正在读取处理日志…</span>';
  try {
    const item = await api(`/api/resources/${encodeURIComponent(row.dataset.name)}?directory=${encodeURIComponent(row.dataset.directory)}`);
    if (!row.isConnected || !row.classList.contains('selected')) return;
    const history = Object.entries(item.history_log || {}).sort(([a],[b]) => b.localeCompare(a)).map(([date,text]) => `<section class="history-entry"><h3 class="history-date">${escapeHtml(date)}</h3><pre class="resource-log-text">${escapeHtml(text)}</pre></section>`).join('') || '<span class="muted">暂无历史记录</span>';
    $('#resource-detail').innerHTML = `<h3>${escapeHtml(item.monitor_directory)} / ${escapeHtml(item.resource_name)} · 本次解压日志</h3><pre class="resource-log-text current-resource-log">${escapeHtml(item.current_log || '暂无日志')}</pre><h3 class="history-heading">历史解压日志</h3>${history}`;
  } catch (error) {
    if (!row.isConnected || !row.classList.contains('selected')) return;
    $('#resource-detail').innerHTML = resourceDetailPlaceholder;
    toast(error.message);
  }
});

refreshStatus(); refreshLogs(); setInterval(refreshStatus, 2500); setInterval(refreshLogs, 1500);
