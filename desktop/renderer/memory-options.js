'use strict';

function initializeMemoryOptions({ message, current, mutate, settings, enabled, navigate }) {
  const switches = $('memory-switches'), cache = $('memory-cache'), filename = $('memory-filename');
  const fields = [
    '全部工作区 · 立即保存',
    ['enabled', '使用记忆', '控制记忆读写、来源管理、时间和缓存对照。关闭后保留已有数据。', true],
    ['temporary', '临时模式', '暂停记忆功能，直到你手动关闭。当前会话仍会保存，已有聊天内容仍在会话中。'],
    '仅此会话 · 立即保存',
    ['use', '允许模型使用记忆', '关闭后模型不读取已有记忆，你仍可在记录页查看和管理。'],
    ['contribute', '允许产生新记忆', '关闭后本次会话不再贡献新记忆，不影响手动管理。'],
    '发给模型的内容 · 全部工作区 · 立即保存',
    ['every_turn', '自动注入记忆', '每次请求都带上常驻记忆和相关历史。关闭后，模型仍可按需查询。', true],
    ['recall_chars', '检索相关历史', '从其他会话中选取与当前问题相关的项目记录，附带可核对的来源。', true],
    ['time_context', '时间上下文', '自动注入时提供消息接收时间、星期和与上次输入的间隔。'],
    '记录哪些内容 · 全部工作区 · 立即保存',
    ['auto_sediment', '工程记录', '记录已成功的文件操作和附有回执的计划进展。', true],
    ['conversations', '对话历史', '所有项目分别保存用户输入和最终回复。只能在同一项目内检索。'],
    ['facts', '事实与偏好', '你和模型可维护项目事实与偏好。开启后可在记录页添加。'],
    ['failures', '失败经验', '记录失败线索，后续遇到相关问题时可回查。'],
    ['semantic', '模型提炼', '允许当前模型在同一次生成中提炼结构化摘要，不另发请求。'],
    '缓存与用量 · 全部工作区 · 立即保存',
    ['cache_compare', '比较实际命中率', '按模型和记忆位置统计服务商报告的缓存用量，不发起额外测试。'],
  ];
  const inputs = new Map();
  let priorBudget = 800, access;
  function save(key, value) {
    const memory = { ...settings(), [key]: value };
    mutate('configure', { memory }, () => {
      navigate('options', '设置已保存。');
      $(key === 'cache_layout' ? 'memory-layout' : 'memory-' + key).focus({ preventScroll: true });
    });
  }
  for (const field of fields) {
    if (typeof field === 'string') { switches.append(element('h3', '', field)); continue; }
    const [key, title, hint, initial = false] = field;
    const row = element('label', 'memory-option'), description = element('span', '', title);
    description.append(element('small', '', hint));
    const input = element('input');
    input.id = 'memory-' + key;
    input.type = 'checkbox';
    input.setAttribute('role', 'switch');
    input.setAttribute('aria-label', title);
    const local = key === 'use' || key === 'contribute';
    inputs.set(key, { input, initial, local });
    input.addEventListener('change', () => {
      const next = input.checked;
      input.checked = !next;
      if (local) {
        mutate('memory_access', { use: access.use, contribute: access.contribute, [key]: next },
          result => {
            access = result;
            input.checked = result[key];
            message('仅当前会话的记忆权限已更新。');
            input.focus({preventScroll:true});
          });
        return;
      }
      save(key, key === 'recall_chars' ? (next ? priorBudget : 0) : next);
    });
    row.append(description, input);
    switches.append(row);
  }
  const position = element('label', 'memory-option', '常驻记忆的位置');
  const layout = element('select');
  layout.id = 'memory-layout';
  layout.append(new Option('放在开头', 'prefix'), new Option('放在末尾', 'tail'));
  position.append(layout);
  switches.append(position);
  layout.addEventListener('change', () => {
    const next = layout.value;
    layout.value = settings().cache_layout || 'prefix';
    save('cache_layout', next);
  });

  async function show(name, ticket, notice) {
    if (name === 'data') {
      if (!filename.value) filename.value = 'memory-' + new Date().toISOString().slice(0, 19).replace(/:/g, '-') + '.json';
      message('仅使用当前工作区中的备份文件。');
      return;
    }
    const values = settings();
    if (values.recall_chars > 0) priorBudget = values.recall_chars;
    for (const [key, { input, initial, local }] of inputs) {
      input.checked = local ? false : (values[key] ?? initial);
      input.disabled = local || (key !== 'enabled' && (values.enabled === false || (key !== 'temporary' && values.temporary)));
    }
    layout.value = values.cache_layout || 'prefix';
    layout.disabled = !enabled();
    cache.replaceChildren();
    message(!enabled() ? (values.enabled === false ? '记忆已关闭。' : '临时模式已启用。') + ' 可在这里恢复，长期目标与角色独立控制。'
      : notice || '更改立即生效。仅此会话的权限受总开关限制，已发送的内容仍在聊天记录中。');
    if (!enabled()) return;
    try {
      const result = await api.request('memory_access', { session_id: state.session_id });
      if (!current(ticket)) return;
      access = result;
      for (const key of ['use', 'contribute']) {
        const { input } = inputs.get(key);
        input.checked = result[key];
        input.disabled = false;
      }
    } catch (error) { if (current(ticket)) message(error.message, true); }
    if (!current(ticket) || !values.cache_compare) return;
    try {
      const result = await api.request('memory_cache', { session_id: state.session_id });
      if (!current(ticket)) return;
      if (result.rows.length) {
        const table = element('table');
        const header = table.createTHead().insertRow();
        for (const title of ['模型', '位置', '已报轮次', '命中 / 输入 token', '命中率']) header.append(element('th', '', title));
        const body = table.createTBody();
        for (const entry of result.rows) {
          const row = body.insertRow();
          const values = [entry.provider + ' · ' + entry.model, entry.layout === 'tail' ? '末尾' : '开头',
            entry.observed + '/' + entry.turns, entry.observed ? number(entry.hits) + ' / ' + number(entry.input_tokens) : '—',
            entry.ratio == null ? '—' : (entry.ratio * 100).toFixed(1) + '%'];
          for (const value of values) row.insertCell().textContent = value;
        }
        cache.append(table);
      }
      cache.append(element('p', 'field-hint', result.recommendation || '暂无可对比的缓存用量。'));
    } catch (error) {
      if (current(ticket)) message(error.message, true);
    }
  }
  for (const op of ['backup', 'restore']) {
    $('memory-' + op).addEventListener('click', () => {
      const name = filename.value.trim();
      if (op === 'restore' && !confirm('从 ' + name + ' 合并项目记忆？其中可能包含已关闭类别的旧记录。')) return;
      mutate('memory_' + op, { filename: name }, result => {
        const count = op === 'backup' ? '已备份 ' + result.count : '已合并 ' + result.count + ' 条，新增 ' + result.added;
        message(count + ' 条记录 · ' + result.file + (result.project_file ? ' · 包含项目 MEMORY.md' : ''));
      });
    });
  }
  $('memory-choose').addEventListener('click', () => navigate('records'));
  return { show, reset() { filename.value = ''; cache.replaceChildren(); } };
}
