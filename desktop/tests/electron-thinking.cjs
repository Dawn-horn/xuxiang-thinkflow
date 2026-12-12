/* Manual Windows Electron check: isolated user data and a local SSE fixture. */
const { _electron: electron } = require('playwright');
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const root = path.resolve(__dirname, '../..');
const tempRoot = path.join(root, 'temp');
fs.mkdirSync(tempRoot, { recursive: true });
const directory = fs.mkdtempSync(path.join(tempRoot, 'desktop-thinking-'));
const workspace = path.join(directory, 'workspace');
const profile = path.join(directory, 'profile');
fs.mkdirSync(workspace);

const requests = [];
let catalogRequests = 0;
const server = http.createServer(async (request, response) => {
  if (request.method === 'GET') {
    catalogRequests++;
    response.writeHead(200, { 'content-type': 'application/json' });
    response.end('{"data":[]}');
    return;
  }
  let raw = '';
  for await (const chunk of request) raw += chunk;
  const body = JSON.parse(raw);
  const options = Object.fromEntries(['thinking', 'reasoning_effort', 'max_tokens']
    .filter(key => Object.hasOwn(body, key)).map(key => [key, body[key]]));
  requests.push({ path: request.url, model: body.model, options });
  response.writeHead(200, { 'content-type': 'text/event-stream' });
  if (request.url === '/v1/messages') {
    const events = [
      { type: 'content_block_delta', index: 0, delta: { type: 'text_delta', text: 'fixture complete' } },
      { type: 'message_delta', delta: { stop_reason: 'end_turn' } },
      { type: 'message_stop' },
    ];
    response.end(events.map(event => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`).join(''));
  } else {
    const chunk = { choices: [{ index: 0, delta: { content: 'fixture complete' }, finish_reason: 'stop' }] };
    response.end(`data: ${JSON.stringify(chunk)}\n\ndata: [DONE]\n\n`);
  }
});

let app, page;
const errors = [];
const state = () => page.evaluate(() => window.thinkflow.request('get_state', {}));
const control = id => page.locator(`#${id}`);
const field = name => page.locator(`#settings-form [name=${name}]`);

async function until(check, label) {
  const deadline = Date.now() + 12000;
  while (Date.now() < deadline) {
    if (await check()) return;
    await page.waitForTimeout(60);
  }
  throw new Error(`未等到 ${label}`);
}

async function verifyThinking(kind, setting, label) {
  await until(async () => {
    const thinking = (await state()).thinking;
    return thinking.kind === kind && thinking.setting === setting;
  }, `思考设置 ${kind} ${setting}`);
  await until(async () => (await control('thinking-label').textContent()) === label, `思考标签 ${label}`);
}

async function showThinkingChoices(expected) {
  await control('thinking-button').click();
  const popup = control('thinking-popover');
  await popup.waitFor();
  if (typeof expected[0] === 'number') {
    const choices = await popup.locator('[data-thinking-choice]').evaluateAll(
      buttons => buttons.map(button => Number(button.dataset.thinkingChoice)),
    );
    assert.deepEqual(choices, expected);
  } else {
    const handle = popup.getByRole('slider', { name: '思考强度', exact: true });
    assert.equal(Number(await handle.getAttribute('aria-valuemin')), 0);
    assert.equal(Number(await handle.getAttribute('aria-valuemax')), expected.length - 1);
  }
}

async function selectThinking(value, kind, label, efforts) {
  const popup = control('thinking-popover');
  if (kind === 'anthropic') {
    await popup.locator(`[data-thinking-choice="${value}"]`).click();
  } else {
    const slider = popup.locator('.thinking-slider');
    const index = efforts.indexOf(value);
    const selected = await slider.evaluate(node => Number(node.noUiSlider.get()));
    if (index === selected) {
      await page.keyboard.press('Escape');
    } else {
      const track = slider.locator('.noUi-base');
      const { width, height } = await track.boundingBox();
      await track.click({ position: { x: Math.max(1, Math.min(width - 1, width * index / (efforts.length - 1))), y: height / 2 } });
      await verifyThinking(kind, value, label);
      assert.equal(await popup.isVisible(), true, 'saving a slider choice keeps the popup open');
      await page.keyboard.press('Escape');
    }
  }
  await popup.waitFor({ state: 'hidden' });
  await verifyThinking(kind, value, label);
}

async function turn(prompt, expected) {
  const previous = requests.length;
  await control('prompt').fill(prompt);
  await control('prompt').press('Enter');
  await until(() => requests.length === previous + 1, '本地 SSE 请求');
  await until(async () => {
    const current = await state();
    return current.status === 'idle' && current.messages.at(-1)?.content === 'fixture complete';
  }, 'SSE 任务完成');
  assert.deepEqual(requests[previous], expected);
}

async function saveSettings() {
  await control('save-settings').click();
  await control('settings-dialog').waitFor({ state: 'hidden' });
}

function starMotion(slider) {
  return slider.evaluate(track => {
    const layer = track.querySelector('.codex-efstars');
    const layerVisible = Boolean(layer && !layer.hidden && layer.checkVisibility({ visibilityProperty: true }));
    const logicalSpeed = layer ? Number(layer.dataset.starSpeed) : 0;
    const renderedAnimations = layerVisible
      ? track.getAnimations({ subtree: true }).filter(animation =>
        animation.effect?.target?.classList?.contains('codex-efstar')
        && animation.effect.target.parentElement === layer)
      : [];
    const animations = layerVisible && logicalSpeed > 0 ? renderedAnimations : [];
    return {
      layerVisible,
      logicalSpeed,
      reducedMotion: matchMedia('(prefers-reduced-motion: reduce)').matches,
      renderedStarCount: renderedAnimations.length,
      starCount: animations.length,
      durations: animations.map(animation => Number(animation.effect.getTiming().duration)),
      playbackRates: animations.map(animation => animation.playbackRate),
      periods: animations.map(animation => Number(animation.effect.getTiming().duration) / animation.playbackRate),
    };
  });
}

async function waitForStarSpeed(slider, speed, label) {
  await until(async () => {
    const motion = await starMotion(slider);
    return speed === 0
      ? !motion.layerVisible && motion.renderedStarCount === 0 && motion.starCount === 0
        && (motion.logicalSpeed === 0 || motion.reducedMotion)
      : motion.layerVisible && motion.starCount === 22
        && motion.playbackRates.every(rate => Math.abs(rate - speed) < 0.001);
  }, `${label} 动画速率`);
  return starMotion(slider);
}

function assertNoStars(motion, label) {
  assert.equal(motion.renderedStarCount, 0, label);
  assert.equal(motion.starCount, 0, label);
  assert.deepEqual(motion.periods, [], label);
}

function assertStarSpeed(motion, normalMotion, speed, label) {
  assert.equal(motion.layerVisible, true, label);
  assert.equal(motion.starCount, 22, label);
  assert.equal(motion.periods.length, normalMotion.periods.length, label);
  motion.periods.forEach((period, index) => {
    assert.ok(Math.abs(normalMotion.periods[index] / period - speed) < 0.001, label);
    assert.ok(Math.abs(motion.durations[index] - normalMotion.durations[index]) < 0.001,
      `${label}: star duration should stay fixed`);
    assert.ok(Math.abs(motion.playbackRates[index] - speed) < 0.001,
      `${label}: playback rate should settle at ${speed}`);
  });
}

function assertPhaseContinuity(transition) {
  assert.equal(transition.before.length, 22, 'phase continuity samples all rendered stars');
  assert.equal(transition.after.length, transition.before.length, 'the same stars remain rendered');
  transition.before.forEach((phase, index) => {
    const delta = Math.abs(phase - transition.after[index]);
    assert.ok(Math.min(delta, Math.abs(1 - delta)) < 0.01,
      `star ${index} should not jump when its playback rate changes`);
  });
}

async function assertStarfieldGeometry(slider) {
  const geometry = await slider.evaluate(track => {
    const base = track.querySelector('.noUi-base');
    const rail = base?.querySelector('.noUi-connects');
    const fill = rail?.querySelector('.noUi-connect');
    const layer = rail?.querySelector('.codex-efstars');
    const origin = base?.querySelector('.noUi-origin');
    const railRect = rail?.getBoundingClientRect();
    const layerRect = layer?.getBoundingClientRect();
    return {
      railHeight: railRect.height,
      thumbSize: track.querySelector('.noUi-handle').offsetHeight,
      layerInsideRail: Boolean(layer && layer.parentElement === rail),
      layerAfterFill: Boolean(layer && fill && layer.previousElementSibling === fill),
      layerMatchesRail: Boolean(railRect && layerRect
        && Math.abs(railRect.left - layerRect.left) < 0.5
        && Math.abs(railRect.top - layerRect.top) < 0.5
        && Math.abs(railRect.width - layerRect.width) < 0.5
        && Math.abs(railRect.height - layerRect.height) < 0.5),
      connectsZ: Number(getComputedStyle(rail).zIndex),
      originZ: Number(getComputedStyle(origin).zIndex),
    };
  });
  assert.equal(geometry.layerInsideRail, true, 'stars should be contained by the rendered rail');
  assert.equal(geometry.layerAfterFill, true, 'stars should sit above the rail fill');
  assert.equal(geometry.layerMatchesRail, true, 'star layer should match the rail bounds');
  assert.ok(geometry.railHeight > geometry.thumbSize / 2 && geometry.railHeight < geometry.thumbSize, 'the rail should be slightly over half the thumb height');
  assert.ok(geometry.originZ > geometry.connectsZ, 'the thumb origin should stack above the rail');
}

async function configureEffortPreset(efforts, effort, model) {
  await page.evaluate(({ baseUrl, efforts, effort, model }) => window.thinkflow.request('configure', {
    active_provider: 'effectFixture',
    providers: {
      effectFixture: {
        provider: 'openai',
        base_url: baseUrl,
        model,
        supported_efforts: efforts,
      },
    },
    thinking_mode: 'enabled',
    reasoning_effort: effort,
  }), { baseUrl: `http://127.0.0.1:${server.address().port}`, efforts, effort, model });
  await until(async () => (await control('model-label').textContent()) === model, `预设模型 ${model}`);
}

async function setEffortPreset(efforts, effort, label) {
  await configureEffortPreset(efforts, effort, 'fixture-effects');
  await verifyThinking('openai', effort, label);
}

async function verifyEffortAnimations() {
  const efforts = ['xhigh', 'low', 'high', 'medium', 'max'];
  await setEffortPreset(efforts, 'medium', '中');
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await showThinkingChoices(efforts);
  const popup = control('thinking-popover');
  const slider = popup.locator('.thinking-slider');
  const contextSlider = control('context-window-slider');
  await assertStarfieldGeometry(slider);
  await assertStarfieldGeometry(contextSlider);
  assertNoStars(await waitForStarSpeed(slider, 0, 'ordinary effort'), 'the lower half should stay plain on an effort slider');
  assertNoStars(await waitForStarSpeed(contextSlider, 0, 'ordinary context value'), 'the initial context value is past the midpoint');

  const handle = slider.getByRole('slider');
  const handleBox = await handle.boundingBox();
  const trackBox = await slider.locator('.noUi-base').boundingBox();
  const x = handleBox.x + handleBox.width / 2, y = handleBox.y + handleBox.height / 2;
  const dragTo = index => page.mouse.move(trackBox.x + trackBox.width * index / (efforts.length - 1), y, { steps: 8 });
  await page.mouse.move(x, y);
  await page.mouse.down();
  await dragTo(0);
  assert.equal(await handle.getAttribute('aria-valuetext'), '低');
  assertNoStars(await waitForStarSpeed(slider, 0, 'lowest effort'), 'the lowest of five supported efforts stays plain');
  await dragTo(2);
  assert.equal(await handle.getAttribute('aria-valuetext'), '高');
  assertNoStars(await waitForStarSpeed(slider, 0, 'ordinary effort'), 'the third-highest supported effort stays plain');
  await dragTo(3);
  assert.equal(await handle.getAttribute('aria-valuetext'), '超高');
  const normalMotion = await waitForStarSpeed(slider, 1, 'penultimate effort');
  assert.ok(normalMotion.periods.every(period => period > 0), 'the penultimate supported effort animates stars');
  const transition = await slider.evaluate(track => {
    const layer = track.querySelector('.codex-efstars');
    const positions = () => [...layer.querySelectorAll('.codex-efstar')].map(star => {
      const transform = new DOMMatrixReadOnly(getComputedStyle(star).transform);
      return -transform.m41 / star.getBoundingClientRect().width;
    });
    const before = positions();
    track.noUiSlider.set(4, false, true);
    return { before, after: positions() };
  });
  assertPhaseContinuity(transition);
  await dragTo(4);
  assert.equal(await handle.getAttribute('aria-valuetext'), '极致');
  const acceleratedMotion = await waitForStarSpeed(slider, 1.5, 'maximum effort');
  assertStarSpeed(acceleratedMotion, normalMotion, 1.5, 'the highest effort sweeps at 1.5x');
  await dragTo(1);
  assertNoStars(await waitForStarSpeed(slider, 0, 'ordinary effort'), 'dragging back to an ordinary effort clears stars before release');
  await dragTo(4);
  assertStarSpeed(await waitForStarSpeed(slider, 1.5, 'maximum effort'), normalMotion, 1.5,
    'returning to the highest effort restores accelerated stars');
  assert.equal((await state()).thinking.setting, 'medium', 'drag previews should not commit settings');
  await slider.evaluate(track => {
    window.__effortSliderBeforeSave = track;
    window.__effortStarsBeforeSave = track.querySelector('.codex-efstars');
    window.__effortAnimationsBeforeSave = window.__effortStarsBeforeSave.getAnimations({ subtree: true }).filter(animation => animation.animationName === 'codex-efstar-sweep');
  });
  await page.mouse.up();
  await verifyThinking('openai', 'max', '最高');
  assert.equal(await popup.isVisible(), true, 'releasing inside the popup keeps it open');
  assert.equal(await slider.evaluate(track => track === window.__effortSliderBeforeSave && track.querySelector('.codex-efstars') === window.__effortStarsBeforeSave), true,
    'saving preserves the slider and star animation DOM');
  assert.equal(await slider.evaluate(track => {
    const animations = track.querySelector('.codex-efstars').getAnimations({ subtree: true }).filter(animation => animation.animationName === 'codex-efstar-sweep');
    return animations.length === 22 && animations.every((animation, i) => animation === window.__effortAnimationsBeforeSave[i]);
  }), true, 'saving retains the running animations');
  assertStarSpeed(await waitForStarSpeed(slider, 1.5, 'maximum effort'), normalMotion, 1.5,
    'saving should retain the endpoint effect');
  await handle.press('ArrowLeft');
  await verifyThinking('openai', 'xhigh', '极高');
  assertStarSpeed(await waitForStarSpeed(slider, 1, 'penultimate effort'), normalMotion, 1,
    'keyboard change to the penultimate effort restores regular stars');
  await handle.press('ArrowLeft');
  await verifyThinking('openai', 'high', '高');
  await handle.press('ArrowRight');
  await verifyThinking('openai', 'xhigh', '极高');
  await handle.press('ArrowRight');
  await verifyThinking('openai', 'max', '最高');
  assert.equal(await popup.isVisible(), true, 'repeated saves keep the same popup open');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  assertNoStars(await waitForStarSpeed(slider, 0, 'reduced motion'), 'reduced motion should suppress stars');
  await page.keyboard.press('Escape');
  await popup.waitFor({ state: 'hidden' });

  const twoEfforts = ['high', 'low'];
  await setEffortPreset(twoEfforts, 'low', '低');
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  // With the pointer elsewhere, repeated keyboard changes must retain actual focus.
  await page.mouse.move(2, 2);
  await control('thinking-button').focus();
  await page.keyboard.press('ArrowDown');
  await popup.waitFor();
  assertStarSpeed(await waitForStarSpeed(slider, 1, 'two-effort minimum'), normalMotion, 1,
    'two-effort minimum is also the penultimate effort');
  await page.keyboard.press('End');
  await verifyThinking('openai', 'high', '高');
  await page.waitForTimeout(300);
  assert.equal(await handle.evaluate(node => document.activeElement === node), true, 'saving preserves keyboard focus');
  assertStarSpeed(await waitForStarSpeed(slider, 1.5, 'two-effort maximum'), normalMotion, 1.5,
    'two-effort maximum accelerates');
  assertNoStars(await waitForStarSpeed(contextSlider, 0, 'ordinary context value'),
    'context window stays ordinary at maximum effort');
  await page.keyboard.press('ArrowLeft');
  await verifyThinking('openai', 'low', '低');
  await page.keyboard.press('Escape');
  await popup.waitFor({ state: 'hidden' });

  await setEffortPreset(['high'], 'high', '高');
  await control('thinking-button').click();
  await popup.waitFor();
  const fixedEffect = control('thinking-options');
  assert.equal(await fixedEffect.getByRole('slider').count(), 0, 'a single effort should not be draggable');
  assertStarSpeed(await waitForStarSpeed(fixedEffect, 1.5, 'single effort'), normalMotion, 1.5,
    'single effort is also the maximum');
  await page.keyboard.press('Escape');
  await popup.waitFor({ state: 'hidden' });

  const aliasedEfforts = ['low', 'high', 'xhigh'];
  await configureEffortPreset(aliasedEfforts, 'xhigh', 'deepseek-fixture-effects');
  const configured = await state();
  assert.equal(configured.thinking.setting, 'high', 'DeepSeek normalizes xhigh to high on the wire');
  assert.equal(configured.config.reasoning_effort, 'xhigh');
  await showThinkingChoices(aliasedEfforts);
  assert.equal(await handle.getAttribute('aria-valuetext'), '超高');
  assertStarSpeed(await waitForStarSpeed(slider, 1.5, 'aliased maximum'), normalMotion, 1.5,
    'model alias should retain the saved maximum effect');
  await handle.press('ArrowLeft');
  await until(async () => (await state()).config.reasoning_effort === 'high', 'aliased effort saved');
  assert.equal((await state()).config.reasoning_effort, 'high', 'adjacent effort must still save when the wire value is the same');
  assertStarSpeed(await waitForStarSpeed(slider, 1, 'adjacent aliased effort'), normalMotion, 1,
    'adjacent aliased effort should play at normal speed');
  await page.keyboard.press('Escape');
}

async function verify() {
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  const env = {
    ...process.env,
    THINKFLOW_HOME: directory,
    THINKFLOW_TEST_USER_DATA: profile,
    PYTHONDONTWRITEBYTECODE: '1',
  };
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.THINKFLOW_PORTABLE_ROOT;
  app = await electron.launch({ args: [path.join(root, 'desktop')], env });
  page = await app.firstWindow();
  // Only Playwright should move the pointer across the hover-sensitive popup.
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setIgnoreMouseEvents(true));
  page.on('pageerror', error => errors.push(error.message));
  await page.waitForFunction(() => document.getElementById('connection-label').textContent === '本地后端已连接');

  await control('settings-side').click();
  const gatewayModel = 'DeepSeek-V4.1-Flash';
  await field('model').fill(gatewayModel);
  await field('base_url').fill(`http://127.0.0.1:${server.address().port}`);
  await field('api_key').fill('local-fixture');
  await control('settings-nav-advanced').click();
  await control('runtime-config').fill('{"context":{"enabled":false}}');
  await saveSettings();
  await app.evaluate(({ dialog }, cwd) => {
    dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [cwd] });
  }, workspace);
  await control('workspace').click();
  await until(async () => Boolean((await state()).session_id), '新工作区会话');

  const deepseek = ['off', 'low', 'high', 'max'];
  await verifyThinking('deepseek', 'off', '关闭');
  await showThinkingChoices(deepseek);
  const effortHandle = control('thinking-popover').getByRole('slider', { name: '思考强度', exact: true });
  assert.equal(Number(await effortHandle.getAttribute('aria-valuenow')), 0);
  assert.equal(await effortHandle.getAttribute('aria-valuetext'), '关闭');
  await selectThinking('low', 'deepseek', '低', deepseek);
  assert.equal(requests.length, 0);
  await turn('DeepSeek low', { path: '/v1/chat/completions', model: gatewayModel,
    options: { reasoning_effort: 'low' } });
  await showThinkingChoices(deepseek);
  await selectThinking('off', 'deepseek', '关闭', deepseek);
  assert.equal(requests.length, 1);
  await turn('DeepSeek off', { path: '/v1/chat/completions', model: gatewayModel,
    options: { reasoning_effort: 'none' } });

  await control('settings-top').click();
  await control('model-picker-search').fill('fixture-compatible');
  await control('model-picker-search').press('Enter');
  await verifyThinking('openai', 'default', '默认');
  const compatible = ['default', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];
  await showThinkingChoices(compatible);
  await selectThinking('default', 'openai', '默认', compatible);
  assert.equal(requests.length, 2);
  await turn('OpenAI model default', { path: '/v1/chat/completions', model: 'fixture-compatible', options: {} });
  await showThinkingChoices(compatible);
  await selectThinking('xhigh', 'openai', '极高', compatible);
  assert.equal(requests.length, 3);
  await turn('OpenAI xhigh', { path: '/v1/chat/completions', model: 'fixture-compatible',
    options: { reasoning_effort: 'xhigh' } });

  await control('settings-side').click();
  await field('provider').selectOption('anthropic');
  await field('model').fill('fixture-claude');
  await control('settings-nav-context').click();
  await field('max_tokens').fill('8192');
  await saveSettings();
  await verifyThinking('anthropic', 0, '关闭');
  await showThinkingChoices([0, 1024, 4096]);
  await selectThinking(4096, 'anthropic', '4.1k');
  assert.match(await control('thinking-button').getAttribute('title'), /^思考 · 4,096 tokens/);
  assert.equal(requests.length, 4);
  await turn('Anthropic preset', { path: '/v1/messages', model: 'fixture-claude',
    options: { max_tokens: 8192, thinking: { type: 'enabled', budget_tokens: 4096 } } });

  await showThinkingChoices([0, 1024, 4096]);
  await control('thinking-popover').getByRole('button', { name: '自定义预算…' }).click();
  await field('thinking_budget').fill('8192');
  await control('save-settings').click();
  await control('settings-error').waitFor();
  assert.match(await control('settings-error').textContent(), /思考预算.*小于输出 token 上限/);
  assert.equal(await field('thinking_budget').inputValue(), '8192');
  assert.equal((await state()).config.thinking_budget, 4096);
  assert.equal(requests.length, 5);
  await control('cancel-settings').click();
  await showThinkingChoices([0, 1024, 4096]);
  await control('thinking-popover').getByRole('button', { name: '自定义预算…' }).click();
  assert.equal(await field('thinking_budget').inputValue(), '4096');
  await field('thinking_budget').fill('3072');
  await saveSettings();
  await verifyThinking('anthropic', 3072, '3.1k');
  assert.equal(requests.length, 5);
  await turn('Anthropic custom', { path: '/v1/messages', model: 'fixture-claude',
    options: { max_tokens: 8192, thinking: { type: 'enabled', budget_tokens: 3072 } } });

  await verifyEffortAnimations();
  assert.equal(requests.length, 6);
  assert.equal(catalogRequests, 0);
  assert.deepEqual(errors, []);
  return { passed: true, modelRequests: requests.length, catalogRequests, requests,
    animations: { checked: ['drag preview', 'rank-based effort effects', 'keyboard', 'reopen',
      'two-effort model', 'single-effort model', 'context window', 'reduced motion', 'DeepSeek effort alias'] },
    invalidBudget: { attempted: 8192, preserved: 4096 }, pageErrors: errors };
}

function recycleFixture() {
  execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command', `
    $fixtureRoot = (Resolve-Path -LiteralPath $env:THINKFLOW_THINKING_FIXTURE_ROOT).Path
    $fixturePath = (Resolve-Path -LiteralPath $env:THINKFLOW_THINKING_FIXTURE_DIR).Path
    if ([IO.Path]::GetDirectoryName($fixturePath) -ne $fixtureRoot -or
        [IO.Path]::GetFileName($fixturePath) -notlike 'desktop-thinking-*') {
      throw 'Fixture path is outside the expected temporary directory'
    }
    Add-Type -AssemblyName Microsoft.VisualBasic
    [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($fixturePath, 'OnlyErrorDialogs', 'SendToRecycleBin')
  `], {
    env: { ...process.env, THINKFLOW_THINKING_FIXTURE_ROOT: tempRoot, THINKFLOW_THINKING_FIXTURE_DIR: directory },
    windowsHide: true,
  });
  assert.equal(fs.existsSync(directory), false);
}

async function main() {
  let result;
  try {
    result = await verify();
  } finally {
    try {
      if (app) await app.close();
    } finally {
      if (server.listening) {
        await new Promise(resolve => {
          server.close(resolve);
          server.closeAllConnections();
        });
      }
      recycleFixture();
    }
  }
  console.log(JSON.stringify(result, null, 2));
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
