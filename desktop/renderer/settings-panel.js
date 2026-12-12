'use strict';
const EFFORT_LABELS = { off: '关闭', low: '低', medium: '中', high: '高', xhigh: '超高', max: '极致', none: '无', minimal: '极低' };
const PRESET_CONNECTION_FIELDS = ['provider', 'base_url', 'api_path', 'model'];
function presetMap() { return state.config.providers || {}; }
let editingPreset = null;
let connectionBeforeEdit = null;
let presetBaseline = '';
function renderPresetManager() {
  const container = $('preset-cards');
  if (!container) return;
  container.replaceChildren();
  const presets = presetMap();
  const names = Object.keys(presets);
  if (!names.length) {
    container.append(element('p', 'preset-empty', '保存常用的模型和端点，之后可以一键切换。预设不包含 API 密钥。'));
    return;
  }
  for (const name of names) container.append(buildPresetCard(name, presets[name]));
}
function buildPresetCard(name, profile) {
  const active = state.config.active_provider === name;
  const card = element('div', 'preset-card' + (active ? ' active' : ''));
  card.dataset.preset = name;
  const head = element('div', 'preset-card-head');
  const title = element('span', 'preset-card-name', profile.label || name);
  title.title = title.textContent;
  head.append(title);
  if (active) head.append(element('span', 'preset-card-badge', '使用中'));
  card.append(head);
  function addLine(className, text) {
    const line = element('div', className, text);
    line.title = text;
    card.append(line);
  }
  if (profile.model && profile.model !== title.textContent) addLine('preset-card-model', profile.model);
  addLine('preset-card-url', profile.base_url);
  const efforts = profile.supported_efforts || [];
  if (efforts.length) addLine('preset-card-tags', efforts.map(e => EFFORT_LABELS[e] || e).join(' / '));
  const actions = element('div', 'preset-card-actions');
  if (!active) {
    const activateBtn = element('button', 'preset-btn', '启用');
    activateBtn.type = 'button';
    activateBtn.addEventListener('click', () => activatePreset(name));
    actions.append(activateBtn);
  }
  const editBtn = element('button', 'preset-btn', '编辑');
  editBtn.type = 'button';
  editBtn.addEventListener('click', () => editPreset(name));
  actions.append(editBtn);
  const deleteBtn = element('button', 'preset-btn danger', '删除');
  deleteBtn.type = 'button';
  deleteBtn.addEventListener('click', () => deletePreset(name));
  actions.append(deleteBtn);
  card.append(actions);
  return card;
}
function readConnectionForm() {
  const form = $('settings-form').elements;
  return Object.fromEntries(PRESET_CONNECTION_FIELDS.map(name => [name, form.namedItem(name).value.trim()]));
}
function fillConnectionForm(profile) {
  const form = $('settings-form').elements;
  for (const name of PRESET_CONNECTION_FIELDS) form.namedItem(name).value = profile[name] ?? (name === 'provider' ? 'openai' : '');
  updateThinkingSettings();
}
function restoreSavedConnection() {
  const form = $('settings-form').elements;
  for (const name of ['thinking_mode', 'reasoning_effort']) form.namedItem(name).value = state.config[name];
  fillConnectionForm(state.config);
}
function resetKeyField() {
  resetModelTools();
  const form = $('settings-form').elements;
  form.namedItem('api_key').value = '';
  form.namedItem('api_key').disabled = false;
  const clear = form.namedItem('clear_api_key');
  clear.checked = false;
  clear.labels[0].hidden = !state.config.has_api_key && !state.settings_warning;
  $('key-state').textContent = state.settings_warning ? '未解锁 · 请替换或清除密钥' : state.config.has_api_key ? '已加密保存 · 留空保留' : '尚未保存';
}
function presetDraft() {
  return JSON.stringify([readConnectionForm(), $('preset-label').value, collectPresetEfforts()]);
}
function hasPresetChanges() {
  return editingPreset !== null && presetDraft() !== presetBaseline;
}
function setPresetEditor(name, efforts = []) {
  const editing = name !== null;
  const form = $('settings-form');
  if (!editing) connectionBeforeEdit = null;
  else if (editingPreset === null) connectionBeforeEdit = readConnectionForm();
  editingPreset = name;
  // Keep the ordinary connection's secret in its own disabled field, never in a preset draft.
  const clear = form.elements.clear_api_key;
  clear.disabled = editing;
  form.elements.api_key.disabled = editing || clear.checked;
  form.elements.api_key.closest('.wide').hidden = editing;
  form.querySelector('.connection-reasoning').hidden = editing;
  form.querySelector('.model-probe-tools').hidden = editing;
  for (const id of ['connection-state', 'deepseek-preset', 'preset-cards']) $(id).hidden = editing;
  if (name) fillConnectionForm(presetMap()[name]);
  $('preset-label').value = name && presetMap()[name]?.label !== presetMap()[name]?.model ? presetMap()[name]?.label || '' : '';
  $('preset-efforts').hidden = name === null;
  $('preset-heading').textContent = name === null ? '模型预设' : name ? '编辑预设' : '添加预设';
  $('settings-save-hint').textContent = name === null
    ? '连接与运行配置保存在本机'
    : '仅保存连接参数和支持的思考强度。启用预设后再填写密钥。';
  $('preset-add').textContent = name === null ? '＋ 添加预设' : '退出编辑';
  $('preset-save-current').hidden = name !== null;
  $('save-settings').textContent = name === null ? '保存设置' : '保存预设';
  $('save-settings').formNoValidate = editing; // Unrelated draft fields may be temporarily invalid.
  for (const box of $('preset-efforts').querySelectorAll('input[type=checkbox]')) box.checked = efforts.includes(box.value);
  presetBaseline = editing ? presetDraft() : '';
}
function exitPresetEditor(previous = state.config) {
  if (editingPreset === null) return;
  const draft = connectionBeforeEdit;
  setPresetEditor(null);
  // Editing the active preset may also update the live connection. Keep any
  // pre-existing connection edits together, including the endpoint of a draft key.
  const form = $('settings-form').elements;
  const changed = PRESET_CONNECTION_FIELDS.some(key => draft[key] !== previous[key]);
  for (const key of ['thinking_mode', 'reasoning_effort']) {
    if (form[key].value === previous[key]) form[key].value = state.config[key];
  }
  fillConnectionForm(changed || form.api_key.value || form.clear_api_key.checked ? draft : state.config);
  if (previous.base_url !== state.config.base_url) {
    form.clear_api_key.labels[0].hidden = !state.config.has_api_key && !state.settings_warning;
    if (!state.config.has_api_key && form.clear_api_key.checked) resetKeyField();
  }
  if (PRESET_CONNECTION_FIELDS.some(key => previous[key] !== state.config[key])) resetModelTools();
  settingsFields.resetConnection();
}
async function configurePresets(patch) {
  if (busy) return null;
  $('settings-error').hidden = true;
  return perform(() => api.request('configure', patch), { settings: true });
}
async function activatePreset(name) {
  const result = await configurePresets({ active_provider: name });
  if (!result) return;
  restoreSavedConnection();
  resetKeyField();
  setPresetEditor(null);
  settingsFields.resetConnection();
  toast(`已启用「${presetMap()[name].label || name}」`);
  renderPresetManager();
}
function editPreset(name) {
  if (busy) return;
  const profile = presetMap()[name];
  setPresetEditor(name, profile.supported_efforts);
  $('settings-form').elements.namedItem('model').focus();
}
async function deletePreset(name) {
  const providers = { ...presetMap() };
  const label = providers[name].label || name;
  delete providers[name];
  const result = await configurePresets({ providers });
  if (!result) return;
  toast(`已删除预设「${label}」`);
  renderPresetManager();
}
function collectPresetEfforts() {
  return [...$('preset-efforts').querySelectorAll('input[type=checkbox]:checked')].map(box => box.value);
}
async function saveCurrentAsPreset() {
  const base = readConnectionForm();
  if (!base.model || !base.base_url) { toast('请先填写模型名称与端点地址'); return; }
  const providers = { ...presetMap() };
  const baseName = (base.model.split('/').pop() || 'model').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'model';
  let name = editingPreset || baseName, index = 2;
  while (Object.hasOwn(providers, name) && name !== editingPreset) name = `${baseName}-${index++}`;
  const previous = Object.hasOwn(providers, name) ? providers[name] : {};
  const label = editingPreset !== null ? $('preset-label').value.trim() || base.model : base.model;
  const supported_efforts = editingPreset === null
    ? presetMap()[state.config.active_provider]?.supported_efforts ?? []
    : collectPresetEfforts();
  providers[name] = { ...previous, ...base, label, supported_efforts };
  const previousConfig = state.config;
  const result = await configurePresets({ providers });
  if (!result) return;
  exitPresetEditor(previousConfig);
  toast(`已保存预设「${label}」`);
  renderPresetManager();
}
function initializePresetManager() {
  if (!$('preset-cards')) return;
  $('preset-add').addEventListener('click', () => {
    if (busy) return;
    if (editingPreset !== null) return exitPresetEditor();
    setPresetEditor('');
    $('settings-form').elements.namedItem('model').focus();
  });
  $('preset-save-current').addEventListener('click', saveCurrentAsPreset);
  $('settings-dialog').addEventListener('close', () => {
    if ($('settings-dialog').open) return;
    clearSettingsCredentials();
    setPresetEditor(null);
    if ($('settings-dialog').contains($('toast'))) $('toast').hidden = true;
  });
}
const systemTheme = matchMedia('(prefers-color-scheme: dark)');
function applyAppearance() {
  const choice = readLocal('theme','system');
  document.documentElement.dataset.theme = choice === 'system' ? (systemTheme.matches ? 'dark' : 'light') : choice;
  document.documentElement.dataset.reducedMotion = String(readLocal('reduce-motion',false));
  for (const button of document.querySelectorAll('[data-theme-choice]')) button.setAttribute('aria-pressed',String(button.dataset.themeChoice === choice));
  $('reduce-motion').checked = readLocal('reduce-motion',false);
  updateTerminalTheme();
}
function selectSettingsPage(name) {
  for (const button of document.querySelectorAll('[data-settings-page]')) {
    const selected = button.dataset.settingsPage === name;
    button.setAttribute('aria-selected',String(selected)); button.tabIndex = selected ? 0 : -1;
    $('settings-'+button.dataset.settingsPage).hidden = !selected;
  }
  document.querySelector('.settings-content').scrollTop = 0;
  $('settings-nav-'+name).scrollIntoView({block:'nearest'});
}
function updateThinkingSettings() {
  const form = $('settings-form'), anthropic = form.elements.provider.value === 'anthropic';
  const model = form.elements.model.value.split('/').pop();
  const deepseek = /^deepseek(?:-|$)/i.test(model) || /^https?:\/\/api\.deepseek\.com(?:[/:]|$)/i.test(form.elements.base_url.value);
  $('thinking-settings-fields').hidden = anthropic; $('thinking-budget-field').hidden = !anthropic;
  $('thinking-mode-label').textContent = deepseek ? '思考模式' : '推理方式';
  form.elements.thinking_mode.options[0].textContent = deepseek ? '关闭' : '跟随模型默认';
  form.elements.thinking_mode.options[1].textContent = deepseek ? '启用' : '指定思考强度';
  for (const option of form.elements.reasoning_effort.options) option.hidden = deepseek && !['low','high','max'].includes(option.value);
  form.elements.reasoning_effort.disabled = form.elements.thinking_mode.value !== 'enabled';
  $('thinking-settings-hint').textContent = anthropic ? '填 0 关闭思考。启用时至少 1024 token，且低于「上下文与运行」中的输出上限。' : deepseek ? '可选关闭、低、高或最高。强度越高，通常用时越长。' : '默认由模型决定。指定更高的思考强度通常会增加耗时和用量。';
}
function addSettingsIcons() {
  const paths = {
    models: 'M4 6h16M4 12h16M4 18h16M8 3v6M16 9v6M10 15v6',
    runtime: 'M5 3l14 9-14 9z M10 10v4',
    cache: 'M3 6c0-4 18-4 18 0s-18 4-18 0v12c0 4 18 4 18 0V6M3 12c0 4 18 4 18 0',
    memory: 'M9 3a4 4 0 0 0-4 4 4 4 0 0 0-1 7 5 5 0 0 0 8 6V4z M15 3a4 4 0 0 1 4 4 4 4 0 0 1 1 7 5 5 0 0 1-8 6V4z M5 8l3 2M19 8l-3 2M8 15l-3 2M16 15l3 2',
    web: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M3 12h18M12 3c-5 5-5 13 0 18 5-5 5-13 0-18',
    image: 'M3 4h18v16H3z M3 17l5-5 4 4 4-5 5 6M10 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0',
    security: 'M5 10h14v11H5z M8 10V7a4 4 0 1 1 8 0v3M12 14v3',
    connection: 'm12 3 9 5v9l-9 5-9-5V8z M3 8l9 5 9-5 M12 13v9 M7.5 5.5l9 5',
    context: 'M4 5h16v12H9l-5 4z M8 9h8 M8 13h5',
    tools: 'M12 2 4 5v6c0 5 4 9 8 11 4-2 8-6 8-11V5z M8.5 12l2.5 2.5 5-5',
    extensions: 'M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M17 14v6 M14 17h6',
    skills: 'M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
    appearance: 'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 3v18 M15 4v16 M18 6v12',
    advanced: 'M9 6l-6 6 6 6 M15 6l6 6-6 6',
  };
  for (const button of document.querySelectorAll('[data-settings-page]')) {
    const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    icon.setAttribute('viewBox', '0 0 24 24');
    icon.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(icon.namespaceURI, 'path');
    path.setAttribute('d', paths[button.dataset.settingsPage]);
    icon.append(path);
    button.prepend(icon);
  }
}
function initializeSettingsPanel() {
  settingsFields.init();
  addSettingsIcons();
  function searchSettings() {
    const query = $('settings-search').value.trim().toLowerCase(), list = $('settings-search-results');
    list.replaceChildren(); list.hidden = !query;
    if (!query) return;
    const candidates = [...document.querySelectorAll('[data-settings-page]')].map(button=>({title:button.textContent.trim(),page:button.dataset.settingsPage,field:null}));
    candidates.push(
      {page:'connection',title:'模型预设',field:$('preset-add'),key:'providers active_provider supported_efforts'},
      {page:'extensions',title:'自定义命令工具',field:$('custom-tool-add'),key:'interfaces.custom_tools'},
      {page:'appearance',title:'界面主题',field:document.querySelector('[data-theme-choice]'),key:'theme 浅色 深色'},
      {page:'tools',title:'自定义工程指引',field:$('engineering-guidance'),key:'use_builtin_system_prompt system_prompt'},
      {page:'advanced',title:'需要重启的改动',field:$('runtime-config'),key:'环境变量 .env 重启'},
    );
    for (const field of $('settings-form').querySelectorAll('.settings-page input,.settings-page textarea,.settings-page select')) {
      if (field.closest('[hidden]:not(.settings-page)') || !field.labels?.length) continue;
      const label = field.labels[0];
      if (label.classList.contains('visually-hidden')) continue;
      const title = label.cloneNode(true);
      for (const child of title.querySelectorAll('input,select,textarea,.field-hint,.optional')) child.remove();
      const key = field.dataset.runtimePath || field.name || field.id;
      const page = field.closest('.settings-page').id.slice(9);
      const hint = field.closest('.cfg-row')?.querySelector('.field-hint')?.textContent || label.querySelector('.field-hint')?.textContent || '';
      const aliases = settingsCatalog.aliases?.[key] || [];
      candidates.push({title:settingsFields.names[key] || title.textContent.trim(),page,field,key,hint,aliases:[].concat(aliases)});
    }
    const score = item => {
      const value = item.title.toLowerCase(), key = (item.key || '').toLowerCase();
      if (key === query) return 5;
      const names = [value, ...(item.aliases || []).map(alias => alias.toLowerCase())];
      if (names.includes(query)) return 4;
      if (key.startsWith(query) || names.some(name => name.startsWith(query))) return 3;
      if (key.includes(query) || names.some(name => name.includes(query))) return 2;
      return item.hint?.toLowerCase().includes(query) ? 1 : 0;
    };
    for (const item of candidates.filter(score).sort((a,b)=>score(b)-score(a)).slice(0,12)) {
      const button = element('button','settings-search-result',item.title); button.type='button';
      if (item.field) {
        const category = element('small', '', $('settings-nav-' + item.page).textContent.trim());
        category.setAttribute('aria-hidden', 'true');
        button.append(category);
      }
      button.addEventListener('click', () => {
        selectSettingsPage(item.page);
        list.hidden = true;
        $('settings-search').value = '';
        if (!item.field) return $('settings-nav-' + item.page).focus();
        const details = item.field.closest('details');
        if (details) details.open = true;
        const target = item.field.disabled ? item.field.labels?.[0] || item.field : item.field;
        if (target !== item.field) target.tabIndex = -1;
        target.focus();
        target.scrollIntoView({ block: 'center' });
      });
      list.append(button);
    }
    if (!list.childElementCount) list.append(element('p','field-hint','没有匹配的设置。'));
  }
  $('settings-search').addEventListener('input',searchSettings);
  $('settings-search').addEventListener('keydown', event => {
    if (event.isComposing) return;
    const list = $('settings-search-results');
    if (event.key === 'ArrowDown' || event.key === 'Enter') {
      event.preventDefault();
      if (list.hidden) searchSettings();
      const first = list.querySelector('button');
      if (event.key === 'Enter') first?.click();
      else first?.focus();
    } else if (event.key === 'Escape' && event.target.value) {
      event.preventDefault();
      event.stopPropagation();
      event.target.value = '';
      list.hidden = true;
    }
  });
  $('settings-search-results').addEventListener('keydown',event=>{if(!['ArrowDown','ArrowUp'].includes(event.key))return;event.preventDefault();const buttons=[...$('settings-search-results').querySelectorAll('button')],index=buttons.indexOf(document.activeElement);buttons[(index+(event.key==='ArrowDown'?1:-1)+buttons.length)%buttons.length]?.focus();});
  document.addEventListener('pointerdown',event=>{if(!document.querySelector('.settings-search-wrap').contains(event.target))$('settings-search-results').hidden=true;});
  for (const name of ['provider','model','base_url','thinking_mode']) $('settings-form').elements.namedItem(name).addEventListener('change',updateThinkingSettings);
  for (const button of document.querySelectorAll('[data-settings-page]')) button.addEventListener('click', () => selectSettingsPage(button.dataset.settingsPage));
  document.querySelector('.settings-nav').addEventListener('keydown', event => {
    if (!['ArrowUp','ArrowDown','Home','End'].includes(event.key)) return;
    event.preventDefault(); const buttons = [...document.querySelectorAll('[data-settings-page]')];
    const current = buttons.indexOf(document.activeElement), next = event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length-1 : (current+(event.key === 'ArrowDown' ? 1 : -1)+buttons.length)%buttons.length;
    selectSettingsPage(buttons[next].dataset.settingsPage); buttons[next].focus();
  });
  for (const button of document.querySelectorAll('[data-theme-choice]')) button.addEventListener('click', () => { writeLocal('theme',button.dataset.themeChoice); applyAppearance(); });
  $('reduce-motion').addEventListener('change', () => { writeLocal('reduce-motion',$('reduce-motion').checked); applyAppearance(); });
  systemTheme.addEventListener('change',applyAppearance);
  initializePresetManager();
  // Invalid required controls can belong to a different settings category.
  $('settings-form').addEventListener('invalid', event => {
    const page = event.target.closest('.settings-page');
    if (page) selectSettingsPage(page.id.slice('settings-'.length));
    const group = event.target.closest('details');
    if (group) group.open = true;
  },true);
  applyAppearance();
}
