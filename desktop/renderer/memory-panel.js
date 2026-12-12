'use strict';

function initializeMemoryPanel() {
  const dialog = $('memory-dialog'), query = $('memory-query'), list = $('memory-list');
  const detail = $('memory-detail'), editor = $('memory-editor'), text = $('memory-text');
  const actions = $('memory-actions'), more = $('memory-more'), status = $('memory-status');
  const scope = () => JSON.stringify([state.stream_id, contextKey(state)]);
  const labels = { pin: '置顶', unpin: '取消置顶', correct: '纠正', revert: '撤销纠正', archive: '归档', restore: '恢复', share: '共享到其他工作区' };
  const tabs = [...$('memory-tabs').children];
  const page = () => tabs.find(tab => tab.getAttribute('aria-pressed') === 'true')?.dataset.page;
  const settings = () => state.config.memory || {};
  const enabled = () => settings().enabled !== false && !settings().temporary;
  let currentScope, selected, offset, searchTimer;
  let generation = 0, saving = false, reading = false, injected = false;
  const controls = { message, current, mutate, settings, enabled, navigate, open };
  const options = initializeMemoryOptions(controls);
  const assistant = initializeMemoryAssistant(controls);

  function message(value, error = false) {
    status.textContent = value;
    status.classList.toggle('memory-error', error);
  }
  function sync() {
    const unavailable = busy || !connected || !state.session_id;
    $('open-memory').disabled = $('context-memory').disabled = unavailable;
    assistant.reminder();
    if (!dialog.open) return;
    if (scope() !== currentScope || !connected) { dialog.close(); return; }
    const editing = !editor.hidden;
    const locked = unavailable || saving || running();
    for (const tab of tabs) {
      tab.disabled = saving || editing || (!enabled() && ['records', 'data'].includes(tab.dataset.page));
    }
    for (const panel of dialog.querySelectorAll('.memory-page')) panel.inert = locked;
    $('memory-add').disabled = locked || editing;
    $('memory-refresh').hidden = page() === 'data';
    $('memory-close').disabled = saving;
    $('memory-refresh').disabled = $('memory-all').disabled = $('memory-last').disabled =
      query.disabled = list.inert = saving || editing;
    actions.hidden = editing;
    more.disabled = reading || saving;
    for (const button of actions.children) button.disabled = locked || reading;
    $('memory-cancel').disabled = text.disabled = saving;
    const size = [...text.value.trim()].length;
    $('memory-count').textContent = size + ' / 500';
    $('memory-save').disabled = locked || reading || !size || size > 500 || text.value.trim() === selected?.correction;
  }
  function edit(value, adding = false) {
    editor.hidden = value == null;
    $('memory-kind').hidden = !adding;
    $('memory-edit-label').textContent = adding ? '内容' : '纠正内容';
    $('memory-save').textContent = adding ? '保存记忆' : '保存纠正';
    text.placeholder = adding ? '一条稳定的项目事实或偏好' : '填写今后应使用的内容，原始记录保留可查';
    text.value = value || '';
    sync();
    if (!editor.hidden) text.focus();
  }
  function current(ticket) {
    return dialog.open && ticket === generation && currentScope === scope();
  }
  async function mutate(method, params, success) {
    if (!dialog.open || scope() !== currentScope || running() || saving || busy || !connected) return;
    const ticket = ++generation;
    saving = true;
    sync();
    message('正在处理…');
    try {
      const result = await api.request(method, method === 'configure' ? params : { session_id: state.session_id, ...params });
      if (!current(ticket)) return;
      saving = false;
      if (method === 'configure') applyState(result);
      sync();
      success(result);
    } catch (error) {
      if (current(ticket)) message(error.message, true);
    } finally {
      if (current(ticket)) { saving = false; sync(); }
    }
  }
  async function read() {
    const ticket = ++generation;
    const content = $('memory-content');
    reading = true;
    sync();
    if (!offset) content.textContent = '正在读取…';
    try {
      const page = await api.request('memory_read', { session_id: state.session_id, ref: selected.ref, offset });
      if (!current(ticket)) return;
      if (!offset) content.replaceChildren();
      content.append(page.text);
      offset = page.next_offset;
      more.hidden = offset === null;
      more.textContent = '继续读取';
    } catch (error) {
      if (!current(ticket)) return;
      if (!offset) content.replaceChildren();
      message(error.message, true);
      more.hidden = false;
      more.textContent = '重试读取';
    } finally {
      if (current(ticket)) { reading = false; sync(); }
    }
  }
  function badge(item) {
    if (item.kind === 'file') return '记忆文件 · 只读';
    const names = { work: '工程', dialogue: '对话', failure: '失败经验', summary: '提炼', preference: '偏好', fact: '事实', shared: '共享' };
    if (!item.kind) return '上次注入 · 只读';
    const mark = item.status === 'archived' ? '已归档' : item.pinned && '置顶';
    return [names[item.kind], mark, item.correction && '已纠正', item.timestamp?.slice(0, 10)].filter(Boolean).join(' · ');
  }
  function select(item) {
    selected = item;
    for (const row of list.children) row.setAttribute('aria-pressed', String(row.dataset.ref === item.ref));
    detail.hidden = false;
    detail.scrollTop = 0;
    $('memory-name').textContent = item.title;
    $('memory-meta').textContent = [badge(item), item.request, item.turn && '第 ' + item.turn + ' 轮'].filter(Boolean).join(' · ');
    $('memory-ref').textContent = item.ref;
    actions.replaceChildren();
    if (item.kind && item.kind !== 'file') {
      const choices = item.status === 'archived' ? ['restore'] :
        [item.pinned ? 'unpin' : 'pin', 'correct', ...(item.correction ? ['revert'] : []), 'archive', 'share'];
      for (const action of choices) {
        if (action === 'share' && item.kind === 'dialogue' && !item.correction) continue;
        const button = element('button', 'text-button', labels[action]);
        button.dataset.action = action;
        button.addEventListener('click', () => action === 'correct' ? edit(item.correction || '') : update(action));
        actions.append(button);
      }
    }
    edit(null);
    offset = 0;
    more.hidden = true;
    read();
  }
  async function load(keepRef, notice = '') {
    clearTimeout(searchTimer);
    const ticket = ++generation;
    reading = false;
    $('memory-add').hidden = injected || !settings().facts;
    list.replaceChildren();
    $('memory-content').replaceChildren();
    $('memory-name').replaceChildren();
    $('memory-ref').replaceChildren();
    $('memory-meta').replaceChildren();
    $('memory-last').textContent = '上次注入';
    selected = null;
    detail.hidden = $('memory-retry').hidden = true;
    $('memory-empty').hidden = false;
    $('memory-empty').textContent = '正在查找…';
    query.hidden = injected;
    $('memory-all').setAttribute('aria-pressed', String(!injected));
    $('memory-last').setAttribute('aria-pressed', String(injected));
    message(notice);
    try {
      const { items, refs } = await api.request('memory_list', { session_id: state.session_id, query: injected ? '' : query.value.trim() });
      if (!current(ticket)) return;
      $('memory-last').textContent = '上次注入（' + refs.length + '）';
      // Old references can fall outside the list window. Keep their exact revision readable.
      const rows = injected ? refs.map(ref => {
        const item = items.find(row => row.active_ref === ref || row.ref === ref);
        return item ? { ...item, ref, original: item.ref } : { ref, title: ref };
      }) : items;
      for (const item of rows) {
        const row = element('button', 'memory-item');
        row.dataset.ref = item.ref;
        row.append(element('small', '', badge(item)), element('strong', '', item.title));
        if (item.preview && item.preview !== item.title) row.append(element('span', '', item.preview));
        row.addEventListener('click', () => { message(''); select(item); });
        list.append(row);
      }
      $('memory-empty').hidden = !!rows.length;
      $('memory-empty').textContent = injected ? '上次请求没有记忆引用。' : query.value.trim() ? '没有匹配的记忆。' : '暂无记忆记录。';
      if (rows.length) {
        const item = rows.find(row => (row.original || row.ref) === keepRef) || rows[0];
        select(item);
        list.querySelector('[aria-pressed=true]').scrollIntoView({ block: 'nearest' });
      }
      message(notice || (running() ? '任务运行中，仅可查看记忆。' :
        injected ? '按上次请求的引用查看来源。' : '共显示 ' + rows.length + ' 条。归档后不再自动注入，原始记录仍可查阅。'));
    } catch (error) {
      if (!current(ticket)) return;
      $('memory-empty').textContent = '未能读取记忆列表。';
      $('memory-retry').hidden = false;
      message(error.message, true);
    }
  }
  function update(action) {
    if (reading) return;
    if (action === 'add') {
      mutate('memory_fact', { kind: $('memory-kind').value, text: text.value.trim() }, result => {
        query.value = '';
        edit(null);
        load(result.ref, '已保存到当前工作区。');
      });
      return;
    }
    if (!selected?.kind || selected.kind === 'file') return;
    const target = { ref: selected.original || selected.ref, revision: selected.revision };
    if (action === 'share') {
      mutate('memory_share', target, result => message(result.canceled ? '已取消共享。' : '已将这条记忆复制到所选工作区。'));
      return;
    }
    mutate('memory_update', { ...target, action, text: action === 'correct' ? text.value.trim() : '' }, () => {
      edit(null);
      load(target.ref, labels[action] + '成功。');
    });
  }
  function navigate(name, notice = '') {
    clearTimeout(searchTimer);
    const ticket = ++generation;
    reading = false;
    if (!enabled() && ['records', 'data'].includes(name)) name = 'options';
    for (const tab of tabs) {
      const active = tab.dataset.page === name;
      tab.setAttribute('aria-pressed', String(active));
      $('memory-' + tab.dataset.page).hidden = !active;
    }
    $('memory-retry').hidden = true;
    message(notice);
    sync();
    if (name === 'records') load(selected?.original || selected?.ref, notice);
    else if (name === 'options' || name === 'data') options.show(name, ticket, notice);
    else assistant.show(name, ticket, notice);
  }
  function open(name = 'records') {
    $('more-menu').open = false;
    closeComposerPopover();
    currentScope = scope();
    saving = reading = injected = false;
    query.value = '';
    query.hidden = false;
    dialog.showModal();
    edit(null);
    navigate(name);
    if (page() === 'records') query.focus();
    else $('memory-tabs').querySelector('[aria-pressed=true]').focus();
  }
  for (const tab of tabs) tab.addEventListener('click', () => navigate(tab.dataset.page));
  $('context-memory').addEventListener('click', () => open());
  $('open-memory').addEventListener('click', () => open());
  $('memory-add').addEventListener('click', () => {
    ++generation;
    clearTimeout(searchTimer);
    selected = null;
    reading = false;
    detail.hidden = false;
    more.hidden = $('memory-empty').hidden = true;
    for (const id of ['memory-meta', 'memory-content', 'memory-ref', 'memory-actions']) $(id).replaceChildren();
    $('memory-name').textContent = '添加记忆';
    $('memory-kind').value = 'fact';
    message('这条记忆仅用于当前工作区。');
    edit('', true);
  });
  $('memory-all').addEventListener('click', () => { injected = false; load(); query.focus(); });
  $('memory-last').addEventListener('click', () => { injected = true; load(); });
  $('memory-retry').addEventListener('click', () => load());
  $('memory-refresh').addEventListener('click', () => navigate(page()));
  query.addEventListener('input', () => {
    ++generation;
    clearTimeout(searchTimer);
    detail.hidden = true;
    list.replaceChildren();
    searchTimer = setTimeout(load, 180);
  });
  more.addEventListener('click', () => { message(''); read(); });
  function cancelEdit() {
    edit(null);
    if (selected) actions.querySelector('[data-action=correct]').focus();
    else load();
  }
  $('memory-cancel').addEventListener('click', cancelEdit);
  text.addEventListener('input', sync);
  editor.addEventListener('submit', event => { event.preventDefault(); if (!$('memory-save').disabled) update(selected ? 'correct' : 'add'); });
  function leaveEditor(closePanel) {
    if (saving) return;
    const leave = () => closePanel ? dialog.close() : cancelEdit();
    if (!editor.hidden && text.value.trim() !== (selected?.correction || '')) {
      askDiscard('这段记忆还没有保存。放弃后，原记录保持不变。', leave);
    } else leave();
  }
  $('memory-close').addEventListener('click', () => leaveEditor(true));
  dialog.addEventListener('cancel', event => {
    event.preventDefault();
    leaveEditor(editor.hidden);
  });
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    ++generation;
    clearTimeout(searchTimer);
    list.replaceChildren();
    $('memory-content').replaceChildren();
    assistant.reset();
    options.reset();
    selected = null;
    $('prompt').focus();
  });
  return { sync, open };
}
