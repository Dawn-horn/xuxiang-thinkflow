/* Exercise only a disposable copy of the portable build. Never display test windows. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { _electron: electron } = require('playwright');

const packageDirectory = process.argv[2];
if (!packageDirectory) throw new Error('Pass the assembled ThinkFlow portable directory');
const testRoot = path.resolve(__dirname, '../temp');
fs.mkdirSync(testRoot, { recursive: true });
const fixture = fs.mkdtempSync(path.join(testRoot, 'portable-relocation-'));
const original = path.join(fixture, 'Original folder');
const relocated = path.join(fixture, 'Moved folder 便携');
const memoryMarker = 'THINKFLOW_RELOCATABLE_MEMORY_FIXTURE';
const draft = '保留这一份草稿';
const apiKey = 'portable-key-fixture-only';
let application;
const requests = [];
const server = http.createServer((request, response) => {
  let body = '';
  request.setEncoding('utf8');
  request.on('data', chunk => { body += chunk; });
  request.on('end', () => {
    requests.push({ body: JSON.parse(body), authorized: request.headers.authorization === `Bearer ${apiKey}` });
    response.writeHead(200, { 'Content-Type': 'text/event-stream' });
    response.end('data: {"choices":[{"delta":{"content":"本地验证成功"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n');
  });
});

const rpc = (page, method, params = {}) => page.evaluate(
  ({ method, params }) => window.thinkflow.request(method, params), { method, params }
);

async function launch(root) {
  const home = path.join(root, '.thinkflow-home');
  const profile = path.join(home, 'desktop');
  const temp = path.join(home, 'tmp');
  const roaming = path.join(home, 'profile', 'Roaming');
  const local = path.join(home, 'profile', 'Local');
  for (const directory of [profile, temp, roaming, local]) fs.mkdirSync(directory, { recursive: true });
  const env = {
    ...process.env,
    PATH: path.join(process.env.SystemRoot || 'C:\\Windows', 'System32'),
    APPDATA: roaming,
    LOCALAPPDATA: local,
    TEMP: temp,
    TMP: temp,
    THINKFLOW_PORTABLE_ROOT: root,
    THINKFLOW_HOME: path.join(fixture, 'incorrect-host-home'),
    THINKFLOW_TEST_USER_DATA: path.join(fixture, 'incorrect-host-profile'),
    THINKFLOW_PYTHON: path.join(fixture, 'nonexistent-host-python.exe'),
  };
  for (const key of ['ELECTRON_RUN_AS_NODE', 'NODE_OPTIONS', 'NODE_PATH', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'DEEPSEEK_API_KEY']) delete env[key];
  const launcher = path.join(root, 'test-portable.cjs');
  fs.writeFileSync(launcher, `
    const { app, BrowserWindow, dialog } = require('electron');
    BrowserWindow.prototype.show = function () {};
    app.on('browser-window-created', (_, win) => win.webContents.setBackgroundThrottling(false));
    dialog.showErrorBox = (title, message) => console.error(title, message);
    require('./desktop/main.cjs');
  `);
  application = await electron.launch({
    executablePath: path.join(root, '.runtime', 'electron', 'electron.exe'),
    args: [`--user-data-dir=${profile}`, launcher],
    env,
  });
  const page = await application.firstWindow();
  assert.equal(await application.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible()), false);
  await page.waitForFunction(() => document.getElementById('connection-label').textContent === '本地后端已连接');
  const actual = await application.evaluate(({ app }) => ({
    exe: app.getPath('exe'), appData: app.getPath('appData'), userData: app.getPath('userData'),
    sessionData: app.getPath('sessionData'), temp: app.getPath('temp'),
    logs: app.getPath('logs'), crashDumps: app.getPath('crashDumps'),
  }));
  assert.equal(actual.exe, path.join(root, '.runtime', 'electron', 'electron.exe'));
  assert.equal(actual.appData, home);
  assert.equal(actual.userData, profile);
  assert.equal(actual.sessionData, path.join(profile, 'browser'));
  assert.equal(actual.temp, temp);
  assert.equal(actual.logs, path.join(profile, 'logs'));
  assert.equal(actual.crashDumps, path.join(profile, 'crash-dumps'));
  return page;
}

async function main() {
  fs.mkdirSync(original);
  for (const directory of ['.runtime', 'desktop', 'src']) {
    fs.cpSync(path.join(packageDirectory, directory), path.join(original, directory), { recursive: true });
  }
  const workspace = path.join(original, 'workspace');
  fs.mkdirSync(workspace);
  const memoryDir = path.join(original, '.thinkflow-home', 'memory');
  fs.mkdirSync(memoryDir, { recursive: true });
  fs.writeFileSync(path.join(memoryDir, 'MEMORY.md'), memoryMarker, 'utf8');
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let page = await launch(original);
  await application.evaluate(({ dialog }, folder) => {
    dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [folder] });
  }, workspace);
  await page.locator('#workspace').click();
  await page.waitForFunction(() => document.getElementById('workspace-name').textContent === 'workspace');
  const initial = await rpc(page, 'get_state');
  assert.equal(initial.cwd, workspace);
  assert.match(initial.workspace_key, /^portable:workspace$/);
  const endpoint = `http://127.0.0.1:${server.address().port}`;
  await page.locator('#settings-side').click();
  await page.locator('[name=model]').fill('local-portable-fixture');
  await page.locator('[name=base_url]').fill(endpoint);
  await page.locator('[name=api_key]').fill(apiKey);
  await page.locator('#save-settings').click();
  await page.locator('#settings-dialog').waitFor({ state: 'hidden' });
  await page.locator('#prompt').fill('验证便携模型服务');
  await page.locator('#send').click();
  await page.waitForFunction(() => document.querySelector('#message-list').textContent.includes('本地验证成功'));
  await page.waitForFunction(() => !running());
  const sent = JSON.stringify(requests);
  assert.equal(sent.split(memoryMarker).length - 1, 1);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].authorized, true);
  await page.locator('#prompt').fill(draft);
  await application.close();
  application = null;

  fs.cpSync(original, relocated, { recursive: true });
  fs.rmSync(original, { recursive: true, maxRetries: 4, retryDelay: 100 });
  page = await launch(relocated);
  const state = await rpc(page, 'get_state');
  assert.equal(state.cwd, path.join(relocated, 'workspace'));
  assert.equal(state.session_id, initial.session_id);
  assert.equal(state.config.base_url, endpoint);
  assert.equal(state.config.has_api_key, true);
  const saved = fs.readFileSync(path.join(relocated, '.thinkflow-home', 'desktop', 'settings.json'), 'utf8');
  assert.equal(saved.includes(apiKey), false);
  assert.ok(JSON.parse(saved).encrypted_key);
  assert.ok(state.messages.some(message => message.content === '本地验证成功'));
  assert.equal(await page.locator('#prompt').inputValue(), draft);
  assert.equal(fs.existsSync(path.join(fixture, 'incorrect-host-home')), false);
  assert.equal(fs.existsSync(path.join(fixture, 'incorrect-host-profile')), false);
  console.log('Relocated portable Electron and Python kept settings, workspace, session, draft and memory');
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
}).finally(async () => {
  if (application) await application.close();
  server.closeAllConnections();
  server.close();
  fs.rmSync(fixture, { recursive: true, maxRetries: 4, retryDelay: 100 });
});
