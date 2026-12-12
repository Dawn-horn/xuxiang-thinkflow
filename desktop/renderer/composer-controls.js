'use strict';
let activeComposerPopover = '', contextHideTimer, contextPinned = false, modelPickerBusy = false, closingComposerPopover = false;
const compactNumber = value => value >= 1000 ? `${(value/1000).toFixed(value >= 10000 ? 0 : 1)}k` : String(value);
const modelEndpointKey = () => JSON.stringify(['remote-models',state.config.provider,state.config.base_url,state.config.model_discovery?.path || '']);
function closeComposerPopover(focusPrompt = false) {
  if (activeComposerPopover) {
    const popup = $(activeComposerPopover); activeComposerPopover = '';
    closingComposerPopover = true; popup.hidePopover(); closingComposerPopover = false;
  }
  if (focusPrompt) $('prompt').focus();
}
function scheduleThinkingClose() {
  clearTimeout(contextHideTimer);
  contextHideTimer = setTimeout(() => {
    const popup = $('thinking-popover'), button = $('thinking-button');
    if (activeComposerPopover === 'thinking-popover'
      && !popup.matches(':hover') && !button.matches(':hover')
      && !popup.querySelector('.is-dragging')) closeComposerPopover();
  }, 200);
}
function positionComposerPopover(id, anchorId) {
  const popup = $(id), anchor = $(anchorId).getBoundingClientRect();
  if (id === 'thinking-popover') popup.style.setProperty('--available-height', `${Math.max(0, anchor.top - 20)}px`);
  popup.style.left = `${Math.min(Math.max(12,anchor.left),innerWidth-popup.offsetWidth-12)}px`;
  popup.style.top = `${Math.max(12,anchor.top-popup.offsetHeight-8)}px`;
}
function openComposerPopover(id, anchorId, focus = false) {
  if (closingComposerPopover) return;
  clearTimeout(contextHideTimer);
  if (activeComposerPopover && activeComposerPopover !== id) closeComposerPopover();
  const popup = $(id);
  if (!popup.matches(':popover-open')) popup.showPopover({ source: $(anchorId) });
  activeComposerPopover = id; $(anchorId).setAttribute('aria-expanded','true');
  positionComposerPopover(id,anchorId);
  if (focus) (
    popup.querySelector('input, #thinking-options [role=slider]')
    || popup.querySelector('[aria-pressed=true]:not(:disabled)')
    || popup.querySelector('[role=slider], button:not(:disabled)')
  )?.focus();
}
async function saveQuickConfig(patch, close = true) {
  const result = await perform(() => api.request('configure', patch));
  if (result && close) closeComposerPopover(true);
  return result;
}
const MAX_QUICK_THRESHOLD = 900000;
const FAST_STAR_SPEED = 1.5;
function inputThreshold() {
  return state.config.compaction?.max_input_tokens ?? 0;
}
function reportedCacheUsage({ cache_hit_ratio: ratio, cache_observed_turns: observed, logical_turns: total }) {
  if (ratio == null) return observed ? '暂无输入 token' : '未报告';
  const coverage = observed < total ? ` · 已报 ${observed}/${total} 轮` : ' · 已报告';
  return `${(ratio * 100).toFixed(1)}%${coverage}`;
}
function renderContextUsage() {
  const context = state.context || {};
  const estimate = Number(context.last_input_tokens_estimate) || 0;
  const input = context.last_input_token_breakdown || {};
  const segments = [
    { label: '系统提示词', value: input.system, color: 'var(--ctx-system,#6366f1)' },
    { label: '对话与工具', value: input.conversation, color: 'var(--ctx-conversation,#f59e0b)' },
    { label: '记忆注入', value: input.memory, color: 'var(--ctx-memory,#10b981)' },
  ];
  const bar = $('context-usage-bar'); bar.replaceChildren();
  const breakdown = $('context-breakdown'); breakdown.replaceChildren();
  bar.hidden = !estimate;
  for (const seg of segments.filter(seg => seg.value > 0)) {
    const share = seg.value / estimate * 100;
    const part = element('span', 'context-segment');
    part.style.width = `${share}%`;
    part.style.background = seg.color;
    part.title = `${seg.label} ${share.toFixed(1)}%`;
    bar.append(part);
    const row = element('div', 'context-breakdown-row');
    const dot = element('span', 'context-dot'); dot.style.background = seg.color;
    const label = element('dt', 'context-breakdown-label');
    label.append(dot, seg.label);
    row.append(label, element('dd', 'context-breakdown-value', `${share.toFixed(1)}%`));
    breakdown.append(row);
  }
  $('context-cache-hit').textContent = reportedCacheUsage(state.usage || {});
  const refs = context.memory_refs || [];
  const sources = $('context-memory-sources');
  sources.hidden = !refs.length;
  const text = refs.join('\n');
  const code = sources.querySelector('code');
  if (code.textContent !== text) {
    sources.open = false;
    sources.querySelector('summary').textContent = `上次请求的记忆来源（${refs.length}）`;
    code.textContent = text;
  }
}
async function saveSliderConfig(patch) {
  const popup = $('thinking-popover');
  const tracks = popup.querySelectorAll('.noUi-target');
  // noUiSlider checks the track attribute for both pointer and keyboard input.
  // Its disable() method also removes the focused handle's tabindex, causing blur.
  popup.setAttribute('aria-busy', 'true');
  tracks.forEach(track => track.toggleAttribute('disabled', true));
  try {
    return await saveQuickConfig(patch, false);
  } finally {
    tracks.forEach(track => track.removeAttribute('disabled'));
    popup.removeAttribute('aria-busy');
  }
}
function buildContextWindowSlider() {
  const el = $('context-window-slider');
  el.noUiSlider?.destroy();
  const value = inputThreshold();
  const min = 0, max = Math.max(value, MAX_QUICK_THRESHOLD);
  $('context-window-min').textContent = '关闭此条件';
  $('context-window-max').textContent = compactNumber(max);
  noUiSlider.create(el, {
    start: value,
    step: 50000,
    range: { min, max },
    connect: [true, false],
    behaviour: 'tap',
    animate: false,
    ariaFormat: { to: value => value ? `${number(value)} token` : '不按输入长度整理' },
    handleAttributes: [{ 'aria-label': '输入整理阈值', 'aria-describedby': 'context-threshold-hint' }],
  });
  el.noUiSlider.set(value, false, true);
  const starfield = mountCodexStarfield(el);
  el.noUiSlider.on('update', (_values, _handle, [tokens]) => {
    const selected = Math.round(tokens);
    const progress = (selected - min) / (max - min);
    const starSpeed = progress === 1 ? FAST_STAR_SPEED : progress > 0 && progress <= 0.5 ? FAST_STAR_SPEED - progress : 0;
    $('context-window-label').textContent = selected ? number(selected) + ' token' : '未启用';
    updateSliderVisual(el, starfield, progress, starSpeed);
  });
  el.noUiSlider.on('change', async (_values, _handle, [tokens]) => {
    const slider = el.noUiSlider;
    const previous = state.config.compaction || {};
    const max_input_tokens = Math.round(tokens);
    if (inputThreshold() === max_input_tokens) return;
    const result = await saveSliderConfig({ compaction: { ...previous, max_input_tokens } });
    if (el.noUiSlider === slider && !result) slider.set(inputThreshold(), false, true);
  });
}
function renderComposerControls() {
  const policy = state.effective_security;
  if (policy) {
    const roots = policy.allowed_roots;
    const scope = roots == null ? '不限目录' : !roots.length ? '禁止访问目录'
      : roots.length === 1 && ['.',state.cwd].includes(roots[0]) ? '仅工作区' : `限 ${roots.length} 个目录`;
    const approval = policy.approval_mode === 'request_all' ? '高风险操作需确认' : '高风险操作无需逐次确认';
    $('active-policy-summary').textContent = '当前 · ' + scope + ' · ' + approval;
  }
  for (const button of document.querySelectorAll('[data-policy-choice]')) {
    button.setAttribute('aria-pressed',String(button.dataset.policyChoice === state.config.security_profile));
    button.disabled = busy || running() || !connected;
  }
  const context = state.context || {}, estimate = context.last_input_tokens_estimate || 0;
  $('context-compact-value').textContent = estimate ? `≈${compactNumber(estimate)}` : '';
  if ($('thinking-popover').matches(':popover-open')) renderContextUsage();
  $('context-token-value').textContent = estimate ? `约 ${number(estimate)} token` : '首次请求后显示';
  $('context-estimate-label').textContent = estimate ? '最近一次输入的估算值，百分比表示各部分占比。' : '';
  $('context-retained').textContent = `${number(context.messages)} 条 · ${number(context.chars)} 字符`;
  $('context-compactions').textContent = `${number(context.compactions)} 次`;
  const compaction = state.config.compaction || {};
  $('context-budget').textContent = settingsCatalog.compactionSummary(compaction);
  $('context-threshold-hint').textContent = compaction.enabled === false
    ? '自动整理已关闭。调整后仅保存数值，重新启用时生效。'
    : '输入超过此值时整理旧消息。调整立即保存，模型容量不变。';
  $('context-compact').disabled = $('compact').disabled;
  $('context-settings').disabled = busy || running() || !connected;
  const windowed = state.transcript_window?.total > state.transcript_window?.shown;
  $('context-window-note').hidden = !windowed;
  $('context-window-note').textContent = windowed ? `界面显示最近 ${state.transcript_window.shown} 条，完整会话保存在本机。` : '';
  $('thinking-button').disabled = busy || running() || !connected || !state.config.model;
  const thought = state.thinking;
  const setting = thought.kind === 'anthropic' ? thought.setting : selectedEffort();
  const labels = {default:'默认',off:'关闭',none:'无',minimal:'极低',low:'低',medium:'中',high:'高',xhigh:'极高',max:'最高'};
  const label = typeof setting === 'number' ? (setting ? compactNumber(setting) : '关闭') : labels[setting];
  const thoughtLabel = setting === thought.setting ? thought.label : label;
  $('thinking-label').textContent = label;
  $('thinking-button').title = estimate ? `思考 · ${thoughtLabel} · 最近一次输入约 ${number(estimate)} token` : `思考 · ${thoughtLabel}`;
}
const EFFORT_ORDER = ['off', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];
const EFFORT_NAMES = { off: '关闭', none: '不推理', minimal: '极低', low: '低', medium: '中', high: '高', xhigh: '超高', max: '极致', default: '跟随模型' };
/* Codex power-slider 配色：左端恒蓝，右端蓝 → 紫罗兰 → 深紫 */
const CODEX_BLUE = [59, 130, 246], CODEX_VIOLET = [168, 85, 247], CODEX_DEEP = [124, 58, 237];
const CODEX_COLOR_START = 0.05, CODEX_COLOR_MIDPOINT = 2 / 3;
function codexMix(from, to, t) {
  const k = Math.min(1, Math.max(0, t));
  return `rgb(${Math.round(from[0] + (to[0] - from[0]) * k)},${Math.round(from[1] + (to[1] - from[1]) * k)},${Math.round(from[2] + (to[2] - from[2]) * k)})`;
}
function codexRgb(c) { return `rgb(${c[0]},${c[1]},${c[2]})`; }
function codexFillColor(pct) {
  const t = Math.min(1, Math.max(0, pct));
  if (t <= CODEX_COLOR_START) return codexRgb(CODEX_BLUE);
  if (t <= CODEX_COLOR_MIDPOINT) return codexMix(CODEX_BLUE, CODEX_VIOLET, (t - CODEX_COLOR_START) / (CODEX_COLOR_MIDPOINT - CODEX_COLOR_START));
  return codexMix(CODEX_VIOLET, CODEX_DEEP, (t - CODEX_COLOR_MIDPOINT) / (1 - CODEX_COLOR_MIDPOINT));
}
function codexStarHash(index, salt) {
  const value = (index + 1) * salt * 2654435761 % 4294967296;
  return ((value >>> 8) % 1000) / 1000;
}
const CODEX_PARTICLES = (() => {
  const count = 22, golden = 0.6180339887498949, out = [];
  for (let i = 0; i < count; i++) out.push({ y: 0, phase: (i + 1) * golden % 1 });
  const byPhase = out.map((_, i) => i).sort((a, b) => out[a].phase - out[b].phase);
  let slots = null;
  for (let salt = 71; salt < 4000 && !slots; salt++) {
    const candidate = out.map((_, i) => i).sort((a, b) => {
      const ha = codexStarHash(a, salt), hb = codexStarHash(b, salt);
      return ha === hb ? a - b : ha - hb;
    });
    let ok = true;
    for (let k = 1; k < count && ok; k++) if (Math.abs(candidate[k] - candidate[k - 1]) < 3) ok = false;
    if (ok) slots = candidate;
  }
  if (!slots) slots = out.map((_, i) => (i * 5) % count);
  for (let rank = 0; rank < count; rank++) out[byPhase[rank]].y = 24 + (slots[rank] / (count - 1)) * 52;
  return out;
})();
function mountCodexStarfield(track) {
  const layer = element('div', 'codex-efstars');
  layer.setAttribute('aria-hidden', 'true');
  layer.dataset.starSpeed = '0';
  layer.addEventListener('transitionend', event => {
    if (event.propertyName === 'opacity' && layer.dataset.starSpeed === '0') applyStarSpeed(layer);
  });
  for (let i = 0; i < CODEX_PARTICLES.length; i++) {
    const p = CODEX_PARTICLES[i];
    const star = element('span', 'codex-efstar');
    const brightness = 0.5 + 0.5 * codexStarHash(i, 61);
    const duration = 3 * (1 - 0.08 + 0.16 * codexStarHash(i, 29));
    const delay = -((p.phase + codexStarHash(i, 53) * 0.03) % 1) * duration;
    star.style.top = `${p.y}%`;
    star.style.setProperty('--star-duration', `${duration}s`);
    star.style.setProperty('--star-delay', `${delay}s`);
    const dot = element('i', 'codex-efstar-dot');
    dot.style.setProperty('--ces-b', brightness.toFixed(3));
    star.append(dot);
    layer.append(star);
  }
  if (track.noUiSlider) {
    // The rail clips both the fill and particles below the vendor slider's handles.
    track.querySelector('.noUi-connects').append(layer);
    track.classList.remove('is-dragging');
    track.noUiSlider.on('start.motion', () => {
      track.classList.add('is-dragging');
      clearTimeout(contextHideTimer);
    });
    track.noUiSlider.on('end.motion', () => {
      track.classList.remove('is-dragging');
      if (!$('thinking-popover').matches(':hover') && !$('thinking-button').matches(':hover')) scheduleThinkingClose();
    });
  } else {
    track.append(layer);
  }
  return layer;
}
function applyStarSpeed(starfield) {
  const speed = Number(starfield.dataset.starSpeed);
  const animations = starfield.getAnimations({ subtree: true });
  // Leave the sweep running through the fade, then hold its phase until needed again.
  if (!speed && animations.some(animation => animation.transitionProperty === 'opacity')) return;
  for (const animation of animations) {
    if (animation.animationName === 'codex-efstar-sweep') animation.updatePlaybackRate(speed);
  }
}
function updateSliderVisual(track, starfield, progress, starSpeed) {
  track.style.setProperty('--slider-fill-end', codexFillColor(progress));
  const speed = String(starSpeed);
  if (starfield.dataset.starSpeed === speed) return;
  starfield.dataset.starSpeed = speed;
  applyStarSpeed(starfield);
}
function configuredEfforts() {
  return state.config.providers?.[state.config.active_provider]?.supported_efforts;
}
function selectedEffort() {
  const { thinking_mode, reasoning_effort } = state.config;
  const configured = thinking_mode === 'enabled' ? reasoning_effort : 'off';
  return configuredEfforts()?.includes(configured) ? configured : state.thinking.setting;
}
function legalEfforts() {
  const efforts = configuredEfforts();
  if (efforts?.length) {
    return [...new Set(efforts)].sort((a, b) => EFFORT_ORDER.indexOf(a) - EFFORT_ORDER.indexOf(b));
  }
  if (state.thinking.kind === 'deepseek') return ['off', 'low', 'high', 'max'];
  return ['default', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'];
}
function applyEffort(value) {
  if (['default', 'off'].includes(value)) return saveSliderConfig({ thinking_mode: 'disabled' });
  return saveSliderConfig({ thinking_mode: 'enabled', reasoning_effort: value });
}
function renderThinkingPicker() {
  const thought = state.thinking, options = $('thinking-options');
  options.querySelector('.thinking-slider')?.noUiSlider?.destroy();
  options.replaceChildren();
  if (thought.kind === 'anthropic') {
    const values = [...new Set([0, 1024, 4096, 8192, 16384, thought.setting])].filter(value => value === 0 || value < thought.output_limit);
    for (const value of values) {
      const button = element('button', 'choice-row');
      button.dataset.thinkingChoice = String(value);
      button.setAttribute('aria-pressed', String(value === thought.setting));
      const label = value ? number(value) + ' token' : '关闭思考';
      button.append(element('span', '', label), element('span', 'choice-check', '✓'));
      button.addEventListener('click', () => saveQuickConfig({ thinking_budget: value }));
      options.append(button);
    }
    const custom = element('button', 'popover-link', '自定义预算…');
    custom.addEventListener('click', () => {
      closeComposerPopover();
      openSettings();
      $('settings-form').elements.namedItem('thinking_budget').focus();
    });
    options.append(custom);
    return;
  }

  const efforts = legalEfforts();
  const currentEffort = selectedEffort();
  const index = Math.max(0, efforts.indexOf(currentEffort));
  const header = element('div', 'thinking-slider-header', EFFORT_NAMES[efforts[index]]);
  options.append(header, element('div', 'thinking-slider-model', state.config.model));
  const sliderEl = element('div', 'thinking-slider codex-track');
  const lastIndex = efforts.length - 1;
  if (lastIndex === 0) {
    sliderEl.classList.add('fixed-effort-track');
    sliderEl.setAttribute('aria-hidden', 'true');
    options.append(sliderEl);
    updateSliderVisual(sliderEl, mountCodexStarfield(sliderEl), 1, FAST_STAR_SPEED);
    return;
  }

  const dots = element('div', 'thinking-slider-dots');
  dots.setAttribute('aria-hidden', 'true');
  const dotElements = efforts.map(() => element('span', 'thinking-slider-dot'));
  dots.append(...dotElements);
  const ticks = element('div', 'thinking-slider-ticks');
  ticks.append(element('span', '', EFFORT_NAMES[efforts[0]]), element('span', '', EFFORT_NAMES[efforts.at(-1)]));
  options.append(sliderEl, dots, ticks);
  noUiSlider.create(sliderEl, {
    start: index,
    step: 1,
    range: { min: 0, max: lastIndex },
    connect: [true, false],
    behaviour: 'tap',
    animate: false,
    ariaFormat: { to: index => EFFORT_NAMES[efforts[Math.round(index)]] },
    handleAttributes: [{ 'aria-label': '思考强度' }],
  });
  const starfield = mountCodexStarfield(sliderEl);
  sliderEl.noUiSlider.on('update', (_values, _handle, [value]) => {
    const i = Math.round(value);
    const stepsBelowMaximum = lastIndex - i;
    const starSpeed = stepsBelowMaximum === 0 ? FAST_STAR_SPEED : stepsBelowMaximum === 1 ? 1 : 0;
    header.textContent = EFFORT_NAMES[efforts[i]];
    dotElements.forEach((dot, position) => dot.classList.toggle('active', position === i));
    updateSliderVisual(sliderEl, starfield, i / lastIndex, starSpeed);
  });
  sliderEl.noUiSlider.on('change', async (_values, _handle, [value]) => {
    const slider = sliderEl.noUiSlider;
    const effort = efforts[Math.round(value)];
    const previousIndex = Math.max(0, efforts.indexOf(selectedEffort()));
    if (effort === efforts[previousIndex]) return;
    const result = await applyEffort(effort);
    if (sliderEl.noUiSlider === slider && !result) slider.set(previousIndex, false);
  });
}
function renderModelPicker() {
  const query = $('model-picker-search').value.trim(), current = state.config.model;
  const remote = state.config.model_discovery?.enabled === false ? [] : readLocal(modelEndpointKey(),[]);
  const names = [...new Set([current,...(state.config.models || []),...remote].filter(Boolean))];
  const order = (state.config.model_preference || []).map(name => name.toLowerCase());
  const rank = name => {
    const i = order.indexOf(name.toLowerCase());
    return i < 0 ? order.length : i;
  };
  names.sort((a,b) => rank(a) - rank(b));
  const list = $('model-picker-list'); list.replaceChildren();
  for (const name of names.filter(name => name.toLowerCase().includes(query.toLowerCase()))) {
    const button = element('button','choice-row'); button.title = name; button.setAttribute('aria-pressed',String(name === current));
    button.append(element('span','model-choice-name',name),element('span','choice-check','✓'));
    button.addEventListener('click', () => selectQuickModel(name)); list.append(button);
  }
  $('model-picker-custom').hidden = !query || names.includes(query);
  $('model-picker-custom').textContent = `使用「${query}」`;
  $('refresh-model-picker').disabled = modelPickerBusy;
}
function selectQuickModel(model) {
  if (model === state.config.model) closeComposerPopover(true);
  else saveQuickConfig({ model, active_provider: '' });
}
function rememberCatalog(result) {
  const names = result.remote_models.map(item => typeof item === 'string' ? item : item.id || item.name);
  writeLocal(modelEndpointKey(),names);
}
function initializeComposerControls() {
  const pairs = [['policy-popover','policy-button'],['model-popover','settings-top'],['thinking-popover','thinking-button']];
  for (const [id,anchor] of pairs) {
    $(id).addEventListener('beforetoggle', event => {
      if (event.newState !== 'closed') return;
      closingComposerPopover = true;
      queueMicrotask(() => { closingComposerPopover = false; });
      if (id === 'thinking-popover') {
        clearTimeout(contextHideTimer);
        contextPinned = false;
      }
    });
    $(id).addEventListener('toggle', event => {
      if (event.newState !== 'closed') return;
      $(anchor).setAttribute('aria-expanded', 'false');
      if (activeComposerPopover === id) activeComposerPopover = '';
    });
    $(id).addEventListener('keydown',event => {
      if (event.isComposing) return;
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeComposerPopover(true); return; }
      if (!['ArrowUp','ArrowDown'].includes(event.key) || event.target.matches('select, [role=slider]')) return;
      const buttons = [...$(id).querySelectorAll('button:not(:disabled):not([hidden])')].filter(button => button.getClientRects().length);
      event.preventDefault(); const index = buttons.indexOf(document.activeElement); buttons[(index+(event.key === 'ArrowDown' ? 1 : -1)+buttons.length)%buttons.length]?.focus();
    });
  }
  $('policy-button').addEventListener('click', () => { renderComposerControls(); openComposerPopover('policy-popover','policy-button',true); });
  for (const button of document.querySelectorAll('[data-policy-choice]')) button.addEventListener('click', () => saveQuickConfig({security_profile:button.dataset.policyChoice}));
  $('permission-settings').addEventListener('click', () => {
    closeComposerPopover(); openSettings('security');
    $('settings-security-note').parentElement.querySelector('.cfg-effective').open = true;
  });
  $('settings-top').addEventListener('click', () => {
    if (!state.config.base_url) { openSettings(); return; }
    $('model-picker-search').value = ''; $('model-picker-feedback').textContent = ''; renderModelPicker(); openComposerPopover('model-popover','settings-top',true);
  });
  $('model-connection-settings').addEventListener('click', () => { closeComposerPopover(); openSettings(); });
  $('model-picker-search').addEventListener('input', () => { renderModelPicker(); positionComposerPopover('model-popover','settings-top'); });
  $('model-picker-search').addEventListener('keydown',event => { if (event.key === 'Enter' && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); const value = event.target.value.trim(); if (value) selectQuickModel(value); } });
  $('model-picker-custom').addEventListener('click', () => selectQuickModel($('model-picker-search').value.trim()));
  $('refresh-model-picker').addEventListener('click', async () => {
    if (modelPickerBusy) return;
    modelPickerBusy = true; $('refresh-model-picker').disabled = true; $('model-picker-feedback').textContent = '正在获取模型列表…';
    const endpoint = modelEndpointKey();
    try {
      const result = await api.request('model_catalog');
      if (endpoint !== modelEndpointKey()) return;
      rememberCatalog(result);
      $('model-picker-feedback').textContent = result.models.length ? '' : '端点未返回模型，可直接输入名称。';
      renderModelPicker();
    } catch (error) {
      if (endpoint === modelEndpointKey()) $('model-picker-feedback').textContent = error.message;
    } finally {
      modelPickerBusy = false;
      $('refresh-model-picker').disabled = false;
      if (activeComposerPopover === 'model-popover') positionComposerPopover('model-popover','settings-top');
    }
  });
  const thinkingButton = $('thinking-button'), thinkingPopup = $('thinking-popover');
  const cacheRow = element('div');
  const cacheValue = element('dd');
  cacheValue.id = 'context-cache-hit';
  cacheRow.title = '按服务商已报告的缓存命中 token 与对应输入 token 计算';
  cacheRow.append(element('dt', '', '会话缓存命中率'), cacheValue);
  thinkingPopup.querySelector('.context-details').prepend(cacheRow);
  const sources = element('details', 'popover-feedback');
  sources.id = 'context-memory-sources';
  sources.append(element('summary'), element('code'));
  $('context-estimate-label').after(sources);
  sources.addEventListener('toggle', () => {
    if (thinkingPopup.matches(':popover-open')) positionComposerPopover('thinking-popover', 'thinking-button');
  });
  const syncThinkingStars = () => {
    if (thinkingPopup.matches(':popover-open')) thinkingPopup.querySelectorAll('.codex-efstars').forEach(applyStarSpeed);
  };
  const openThinking = (pin = false) => {
    const opening = !thinkingPopup.matches(':popover-open');
    if (opening) {
      renderThinkingPicker();
      buildContextWindowSlider();
      renderContextUsage();
      thinkingPopup.scrollTop = 0;
    }
    if (pin) contextPinned = true;
    openComposerPopover('thinking-popover', 'thinking-button', pin);
    if (opening) syncThinkingStars();
  };
  matchMedia('(prefers-reduced-motion: reduce)').addEventListener('change', () => requestAnimationFrame(syncThinkingStars));
  const onThinkingBlur = ({ relatedTarget }) => {
    if (relatedTarget !== thinkingButton && !thinkingPopup.contains(relatedTarget)) scheduleThinkingClose();
  };
  thinkingButton.addEventListener('mouseenter', () => { if (!thinkingButton.disabled) openThinking(); });
  thinkingButton.addEventListener('focus', () => { if (thinkingButton.matches(':focus-visible')) openThinking(); });
  thinkingButton.addEventListener('mouseleave', scheduleThinkingClose);
  thinkingButton.addEventListener('focusout', onThinkingBlur);
  thinkingButton.addEventListener('click', event => {
    // The anchor belongs to the popover for light dismiss. Keep the hover-opened
    // instance alive on the first click instead of letting the browser toggle it.
    event.preventDefault();
    if (contextPinned) closeComposerPopover(true);
    else openThinking(true);
  });
  thinkingButton.addEventListener('keydown', event => {
    if (event.key === 'ArrowDown') { event.preventDefault(); openThinking(true); }
  });
  thinkingPopup.addEventListener('mouseenter', () => clearTimeout(contextHideTimer));
  thinkingPopup.addEventListener('mouseleave', scheduleThinkingClose);
  thinkingPopup.addEventListener('focusout', onThinkingBlur);
  $('context-compact').addEventListener('click', () => { closeComposerPopover(); $('compact').click(); });
  $('context-settings').addEventListener('click', () => { closeComposerPopover(); openSettings('context'); });
  $('expand-approval-command').addEventListener('click', () => { const expanded = $('approval-command').classList.toggle('expanded'); $('expand-approval-command').setAttribute('aria-expanded',String(expanded)); $('expand-approval-command').textContent = expanded ? '收起命令' : '展开命令'; });
  addEventListener('resize',()=>closeComposerPopover());
}
