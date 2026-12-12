// Main workbench → real IPC and Python service, with an isolated loopback model.
const { _electron: electron } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const root = path.resolve(__dirname, '../..'), temp = path.join(root, 'temp');
fs.mkdirSync(temp, { recursive: true });
const directory = fs.mkdtempSync(path.join(temp, 'workflows-'));
const profile = path.join(directory, 'profile'), launcher = path.join(directory, 'launch.cjs');
const projectA = path.join(directory, 'A'), projectB = path.join(directory, 'B');
const requests = [], errors = [];
let app, page, askQuestion;
const server = http.createServer((request, response) => {
  let raw = '';
  request.on('data', chunk => raw += chunk);
  request.on('end', () => {
    requests.push(JSON.parse(raw).messages);
    response.writeHead(200, { 'content-type': 'text/event-stream' });
    const send = (delta, finish_reason = null) => response.write('data: ' +
      JSON.stringify({ choices: [{ index: 0, delta, finish_reason }] }) + '\n\n');
    send({ content: '正在处理。\n' });
    // Requests 1 and 3 remain open until the UI stops the run.
    if (requests.length === 2) askQuestion = () => {
      const steps = [{ id: 'format', title: '导出', acceptance: '格式已确定', status: 'blocked', evidence: [] }];
      send({ content: '<tf-update_plan id="1">' + JSON.stringify({ explanation: '需要格式', steps }) +
        '</tf-update_plan>您想采用哪种格式？' });
      send({}, 'stop');
      response.end('data: [DONE]\n\n');
    };
  });
});

const ui = selector => page.locator(selector);
const snapshot = () => page.evaluate(() => window.thinkflow.request('get_state'));
async function choose(cwd) {
  await app.evaluate(({ dialog }, folder) => {
    dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [folder] });
  }, cwd);
  await ui('#workspace').click();
  await page.waitForFunction(folder => !busy && state.cwd === folder, cwd);
}
async function command(name) {
  await page.keyboard.press('Control+k');
  await ui('#command-search').fill(name);
  await ui('#command-search').press('Enter');
}
async function submit(text, key = 'Enter') {
  await ui('#prompt').fill(text);
  await ui('#prompt').press(key);
  await page.waitForFunction(() => !sending && !pendingInput);
}
async function composingKey(selector, key) {
  await ui(selector).evaluate((node, key) => node.dispatchEvent(new KeyboardEvent('keydown',
    { key, bubbles: true, isComposing: true, cancelable: true })), key);
}
async function start() {
  fs.mkdirSync(projectA);
  fs.mkdirSync(projectB);
  fs.writeFileSync(launcher, 'const { app, BrowserWindow } = require("electron");\n' +
    'BrowserWindow.prototype.show = function () {};\n' +
    'app.on("browser-window-created", (_, win) => { win.webContents.setBackgroundThrottling(false); win.setSize(1000,700); });\n' +
    'require(' + JSON.stringify(path.join(root, 'desktop/main.cjs')) + ');');
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const env = { ...process.env, THINKFLOW_HOME: directory, THINKFLOW_TEST_USER_DATA: profile };
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.THINKFLOW_PORTABLE_ROOT;
  const python = path.join(root, '.venv/Scripts/python.exe');
  if (fs.existsSync(python)) env.THINKFLOW_PYTHON = python;
  app = await electron.launch({ args: [launcher], env });
  page = await app.firstWindow();
  page.setDefaultTimeout(12000);
  page.on('pageerror', error => errors.push(error.message));
  assert.equal(await app.evaluate(({ app }) => app.getPath('userData')), profile);
  assert.equal(await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].isVisible()), false);
  await page.waitForFunction(() => document.getElementById('connection-label').textContent === '本地后端已连接');
}

async function draftsAndCommands() {
  const startup = '先写任务\n再选项目', original = '项目 A 的独立草稿';
  await ui('#prompt').fill(startup);
  await ui('#prompt').press('Enter');
  assert.match(await ui('#toast').innerText(), /选择工作区/);
  assert.ok((await ui('#composer-hint').boundingBox()).height > 10);
  await choose(projectA);
  assert.match(await ui('#composer-hint').innerText(), /模型和端点/);
  await ui('#prompt').fill(original);
  await ui('#restore-startup-draft').click();
  assert.equal(await ui('#prompt').inputValue(), original);
  await choose(projectB);
  assert.equal(await ui('#prompt').inputValue(), '');
  await ui('#restore-startup-draft').click();
  assert.equal(await ui('#prompt').inputValue(), startup);
  await choose(projectA);
  assert.equal(await ui('#prompt').inputValue(), original);
  assert.equal(await ui('#restore-startup-draft').isVisible(), false);
  await choose(projectB);
  assert.equal(await ui('#prompt').inputValue(), startup);
  await ui('#settings-side').click();
  await ui('[name=model]').fill('workflow-fixture');
  await ui('[name=base_url]').fill('http://127.0.0.1:' + server.address().port);
  await ui('[name=api_key]').fill('fixture-only');
  await ui('#save-settings').click();
  await ui('#settings-dialog').waitFor({ state: 'hidden' });
  await command('设置');
  await ui('#settings-dialog').waitFor();
  await ui('#cancel-settings').click();
  for (const [name, tab] of [['记忆', 'records'], ['长期目标', 'goals'], ['角色', 'roles']]) {
    await command(name);
    await ui('#memory-dialog').waitFor();
    assert.equal(await ui('#memory-tabs [aria-pressed=true]').getAttribute('data-page'), tab);
    await ui('#memory-close').click();
  }
  const initial = (await snapshot()).session_id;
  await page.keyboard.press('Control+k');
  await ui('#command-search').fill('新建会话');
  await composingKey('#command-search', 'Enter');
  await ui('#command-search').evaluate(node => node.dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true })));
  await ui('#command-search').press('Enter');
  await ui('#command-search').evaluate(node => node.dispatchEvent(new CompositionEvent('compositionend', { bubbles: true })));
  assert.equal((await snapshot()).session_id, initial);
  assert.equal(await ui('#command-dialog').isVisible(), true);
  await ui('#command-search').press('Enter');
  await page.waitForFunction(id => !busy && state.session_id !== id, initial);
  assert.equal(requests.length, 0);
}

async function filesAndStop() {
  const notes = path.join(projectB, 'notes.txt'), text = '请阅读附件';
  fs.writeFileSync(notes, 'STALE_FIXTURE');
  await ui('#attach-file').click();
  await ui('[data-path="notes.txt"]').click();
  await ui('#attach-preview-file').click();
  fs.writeFileSync(notes, 'UPDATED_FIXTURE');
  await ui('#prompt').fill(text);
  await ui('#prompt').press('Enter');
  await ui('#restore-unreceived-input').waitFor();
  await ui('#query-input-receipt').click();
  await page.waitForFunction(() => !receiptQueryBusy);
  assert.match(await ui('#input-receipt-status').innerText(), /notes.txt 已变化.*刷新文件预览/);
  assert.equal(await ui('#retry-input').isVisible(), false);
  assert.equal(requests.length, 0);
  await ui('#restore-unreceived-input').click();
  assert.equal(await ui('#prompt').inputValue(), text);
  await ui('#refresh-files').click();
  await page.waitForFunction(() => document.getElementById('preview-file-content').textContent.includes('UPDATED_FIXTURE'));
  await ui('#attach-preview-file').click();
  await submit(text);
  await page.waitForFunction(() => state.messages.at(-1)?.content.includes('正在处理'));
  assert.equal(requests.length, 1);
  assert.match(JSON.stringify(requests[0]), /UPDATED_FIXTURE/);
  assert.doesNotMatch(JSON.stringify(requests[0]), /STALE_FIXTURE/);
  const draft = '停止时请保留这份草稿';
  await page.waitForFunction(() => document.getElementById('composer').getAnimations().length === 0);
  const stop = await ui('#stop').boundingBox();
  await ui('#prompt').fill(draft);
  assert.deepEqual(await ui('#stop').boundingBox(), stop);
  const fits = await ui('#composer').evaluate(form => {
    const bounds = form.getBoundingClientRect();
    const controls = ['attach-file', 'policy-button', 'settings-top', 'thinking-button', 'input-delivery', 'stop', 'send']
      .map(id => document.getElementById(id).getBoundingClientRect());
    return controls.every((rect, i) => rect.width > 0 && rect.left >= bounds.left && rect.right <= bounds.right &&
      (!i || controls[i - 1].right <= rect.left));
  });
  assert.equal(fits, true);
  await ui('#close-ledger').click();
  await ui('#toggle-session-search').click();
  await ui('#session-search').fill('搜索');
  await composingKey('#session-search', 'Escape');
  assert.equal(await ui('#session-search').isVisible(), true);
  await ui('#session-search').press('Escape');
  assert.equal(await ui('#session-search').isVisible(), false);
  await composingKey('#prompt', 'Escape');
  assert.equal((await snapshot()).status, 'running');
  for (const task of ['任务一', '任务二', '任务三']) await submit(task, 'Alt+Enter');
  await ui('#prompt').fill(draft);
  await ui('#prompt').press('Escape');
  await page.waitForFunction(() => !busy && state.status === 'cancelled' && state.queue_paused);
  assert.equal(await ui('#prompt').inputValue(), draft);
}

async function pausedQueue() {
  const initial = (await snapshot()).session_id;
  await ui('.queue-remove').first().click();
  await ui('.queue-edit').first().click();
  await ui('#queue-edit-prompt').fill('已编辑');
  await ui('#save-queue-edit').click();
  await ui('#queue-edit-dialog').waitFor({ state: 'hidden' });
  await ui('#new-session').click();
  await page.waitForFunction(id => !busy && state.session_id !== id, initial);
  await ui('[data-session-id="' + initial + '"]').click();
  await page.waitForFunction(id => !busy && state.session_id === id, initial);
  await ui('.queue-remove').last().click();
  await page.waitForFunction(() => !busy && queue.length === 1);
  assert.equal(await ui('.queue-edit').isEnabled(), true);
  assert.equal(await ui('.queue-remove').isEnabled(), true);
  const result = await snapshot();
  assert.equal(result.queue_paused, true);
  assert.deepEqual(result.input_queue.map(item => item.prompt), ['已编辑']);
  assert.equal(requests.length, 1);
  await ui('#new-session').click();
  await page.waitForFunction(id => !busy && state.session_id !== id, initial);
}

async function fullQueue() {
  await submit('请在导出前询问格式');
  await page.waitForFunction(() => state.messages.at(-1)?.content.includes('正在处理'));
  const waiting = Array.from({ length: 20 }, (_, i) => '排队 ' + (i + 1));
  for (const task of waiting) await submit(task, 'Alt+Enter');
  await ui('#prompt').fill('CSV');
  assert.equal(await ui('#send').isDisabled(), true);
  askQuestion();
  await page.waitForFunction(() => state.status === 'awaiting_input');
  assert.equal(await ui('#send').getAttribute('aria-label'), '回复当前问题');
  assert.equal(await ui('#send').isEnabled(), true);
  assert.match(await ui('#queue-reason').innerText(), /等待您回答/);
  const reason = await ui('#queue-reason').boundingBox(), extras = await ui('#input-extras').boundingBox();
  assert.ok(reason.y >= extras.y && reason.y + reason.height <= extras.y + extras.height);
  await ui('#prompt').press('Enter');
  await page.waitForFunction(() => state.status === 'running' && state.messages.at(-1)?.content.includes('正在处理'));
  const result = await snapshot();
  assert.equal(requests.length, 3);
  assert.match(JSON.stringify(requests[2]), /CSV/);
  assert.deepEqual(result.input_queue.filter(item => item.status !== 'running').map(item => item.prompt), waiting);
  await ui('#stop').click();
  await page.waitForFunction(() => !busy && state.status === 'cancelled');
}

(async () => {
  try {
    await start();
    for (const test of [draftsAndCommands, filesAndStop, pausedQueue, fullQueue]) {
      await test();
      console.log('PASS', test.name);
    }
    assert.deepEqual(errors, []);
    console.log('Loopback model requests:', requests.length);
  } finally {
    if (app) await app.close();
    server.closeAllConnections();
    server.close();
    assert.equal(path.dirname(fs.realpathSync(directory)), fs.realpathSync(temp));
    fs.rmSync(directory, { recursive: true, force: true, maxRetries: 5 });
  }
})().catch(error => { console.error(error, errors); process.exitCode = 1; });
