// Real Electron drag through the renderer, private service and desktop settings store.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { _electron: electron } = require('playwright');
const { DEFAULTS } = require('../settings.cjs');

const root = path.resolve(__dirname, '..');
const temporaryRoot = fs.realpathSync(os.tmpdir());
const home = fs.mkdtempSync(path.join(temporaryRoot, 'thinkflow-context-slider-'));
const userData = path.join(home, 'desktop');
const settingsFile = path.join(userData, 'settings.json');
const startingValue = 600000;
const targetValue = 400000;
const start = { enabled: true, max_input_tokens: startingValue, keep_recent_tokens: 32000 };
const pageErrors = [];
let app;

async function launch() {
  const portablePython = path.resolve(root, '..', '.venv', 'Scripts', 'python.exe');
  const env = {
    ...process.env,
    PYTHONDONTWRITEBYTECODE: '1',
    THINKFLOW_HOME: home,
    THINKFLOW_TEST_USER_DATA: userData,
  };
  if (!env.THINKFLOW_PYTHON && fs.existsSync(portablePython)) env.THINKFLOW_PYTHON = portablePython;
  delete env.ELECTRON_RUN_AS_NODE;
  delete env.THINKFLOW_PORTABLE_ROOT;
  app = await electron.launch({ args: [root], env });
  const page = await app.firstWindow();
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setIgnoreMouseEvents(true));
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.waitForFunction(() => document.getElementById('connection-label').textContent === '本地后端已连接');
  return page;
}

async function showSlider(page) {
  await page.locator('#thinking-button').press('ArrowDown');
  const slider = page.locator('#context-window-slider');
  await slider.waitFor();
  return slider;
}

const getValue = slider => slider.evaluate(node => Number(node.noUiSlider.get()));
const getState = page => page.evaluate(() => window.thinkflow.request('get_state'));
const starMotion = slider => slider.evaluate(track => {
  const layer = track.querySelector('.codex-efstars');
  const layerVisible = Boolean(layer && !layer.hidden && layer.checkVisibility({ visibilityProperty: true }));
  const logicalSpeed = layer ? Number(layer.dataset.starSpeed) : 0;
  const renderedAnimations = layerVisible
    ? track.getAnimations({ subtree: true }).filter(animation =>
      animation.animationName === 'codex-efstar-sweep'
      && animation.effect?.target?.parentElement === layer)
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

async function waitForStarSpeed(page, slider, speed) {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    const motion = await starMotion(slider);
    const settled = speed === 0
      ? !motion.layerVisible && motion.renderedStarCount === 0 && motion.starCount === 0
        && (motion.logicalSpeed === 0 || motion.reducedMotion)
      : motion.layerVisible && motion.starCount === 22
        && motion.playbackRates.every(rate => Math.abs(rate - speed) < 0.001);
    if (settled) return motion;
    await page.waitForTimeout(30);
  }
  throw new Error(`Star animations did not settle at ${speed}x`);
}

function assertNoStars(motion) {
  assert.equal(motion.renderedStarCount, 0);
  assert.equal(motion.starCount, 0);
  assert.deepEqual(motion.periods, []);
}

function assertStarSpeed(motion, normalMotion, speed) {
  assert.equal(motion.layerVisible, true);
  assert.equal(motion.starCount, 22);
  assert.equal(motion.periods.length, normalMotion.periods.length);
  motion.periods.forEach((period, index) => {
    assert.ok(Math.abs(normalMotion.periods[index] / period - speed) < 0.001);
    assert.ok(Math.abs(motion.durations[index] - normalMotion.durations[index]) < 0.001,
      'star duration should stay fixed');
    assert.ok(Math.abs(motion.playbackRates[index] - normalMotion.playbackRates[index] * speed) < 0.001,
      'playback rate should settle at the expected speed');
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

async function assertVisibleFill(slider) {
  const fill = await slider.locator('.noUi-connect').evaluate(node => {
    const paint = node.getBoundingClientRect();
    const clip = node.parentElement.getBoundingClientRect();
    const track = node.closest('.noUi-target').getBoundingClientRect();
    return {
      gradient: getComputedStyle(node).backgroundImage,
      width: Math.min(paint.right, clip.right, track.right) - Math.max(paint.left, clip.left, track.left),
      height: Math.min(paint.bottom, clip.bottom, track.bottom) - Math.max(paint.top, clip.top, track.top),
    };
  });
  assert.match(fill.gradient, /linear-gradient\(90deg, rgb\(59, 130, 246\), rgb\((?!59, 130, 246)/);
  assert.ok(fill.width > 10 && fill.height > 4, JSON.stringify(fill));
}

async function main() {
  fs.mkdirSync(userData);
  fs.writeFileSync(settingsFile, JSON.stringify({
    config: { ...DEFAULTS, model: 'context-slider-fixture', thinking_mode: 'enabled', reasoning_effort: 'medium', compaction: start },
    encrypted_key: '',
  }));

  let page = await launch();
  let slider = await showSlider(page);
  assert.equal(await getValue(slider), startingValue);
  await assertStarfieldGeometry(page.locator('.thinking-slider'));
  await assertStarfieldGeometry(slider);
  await assertVisibleFill(page.locator('.thinking-slider'));
  await assertVisibleFill(slider);

  // Start on the handle so this exercises drag and release, rather than a track tap.
  const handle = slider.locator('.noUi-handle');
  await handle.scrollIntoViewIfNeeded();
  const handleBox = await handle.boundingBox();
  const trackBox = await slider.locator('.noUi-base').boundingBox();
  const x = handleBox.x + handleBox.width / 2;
  const y = handleBox.y + handleBox.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  const previewDrag = async tokens => {
    const delta = (tokens - startingValue) / 900000 * trackBox.width;
    await page.mouse.move(x + delta, y, { steps: 6 });
    assert.equal(await getValue(slider), tokens);
    const progress = tokens / 900000;
    const speed = progress === 1 ? 1.5 : progress > 0 && progress <= 0.5 ? 1.5 - progress : 0;
    return waitForStarSpeed(page, slider, speed);
  };
  const regular = await previewDrag(450000);
  assertStarSpeed(regular, regular, 1, 'the midpoint plays normal stars');
  assertStarSpeed(await previewDrag(300000), regular, 1.5 - 300000 / 900000);
  assertNoStars(await previewDrag(0));
  assertStarSpeed(await previewDrag(150000), regular, 1.5 - 150000 / 900000);
  assertNoStars(await previewDrag(550000));
  assertNoStars(await previewDrag(850000));
  assertStarSpeed(await previewDrag(900000), regular, 1.5);
  assertNoStars(await previewDrag(850000));
  const savedMotion = await previewDrag(targetValue);
  assertStarSpeed(savedMotion, regular, 1.5 - targetValue / 900000);
  assert.equal((await getState(page)).config.compaction.max_input_tokens, startingValue);
  await slider.evaluate(track => { window.__contextSliderBeforeSave = track; window.__contextStarsBeforeSave = track.querySelector('.codex-efstars'); });
  await page.mouse.up();

  await page.waitForFunction(async expected => {
    const state = await window.thinkflow.request('get_state');
    const banner = document.getElementById('error-banner');
    if (!banner.hidden) throw new Error(banner.textContent);
    return state.config.compaction.max_input_tokens === expected && state.runtime_config.compaction.max_input_tokens === expected;
  }, targetValue, { timeout: 6000 });
  const expected = { ...start, max_input_tokens: targetValue };
  assert.deepEqual((await getState(page)).config.compaction, expected);
  assert.deepEqual(JSON.parse(fs.readFileSync(settingsFile, 'utf8')).config.compaction, expected);
  const popup = page.locator('#thinking-popover');
  assert.equal(await popup.isVisible(), true, 'saving inside the popup keeps it open');
  assert.equal(await slider.evaluate(track => track === window.__contextSliderBeforeSave && track.querySelector('.codex-efstars') === window.__contextStarsBeforeSave), true,
    'saving preserves the slider and star animation DOM');

  // Leaving during a drag must not interrupt it; release outside then closes the popup.
  const currentHandle = await handle.boundingBox();
  await page.mouse.move(currentHandle.x + currentHandle.width / 2, currentHandle.y + currentHandle.height / 2);
  await page.mouse.down();
  await page.mouse.move(trackBox.x + trackBox.width / 2, 2, { steps: 8 });
  await page.waitForTimeout(350);
  assert.equal(await popup.isVisible(), true, 'drag remains active outside the popup');
  await page.mouse.up();
  await popup.waitFor({ state: 'hidden' });
  await page.waitForFunction(async () => (await window.thinkflow.request('get_state')).config.compaction.max_input_tokens === 450000);

  // Hover and click openings both close on pointer departure.
  const button = page.locator('#thinking-button');
  await button.hover();
  await popup.waitFor();
  const hoveredStars = await slider.locator('.codex-efstars').elementHandle();
  await button.click();
  assert.equal(await hoveredStars.evaluate(node => node.isConnected && !!node.closest(':popover-open')), true,
    'clicking after hover keeps the original animation layer');
  await button.click();
  await popup.waitFor({ state: 'hidden' });
  await page.mouse.move(2, 2);
  await button.hover();
  await popup.waitFor();
  await page.mouse.move(2, 2);
  await popup.waitFor({ state: 'hidden' });
  await button.click();
  await popup.waitFor();
  await page.mouse.move(2, 2);
  await popup.waitFor({ state: 'hidden' });

  // A second saved change in the same popup restores the original target.
  await showSlider(page);
  slider = page.locator('#context-window-slider');
  await slider.locator('.noUi-handle').press('ArrowLeft');
  await page.waitForFunction(async () => (await window.thinkflow.request('get_state')).config.compaction.max_input_tokens === 400000);
  await page.waitForFunction(() => !document.getElementById('context-window-slider').hasAttribute('disabled'));
  await slider.locator('.noUi-handle').press('ArrowLeft');
  await page.waitForFunction(async () => (await window.thinkflow.request('get_state')).config.compaction.max_input_tokens === 350000);
  assert.equal(await popup.isVisible(), true);

  // Hold one real save in flight and try the other slider before it completes.
  await page.waitForFunction(() => !document.getElementById('context-window-slider').hasAttribute('disabled'));
  await page.evaluate(() => {
    window.__originalPerform = perform;
    perform = (action, options) => window.__originalPerform(async () => {
      await new Promise(resolve => { window.__releaseContextSave = resolve; });
      return action();
    }, options);
  });
  await slider.locator('.noUi-handle').press('ArrowRight');
  await page.waitForFunction(() => Boolean(window.__releaseContextSave));
  const effortSlider = popup.locator('.thinking-slider');
  const originalEffort = await getValue(effortSlider);
  assert.equal(await slider.getAttribute('disabled'), '');
  assert.equal(await effortSlider.getAttribute('disabled'), '', 'both sliders indicate that saving is in progress');
  await effortSlider.locator('.noUi-handle').press('End');
  await page.waitForFunction(expected => Number(document.querySelector('.thinking-slider').noUiSlider.get()) === expected, originalEffort);
  assert.equal(await popup.isVisible(), true, 'an in-flight save does not close the popup');
  await page.evaluate(() => { perform = window.__originalPerform; window.__releaseContextSave(); });
  await page.waitForFunction(async () => (await window.thinkflow.request('get_state')).config.compaction.max_input_tokens === 400000);
  await page.waitForFunction(() => !document.getElementById('context-window-slider').hasAttribute('disabled'));
  assert.equal(await effortSlider.getAttribute('disabled'), null, 'both sliders are available after saving');
  await slider.locator('.noUi-handle').press('ArrowLeft');
  await page.waitForFunction(async () => (await window.thinkflow.request('get_state')).config.compaction.max_input_tokens === 350000);
  await slider.locator('.noUi-handle').press('ArrowRight');
  await page.waitForFunction(async () => (await window.thinkflow.request('get_state')).config.compaction.max_input_tokens === 400000);
  await page.locator('#prompt').click();
  await popup.waitFor({ state: 'hidden' });
  assert.deepEqual(JSON.parse(fs.readFileSync(settingsFile, 'utf8')).config.compaction, expected);

  await app.close();
  app = null;
  page = await launch();
  assert.deepEqual((await getState(page)).config.compaction, expected);
  slider = await showSlider(page);
  assert.equal(await getValue(slider), targetValue);
  assertStarSpeed(await waitForStarSpeed(page, slider, 1.5 - targetValue / 900000), savedMotion, 1);
  await page.keyboard.press('Escape');
  await page.evaluate(async () => perform(() => api.request('configure', {
    compaction: { enabled:false, max_input_tokens:0 },
  })));
  slider = await showSlider(page);
  assert.equal(await getValue(slider), 0);
  assert.equal(await page.locator('#context-window-label').textContent(), '未启用');
  assert.equal(await page.locator('#context-budget').textContent(), '已关闭');
  await slider.getByRole('slider', { name: '输入整理阈值' }).press('ArrowRight');
  await page.waitForFunction(async () => (await window.thinkflow.request('get_state')).config.compaction.max_input_tokens === 50000);
  assert.equal((await getState(page)).config.compaction.enabled, false, 'changing a threshold must not enable compaction');
  assert.deepEqual(pageErrors, []);
  console.log(JSON.stringify({ passed: true, before: startingValue, restored: targetValue, preservedKeepRecentTokens: expected.keep_recent_tokens, disabledAfterEdit:true }));
}

main().finally(async () => {
  try {
    if (app) await app.close();
  } finally {
    const fixture = fs.realpathSync(home);
    assert.equal(path.dirname(fixture), temporaryRoot);
    assert.match(path.basename(fixture), /^thinkflow-context-slider-/);
    fs.rmSync(fixture, { recursive: true });
  }
}).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
