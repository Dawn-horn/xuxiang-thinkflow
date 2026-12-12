/* Hidden Electron + private Python service + loopback-only model fixture. */
const { _electron: electron } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');

const desktop = path.resolve(__dirname, '..');
const testRoot = fs.realpathSync(desktop);
const fixture = fs.mkdtempSync(path.join(testRoot, 'temp-memory-'));
const workspace = path.join(fixture, 'work'), profile = path.join(fixture, 'profile');
const launcher = path.join(fixture, 'launch.cjs');
const requests = [];
const features = process.argv.includes('--features');
let app;
const endpoint = http.createServer((request, response) => {
  let body = '';
  request.setEncoding('utf8').on('data', chunk => { body += chunk; });
  request.on('end', () => {
    requests.push(JSON.parse(body));
    const content = !features && requests.length === 1 ? '<tf-write id="1" path="index.ts">fixture</tf-write>完成。' : '完成。';
    const frame = { choices: [{ delta: { content }, finish_reason: 'stop' }],
      usage: { prompt_tokens: 200, completion_tokens: 30, prompt_cache_hit_tokens: 50, prompt_cache_miss_tokens: 150 } };
    response.writeHead(200, { 'content-type': 'text/event-stream' });
    response.end('data: ' + JSON.stringify(frame) + '\n\ndata: [DONE]\n\n');
  });
});

async function main() {
  await new Promise(resolve => endpoint.listen(0, '127.0.0.1', resolve));
  const env = { ...process.env, THINKFLOW_TEST_USER_DATA: profile, THINKFLOW_HOME: path.join(fixture, 'home') };
  delete env.THINKFLOW_PORTABLE_ROOT;
  delete env.ELECTRON_RUN_AS_NODE;
  const memory = path.join(workspace, '.thinkflow', 'memory');
  fs.mkdirSync(memory, { recursive: true });
  const original = '<b>项目规则</b>\n' + '文本'.repeat(4123) + '\n原文结尾';
  fs.writeFileSync(path.join(memory, 'MEMORY.md'), original);
  fs.writeFileSync(launcher, `
    const { app, BrowserWindow } = require('electron');
    BrowserWindow.prototype.show = function () {};
    app.on('browser-window-created', (_, win) => win.webContents.setBackgroundThrottling(false));
    require(${JSON.stringify(path.join(desktop, 'main.cjs'))});
  `);
  app = await electron.launch({ args: [launcher], env });
  assert.equal(await app.evaluate(({ app }) => app.getPath('userData')), profile);
  const page = await app.firstWindow(), errors = [];
  page.on('pageerror', error => errors.push(error.message));
  page.setDefaultTimeout(8000);
  const byId = id => page.locator('#' + id);
  const action = name => page.locator('#memory-actions [data-action=' + name + ']');
  const waitForText = (id, value) => page.waitForFunction(([id, value]) =>
    document.getElementById(id).textContent.includes(value), [id, value]);
  await page.waitForFunction(() => connected);
  await app.evaluate(({ dialog, BrowserWindow }, folder) => {
    dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [folder] });
    BrowserWindow.getAllWindows()[0].setSize(1000, 700);
  }, workspace);
  await byId('workspace').click();
  await page.waitForFunction(() => state.session_id && !busy);
  const base_url = 'http://127.0.0.1:' + endpoint.address().port;
  if (features) {
    await require('./memory-features.cjs')({ page, app, requests, workspace, fixture, base_url });
    assert.deepEqual(errors, []);
    return;
  }
  await page.locator('#more-menu summary').click();
  await byId('open-memory').click();
  await byId('memory-more').click();
  await waitForText('memory-content', '原文结尾');
  assert.equal(await byId('memory-content').textContent(), original);
  assert.equal(await page.locator('#memory-content b, #memory-actions button').count(), 0);
  await byId('memory-close').click();

  await page.evaluate(url => perform(() => api.request('configure', { model: 'memory-test', base_url: url })), base_url);
  await byId('prompt').fill('写入 index.ts');
  await byId('prompt').press('Enter');
  await page.waitForFunction(() => !running() && !sending && state.ledger.some(row => row.tool === 'write'));
  await byId('thinking-button').click();
  await waitForText('context-cache-hit', '25.0%');
  await byId('context-memory').click();
  await byId('memory-last').click();
  await waitForText('memory-ref', 'memory:p:');
  await byId('memory-all').click();
  await byId('memory-query').fill('index.ts');
  await waitForText('memory-content', 'index.ts');
  await action('pin').click();
  await action('unpin').waitFor();
  await action('correct').click();
  await byId('memory-text').fill('文'.repeat(501));
  assert.ok(await byId('memory-save').isDisabled());
  await byId('memory-text').fill('保留入口文件 index.ts');
  await byId('memory-text').press('Escape');
  await page.locator('#discard-dialog [value=keep]').click();
  assert.equal(await byId('memory-text').inputValue(), '保留入口文件 index.ts');
  await byId('memory-save').click();
  await action('revert').waitFor();
  assert.ok(await action('unpin').isVisible());
  await action('archive').click();
  await action('restore').waitFor();
  assert.equal(await page.locator('#memory-actions button').count(), 1);
  await action('restore').click();
  await action('revert').click();
  await page.waitForFunction(() => document.getElementById('memory-status').textContent.includes('撤销纠正成功'));
  await action('unpin').click();
  await action('pin').waitFor();
  await page.evaluate(() => { document.documentElement.dataset.theme = 'dark'; });
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(1380, 900));
  await page.waitForFunction(() => innerWidth > 1100);
  assert.ok(await page.evaluate(() => {
    const dialog = document.getElementById('memory-dialog');
    return dialog.scrollWidth === dialog.clientWidth && dialog.offsetHeight <= innerHeight;
  }));

  await assert.rejects(page.evaluate(() => api.request('memory_read', {
    session_id: state.session_id, ref: 'memory:p:1234567890abcdef', offset: -1,
  })), /读取位置/);
  const old = await page.evaluate(() => state.session_id);
  await page.evaluate(async () => applyState(await api.request('new_session'), { navigation: true }));
  await byId('memory-dialog').waitFor({ state: 'hidden' });
  await assert.rejects(page.evaluate(session_id => api.request('memory_list', { session_id, query: '' }), old));
  assert.deepEqual(errors, []);
  assert.equal(requests.length, 1);
  console.log('PASS memory dialog, source paging, search, six actions, cache, session isolation and IPC validation');
}

main().catch(error => { console.error(error); process.exitCode = 1; }).finally(async () => {
  if (app) await app.close();
  endpoint.closeAllConnections();
  endpoint.close();
  const target = fs.realpathSync(fixture);
  assert.equal(path.dirname(target), testRoot);
  assert.equal(target, fixture);
  fs.rmSync(target, { recursive: true, force: true, maxRetries: 3 });
});
