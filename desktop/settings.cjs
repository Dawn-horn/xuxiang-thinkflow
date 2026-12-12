const fs = require('node:fs');
const path = require('node:path');

const DEFAULTS = Object.freeze({ provider: 'openai', base_url: '', api_path: '', model: '', max_tokens: null, max_run_turns: 40, max_run_seconds: 1800, security_profile: 'balanced', thinking_budget: 0, thinking_mode: 'disabled', reasoning_effort: 'high', stream_options_include_usage: true, enable_native_tools: false, use_builtin_system_prompt: true, system_prompt: '', providers: Object.freeze({}), active_provider: '' });
const CONNECTION_FIELDS = ['provider', 'base_url', 'api_path', 'model'];
const RUNTIME_CONFIG_FIELDS = Object.freeze([
  'compaction', 'context', 'interfaces', 'tool_protocol', 'max_read_chars', 'max_retries',
  'retry_backoff_seconds', 'max_auto_continues', 'max_consecutive_failures', 'delivery_verify',
  'auto_verify_runnable_artifacts', 'max_delivery_fix_attempts', 'native_tools', 'disabled_native_tools',
  'prompt_cache_key', 'anthropic_prompt_cache', 'memory', 'goals_enabled', 'roles_enabled',
  'disable_system_prompt', 'verbose', 'security', 'models', 'model_preference', 'model_discovery',
]);
function runtimeConfig(config) {
  const runtime = Object.fromEntries(RUNTIME_CONFIG_FIELDS.filter(key => Object.hasOwn(config, key)).map(key => [key, config[key]]));
  if (Object.hasOwn(runtime.interfaces?.web ?? {}, 'deepseek_api_key')) {
    const web = { ...runtime.interfaces.web };
    delete web.deepseek_api_key;
    runtime.interfaces = { ...runtime.interfaces, web };
  }
  return runtime;
}
// The JSON editor replaces the runtime section. A quick control only changes
// the fields it sends, with the same array/null replacement rules as Python.
function mergeRuntime(base, patch) {
  const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  if (!object(base) || !object(patch)) return patch;
  return { ...base, ...Object.fromEntries(Object.entries(patch).map(([key, value]) =>
    [key, Object.hasOwn(base, key) ? mergeRuntime(base[key], value) : value])) };
}
function validateRuntimeConfig(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('更多运行配置须为 JSON 对象');
  const unsupported = Object.keys(value).filter(key => !RUNTIME_CONFIG_FIELDS.includes(key));
  if (unsupported.length) throw new Error(`更多运行配置不支持以下字段：${unsupported.join('、')}`);
  return runtimeConfig(value);
}
function rejectPlainKeys(value) {
  if (!value || typeof value !== 'object') return;
  for (const [key, child] of Object.entries(value)) {
    if ((key === 'api_key' || key === 'deepseek_api_key') && typeof child === 'string' && child) {
      throw new Error('请使用模型或 DeepSeek 搜索密钥专用输入框，不可写入运行配置。');
    }
    rejectPlainKeys(child);
  }
}
function validateConnection(config) {
  if (config.provider !== undefined && !['openai', 'anthropic'].includes(config.provider)) throw new Error('请选择支持的接口类型');
  if (config.base_url) {
    if (!/^https?:\/\//i.test(config.base_url) || /[\\\s]/.test(config.base_url)) throw new Error('端点地址必须是完整的 HTTP/HTTPS URL');
    let url;
    try { url = new URL(config.base_url); } catch { throw new Error('端点地址必须是完整 URL'); }
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw new Error('端点地址须为 HTTP/HTTPS，且不能包含凭据、查询或片段');
  }
  if (config.api_path && (!config.api_path.startsWith('/') || config.api_path.startsWith('//') || /[?#]/.test(config.api_path))) throw new Error('接口路径须以单个 / 开头且不包含查询参数');
  if (config.model?.length > 512 || config.base_url?.length > 4096 || config.api_path?.length > 1024) throw new Error('设置字段过长');
}
function normalizeConfig(input, runtime = null) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw new Error('设置格式不正确');
  const providers = normalizeProviders(input.providers);
  const selected = typeof input.active_provider === 'string' ? input.active_provider.trim() : '';
  const active_provider = selected && Object.hasOwn(providers, selected) ? selected : '';
  const profile = active_provider ? providers[active_provider] : {};
  const config = { providers, active_provider };
  for (const key of [...CONNECTION_FIELDS, 'security_profile']) {
    const value = profile[key] ?? input[key];
    if (typeof value !== 'string') throw new Error('设置字段不完整');
    config[key] = value.trim();
  }
  validateConnection(config);
  if (!['balanced', 'read-only', 'open'].includes(config.security_profile)) throw new Error('权限策略无效');
  config.thinking_mode = input.thinking_mode ?? 'disabled';
  config.thinking_budget = input.thinking_budget ?? 0;
  config.reasoning_effort = input.reasoning_effort ?? 'high';
  config.stream_options_include_usage = input.stream_options_include_usage !== false;
  config.enable_native_tools = input.enable_native_tools ?? false;
  if (typeof config.enable_native_tools !== 'boolean') throw new Error('原生工具设置须为布尔值');
  config.use_builtin_system_prompt = input.use_builtin_system_prompt ?? true;
  config.system_prompt = input.system_prompt ?? '';
  if (typeof config.use_builtin_system_prompt !== 'boolean' || typeof config.system_prompt !== 'string') throw new Error('工程指引设置格式不正确');
  if (!['disabled', 'enabled'].includes(config.thinking_mode) || !['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'].includes(config.reasoning_effort)) throw new Error('思考设置无效');
  const efforts = profile.supported_efforts;
  const currentEffort = config.thinking_mode === 'disabled' ? 'off' : config.reasoning_effort;
  if (config.provider === 'openai' && efforts?.length && !efforts.includes(currentEffort)) {
    if (efforts.includes('off')) config.thinking_mode = 'disabled';
    else {
      config.thinking_mode = 'enabled';
      config.reasoning_effort = efforts[0];
    }
  }
  if (!Number.isInteger(config.thinking_budget) || config.thinking_budget < 0) throw new Error('思考预算须为非负整数');
  for (const [key, max] of [['max_tokens', 1000000], ['max_run_turns', 1000], ['max_run_seconds', 86400]]) {
    if (key !== 'max_tokens' && (input[key] == null || input[key] === '')) {
      config[key] = null;
      continue;
    }
    if (key === 'max_tokens' && (input[key] == null || input[key] === '' || input[key] === 0)) {
      if (config.provider === 'anthropic') throw new Error('Anthropic 接口要求显式填写输出 token 上限');
      config[key] = null;
      continue;
    }
    const value = Number(input[key]);
    if (!Number.isFinite(value) || (key !== 'max_run_seconds' && !Number.isInteger(value))
        || value < (key === 'max_run_seconds' ? 0 : 1) || value > max) throw new Error('运行限制数值无效');
    config[key] = value;
  }
  if (config.provider === 'anthropic' && config.thinking_budget && (config.thinking_budget < 1024 || config.thinking_budget >= config.max_tokens)) throw new Error('Anthropic 思考预算须至少为 1024，并小于输出 token 上限');
  for (const key of ['goals_enabled', 'roles_enabled', 'disable_system_prompt', 'verbose']) {
    const values = runtime ?? input;
    if (Object.hasOwn(values, key) && typeof values[key] !== 'boolean') throw new Error(key + ' 须为布尔值');
  }
  const settings = runtimeConfig(runtime ?? input);
  rejectPlainKeys(settings);
  const web = settings.interfaces?.web;
  for (const value of [settings.interfaces, web]) {
    if (value != null && (typeof value !== 'object' || Array.isArray(value))) throw new Error('接口配置须为 JSON 对象');
  }
  if (web?.deepseek_base_url != null) {
    if (typeof web.deepseek_base_url !== 'string') throw new Error('DeepSeek 搜索端点必须为文本');
    validateConnection({ base_url: web.deepseek_base_url });
  }
  return { ...config, ...settings };
}
const EFFORT_VALUES = ['off', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];
function normalizeProviders(input) {
  if (input == null) return {};
  if (typeof input !== 'object' || Array.isArray(input)) throw new Error('预设模型须为对象');
  return Object.fromEntries(Object.entries(input).map(([name, profile]) => {
    if (!profile || typeof profile !== 'object' || Array.isArray(profile)) throw new Error(`预设 ${name} 格式不正确`);
    const clean = {};
    for (const key of CONNECTION_FIELDS) {
      if (profile[key] != null) clean[key] = String(profile[key]).trim();
    }
    validateConnection(clean);
    if (profile.api_key_env != null) clean.api_key_env = String(profile.api_key_env).trim();
    if (profile.label != null) clean.label = String(profile.label).trim();
    if (profile.supported_efforts != null) {
      if (!Array.isArray(profile.supported_efforts)) throw new Error(`预设 ${name} 的思考强度须为数组`);
      const efforts = [...new Set(profile.supported_efforts.map(v => String(v).trim()).filter(Boolean))];
      const invalid = efforts.filter(v => !EFFORT_VALUES.includes(v));
      if (invalid.length) throw new Error(`预设 ${name} 含非法思考强度：${invalid.join('、')}`);
      clean.supported_efforts = efforts;
    }
    return [name, clean];
  }));
}
function connectionOrigin(config) {
  return typeof config.base_url === 'string' && URL.canParse(config.base_url) ? new URL(config.base_url).origin : '';
}
const MODEL_KEY = { name: 'api_key', slot: 'encrypted_key', title: '模型', origin: connectionOrigin };
const SEARCH_KEY = { name: 'deepseek_api_key', slot: 'encrypted_deepseek_key', title: 'DeepSeek 搜索',
  origin: config => new URL(config.interfaces?.web?.deepseek_base_url || 'https://api.deepseek.com').origin };
const CREDENTIALS = [MODEL_KEY, SEARCH_KEY];
const ENVELOPE = 'thinkflow-key-v1:';

function backendSettings(config, modelKey, searchKey) {
  const backend = { ...config, api_key: modelKey };
  if (searchKey) {
    const web = { ...config.interfaces?.web, deepseek_api_key: searchKey };
    backend.interfaces = { ...config.interfaces, web };
  }
  return backend;
}

class SettingsStore {
  constructor(directory, safeStorage) {
    this.file = path.join(directory, 'settings.json');
    this.safeStorage = safeStorage;
    this.current = { config: { ...DEFAULTS }, encrypted_key: '', encrypted_deepseek_key: '' };
  }
  load() {
    if (!fs.existsSync(this.file)) return;
    let legacy;
    try {
      const data = JSON.parse(fs.readFileSync(this.file, 'utf8'));
      const config = normalizeConfig(data.config);
      const sameOrigin = connectionOrigin(config) === connectionOrigin(data.config);
      this.current = { config,
        encrypted_key: sameOrigin && typeof data.encrypted_key === 'string' ? data.encrypted_key : '',
        encrypted_deepseek_key: typeof data.encrypted_deepseek_key === 'string' ? data.encrypted_deepseek_key : '' };
      legacy = data.config.interfaces?.web?.deepseek_api_key;
    } catch { throw new Error('本地设置无法读取，请检查用户数据目录中的 settings.json'); }
    // Older versions allowed this field in the JSON editor. Migrate it before
    // sending any state to the renderer, leaving the original intact on failure.
    if (typeof legacy === 'string' && legacy.trim()) {
      this.pendingMigration = true;
      const encrypted_deepseek_key = this.current.encrypted_deepseek_key || this.encrypt(SEARCH_KEY, this.current.config, legacy.trim());
      this.save({ ...this.current, encrypted_deepseek_key });
    }
  }
  encrypt(spec, config, key) {
    if (key.length > 16384) throw new Error(spec.title + '密钥过长');
    if (!this.safeStorage.isEncryptionAvailable()) throw new Error('Windows 凭据加密不可用，未保存' + spec.title + '密钥');
    const payload = ENVELOPE + JSON.stringify([spec.name, spec.origin(config), key]);
    try { return this.safeStorage.encryptString(payload).toString('base64'); }
    catch { throw new Error(spec.title + '密钥加密失败'); }
  }
  decrypt(spec) {
    const encrypted = this.current[spec.slot];
    if (!encrypted) return '';
    if (!this.safeStorage.isEncryptionAvailable()) throw new Error('Windows 凭据加密不可用，无法解锁' + spec.title + '密钥');
    try {
      const raw = this.safeStorage.decryptString(Buffer.from(encrypted, 'base64'));
      if (spec === MODEL_KEY && !raw.startsWith(ENVELOPE)) return raw; // Original model-only format.
      const [name, origin, key] = JSON.parse(raw.slice(ENVELOPE.length));
      if (!raw.startsWith(ENVELOPE) || name !== spec.name || origin !== spec.origin(this.current.config) ||
          typeof key !== 'string') throw new Error();
      return key;
    } catch { throw new Error('已保存的' + spec.title + '密钥无法解锁或端点已变化，请重新设置密钥'); }
  }
  backendConfig(onError) {
    const keys = CREDENTIALS.map(spec => {
      try { return this.decrypt(spec); }
      catch (error) {
        if (!onError) throw error;
        onError(error);
        return '';
      }
    });
    return backendSettings(this.current.config, ...keys);
  }
  prepare(input) {
    if (input.interfaces?.web?.deepseek_api_key || input.runtime_config?.interfaces?.web?.deepseek_api_key) {
      throw new Error('请在 DeepSeek 搜索密钥专用输入框中填写，不可写入运行配置。');
    }
    const base = Object.hasOwn(input, 'runtime_config')
      ? validateRuntimeConfig(input.runtime_config) : runtimeConfig(this.current.config);
    const runtime = mergeRuntime(base, runtimeConfig(input));
    const config = normalizeConfig({ ...this.current.config, ...input }, runtime);
    const prepared = { config };
    const keys = CREDENTIALS.map(spec => {
      const clear = 'clear_' + spec.name;
      if ((Object.hasOwn(input, clear) && typeof input[clear] !== 'boolean') ||
          (Object.hasOwn(input, spec.name) && typeof input[spec.name] !== 'string')) throw new Error(spec.title + '密钥参数无效');
      const value = input[spec.name]?.trim();
      if (input[clear] || (!value && spec.origin(this.current.config) !== spec.origin(config))) {
        prepared[spec.slot] = '';
        return '';
      }
      if (value) {
        prepared[spec.slot] = this.encrypt(spec, config, value);
        return value;
      }
      if (spec === SEARCH_KEY && this.pendingMigration) throw new Error('旧版搜索密钥未能迁移，请替换或清除。');
      prepared[spec.slot] = this.current[spec.slot];
      return this.decrypt(spec);
    });
    return { ...prepared, backend: backendSettings(config, ...keys) };
  }
  save(prepared) {
    fs.mkdirSync(path.dirname(this.file), { recursive: true });
    const target = { config: prepared.config, encrypted_key: prepared.encrypted_key,
      encrypted_deepseek_key: prepared.encrypted_deepseek_key };
    const temp = `${this.file}.tmp`;
    fs.writeFileSync(temp, JSON.stringify(target, null, 2), { mode: 0o600 });
    fs.renameSync(temp, this.file);
    this.current = target;
    this.pendingMigration = false;
  }
}
module.exports = { DEFAULTS, RUNTIME_CONFIG_FIELDS, normalizeConfig, runtimeConfig, SettingsStore };
