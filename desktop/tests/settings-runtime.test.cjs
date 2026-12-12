const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const vm = require('node:vm');
const { DEFAULTS, RUNTIME_CONFIG_FIELDS, SettingsStore, runtimeConfig } = require('../settings.cjs');

// The shape matches Electron safeStorage. No OS key store or user profile is used.
const cipher = {
  isEncryptionAvailable: () => true,
  encryptString: text => Buffer.from('fixture:' + text),
  decryptString: bytes => {
    if (!bytes.toString().startsWith('fixture:')) throw new Error('unreadable');
    return bytes.toString().slice(8);
  },
};
const modelKey = 'mock-model-credential';
const searchKey = 'mock-search-credential';
const credentials = { base_url: 'https://models.test/v1', api_key: modelKey, deepseek_api_key: searchKey };

function setup(t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'thinkflow-runtime-'));
  t.after(() => {
    for (const name of ['settings.json', 'settings.json.tmp']) {
      const file = path.join(directory, name);
      if (fs.existsSync(file)) fs.unlinkSync(file);
    }
    fs.rmdirSync(directory);
  });
  return new SettingsStore(directory, cipher);
}
function restart(store) {
  const next = new SettingsStore(path.dirname(store.file), cipher);
  next.load();
  return next;
}
function privateView(store, model, search) {
  const backend = store.backendConfig();
  assert.equal(backend.api_key, model);
  assert.equal(backend.interfaces?.web?.deepseek_api_key, search);
  for (const saved of [JSON.stringify(store.current), fs.readFileSync(store.file, 'utf8'),
                       JSON.stringify(runtimeConfig(backend))]) {
    assert.ok(!saved.includes(modelKey));
    assert.ok(!saved.includes(searchKey));
    assert.ok(!saved.includes('"deepseek_api_key"'));
  }
}

test('advanced settings round trip; quick edits preserve siblings and arrays replace', t => {
  const store = setup(t);
  const runtime = {
    disable_system_prompt: true, verbose: false,
    security: { allowed_roots: ['.'], allow_sensitive_paths: false, bash_policy: 'safe',
      approval_mode: 'request_all', bash_timeout_seconds: 42, max_bash_output_chars: 8500, env_passthrough: ['PATH'] },
    models: ['small', 'large'], model_preference: ['large'],
    model_discovery: { enabled: true, path: '/v1/models', timeout_seconds: 3.5 },
    interfaces: { web: { search_provider: 'auto', timeout_seconds: 20 }, skills: { enabled: true, roots: ['docs'] } },
    memory: { enabled: true, conversations: true, files: ['project-notes'] },
    compaction: { max_input_tokens: 36000, max_messages: 70 },
    goals_enabled: false, roles_enabled: true,
  };
  for (const field of Object.keys(runtime)) assert.ok(RUNTIME_CONFIG_FIELDS.includes(field));
  store.save(store.prepare({ runtime_config: runtime }));
  const next = restart(store);
  assert.deepEqual(runtimeConfig(next.current.config), runtime);
  const patch = next.prepare({ security: { env_passthrough: [] }, models: ['small'],
    interfaces: { web: { timeout_seconds: 11 } }, memory: { conversations: false },
    compaction: { max_input_tokens: 65000 } });
  assert.deepEqual(patch.config.security, { ...runtime.security, env_passthrough: [] });
  assert.deepEqual(patch.config.models, ['small']);
  assert.deepEqual(patch.config.interfaces, { web: { search_provider: 'auto', timeout_seconds: 11 },
    skills: runtime.interfaces.skills });
  assert.deepEqual(patch.config.memory, { ...runtime.memory, conversations: false });
  assert.deepEqual(patch.config.compaction, { ...runtime.compaction, max_input_tokens: 65000 });
  assert.deepEqual(runtimeConfig(next.current.config), runtime);
  next.save(patch);
  assert.deepEqual(restart(next).current.config, patch.config);
  const reset = next.prepare({ runtime_config: {}, memory: { facts: true } });
  assert.deepEqual(reset.config, { ...DEFAULTS, memory: { facts: true } });
});

test('credentials encrypt, retain, replace and clear independently, including full JSON replacement', t => {
  const store = setup(t);
  store.save(store.prepare({ ...credentials, interfaces: { web: { search_provider: 'deepseek' } } }));
  privateView(store, modelKey, searchKey);
  const next = restart(store);
  next.save(next.prepare({ api_key: '', deepseek_api_key: ' ', runtime_config: { memory: { enabled: false } } }));
  privateView(next, modelKey, searchKey);
  assert.equal(next.current.config.interfaces, undefined);
  next.save(next.prepare({ clear_api_key: true }));
  privateView(restart(next), '', searchKey);
  next.save(next.prepare({ api_key: modelKey, clear_deepseek_api_key: true }));
  privateView(restart(next), modelKey, undefined);
  assert.equal(next.current.encrypted_deepseek_key, '');
  next.save(next.prepare({ deepseek_api_key: searchKey }));
  privateView(restart(next), modelKey, searchKey);
});

test('origin changes and mixed-up ciphertext never reuse another endpoint or purpose', t => {
  const store = setup(t);
  store.save(store.prepare(credentials));
  store.save(store.prepare({ base_url: 'https://other.test/v1' }));
  privateView(store, '', searchKey);
  const web = { deepseek_base_url: 'http://localhost:8212' };
  store.save(store.prepare({ api_key: modelKey, interfaces: { web } }));
  privateView(restart(store), modelKey, undefined);
  store.save(store.prepare({ deepseek_api_key: searchKey }));
  privateView(store, modelKey, searchKey);
  const saved = JSON.parse(fs.readFileSync(store.file, 'utf8'));
  saved.config.interfaces.web.deepseek_base_url = 'https://unrelated.test';
  fs.writeFileSync(store.file, JSON.stringify(saved));
  const warnings = [];
  const result = restart(store).backendConfig(error => warnings.push(error.message));
  assert.equal(result.api_key, modelKey);
  assert.equal(result.interfaces.web.deepseek_api_key, undefined);
  assert.equal(warnings.length, 1);
  const swapped = { ...store.current, encrypted_key: store.current.encrypted_deepseek_key,
    encrypted_deepseek_key: store.current.encrypted_key };
  fs.writeFileSync(store.file, JSON.stringify(swapped));
  const recovered = restart(store).backendConfig(() => {});
  assert.equal(recovered.api_key, '');
  assert.equal(recovered.interfaces.web.deepseek_api_key, undefined);
  for (const deepseek_base_url of ['file:///x', 'https://user:pass@example.test', 'https://x.test/?token=x']) {
    assert.throws(() => store.prepare({ interfaces: { web: { deepseek_base_url } } }), /端点/);
  }
});

test('legacy search key is migrated before display; runtimes cannot persist new cleartext', t => {
  const store = setup(t);
  const encrypted_key = cipher.encryptString(modelKey).toString('base64');
  fs.writeFileSync(store.file, JSON.stringify({ encrypted_key, config: { ...DEFAULTS, base_url: credentials.base_url,
    interfaces: { web: { deepseek_api_key: searchKey, enabled: true } } } }));
  const migrated = restart(store);
  privateView(migrated, modelKey, searchKey);
  assert.deepEqual(migrated.current.config.interfaces, { web: { enabled: true } });
  for (const patch of [{ interfaces: { web: { deepseek_api_key: searchKey } } },
    { runtime_config: { interfaces: { web: { deepseek_api_key: searchKey } } } },
    { runtime_config: { interfaces: { web: { api_key: searchKey } } } }]) {
    assert.throws(() => migrated.prepare(patch), /专用输入框/);
  }
  privateView(restart(migrated), modelKey, searchKey);
});

test('unavailable encryption never saves a new secret; a broken search key can be replaced or cleared', t => {
  const store = setup(t);
  store.safeStorage = { isEncryptionAvailable: () => false };
  assert.throws(() => store.prepare({ deepseek_api_key: searchKey }), /加密不可用/);
  assert.equal(fs.existsSync(store.file), false);
  store.safeStorage = cipher;
  store.save(store.prepare(credentials));
  store.current.encrypted_deepseek_key = 'broken';
  assert.throws(() => store.prepare({ deepseek_api_key: '' }), /无法解锁/);
  assert.equal(store.prepare({ clear_deepseek_api_key: true }).backend.api_key, modelKey);
  store.save(store.prepare({ deepseek_api_key: searchKey }));
  privateView(restart(store), modelKey, searchKey);
});

test('configure IPC keeps both keys off renderer state and hides unsaved keys on errors', async t => {
  const store = setup(t);
  const handlers = {};
  const source = fs.readFileSync(path.join(__dirname, '../main.cjs'), 'utf8');
  const backend = { async request(method, input) {
    assert.equal(method, 'configure');
    assert.equal(input.replace_runtime_config, true);
    if (input.model === 'reject') throw new Error(input.api_key + ' ' + input.interfaces.web.deepseek_api_key);
    assert.equal(input.api_key, modelKey);
    assert.equal(input.interfaces.web.deepseek_api_key, searchKey);
    return { messages: [], config: structuredClone(input) };
  } };
  vm.runInNewContext(source.slice(source.indexOf('function validateParams('), source.indexOf('async function createWindow('))
    + '\nregisterIPC()', {
      ipcMain: { handle: (key, handler) => { handlers[key] = handler; } },
      PUBLIC_METHODS: new Set(['configure']), validateSender() {}, initialized: Promise.resolve(),
      backend, store, RUNTIME_CONFIG_FIELDS, runtimeConfig, settingsWarning: '', navigationWarning: '',
      navigation: { recent: () => [] },
    });
  const rpc = patch => handlers['thinkflow:request']({}, 'configure', patch);
  const result = await rpc({ ...credentials, clear_deepseek_api_key: false,
    models: ['test-model'], model_preference: ['test-model'], security: { bash_timeout_seconds: 120 } });
  assert.equal(result.ok, true, result.error);
  assert.equal(result.result.has_deepseek_api_key, true);
  assert.ok(!JSON.stringify(result).includes(searchKey));
  assert.ok(!JSON.stringify(result).includes(modelKey));
  const rejected = await rpc({ model: 'reject', api_key: 'new-model-secret', deepseek_api_key: 'new-search-secret' });
  assert.equal(rejected.ok, false);
  assert.doesNotMatch(rejected.error, /new-.*secret/);
  privateView(restart(store), modelKey, searchKey);
});
