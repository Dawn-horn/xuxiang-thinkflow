'use strict';

function initializeMemoryAssistant({ message, current, mutate, navigate, open }) {
  const goalForm = $('goal-form'), roleForm = $('role-form');
  const notice = $('memory-reminder');
  const reasons = { manual: '手动', condition: '达到停止条件', limit: '次数用尽', failed: '任务失败',
    cancelled: '已取消', interrupted: '执行中断', awaiting_input: '等待输入' };
  const dateTime = seconds => new Date(seconds * 1000).toLocaleString('zh-CN', { hour12: false });
  let editingRole, checking = false;

  function resetRole() {
    editingRole = null;
    $('role-new').open = false;
    $('role-new').querySelector('summary').textContent = '＋ 添加角色';
    roleForm.reset();
  }
  function resetGoal() {
    $('goal-new').open = false;
    goalForm.reset();
    const future = new Date(Date.now() + 3600000);
    goalForm.elements.due_at.value = new Date(+future - future.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
    goalMode();
  }
  function goalMode() {
    const inputs = goalForm.elements;
    const automatic = inputs.mode.value === 'auto';
    $('goal-mode-hint').textContent = automatic
      ? '到期后在空闲时调用当前模型和工具，可能产生费用。高风险操作仍需逐次确认。'
      : '到期后显示在当前会话，不自动调用模型。';
    goalForm.querySelector('button').textContent = automatic ? '授权自动执行并添加' : '添加提醒';
    inputs.max_runs.disabled = !Number(inputs.interval_minutes.value);
    if (inputs.max_runs.disabled) inputs.max_runs.value = '1';
  }
  function action(row, label, run) {
    const button = element('button', 'text-button', label);
    button.addEventListener('click', run);
    row.append(button);
  }
  function goalRow(item) {
    const row = element('article', 'assistant-record');
    const schedule = item.interval_minutes ? '每 ' + item.interval_minutes + ' 分钟' : '单次';
    const count = item.runs + '/' + item.max_runs + ' 次';
    const status = item.status === 'completed' ? '已结束' : item.status === 'paused' ? '已暂停'
      : item.due ? '已到期' : item.next_at ? dateTime(item.next_at) : '执行中';
    const meta = [item.mode === 'auto' ? '自动执行' : '提醒', schedule, count, status, reasons[item.stop_reason]];
    row.append(element('small', '', meta.filter(Boolean).join(' · ')), element('strong', '', item.title),
      element('p', '', '停止条件　' + item.stop_condition));
    if (item.last_command_id) row.append(element('small', '', '最近执行　' + item.last_command_id + ' · ' + item.last_status));
    const buttons = element('div');
    const change = (key, label) => action(buttons, label, () => {
      if (key === 'delete' && !confirm('从当前会话删除这个目标？')) return;
      mutate('goals_update', { id: item.id, action: key }, result => {
        if (key === 'run') { $('memory-dialog').close(); scheduleRefresh(); }
        else showEntries('goals', result);
      });
    });
    if (item.due) {
      if (item.mode === 'remind') change('ack', '确认本次提醒');
      change('run', '立即执行任务');
    }
    if (item.status !== 'completed') {
      if (item.status === 'paused') change('resume', '恢复');
      else change('pause', '暂停');
      change('complete', '结束目标');
    }
    change('delete', '删除');
    row.append(buttons);
    return row;
  }
  function roleRow(item, id) {
    const row = element('article', 'assistant-record');
    row.append(element('strong', '', (item.id === id ? '当前角色 · ' : '') + item.name), element('p', '', item.prompt));
    const buttons = element('div');
    action(buttons, item.id === id ? '取消选用' : '使用角色', () => {
      mutate('roles_select', { id: item.id === id ? '' : item.id }, result => showEntries('roles', result));
    });
    action(buttons, '编辑', () => {
      editingRole = item.id;
      roleForm.elements.namedItem('name').value = item.name;
      roleForm.elements.prompt.value = item.prompt;
      $('role-new').querySelector('summary').textContent = '编辑角色';
      $('role-new').open = true;
      roleForm.elements.namedItem('name').focus();
    });
    action(buttons, '删除', () => {
      if (confirm('从当前会话删除角色「' + item.name + '」？')) {
        mutate('roles_delete', { id: item.id }, result => { if (editingRole === item.id) resetRole(); showEntries('roles', result); });
      }
    });
    row.append(buttons);
    return row;
  }
  function showEntries(page, view) {
    state.assistant = view;
    reminder();
    const goals = page === 'goals';
    const items = view[page], list = $(goals ? 'goal-list' : 'role-list');
    list.replaceChildren(...items.map(item => goals ? goalRow(item) : roleRow(item, view.role_id)));
    message(items.length ? '当前会话 · ' + items.length + (goals ? ' 个目标' : ' 个角色') :
      goals ? '还没有目标。默认只提醒，不自动执行。' : '还没有角色。保存后会应用到当前会话的后续请求。');
  }
  async function show(page, ticket) {
    const active = state.config[page + '_enabled'] === true;
    const goals = page === 'goals';
    const add = $(goals ? 'goal-new' : 'role-new');
    $(page + '-enabled').checked = active;
    add.hidden = !active;
    $(goals ? 'goal-list' : 'role-list').replaceChildren();
    if (!active) {
      message((goals ? '主动调度' : '会话角色') + '已关闭。开关适用于桌面端，内容按会话分别保存。');
      return;
    }
    if (goals && !goalForm.elements.due_at.value) resetGoal();
    try {
      const result = await api.request(page + '_list', { session_id: state.session_id });
      if (current(ticket)) showEntries(page, result);
    } catch (error) { if (current(ticket)) message(error.message, true); }
  }
  for (const page of ['goals', 'roles']) {
    const control = $(page + '-enabled');
    control.addEventListener('change', () => {
      const next = control.checked;
      control.checked = !next;
      mutate('configure', { [page + '_enabled']: next }, () => {
        if (page === 'goals') resetGoal();
        else resetRole();
        navigate(page);
      });
    });
  }
  goalForm.elements.mode.addEventListener('change', goalMode);
  goalForm.elements.interval_minutes.addEventListener('input', goalMode);
  goalForm.addEventListener('submit', event => {
    event.preventDefault();
    const f = goalForm.elements;
    const value = {
      title: f.title.value.trim(), stop_condition: f.stop_condition.value.trim(), mode: f.mode.value,
      due_at: new Date(f.due_at.value).getTime() / 1000,
      interval_minutes: Number(f.interval_minutes.value), max_runs: Number(f.max_runs.value),
    };
    mutate('goals_create', value, result => {
      resetGoal();
      showEntries('goals', result);
    });
  });
  roleForm.addEventListener('submit', event => {
    event.preventDefault();
    const value = { name: roleForm.elements.namedItem('name').value.trim(), prompt: roleForm.elements.prompt.value.trim() };
    if (editingRole) value.id = editingRole;
    mutate('roles_save', value, result => { resetRole(); showEntries('roles', result); });
  });
  $('role-cancel').addEventListener('click', resetRole);

  function reminder() {
    const due = state.assistant?.goals?.filter(item => item.due && item.mode === 'remind') || [];
    notice.hidden = !connected || !state.config.goals_enabled || !due.length;
    notice.textContent = notice.hidden ? '' : '到期提醒（' + due.length + '）　' + due[0].title + ' →';
  }
  notice.addEventListener('click', () => open('goals'));
  // Only the selected idle session can submit work. Never wake a model for reminders.
  setInterval(async () => {
    if (!connected || checking || busy || sending || running() || !state.session_id || !state.config.goals_enabled ||
        document.querySelector('dialog[open]') || currentSession()?.archived || state.recovery_required) return;
    const due = state.assistant?.goals.some(item => item.status === 'active' && item.next_at &&
      item.next_at <= Date.now() / 1000 && (item.mode === 'auto' || !item.due));
    if (!due) return;
    checking = true;
    const { session_id, stream_id, seq } = state;
    try {
      const result = await api.request('goals_tick', { session_id });
      if (state.session_id === session_id && state.stream_id === stream_id && state.seq === seq) {
        state.assistant = result;
        reminder();
      }
    } catch (error) {
      if (state.session_id === session_id && state.stream_id === stream_id) showError(error.message);
    } finally { checking = false; }
  }, 15000);
  return { show, reminder, reset() {
    resetRole();
    $('goal-new').open = false;
    goalForm.reset();
    $('goal-list').replaceChildren();
    $('role-list').replaceChildren();
  } };
}
