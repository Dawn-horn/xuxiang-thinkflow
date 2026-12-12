const { app, BrowserWindow, ipcMain, dialog, safeStorage, Menu, clipboard } = require('electron');
const path = require('node:path');
const fs = require('node:fs/promises');
const { mkdirSync } = require('node:fs');
const { pathToFileURL } = require('node:url');
const { BackendClient } = require('./backend.cjs');
const { SettingsStore, RUNTIME_CONFIG_FIELDS, runtimeConfig } = require('./settings.cjs');
const { NavigationStore, openWorkspace, openRecentWorkspace, restoreWorkspace } = require('./navigation.cjs');
const PUBLIC_METHODS = new Set(['get_state', 'configure', 'new_session', 'resume_session', 'fork_session', 'update_session', 'run', 'cancel', 'approve', 'compact', 'acknowledge_recovery', 'submit_input', 'get_input_receipt', 'update_input', 'resume_queue', 'pause_queue', 'workspace_files', 'read_workspace_file', 'workspace_changes', 'workspace_diff', 'revert_workspace_change', 'model_probe', 'model_catalog', 'git_status', 'git_diff', 'terminal_list', 'terminal_create', 'terminal_input', 'terminal_resize', 'terminal_close', 'runtime_catalog', 'read_catalog_skill',
  'memory_list', 'memory_read', 'memory_update', 'memory_cache', 'memory_backup', 'memory_restore', 'memory_fact', 'memory_share', 'memory_access',
  'goals_list', 'goals_create', 'goals_update', 'goals_tick', 'roles_list', 'roles_save', 'roles_select', 'roles_delete']);
let window, backend, store, navigation, initialized, quitting = false, settingsWarning = '', navigationWarning = '';
const sourceRoot = path.resolve(__dirname, '..');
const portableRoot = process.env.THINKFLOW_PORTABLE_ROOT ? sourceRoot : null;
const portableHome = portableRoot && path.join(portableRoot, '.thinkflow-home');
const portablePython = portableRoot && path.join(portableRoot, '.runtime', 'python', 'python.exe');
if (portableHome) {
  const userData = path.join(portableHome, 'desktop');
  const paths = {
    appData: portableHome,
    userData,
    sessionData: path.join(userData, 'browser'),
    crashDumps: path.join(userData, 'crash-dumps'),
    temp: path.join(portableHome, 'tmp'),
  };
  for (const [name, directory] of Object.entries(paths)) {
    mkdirSync(directory, { recursive: true });
    app.setPath(name, directory);
  }
  app.setAppLogsPath(path.join(userData, 'logs'));
} else if (!app.isPackaged && process.env.THINKFLOW_TEST_USER_DATA) {
  app.setPath('userData', path.resolve(process.env.THINKFLOW_TEST_USER_DATA));
}
const hasLock = app.requestSingleInstanceLock();
if (!hasLock) app.quit();
app.on('second-instance', () => { if (window && !window.isDestroyed()) { if (window.isMinimized()) window.restore(); window.show(); window.focus(); } });
function validateSender(event) {
  if (!window || event.sender !== window.webContents || event.senderFrame !== window.webContents.mainFrame) throw new Error('请求来源无效');
}
function validateParams(method, params) {
  if (!params || typeof params !== 'object' || Array.isArray(params) || JSON.stringify(params).length > 1024 * 1024) throw new Error('请求参数无效或过大');
  const fields = { get_state: [], configure: ['provider', 'base_url', 'api_path', 'model', 'api_key', 'clear_api_key', 'deepseek_api_key', 'clear_deepseek_api_key', 'max_tokens', 'max_run_turns', 'max_run_seconds', 'security_profile', 'thinking_mode', 'thinking_budget', 'reasoning_effort', 'stream_options_include_usage', 'enable_native_tools', 'use_builtin_system_prompt', 'system_prompt', 'providers', 'active_provider', 'runtime_config', ...RUNTIME_CONFIG_FIELDS], new_session: [], resume_session: ['session_id'], fork_session: [], update_session: ['session_id', 'title', 'pinned', 'archived'], run: ['prompt'], cancel: [], approve: ['request_id', 'approved'], compact: [], acknowledge_recovery: [], submit_input: ['command_id', 'prompt', 'session_id', 'attachments', 'delivery'], get_input_receipt: ['command_id', 'session_id'], update_input: ['command_id', 'action', 'prompt'], resume_queue: [], pause_queue: [], workspace_files: ['path', 'query'], read_workspace_file: ['path'], workspace_changes: [], workspace_diff: ['change_id'], revert_workspace_change: ['change_id', 'expected_revision'], model_probe: [], model_catalog: [], git_status: [], git_diff: ['path','staged'], terminal_list: [], terminal_create: ['cols','rows'], terminal_input: ['id','data'], terminal_resize: ['id','cols','rows'], terminal_close: ['id'], runtime_catalog: [], read_catalog_skill: ['name'],
    memory_list: ['session_id', 'query'], memory_read: ['session_id', 'ref', 'offset'],
    memory_update: ['session_id', 'ref', 'action', 'revision', 'text'],
    memory_fact: ['session_id', 'kind', 'text'], memory_cache: ['session_id'],
    memory_access: ['session_id', 'use', 'contribute'],
    memory_backup: ['session_id', 'filename'], memory_restore: ['session_id', 'filename'],
    memory_share: ['session_id', 'ref', 'revision'],
    goals_list: ['session_id'], goals_tick: ['session_id'],
    goals_create: ['session_id', 'title', 'stop_condition', 'due_at', 'interval_minutes', 'max_runs', 'mode'],
    goals_update: ['session_id', 'id', 'action'],
    roles_list: ['session_id'], roles_select: ['session_id', 'id'], roles_delete: ['session_id', 'id'],
    roles_save: ['session_id', 'id', 'name', 'prompt'],
  }[method];
  if (!fields || Object.keys(params).some(key => !fields.includes(key))) throw new Error('不支持的请求参数');
  if (/^(memory|goals|roles)_/.test(method)) {
    if (typeof params.session_id !== 'string' || !/^[a-f0-9]{32}$/.test(params.session_id)) throw new Error('会话标识无效');
    const validText = (value, max) => typeof value === 'string' && value.trim() && !value.includes('\0') && [...value].length <= max;
    if (['goals_list', 'goals_tick', 'roles_list', 'memory_cache'].includes(method)) return;
    if (method === 'memory_access') {
      if (('use' in params || 'contribute' in params) && (typeof params.use !== 'boolean' || typeof params.contribute !== 'boolean')) throw new Error('请同时指定本会话的记忆读取和写入权限');
      return;
    }
    if (method === 'goals_create') {
      if (!validText(params.title, 500) || !validText(params.stop_condition, 500)) throw new Error('目标与停止条件须各为 1–500 字符');
      if (!Number.isSafeInteger(params.due_at) || params.due_at <= 0 ||
          !Number.isInteger(params.interval_minutes) || params.interval_minutes < 0 || params.interval_minutes > 525600 ||
          !Number.isInteger(params.max_runs) || params.max_runs < 1 || params.max_runs > 1000 ||
          !['remind', 'auto'].includes(params.mode)) throw new Error('目标时间或执行方式无效');
      return;
    }
    if (method === 'goals_update' || method.startsWith('roles_')) {
      if (method === 'roles_select' && params.id === '') return;
      if (method !== 'roles_save' || params.id !== undefined) {
        if (typeof params.id !== 'string' || !/^[a-f0-9]{32}$/.test(params.id)) throw new Error('目标或角色标识无效');
      }
      if (method === 'roles_save' && (!validText(params.name, 60) || !validText(params.prompt, 4000))) throw new Error('请填写角色名称和说明');
      if (method === 'goals_update' && !['pause', 'resume', 'complete', 'ack', 'run', 'delete'].includes(params.action)) throw new Error('目标操作无效');
      return;
    }
    if (method === 'memory_fact') {
      if (!['fact', 'preference'].includes(params.kind) || !validText(params.text, 500)) throw new Error('事实或偏好须为 1–500 字符');
      return;
    }
    if (method === 'memory_backup' || method === 'memory_restore') {
      if (!validText(params.filename, 69) || !/^[\p{L}\p{N}_-]{1,64}\.json$/u.test(params.filename)) throw new Error('文件名须为 1–64 个字母、数字、汉字、下划线或短横线，后接 .json');
      return;
    }
    if (method === 'memory_list') {
      if (typeof params.query !== 'string' || [...params.query].length > 300) throw new Error('搜索关键词最多 300 字符');
      return;
    }
    if (typeof params.ref !== 'string' || !params.ref.startsWith('memory:') || params.ref.length > 128) throw new Error('记忆引用无效');
    if (method === 'memory_read') {
      if (!Number.isSafeInteger(params.offset) || params.offset < 0) throw new Error('读取位置无效');
      return;
    }
    if (typeof params.revision !== 'string' || !/^[a-f0-9]{16}$/.test(params.revision)) throw new Error('记忆版本无效');
    if (method === 'memory_share') return;
    if (!['pin', 'unpin', 'archive', 'restore', 'correct', 'revert'].includes(params.action)) throw new Error('记忆操作无效');
    if (params.action === 'correct') {
      if (!validText(params.text, 500)) throw new Error('纠正内容须为 1–500 字符');
    } else if (params.text !== '') throw new Error('此操作不接受纠正内容');
    return;
  }
  if (['run', 'submit_input'].includes(method) && (typeof params.prompt !== 'string' || !params.prompt.trim() || params.prompt.length > 200000)) throw new Error('请输入有效任务，最多 20 万字符');
  if (['submit_input', 'get_input_receipt', 'update_input'].includes(method) && (typeof params.command_id !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(params.command_id))) throw new Error('输入命令编号无效');
  if (['submit_input', 'get_input_receipt'].includes(method) && (typeof params.session_id !== 'string' || !/^[a-f0-9]{32}$/.test(params.session_id))) throw new Error('会话标识无效');
  if (method === 'submit_input' && params.attachments !== undefined && (!Array.isArray(params.attachments) || params.attachments.length > 8 || params.attachments.some(item => !item || typeof item !== 'object' || Array.isArray(item) || Object.keys(item).sort().join(',') !== 'path,revision' || typeof item.path !== 'string' || item.path.length > 32768 || typeof item.revision !== 'string' || item.revision.length > 128))) throw new Error('附件参数无效');
  if (method === 'update_input' && (!['remove', 'edit'].includes(params.action) || (params.action === 'edit' && (typeof params.prompt !== 'string' || !params.prompt.trim() || params.prompt.length > 200000)))) throw new Error('队列编辑参数无效');
  for (const field of ['path', 'query', 'change_id', 'expected_revision']) if (field in params && (typeof params[field] !== 'string' || params[field].length > (field === 'path' ? 32768 : 2048))) throw new Error('文件参数无效');
  if (method === 'read_workspace_file' && typeof params.path !== 'string') throw new Error('缺少文件路径');
  if (['workspace_diff', 'revert_workspace_change'].includes(method) && (typeof params.change_id !== 'string' || !params.change_id)) throw new Error('缺少变更编号');
  if (method === 'revert_workspace_change' && (typeof params.expected_revision !== 'string' || !/^[a-f0-9]{64}$/.test(params.expected_revision))) throw new Error('文件版本无效');
  if (['resume_session', 'update_session'].includes(method) && (typeof params.session_id !== 'string' || !/^[a-f0-9]{32}$/.test(params.session_id))) throw new Error('会话标识无效');
  if (method === 'update_session') {
    if ('title' in params && (typeof params.title !== 'string' || !params.title.trim() || params.title.trim().length > 120)) throw new Error('会话标题须为 1–120 字符');
    for (const name of ['pinned', 'archived']) if (name in params && typeof params[name] !== 'boolean') throw new Error('置顶和归档须为布尔值');
  }
  if (method === 'approve' && (typeof params.request_id !== 'string' || typeof params.approved !== 'boolean')) throw new Error('授权参数无效');
}
function cleanError(error, incoming = {}) {
  let message = String(error?.message || '操作失败');
  const saved = store?.backendConfig(() => {});
  const keys = [saved?.api_key, saved?.interfaces?.web?.deepseek_api_key, incoming?.api_key, incoming?.deepseek_api_key];
  for (const key of keys.filter(value => typeof value === 'string' && value.trim()).map(value => value.trim()).sort((a,b) => b.length - a.length)) {
    message = message.split(key).join('[密钥已隐藏]');
  }
  return message.replace(/(?:sk-|Bearer\s+)[A-Za-z0-9_.-]{8,}/gi, '[凭据已隐藏]').slice(0, 2000);
}
async function wrapped(event, action, incoming) {
  try { validateSender(event); await initialized; return { ok: true, result: decorateState(await action()) }; }
  catch (error) { return { ok: false, error: cleanError(error, incoming) }; }
}
function decorateState(state) {
  if (state?.state) state.state = decorateState(state.state);
  if (!state?.messages) return state;
  if (state.config) {
    delete state.config.api_key;
    delete state.config.interfaces?.web?.deepseek_api_key;
  }
  state.runtime_config = runtimeConfig(store.current.config);
  state.runtime_config_fields = RUNTIME_CONFIG_FIELDS;
  state.has_deepseek_api_key = Boolean(store.current.encrypted_deepseek_key);
  if (settingsWarning) state.settings_warning = settingsWarning;
  state.recent_workspaces = navigation.recent();
  state.navigation_warning = [navigationWarning, state.navigation_warning].filter(Boolean).join(' ');
  return state;
}
function rememberState(state) {
  try {
    navigation.remember(state);
    if (navigation.recoveryBackup) navigationWarning = '工作区历史已重新保存；损坏原件已保留为用户目录中的 navigation.json.corrupt-*.bak。';
  }
  catch (error) { navigationWarning = cleanError(error); }
  return state;
}
function registerIPC() {
  ipcMain.handle('thinkflow:copy', (event, text) => wrapped(event, async () => {
    if (typeof text !== 'string' || text.length > 2000000) throw new Error('复制内容无效或过大');
    clipboard.writeText(text);
    return { copied: true };
  }));
  ipcMain.handle('thinkflow:request', (event, method, params = {}) => wrapped(event, async () => {
    if (!PUBLIC_METHODS.has(method)) throw new Error('不支持的操作');
    validateParams(method, params);
    if (method === 'memory_share') {
      const chosen = await dialog.showOpenDialog(window, { title: '选择接收这条记忆的工作区', properties: ['openDirectory'] });
      if (chosen.canceled) return { canceled: true };
      const target_cwd = chosen.filePaths[0];
      const { text } = await backend.request('memory_share_preview', params);
      const choice = await dialog.showMessageBox(window, {
        type: 'question', buttons: ['取消', '共享这一条'], defaultId: 0, cancelId: 0, noLink: true,
        message: '将以下内容复制到目标工作区？',
        detail: target_cwd + '\n\n' + text + '\n\n另附来源工作区哈希和引用。不会复制源会话、其他记录或更正前的内容。',
      });
      if (choice.response !== 1) return { canceled: true };
      return backend.request(method, { ...params, target_cwd, text });
    }
    if (method !== 'configure') {
      const result = await backend.request(method, params);
      if (['new_session', 'resume_session', 'fork_session'].includes(method)) rememberState(result);
      return result;
    }
    const prepared = store.prepare(params);
    const previous = store.backendConfig(() => {});
    const result = await backend.request('configure', { ...prepared.backend, clear_api_key: !prepared.backend.api_key, replace_runtime_config: true });
    try { store.save(prepared); }
    catch { await backend.request('configure', { ...previous, clear_api_key: !previous.api_key, replace_runtime_config: true }).catch(() => {}); throw new Error('设置未保存，请检查用户目录写入权限'); }
    settingsWarning = '';
    return result;
  }, method === 'configure' ? params : undefined));
  ipcMain.handle('thinkflow:workspace', event => wrapped(event, async () => {
    const selected = await dialog.showOpenDialog(window, { title: '选择工作区', properties: ['openDirectory'] });
    if (selected.canceled) return null;
    return rememberState(await openWorkspace(backend, navigation, selected.filePaths[0]));
  }));
  ipcMain.handle('thinkflow:recent-workspace', (event, directory) => wrapped(event, async () => rememberState(await openRecentWorkspace(backend, navigation, directory))));
  ipcMain.handle('thinkflow:export', event => wrapped(event, async () => {
    const { markdown } = await backend.request('export_session');
    const selected = await dialog.showSaveDialog(window, { title: '导出会话', defaultPath: '续想会话.md', filters: [{ name: 'Markdown 文档', extensions: ['md'] }] });
    if (selected.canceled) return null;
    await fs.writeFile(selected.filePath, markdown, 'utf8');
    return { saved: true };
  }));
}
async function createWindow() {
  store = new SettingsStore(app.getPath('userData'), safeStorage);
  try { store.load(); } catch (error) { settingsWarning = error.message; }
  navigation = new NavigationStore(app.getPath('userData'), portableRoot);
  try { navigation.load(); } catch (error) { navigationWarning = error.message; }
  const environment = { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' };
  for (const key of Object.keys(environment)) {
    if (key !== 'THINKFLOW_HOME' && (/^THINKFLOW_/.test(key) || /^(OPENAI|ANTHROPIC)_API_KEY$/.test(key))) delete environment[key];
  }
  if (portableRoot) {
    Object.assign(environment, {
      THINKFLOW_PORTABLE_ROOT: portableRoot,
      THINKFLOW_HOME: portableHome,
      THINKFLOW_PYTHON: portablePython,
      TEMP: app.getPath('temp'),
      TMP: app.getPath('temp'),
      TMPDIR: app.getPath('temp'),
    });
  }
  const installed = app.isPackaged && !portableRoot;
  const command = installed ? path.join(process.resourcesPath, 'backend', 'thinkflow-service.exe') : (portablePython || process.env.THINKFLOW_PYTHON || 'python');
  const args = installed ? [] : ['-B', '-X', 'utf8', '-u', '-m', 'src.desktop_service'];
  backend = new BackendClient(command, args, { cwd: installed ? process.resourcesPath : sourceRoot, env: environment });
  initialized = (async () => {
    const config = store.backendConfig(error => {
      settingsWarning = [settingsWarning, error.message + '。请在设置中替换或明确清除密钥。'].filter(Boolean).join(' ');
    });
    const state = await backend.request('initialize', { data_dir: path.join(app.getPath('userData'), 'data'), config });
    const restored = await restoreWorkspace(backend, navigation);
    if (restored.warning) navigationWarning = [navigationWarning, restored.warning].filter(Boolean).join(' ');
    return restored.state ? rememberState(restored.state) : state;
  })();
  // Retain rejection for RPC callers without creating an unhandled rejection before the UI loads.
  initialized.catch(() => {});
  window = new BrowserWindow({ width: 1380, height: 900, minWidth: 1000, minHeight: 700, title: '续想 ThinkFlow', backgroundColor: '#f5f4f0', show: false, webPreferences: { preload: path.join(__dirname, 'preload.cjs'), nodeIntegration: false, contextIsolation: true, sandbox: true, webSecurity: true } });
  Menu.setApplicationMenu(null);
  const entry = pathToFileURL(path.join(__dirname, 'renderer', 'index.html')).href;
  window.webContents.on('will-navigate', event => event.preventDefault());
  window.webContents.on('will-redirect', event => event.preventDefault());
  window.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  window.webContents.session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  backend.on('event', event => { if (event.type === 'state' && event.state) decorateState(event.state); if (!window.isDestroyed()) window.webContents.send('thinkflow:event', event); });
  window.once('ready-to-show', () => window.show());
  registerIPC();
  await window.loadURL(entry);
}
if (hasLock) app.whenReady().then(createWindow).catch(() => { dialog.showErrorBox('续想未能启动', '无法创建桌面应用。请检查安装包是否完整。'); app.quit(); });
app.on('window-all-closed', () => app.quit());
app.on('before-quit', event => {
  if (quitting || !backend) return;
  event.preventDefault(); quitting = true;
  backend.shutdown().finally(() => app.quit());
});
