/* Offline Electron settings, IPC and Python restart. Both keys and the model are fixtures. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const http = require('node:http');
const { _electron: electron } = require('playwright');

const bundle = process.argv[2] && path.resolve(process.argv[2]);
const desktop = bundle ? path.join(bundle, 'desktop') : path.resolve(__dirname, '..');
// On Windows TEMP may contain an 8.3 alias. Match the service's resolved workspace.
const root = fs.realpathSync.native(os.tmpdir());
const directory = fs.mkdtempSync(path.join(root, 'thinkflow-settings-complete-'));
const profile = path.join(directory, 'profile'), workspace = path.join(directory, 'work');
const launcher = path.join(directory, 'launch.cjs');
const chatKey = 'fixture-chat-key-83ev', webKey = 'fixture-search-key-37db';
const requests = [], errors = [];
const endpoint = http.createServer((req, res) => {
  let body = '';
  req.setEncoding('utf8').on('data', chunk => { body += chunk; });
  req.on('end', () => {
    requests.push({ body: JSON.parse(body), authorized: req.headers.authorization === 'Bearer ' + chatKey });
    res.writeHead(200, { 'content-type': 'text/event-stream' });
    res.end('data: {"choices":[{"index":0,"delta":{"content":"已完成。"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n');
  });
});
let app, page;
const wait = (fn, arg) => page.waitForFunction(fn, arg, { polling: 40, timeout: 10000 });
const stateOfService = () => page.evaluate(() => window.thinkflow.request('get_state'));
const field = key => page.locator('#settings-form [data-runtime-path="' + key + '"]');
const named = key => page.locator('#settings-form [name="' + key + '"]');
const editor = () => page.locator('#runtime-config');
const draft = async () => JSON.parse(await editor().inputValue());
const get = (record, key) => key.split('.').reduce((value, part) => value?.[part], record);
const open = () => click('settings-side');
const tab = name => click('settings-nav-' + name);
async function click(id) {
  await page.evaluate(id => {
    const element = document.getElementById(id);
    if (!element || element.disabled || !element.getClientRects().length) throw Error('Unavailable button: ' + id);
    element.click();
  }, id);
}
async function change(input, value) {
  const type = await input.evaluate(node => {
    for (let parent = node.parentElement; parent; parent = parent.parentElement) {
      if (parent.tagName === 'DETAILS') parent.open = true;
    }
    if (!node.getClientRects().length || node.disabled) throw Error('Unavailable setting: ' + (node.dataset.runtimePath || node.name));
    return node.type;
  });
  if (type === 'checkbox') {
    if (await input.isChecked() !== value) await input.evaluate(node => node.click());
    assert.equal(await input.isChecked(), value);
  } else if (type === 'select-one') await input.selectOption(String(value));
  else {
    await input.fill(Array.isArray(value) ? value.join('\n') : String(value));
    await input.blur();
  }
}
async function set(key, value) {
  await change(field(key), value);
  assert.deepEqual(get(await draft(), key), value === '' ? undefined : value, key + ' → JSON');
}
async function save() {
  await click('save-settings');
  await wait(() => !busy && (!$('settings-dialog').open || !$('settings-error').hidden));
  assert.equal(await page.locator('#settings-dialog').isVisible(), false, await page.locator('#settings-error').textContent());
}
function noKeys(data) {
  for (const key of [chatKey, webKey]) assert.ok(!JSON.stringify(data).includes(key), 'credentials escaped encrypted storage');
}
async function launch() {
  const env = { ...process.env, THINKFLOW_HOME: path.join(directory, 'home'), THINKFLOW_TEST_USER_DATA: profile };
  for (const key of ['ELECTRON_RUN_AS_NODE', 'THINKFLOW_PORTABLE_ROOT', 'DEEPSEEK_API_KEY', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY']) delete env[key];
  const python = bundle ? path.join(bundle, '.runtime/python/python.exe') : path.resolve(desktop, '../.venv/Scripts/python.exe');
  if (bundle) assert.ok(fs.existsSync(python), 'portable Python missing');
  if (fs.existsSync(python)) env.THINKFLOW_PYTHON = python;
  app = await electron.launch({ args: [launcher], env });
  page = await app.firstWindow();
  page.setDefaultTimeout(8000);
  page.on('pageerror', error => errors.push(error.message));
  assert.equal(await app.evaluate(({ app }) => app.getPath('userData')), profile);
  assert.equal(await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible()), false);
  await wait(() => connected);
}
async function layout(width, height, theme) {
  await app.evaluate(({ BrowserWindow }, dimensions) => BrowserWindow.getAllWindows()[0].setContentSize(...dimensions), [width, height]);
  await wait(w => Math.abs(innerWidth - w) <= 2, width);
  await tab('appearance');
  await page.locator('[data-theme-choice="' + theme + '"]').evaluate(node => node.click());
  assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
  const pages = await page.locator('[data-settings-page]').evaluateAll(buttons => buttons.map(node => node.dataset.settingsPage));
  for (const name of ['connection', 'models', 'context', 'tools', 'extensions', 'skills', 'memory', 'web', 'image', 'runtime', 'security', 'cache', 'appearance', 'advanced']) {
    assert.ok(pages.includes(name), 'Missing settings tab ' + name);
  }
  for (const name of pages) {
    await tab(name);
    const fits = await page.evaluate(name => {
      const panel = $('settings-' + name), save = $('save-settings').getBoundingClientRect();
      const sizes = [panel, panel.parentElement, $('settings-dialog'), document.querySelector('.settings-nav')];
      return !panel.hidden && save.bottom <= innerHeight && save.right <= innerWidth &&
        sizes.every(node => node.scrollWidth <= node.clientWidth + 1);
    }, name);
    assert.ok(fits, name + ' overflows at ' + width + 'px (' + theme + ')');
  }
}
async function main() {
  fs.mkdirSync(workspace);
  fs.writeFileSync(launcher, `
    const { app, BrowserWindow } = require('electron');
    BrowserWindow.prototype.show = function () {};
    app.on('browser-window-created', (_, window) => window.webContents.setBackgroundThrottling(false));
    require(${JSON.stringify(path.join(desktop, 'main.cjs'))});
  `);
  await new Promise(resolve => endpoint.listen(0, '127.0.0.1', resolve));
  const url = 'http://127.0.0.1:' + endpoint.address().port;
  await launch();
  await app.evaluate(({ dialog }, folder) => {
    dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [folder] });
  }, workspace);
  await click('workspace');
  await wait(cwd => state.cwd === cwd && !busy, workspace);

  await open();
  const missing = await page.evaluate(() => {
    const fields = Object.values(settingsCatalog.groups).flatMap(groups => groups.flatMap(group => group.fields));
    return fields.filter(spec => {
      const attr = spec.direct ? 'name' : 'data-runtime-path';
      return $('settings-form').querySelectorAll('[' + attr + '="' + spec.key + '"]').length !== 1;
    }).map(spec => spec.key);
  });
  assert.deepEqual(missing, [], 'each catalog option needs exactly one editable setting');
  await layout(1000, 700, 'light');
  await layout(1380, 900, 'dark');
  await tab('memory');
  await set('memory.facts', true);
  await save();
  assert.equal((await stateOfService()).config.memory.facts, true, 'saving a local preference must not require a model');
  await open();
  await tab('connection');
  await change(named('model'), 'offline-settings-model');
  await change(named('base_url'), url);
  await change(named('api_key'), chatKey);
  await tab('models');
  await set('models', ['offline-settings-model', 'fixture-alternate']);
  await set('model_preference', ['fixture-alternate']);
  await set('model_discovery.enabled', false);
  await tab('context');
  await set('compaction.max_input_tokens', 12000);
  await set('compaction.max_input_tokens', 0);
  await set('compaction.max_messages', 41);
  await set('compaction.max_messages', '');
  await set('compaction.prior_attachment_chars', 0);
  await tab('tools');
  await set('context.max_chars', 4000);
  await set('tool_protocol.require_final_response', false);
  await change(named('security_profile'), 'read-only');
  await tab('security');
  assert.equal(await field('security.bash_policy').inputValue(), 'off');
  assert.ok(await field('security.bash_policy').isDisabled());
  assert.ok(await field('security.allow_sensitive_paths').isDisabled());
  await tab('tools');
  await change(named('security_profile'), 'balanced');
  await tab('runtime');
  await set('max_retries', 0);
  await set('retry_backoff_seconds', 0.25);
  const unlimited = page.locator('[data-setting="max_auto_continues"] .cfg-unlimited input');
  await change(unlimited, true);
  assert.equal((await draft()).max_auto_continues, null);
  await change(unlimited, false);
  assert.equal((await draft()).max_auto_continues, undefined);
  await tab('security');
  assert.equal(await field('security.bash_policy').inputValue(), 'safe');
  await set('security.bash_timeout_seconds', 48);
  await tab('web');
  await set('interfaces.web.allowed_domains', ['example.invalid', 'docs.invalid']);
  await set('interfaces.web.deepseek_base_url', url);
  await change(named('deepseek_api_key'), webKey);
  await tab('image');
  await set('interfaces.image_generation.enabled', true);
  await set('interfaces.image_generation.provider', 'webhook');
  await set('interfaces.image_generation.webhook_url', url + '/fixture');
  await set('interfaces.image_generation.bearer_token_env', 'OFFLINE_IMAGE_TOKEN');
  await set('interfaces.image_generation.enabled', false);
  await tab('cache');
  await change(named('stream_options_include_usage'), false);
  await set('prompt_cache_key', 'fixture-route');
  await tab('memory');
  await set('memory.facts', true);
  await set('memory.max_chars', 3500);
  await set('memory.recall_chars', 0);
  await set('memory.enabled', false);
  await tab('advanced');
  const config = await draft();
  noKeys(config);
  config.compaction.enabled = false;
  config.memory.enabled = true;
  config.memory.failures = true;
  config.interfaces.skills = { enabled: false, max_list_chars: 4567 };
  config.interfaces.custom_tools = [{ name: 'offline_only', enabled: false, command: ['fixture-command-not-started'],
    description: 'Disabled fixture', parameters: { type: 'object', properties: {} }, timeout_seconds: 10 }];
  await editor().fill(JSON.stringify(config));
  assert.equal(await field('compaction.enabled').inputValue(), 'false');
  assert.equal(await field('memory.failures').isChecked(), true);
  assert.equal(await field('interfaces.skills.max_list_chars').inputValue(), '4567');
  await tab('extensions');
  const command = key => page.locator('#cfg-commands [data-cmd-field="' + key + '"]');
  assert.equal(await command('name').inputValue(), 'offline_only');
  await change(command('description'), 'Renamed without execution');
  assert.deepEqual((await draft()).interfaces.custom_tools[0], {
    ...config.interfaces.custom_tools[0], description: 'Renamed without execution',
  });
  await click('custom-tool-add');
  const second = key => command(key).nth(1);
  await change(second('name'), 'second_fixture');
  await change(second('command'), ['fixture-never-run', 'one argument']);
  await change(second('enabled'), false);
  await change(second('parameters'), '{');
  await tab('context');
  await click('save-settings');
  assert.equal(await page.locator('#settings-nav-extensions').getAttribute('aria-selected'), 'true');
  assert.ok(await second('parameters').evaluate(input => !input.validity.valid));
  await change(second('parameters'), '{"type":"object","properties":{}}');
  assert.deepEqual((await draft()).interfaces.custom_tools[1].command, ['fixture-never-run', 'one argument']);
  await page.locator('#settings-search').fill('memory.facts');
  await page.locator('#settings-search').press('Enter');
  await wait(() => document.activeElement?.dataset.runtimePath === 'memory.facts');
  assert.equal(await page.locator('#settings-nav-memory').getAttribute('aria-selected'), 'true');
  await set('memory.enabled', false);
  const expected = await draft();
  await tab('advanced');
  await editor().fill('{');
  await click('save-settings');
  await wait(() => !busy && !$('settings-error').hidden);
  assert.ok(await page.locator('#settings-dialog').isVisible());
  assert.equal((await stateOfService()).config.model, '');
  const duplicate = structuredClone(expected);
  duplicate.interfaces.custom_tools[1].name = duplicate.interfaces.custom_tools[0].name;
  await editor().fill(JSON.stringify(duplicate));
  await click('save-settings');
  await wait(() => !busy && !$('settings-error').hidden);
  assert.equal((await stateOfService()).config.model, '', 'backend validation must not commit a partial configuration');
  assert.ok(await page.locator('#settings-dialog').isVisible());
  await tab('advanced');
  await editor().fill(JSON.stringify(expected));
  await save();
  await wait(() => !document.querySelector('#settings-form input[type=password][name=api_key]').value &&
    !document.querySelector('#settings-form input[type=password][name=deepseek_api_key]').value);
  const saved = await stateOfService();
  noKeys(saved);
  const persisted = JSON.parse(fs.readFileSync(path.join(profile, 'settings.json'), 'utf8'));
  noKeys(persisted);
  assert.ok(persisted.encrypted_key && persisted.encrypted_deepseek_key);
  assert.equal(saved.has_deepseek_api_key, true);
  assert.deepEqual(saved.runtime_config, expected);
  assert.equal(saved.effective_security.bash_timeout_seconds, 48);
  assert.equal(saved.effective_security.approval_mode, 'request_all');
  assert.equal(saved.config.stream_options_include_usage, false);
  assert.equal(saved.config.memory.enabled, false);
  assert.equal(saved.config.has_api_key, true);
  await open();
  await tab('memory');
  await set('memory.enabled', true);
  await set('memory.facts', false);
  await tab('extensions');
  await page.locator('#cfg-commands .cfg-remove').first().evaluate(button => button.click());
  assert.equal((await draft()).interfaces.custom_tools.length, 1);
  await tab('advanced');
  await editor().fill('{}');
  await page.locator('#settings-search').fill('deepseek_api_key');
  await page.locator('#settings-search').press('Enter');
  await wait(() => document.activeElement?.name === 'deepseek_api_key');
  await change(named('deepseek_api_key'), 'unused-credential-fixture');
  await click('cancel-settings');
  await wait(() => !$('settings-form').elements.deepseek_api_key.value);
  assert.deepEqual((await stateOfService()).runtime_config, expected);
  await app.close();
  app = null;
  await launch();
  await wait(cwd => state.cwd === cwd, workspace);
  const restarted = await stateOfService();
  noKeys(restarted);
  assert.deepEqual(restarted.runtime_config, expected);
  assert.equal(restarted.config.has_api_key, true);
  assert.equal(restarted.has_deepseek_api_key, true);
  assert.equal(restarted.config.has_deepseek_api_key, true);
  assert.equal(restarted.effective_security.bash_timeout_seconds, 48);
  assert.equal(restarted.config.interfaces.custom_tools[1].name, 'second_fixture');
  assert.equal(restarted.config.stream_options_include_usage, false);
  assert.equal(requests.length, 0, 'settings interactions should not contact a provider');
  await open();
  await tab('extensions');
  assert.equal(await second('name').inputValue(), 'second_fixture');
  assert.equal(await second('command').inputValue(), 'fixture-never-run\none argument');
  assert.equal(await second('enabled').isChecked(), false);
  assert.equal(await page.locator('#settings-search').inputValue(), '');
  assert.ok(await page.locator('#settings-changes').isHidden());
  await tab('memory');
  assert.equal(await field('memory.enabled').isChecked(), false);
  await set('memory.enabled', true);
  assert.equal(await field('memory.facts').isChecked(), true);
  assert.equal(await field('memory.recall_chars').inputValue(), '0');
  await tab('web');
  assert.equal(await named('deepseek_api_key').inputValue(), '');
  assert.ok(await named('clear_deepseek_api_key').isVisible());
  await change(named('clear_deepseek_api_key'), true);
  await save();
  const cleared = await stateOfService();
  assert.equal(cleared.has_deepseek_api_key, false);
  assert.equal(cleared.config.has_deepseek_api_key, false);
  assert.equal(cleared.config.has_api_key, true);
  await page.evaluate(() => submitPrompt('本地配置验收', { delivery: 'follow_up' }));
  await wait(() => !running() && state.usage.logical_turns === 1);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].authorized, true);
  assert.equal(requests[0].body.prompt_cache_key, 'fixture-route');
  assert.equal(requests[0].body.stream_options, undefined);
  await open();
  await tab('web');
  assert.ok(await named('clear_deepseek_api_key').isHidden());
  await tab('connection');
  await change(named('clear_api_key'), true);
  await save();
  assert.equal((await stateOfService()).config.has_api_key, false);
  await open();
  await tab('memory');
  await page.locator('#settings-memory .cfg-link').first().evaluate(button => button.click());
  await wait(() => $('memory-dialog').open && !$('memory-use').disabled);
  await click('memory-use');
  await wait(() => !$('memory-close').disabled && !$('memory-use').disabled && !$('memory-use').checked);
  await click('memory-close');
  const access = () => page.evaluate(() => api.request('memory_access', { session_id: state.session_id }));
  assert.deepEqual(await access(), { use: false, contribute: true });
  const originalSession = await page.evaluate(() => state.session_id);
  const updated = await page.evaluate(() => perform(() => api.request('configure', {
    interfaces: { web: { timeout_seconds: 7.5 } }, memory: { max_chars: 3100 },
  })));
  assert.deepEqual(updated.runtime_config.interfaces.web, { ...expected.interfaces.web, timeout_seconds: 7.5 });
  assert.deepEqual(updated.runtime_config.interfaces.custom_tools, expected.interfaces.custom_tools);
  assert.deepEqual(updated.runtime_config.memory, { ...expected.memory, enabled: true, max_chars: 3100 });
  assert.deepEqual(await access(), { use: false, contribute: true });
  await click('new-session');
  await wait(id => !busy && state.session_id !== id, originalSession);
  assert.deepEqual(await access(), { use: true, contribute: true });
  await page.evaluate(session_id => perform(() => api.request('resume_session', { session_id }), { navigation: true }), originalSession);
  assert.deepEqual(await access(), { use: false, contribute: true });
  assert.equal(requests.length, 1);
  assert.deepEqual(errors, []);
  console.log('PASS settings pages, search, defaults and zero, invalid edits, cancellation, custom tools, themes, encrypted keys, restart, deep merge, session access and one loopback request.');
}

main().catch(error => { console.error(error); process.exitCode = 1; }).finally(async () => {
  try { if (app) await app.close(); }
  finally {
    endpoint.closeAllConnections();
    endpoint.close();
    const target = fs.realpathSync.native(directory);
    assert.equal(path.dirname(target), root);
    assert.equal(target, directory);
    fs.rmSync(target, { recursive: true, force: true, maxRetries: 3, retryDelay: 150 });
  }
});
