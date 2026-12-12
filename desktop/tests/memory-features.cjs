/* Run with node desktop/tests/electron-memory.cjs --features. */
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

module.exports = async function checkFeatures({ page, app, workspace, fixture, requests, base_url }) {
  const wait = (fn, arg, timeout = 8000) => page.waitForFunction(fn, arg, { timeout, polling: 35 });
  const click = async selector => {
    await wait(s => {
      const node = document.querySelector(s);
      return node && !node.disabled && !node.closest('[inert]') && node.getClientRects().length;
    }, selector);
    await page.evaluate(s => document.querySelector(s).click(), selector);
  };
  const tab = name => click('#memory-tabs [data-page=' + name + ']');
  const input = (selector, value) => page.locator(selector).fill(value);
  const change = async id => {
    await click('#' + id);
    await wait(() => !$('memory-close').disabled);
  };
  const open = async () => {
    await click('#more-menu summary');
    await click('#open-memory');
  };
  await page.evaluate(base_url => perform(() => api.request('configure', {
    base_url, model: 'offline-fixture', memory: { max_chars: 4321, recall_chars: 503 },
  })), base_url);
  await open();
  await tab('roles');
  assert.equal(await page.locator('#roles-enabled').isChecked(), false);
  await change('roles-enabled');
  await click('#role-new summary');
  await input('#role-form input', '本地测试');
  await input('#role-form textarea', 'ROLE-FIXTURE-749');
  await click('#role-form .primary-button');
  await wait(() => $('role-list').textContent.includes('ROLE-FIXTURE-749'));
  await tab('goals');
  assert.equal(await page.locator('#goals-enabled').isChecked(), false);
  await change('goals-enabled');
  async function addGoal(mode) {
    await click('#goal-new summary');
    await input('#goal-form [name=title]', '检查测试记录 ' + mode);
    await input('#goal-form [name=stop_condition]', '达到一次检查');
    await input('#goal-form [name=due_at]', '2020-01-10T09:00');
    await page.locator('#goal-form select').selectOption(mode);
    await click('#goal-form .primary-button');
    await wait(m => $('goal-list').textContent.includes('检查测试记录 ' + m), mode);
  }
  await addGoal('remind');
  await wait(() => !$('memory-reminder').hidden);
  assert.equal(requests.length, 0);
  await click('#goal-list button');
  await wait(() => $('goal-list').textContent.includes('次数用尽'));
  await tab('options');
  for (const key of ['conversations', 'facts', 'failures', 'semantic', 'time_context', 'cache_compare']) {
    const id = 'memory-' + key;
    assert.equal(await page.locator('#' + id).isChecked(), false);
    await change(id);
    assert.equal(await page.locator('#' + id).isChecked(), true);
  }
  await change('memory-temporary');
  assert.equal(await page.locator('[data-page=records]').isDisabled(), true);
  await change('memory-temporary');
  await change('memory-enabled');
  assert.equal(await page.locator('[data-page=records]').isDisabled(), true);
  await change('memory-enabled');
  assert.equal(await page.evaluate(() => state.config.memory.max_chars), 4321);
  assert.equal(await page.evaluate(() => state.config.memory.recall_chars), 503);
  await tab('goals');
  await addGoal('auto');
  assert.equal(requests.length, 0);
  await click('#memory-close');
  await wait(() => !running() && state.assistant.goals.some(goal => goal.mode === 'auto' && goal.status === 'completed'), null, 23000);
  assert.equal(requests.length, 1);
  assert.match(JSON.stringify(requests[0]), /ROLE-FIXTURE-749/);
  assert.match(JSON.stringify(requests[0]), /检查测试记录 auto/);
  console.log('PASS explicit opt-ins, reminder without model, scheduled local run, role in request');

  await open();
  await tab('options');
  await page.locator('#memory-layout').selectOption('tail');
  await wait(() => state.config.memory.cache_layout === 'tail' && !$('memory-close').disabled);
  await click('#memory-close');
  await page.evaluate(() => submitPrompt('测试另一种布局', { delivery: 'follow_up' }));
  await wait(() => !running() && state.usage.logical_turns >= 2);
  await open();
  await tab('options');
  await wait(() => $('memory-cache').querySelectorAll('tbody tr').length === 2);
  assert.match(await page.locator('#memory-cache').textContent(), /25\.0%/);
  assert.equal(requests.length, 2);
  const access = () => page.evaluate(() => api.request('memory_access', { session_id: state.session_id }));
  const old = await page.evaluate(() => state.session_id);
  await change('memory-use');
  assert.deepEqual(await access(), { use: false, contribute: true });
  await change('memory-contribute');
  assert.deepEqual(await access(), { use: false, contribute: false });
  await click('#memory-close');
  await page.evaluate(() => submitPrompt('PRIVATE-NO-MEMORY-329', { delivery: 'follow_up' }));
  await wait(() => !running() && state.usage.logical_turns >= 3);
  assert.doesNotMatch(JSON.stringify(requests[2]), /项目规则/);
  const search = await page.evaluate(() => api.request('memory_list', {
    session_id: state.session_id, query: 'PRIVATE-NO-MEMORY-329',
  }));
  assert.deepEqual(search.items, []);
  assert.deepEqual(search.refs, []);
  await page.evaluate(() => perform(() => api.request('new_session'), { navigation: true }));
  assert.deepEqual(await access(), { use: true, contribute: true });
  await page.evaluate(session_id => perform(() => api.request('resume_session', { session_id }), { navigation: true }), old);
  assert.deepEqual(await access(), { use: false, contribute: false });
  await open();
  await tab('options');
  await change('memory-use');
  assert.deepEqual(await access(), { use: true, contribute: false });
  console.log('PASS independent use/contribute, no injection or save, fresh session defaults and restore');
  await tab('records');
  await click('#memory-add');
  await page.locator('#memory-kind').selectOption('preference');
  await input('#memory-text', '本项目优先离线测试');
  await click('#memory-save');
  await wait(() => $('memory-content').textContent.includes('本项目优先离线测试'));

  const destination = path.join(fixture, 'destination');
  fs.mkdirSync(destination);
  await app.evaluate(({ dialog }, target) => {
    dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [target] });
    dialog.showMessageBox = async (_, options) => {
      process.sharePreview = options.detail;
      return { response: 1 };
    };
  }, destination);
  await assert.rejects(page.evaluate(() => api.request('memory_share', { session_id: state.session_id, target_cwd: 'not-allowed' })), /不支持/);
  await click('#memory-actions [data-action=share]');
  await wait(() => $('memory-status').textContent.includes('已将这条记忆'));
  assert.match(await app.evaluate(() => process.sharePreview), /本项目优先离线测试/);
  await tab('data');
  await input('#memory-filename', '备份测试.json');
  await change('memory-backup');
  const backup = path.join(workspace, '.thinkflow', 'backups', '备份测试.json');
  assert.ok(fs.existsSync(backup));
  await page.evaluate(() => { window.confirm = message => message.includes('备份测试.json'); });
  await change('memory-restore');
  assert.match(await page.locator('#memory-status').textContent(), /已合并/);
  await click('#memory-close');
  await click('#workspace');
  await wait(cwd => state.cwd === cwd && !busy, destination);
  await open();
  await wait(() => $('memory-meta').textContent.includes('共享') && $('memory-content').textContent.includes('本项目优先离线测试'));
  assert.equal(await page.locator('.memory-item').count(), 1);
  assert.equal(requests.length, 3);
  console.log('PASS actual layout comparison, project preference, share preview, backup and restore');
};
