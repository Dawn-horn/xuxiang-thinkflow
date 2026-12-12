/* Settings layout and interaction regression using isolated Electron state. */
'use strict';

const { _electron: electron } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');

const SETTINGS_PAGES = ['connection', 'models', 'context', 'tools', 'runtime', 'memory', 'cache',
  'appearance', 'security', 'web', 'image', 'extensions', 'skills', 'advanced'];
const CONNECTION_CONTROLS = [
  '[name=provider]', '[name=model]', '[name=base_url]', '[name=api_path]', '[name=api_key]',
  '[name=thinking_mode]', '[name=reasoning_effort]', '#model-probe', '#model-catalog',
];

async function main() {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'thinkflow-settings-layout-'));
  const env = {
    ...process.env,
    THINKFLOW_HOME: path.join(directory, 'home'),
    THINKFLOW_TEST_USER_DATA: path.join(directory, 'profile'),
  };
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.THINKFLOW_PORTABLE_ROOT;
  const localPython = path.resolve(__dirname, '../../.venv/Scripts/python.exe');
  if (!env.THINKFLOW_PYTHON && await fs.stat(localPython).then(() => true, () => false)) env.THINKFLOW_PYTHON = localPython;

  let application;
  try {
    application = await electron.launch({ args: [path.resolve(__dirname, '..')], env });
    const page = await application.firstWindow();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.waitForFunction(() => document.getElementById('connection-label')?.textContent === '本地后端已连接');

    const panel = page.locator('.settings-content');
    const save = page.locator('#save-settings');
    async function clickPage(name) {
      const tab = page.locator(`#settings-nav-${name}`);
      await tab.click();
      await page.locator(`#settings-${name}`).waitFor();
      assert.equal(await tab.getAttribute('aria-selected'), 'true');
    }
    async function checkPages(width, height) {
      await application.evaluate(({ BrowserWindow }, [w, h]) =>
        BrowserWindow.getAllWindows()[0].setSize(w, h), [width, height]);
      for (const name of SETTINGS_PAGES) {
        await clickPage(name);
        const geometry = await panel.evaluate(node => {
          const page = node.querySelector('.settings-page:not([hidden])');
          return {
            viewport: innerWidth, width: page.clientWidth,
            overflow: Math.max(page.scrollWidth - page.clientWidth, node.scrollWidth - node.clientWidth),
          };
        });
        assert.ok(geometry.overflow <= 1, `${name} overflows horizontally at ${geometry.viewport}px`);
        if (width >= 1380) assert.ok(geometry.width > 720, `use the wider window for ${name}`);
      }
    }

    await page.locator('#settings-side').click();
    await page.locator('#settings-dialog').waitFor();
    await checkPages(1000, 700);
    await clickPage('connection');
    assert.equal(await page.locator('.preset-card').count(), 0);
    assert.equal(await panel.evaluate(node => node.scrollHeight <= node.clientHeight + 1), true,
      'the initial connection page fits in the smallest desktop window');
    const clipped = await panel.evaluate((node, selectors) => {
      const bounds = node.getBoundingClientRect();
      return selectors.filter(selector => {
        const control = node.querySelector(selector), box = control.getBoundingClientRect();
        const hit = document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
        return box.top < bounds.top || box.bottom > bounds.bottom || !control.contains(hit);
      });
    }, CONNECTION_CONTROLS);
    assert.deepEqual(clipped, [], 'all connection controls are accessible without scrolling');

    // An expanded custom prompt can scroll without pushing actions below the viewport.
    await clickPage('tools');
    await page.locator('#engineering-guidance').selectOption('custom');
    await page.locator('[name=system_prompt]').evaluate(node => { node.style.height = '100vh'; });
    const before = await save.boundingBox();
    await panel.evaluate(node => { node.scrollTop = node.scrollHeight; });
    assert.ok(await panel.evaluate(node => node.scrollTop > 0));
    assert.deepEqual(await save.boundingBox(), before);
    assert.ok(before.y + before.height <= await page.evaluate(() => innerHeight));
    await checkPages(1380, 900);

    // A search can target controls with external labels without submitting the form.
    const search = page.locator('#settings-search');
    await search.fill('API 密钥');
    await search.press('Enter');
    assert.equal(await page.locator('[name=api_key]').evaluate(node => document.activeElement === node), true);
    await page.locator('[name=thinking_mode]').selectOption('enabled');
    await clickPage('advanced');
    await search.fill('思考强度');
    await page.getByRole('button', { name: '思考强度', exact: true }).click();
    assert.equal(await page.locator('[name=reasoning_effort]').evaluate(node => document.activeElement === node), true);

    // Exercise both directions of the context form and JSON editor synchronization.
    await clickPage('context');
    assert.match(await page.locator('#cfg-limit-summary').innerText(), /40 轮.*30 分钟/);
    await page.locator('[name=max_run_seconds]').fill('0');
    assert.match(await page.locator('#cfg-limit-summary').innerText(), /立即超时/);
    await page.locator('[name=max_run_seconds]').fill('');
    assert.match(await page.locator('#cfg-limit-summary').innerText(), /不限时/);
    await page.locator('[data-runtime-path="compaction.max_input_tokens"]').fill('24680');
    await page.locator('[data-runtime-path="compaction.max_input_tokens"]').press('Tab');
    assert.match(await page.locator('#cfg-compaction-summary').innerText(), /24,680 token/);
    await clickPage('advanced');
    let runtime = JSON.parse(await page.locator('#runtime-config').inputValue());
    assert.equal(runtime.compaction.max_input_tokens, 24680, 'context field updates the JSON editor');
    await page.locator('#runtime-config').fill(JSON.stringify({ compaction: { enabled: false, keep_recent_tokens: 1234 } }, null, 2));
    await clickPage('context');
    assert.equal(await page.locator('[data-runtime-path="compaction.enabled"]').inputValue(), 'false', 'JSON editor updates boolean fields');
    assert.equal(await page.locator('[data-runtime-path="compaction.keep_recent_tokens"]').inputValue(), '1234', 'JSON editor updates numeric fields');
    assert.equal(await page.locator('#cfg-compaction-summary').innerText(), '已关闭');
    for (const [term, key] of [['近期保留 token','compaction.keep_recent_tokens'], ['聊天记录','memory.conversations'],
        ['历史召回预算','memory.recall_chars'], ['memory.recall_chars','memory.recall_chars']]) {
      await search.fill(term);
      await search.press('Enter');
      assert.equal(await page.evaluate(() => document.activeElement.dataset.runtimePath), key, term);
    }
    await page.locator('[data-runtime-path="memory.recall_chars"]').fill('1777');
    await page.keyboard.press('Escape');
    await page.locator('#discard-dialog').waitFor();
    await page.locator('#discard-dialog [value=keep]').click();
    assert.equal(await page.locator('[data-runtime-path="memory.recall_chars"]').inputValue(), '1777');
    assert.equal(await page.locator('#settings-dialog').isVisible(), true);
    await clickPage('context');

    // Keyboard navigation should move to the next settings category.
    await page.locator('#settings-nav-context').focus();
    await page.locator('#settings-nav-context').press('ArrowDown');
    assert.equal(await page.locator('#settings-nav-tools').getAttribute('aria-selected'), 'true', 'arrow keys navigate settings categories');

    await clickPage('appearance');
    await page.locator('[data-theme-choice="dark"]').click();
    assert.equal(await page.locator('html').getAttribute('data-theme'), 'dark', 'dark theme applies immediately');
    await page.locator('[data-theme-choice="system"]').click();
    assert.equal(await page.locator('html').getAttribute('data-theme') === 'light' || await page.locator('html').getAttribute('data-theme') === 'dark', true,
      'system theme remains available');
    await page.locator('#close-settings').click();
    await page.locator('#discard-dialog [value=discard]').click();
    await page.locator('#settings-dialog').waitFor({state:'hidden'});
    await page.locator('#policy-button').click();
    assert.match(await page.locator('#policy-popover .popover-heading').innerText(), /全部工作区/);
    await page.locator('#permission-settings').click();
    assert.ok(await page.locator('#settings-security .cfg-effective[open]').isVisible());
    await page.keyboard.press('Escape');
    await page.locator('#settings-dialog').waitFor({state:'hidden'});

    assert.deepEqual(errors, [], 'settings interactions should not produce renderer errors');
    console.log('Passed settings layout, navigation, search, runtime synchronization, and theme checks.');
  } finally {
    try { if (application) await application.close(); }
    finally { await fs.rm(directory, { recursive: true, force: true }); }
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
