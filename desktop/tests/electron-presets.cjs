/* Real Electron preset lifecycle using isolated state and loopback-only addresses. */
const { _electron: electron } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');

async function main() {
  const root = await fs.realpath(os.tmpdir());
  const directory = await fs.mkdtemp(path.join(root, 'thinkflow-presets-'));
  const launcher = path.join(directory, 'launch.cjs'), workspace = path.join(directory, 'workspace');
  const env = { ...process.env, THINKFLOW_TEST_USER_DATA: path.join(directory, 'profile'), THINKFLOW_HOME: path.join(directory, 'home'),
    PYTHONDONTWRITEBYTECODE: '1', NO_PROXY: '127.0.0.1' };
  for (const key of ['ELECTRON_RUN_AS_NODE', 'THINKFLOW_PORTABLE_ROOT', 'DEEPSEEK_API_KEY', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY']) delete env[key];
  const requests = [], servers = [];
  async function endpoint(name) {
    const server = http.createServer(async (req, res) => {
      let text = '';
      for await (const chunk of req) text += chunk;
      const body = text ? JSON.parse(text) : {};
      requests.push({ name, model: body.model, stream: body.stream, authorization: req.headers.authorization });
      if (body.stream) {
        res.writeHead(200, { 'content-type': 'text/event-stream' });
        res.end('data: {"choices":[{"index":0,"delta":{"content":"已完成。"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n');
      } else {
        res.writeHead(200, { 'content-type': 'application/json' });
        res.end(JSON.stringify(req.method === 'GET' ? { data: [{ id: name + '-only' }] } : { model: body.model, choices: [{}] }));
      }
    });
    servers.push(server);
    await new Promise((resolve, reject) => server.on('error', reject).listen(0, '127.0.0.1', resolve));
    return 'http://127.0.0.1:' + server.address().port + '/v1';
  }
  const errors = [];
  let application, page;

  async function launch() {
    application = await electron.launch({ args: ['--disable-backgrounding-occluded-windows', launcher], env });
    page = await application.firstWindow();
    page.setDefaultTimeout(10000);
    assert.equal(await application.evaluate(({ app }) => app.getPath('userData')), env.THINKFLOW_TEST_USER_DATA);
    assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible()), false);
    page.on('pageerror', error => errors.push(error.message));
    await page.waitForFunction(() => document.getElementById('connection-label').textContent === '本地后端已连接');
  }
  async function openSettings() {
    await page.locator('#settings-side').click();
    await page.locator('#settings-dialog').waitFor({ state: 'visible' });
  }
  async function config() { return (await page.evaluate(() => window.thinkflow.request('get_state'))).config; }
  function card(id) { return page.locator(`[data-preset=${id}]`); }
  function model() { return page.locator('[name=model]'); }
  function effort(level) { return page.locator(`#preset-efforts [value=${level}]`); }
  async function fillConnection(name, url) {
    await model().fill(name);
    await page.locator('[name=base_url]').fill(url);
  }
  async function awaitToast(text) { await page.locator('#toast').filter({ hasText: text }).waitFor({ state: 'visible' }); }
  async function enable(cardId, label = cardId) {
    await card(cardId).getByRole('button', { name: '启用', exact: true }).click();
    await awaitToast(`已启用「${label}」`);
  }
  async function sendTask(name) {
    const count = requests.length;
    await page.locator('#prompt').fill('测试连接 ' + name);
    await page.locator('#send').click();
    await page.waitForFunction(n => !running() && !sending && state.messages.some(item => item.content === '测试连接 ' + n), name);
    assert.equal(requests.length, count + 1);
    assert.equal(requests.at(-1).stream, true);
    assert.equal(requests.at(-1).model, name);
  }
  async function saveAndReopen() {
    await page.locator('#save-settings').click();
    await page.locator('#settings-dialog').waitFor({ state: 'hidden' });
    await openSettings();
    await checkUntested();
  }
  async function checkUntested() {
    assert.match(await page.locator('#model-probe-result').textContent(), /当前连接尚未测试/);
    assert.equal(await page.locator('#model-catalog-list button').count(), 0);
  }

  try {
    await fs.mkdir(workspace);
    await fs.writeFile(launcher, `
      const { app, BrowserWindow } = require('electron');
      BrowserWindow.prototype.show = function () {};
      app.on('browser-window-created', (_, win) => win.webContents.setBackgroundThrottling(false));
      require(${JSON.stringify(path.resolve(__dirname, '../main.cjs'))});
    `);
    const alpha = await endpoint('alpha'), beta = await endpoint('beta');
    await launch();
    await application.evaluate(({ dialog }, folder) => {
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [folder] });
    }, workspace);
    await page.locator('#workspace').click();
    await page.waitForFunction(() => state.session_id && !busy);
    await openSettings();
    await fillConnection('alpha', alpha);
    await page.locator('[name=api_key]').fill('fake-key-for-alpha');
    await page.locator('#save-settings').click();
    await page.locator('#settings-dialog').waitFor({ state: 'hidden' });
    assert.equal((await config()).has_api_key, true);

    await openSettings();
    await model().fill('draft');
    await page.locator('#preset-add').click();
    assert.equal(await page.evaluate(() => hasPresetChanges()), false);
    await model().fill('temporary');
    assert.equal(await page.evaluate(() => hasPresetChanges()), true);
    await page.getByRole('button', { name: '退出编辑' }).click();
    assert.equal(await model().inputValue(), 'draft');
    await model().fill('alpha');
    await page.locator('#preset-add').click();
    await effort('low').check();
    await effort('none').check();
    await page.locator('#save-settings').click();
    await card('alpha').waitFor({ state: 'visible' });
    await enable('alpha');
    let current = await config();
    assert.equal(current.active_provider, 'alpha');
    assert.ok(current.providers.alpha.supported_efforts.includes(current.reasoning_effort));
    assert.equal(current.has_api_key, true);

    await model().fill('draft-alpha');
    await page.locator('[name=api_key]').fill('fake-key-for-alpha');
    await page.locator('#preset-add').click();
    await fillConnection('beta', beta);
    for (const field of ['api_key', 'clear_api_key']) {
      assert.ok(await page.locator('[name=' + field + ']').isHidden());
      assert.ok(await page.locator('[name=' + field + ']').isDisabled());
    }
    assert.ok(await page.locator('#model-probe').isHidden());
    assert.ok(await page.locator('[name=thinking_mode]').isHidden());
    await effort('max').check();
    await page.locator('#save-settings').click();
    await card('beta').waitFor({ state: 'visible' });
    assert.equal((await config()).active_provider, 'alpha');
    assert.equal(await model().inputValue(), 'draft-alpha');
    assert.equal(await page.locator('[name=base_url]').inputValue(), alpha);
    assert.equal(await page.locator('[name=api_key]').inputValue(), 'fake-key-for-alpha');
    assert.ok(await page.locator('[name=api_key]').isEnabled());
    await model().fill('alpha');
    await page.locator('#save-settings').click();
    await page.locator('#settings-dialog').waitFor({ state: 'hidden' });
    await sendTask('alpha');
    await openSettings();
    await page.locator('#model-catalog').click();
    await page.getByRole('button', { name: 'alpha-only' }).waitFor();
    await page.locator('#model-probe').click();
    await page.locator('#model-probe-result').filter({ hasText: '连接测试通过 · alpha' }).waitFor();

    // Delay the IPC delivery of a real A response so that B is active when it arrives.
    await application.evaluate(({ ipcMain }, channel) => {
      const handle = ipcMain._invokeHandlers.get(channel);
      ipcMain.removeHandler(channel);
      ipcMain.handle(channel, async (event, method, params) => {
        const result = await handle(event, method, params);
        if (method === 'model_catalog') await new Promise(resolve => { global.releaseCatalog = resolve; });
        return result;
      });
    }, 'thinkflow:request');
    await page.evaluate(() => { window.delayedCatalog = runModelTool('model_catalog'); });
    await enable('beta');
    await checkUntested();
    await application.evaluate(() => global.releaseCatalog());
    await page.evaluate(() => window.delayedCatalog);
    await checkUntested();
    assert.deepEqual(await page.evaluate(() => readLocal(modelEndpointKey(), [])), []);
    current = await config();
    assert.equal(current.model, 'beta');
    assert.equal(current.reasoning_effort, 'max');
    assert.equal(current.has_api_key, false);
    assert.equal(await page.locator('[name=api_key]').inputValue(), '');
    await page.locator('[name=api_key]').fill('fake-key-for-beta');
    await page.locator('#save-settings').click();
    await page.locator('#settings-dialog').waitFor({ state: 'hidden' });
    await sendTask('beta');
    await openSettings();
    await page.locator('#model-probe').click();
    await page.locator('#model-probe-result').filter({ hasText: '连接测试通过 · beta' }).waitFor();
    for (const request of requests) assert.equal(request.authorization, 'Bearer fake-key-for-' + request.name);

    await card('beta').getByRole('button', { name: '编辑', exact: true }).click();
    assert.equal(await effort('max').isChecked(), true);
    await model().fill('beta-new');
    await effort('max').uncheck();
    await effort('minimal').check();
    await page.locator('#save-settings').click();
    await awaitToast('已保存预设「beta-new」');
    current = await config();
    assert.equal(current.model, 'beta-new');
    assert.equal(current.reasoning_effort, 'minimal');
    assert.equal(await model().inputValue(), 'beta-new');
    assert.ok(await page.locator('#settings-changes').isHidden());
    await checkUntested();

    await page.locator('#model-probe').click();
    await page.locator('#model-probe-result').filter({ hasText: '连接测试通过 · beta-new' }).waitFor();
    await page.locator('[name=api_key]').fill('fake-key-for-beta');
    await fillConnection('alpha', alpha);
    await page.locator('[name=base_url]').blur();
    assert.equal(await page.locator('[name=api_key]').inputValue(), '');
    await saveAndReopen();
    assert.equal((await config()).has_api_key, false);
    await enable('beta', 'beta-new');

    await card('alpha').getByRole('button', { name: '编辑', exact: true }).click();
    assert.equal(await effort('none').isChecked(), true);
    await page.locator('#cancel-settings').click();
    await page.locator('#settings-dialog').waitFor({ state: 'hidden' });
    await openSettings();
    await page.locator('#preset-efforts').waitFor({ state: 'hidden' });
    assert.equal(await model().inputValue(), 'beta-new');
    await card('alpha').getByRole('button', { name: '删除', exact: true }).click();
    await card('alpha').waitFor({ state: 'detached' });

    await application.close();
    application = null;
    await launch();
    await openSettings();
    await card('beta').locator('.preset-card-badge').waitFor({ state: 'visible' });
    assert.equal(await model().inputValue(), 'beta-new');
    assert.equal(await card('alpha').count(), 0);
    await card('beta').getByRole('button', { name: '删除', exact: true }).click();
    await card('beta').waitFor({ state: 'detached' });
    current = await config();
    assert.equal(current.active_provider, '');
    assert.deepEqual(current.providers, {});
    assert.equal(current.model, 'beta-new');
    await page.locator('#preset-save-current').click();
    await card('beta-new').waitFor({ state: 'visible' });
    assert.deepEqual(errors, []);
    console.log('Passed preset lifecycle, connection drafts, two-origin credential isolation, diagnostic reset and delayed catalog checks.');
  } catch (error) {
    if (page && !page.isClosed()) console.error(errors, await page.evaluate(() => ({
      status: state.status, busy, error: $('error-text').textContent, settings: $('settings-error').textContent,
    })));
    throw error;
  } finally {
    for (const server of servers) server.close();
    try { if (application) await application.close(); }
    finally {
      assert.equal(path.dirname(await fs.realpath(directory)), root);
      await fs.rm(directory, { recursive: true, force: true });
    }
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
