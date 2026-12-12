'use strict';

const settingsFields = (() => {
  const byPath = new Map();
  const runtime = () => $('runtime-config');
  const form = () => $('settings-form');
  const get = (obj, path) => path.split('.').reduce((v,key) => v?.[key], obj);
  const parseLines = input => input.value.split('\n').map(s => s.trim()).filter(Boolean);
  const booleanChoices = ['true','false'];
  let baseline, changeList = [], jsonError = '';
  function btn(label, cls = 'quiet-button') {
    const node = element('button', cls, label);
    node.type = 'button';
    return node;
  }
  function error(message) {
    $('settings-error').textContent = message;
    $('settings-error').hidden = !message;
  }
  function read() {
    const data = JSON.parse(runtime().value);
    if (!data || typeof data !== 'object' || Array.isArray(data)) throw Error('顶层必须是 JSON 对象');
    return data;
  }
  function put(obj, path, value) {
    const parts = path.split('.');
    const trail = [];
    let branch = obj;
    for (const name of parts.slice(0,-1)) {
      if (branch[name] == null) branch[name] = {};
      if (typeof branch[name] !== 'object' || Array.isArray(branch[name])) throw Error(name + ' 须为对象');
      trail.push([branch, name]);
      branch = branch[name];
    }
    if (value === undefined) delete branch[parts.at(-1)];
    else branch[parts.at(-1)] = value;
    for (const [parent, key] of trail.reverse()) if (!Object.keys(parent[key]).length) delete parent[key];
  }
  function patch(key, value) {
    try {
      const data = read();
      put(data, key, value);
      runtime().value = JSON.stringify(data, null, 2);
      if (key === 'native_tools' || key === 'disabled_native_tools') {
        runtime().dispatchEvent(new Event('input',{bubbles:true}));
      }
      dependencies(data);
      refresh();
      return true;
    } catch (e) {
      selectSettingsPage('advanced');
      runtime().focus();
      error('请先修正高级配置中的 JSON。' + e.message);
      return false;
    }
  }
  const securityDefaults = {
    'security.allow_sensitive_paths': { open:true, balanced:false, 'read-only':false },
    'security.bash_policy': { open:'unrestricted', balanced:'safe', 'read-only':'off' },
    'security.approval_mode': { open:'approve_all', balanced:'request_all', 'read-only':'request_all' },
  };
  function defaultOf(spec) {
    return securityDefaults[spec.key]?.[$('permission-policy').value] ?? spec.value;
  }
  function display(field, spec, data) {
    const value = get(data, spec.key);
    const fallback = defaultOf(spec);
    const actual = value === undefined ? fallback : value;
    if (spec.type === 'toggle') field.checked = actual === true;
    else if (spec.type === 'select') field.value = value === undefined && spec.choices[0][0] === '' ? '' : String(actual);
    else if (spec.type === 'lines') field.value = Array.isArray(value) ?
      (spec.emptyList && !value.length ? '[]' : value.join('\n')) : value ?? '';
    else field.value = value ?? '';
    if (spec.nullable) {
      const unbounded = value === null;
      field.closest('.cfg-row').querySelector('.cfg-unlimited input').checked = unbounded;
      field.disabled = unbounded;
    }
    field.closest('.cfg-row').querySelector('.cfg-reset').hidden = value === undefined;
  }
  function fieldValue(field, spec) {
    const raw = field.value.trim();
    if (spec.type === 'toggle') return field.checked;
    if (!raw) return undefined;
    if (spec.type === 'number') return Number(raw);
    if (spec.type === 'select' && booleanChoices.includes(raw)) return raw === 'true';
    if (spec.type === 'lines') return spec.emptyList && raw === '[]' ? [] : parseLines(field);
    return raw;
  }
  function makeRow(spec) {
    const row = element('div','cfg-row');
    const copy = element('div','cfg-copy'), label = element('label','cfg-title',spec.title);
    const control = element('div','cfg-control');
    const field = element(spec.type === 'select' ? 'select' : spec.type === 'lines' ? 'textarea' : 'input');
    field.id = 'cfg-' + spec.key.replaceAll('.', '-');
    label.htmlFor = field.id;
    row.dataset.setting = spec.key;
    const help = element('p','field-hint',spec.hint);
    help.id = field.id + '-help';
    field.setAttribute('aria-describedby', help.id);
    label.title = spec.key;
    copy.append(label, help);
    if (spec.direct) field.name = spec.key;
    else field.dataset.runtimePath = spec.key;
    field.dataset.kind = spec.type;
    if (spec.type === 'select') {
      for (const [value, text] of spec.choices) field.add(new Option(text, value));
    } else if (spec.type === 'toggle') {
      field.type = 'checkbox';
      field.className = 'setting-switch';
      field.setAttribute('role','switch');
    } else if (spec.type === 'number') {
      field.type = 'number';
      for (const prop of ['min','max','step']) if (spec[prop] != null) field[prop] = spec[prop];
      field.placeholder = spec.direct ? (spec.key === 'max_tokens' ? '跟随服务商' : '不限') :
        spec.value == null ? '不限' : '默认 ' + spec.value;
    } else {
      field.spellcheck = false;
      field.autocomplete = 'off';
      if (spec.type === 'lines') {
        field.rows = 2;
        field.placeholder = spec.value.length ? '默认 ' + spec.value.join('\n') :
          spec.key === 'security.env_passthrough' ? '按权限档位传递' : '每行一项';
      } else field.placeholder = spec.placeholder || spec.value || '';
      row.classList.add('cfg-wide');
    }
    if (spec.restart) copy.append(element('span', 'cfg-restart', '新增或修改环境变量值后，重启应用'));
    const reset = btn('恢复默认','cfg-reset');
    reset.hidden = true;
    reset.setAttribute('aria-label','恢复默认 · ' + spec.title);
    reset.addEventListener('click', () => {
      if (patch(spec.key, undefined)) {
        display(field, spec, read());
        field.focus();
      }
    });
    const inputWrap = element('div','cfg-input');
    inputWrap.append(field);
    if (spec.unit) inputWrap.append(element('span','cfg-unit',spec.unit));
    if (spec.type === 'toggle') addSwitchState(inputWrap);
    control.append(inputWrap);
    if (spec.nullable) {
      const box = element('input'); box.type = 'checkbox';
      const unlimited = element('label','cfg-unlimited','不限'); unlimited.prepend(box);
      box.addEventListener('change', () => {
        if (patch(spec.key, box.checked ? null : undefined)) display(field, spec, read());
      });
      control.append(unlimited);
    }
    control.append(reset);
    row.append(copy, control);
    byPath.set(spec.key, {field, spec, row, reset});
    if (!spec.direct) {
      const edit = () => {
        if (field.validity.badInput) return;
        const value = fieldValue(field,spec);
        if (patch(spec.key,value)) reset.hidden = value === undefined;
      };
      field.addEventListener('change',edit);
      if (spec.type !== 'toggle' && spec.type !== 'select' && !['native_tools','disabled_native_tools'].includes(spec.key)) {
        field.addEventListener('input',edit);
      }
    }
    return row;
  }
  function addSwitchState(wrapper) {
    const status = element('span','cfg-switch-state');
    status.setAttribute('aria-hidden','true');
    wrapper.prepend(status);
  }
  function duration(seconds) {
    if (seconds === '') return '不限时';
    if (Number(seconds) === 0) return '立即超时';
    if (seconds % 3600 === 0) return number(seconds / 3600) + ' 小时';
    if (seconds % 60 === 0) return number(seconds / 60) + ' 分钟';
    return number(seconds) + ' 秒';
  }
  function updateSummary(data) {
    const fields = form().elements;
    const turns = fields.max_run_turns.value;
    const time = fields.max_run_seconds.value;
    const limit = $('cfg-limit-summary');
    limit.textContent = fields.max_run_turns.validity.valid && fields.max_run_seconds.validity.valid
      ? (turns ? '最多 ' + number(turns) + ' 轮' : '不限轮数') + ' · ' + duration(time)
      : '请检查任务限制';
    limit.classList.toggle('cfg-warning', time !== '' && Number(time) === 0);
    const summary = settingsCatalog.compactionSummary(data.compaction || {});
    $('cfg-compaction-summary').textContent = summary;
    const memory = data.memory || {};
    const recording = memory.enabled === false ? '记忆已关闭' : memory.temporary ? '记忆已暂停'
      : memory.conversations ? '各项目分别记录对话' : '不把对话存为记忆';
    $('cfg-memory-summary').textContent = recording;
  }
  function note(title, body, cls='') {
    const box = element('aside','cfg-note ' + cls);
    box.append(element('strong','',title),element('span','',body));
    return box;
  }
  function dependencies(data) {
    const profile = $('permission-policy').value || 'balanced';
    const open = profile === 'open';
    const set = (key, reason) => {
      const item = byPath.get(key);
      item.field.disabled = !!reason;
      item.row.classList.toggle('cfg-locked',!!reason);
      const desc = item.row.querySelector('.cfg-condition') || element('span','cfg-condition');
      desc.textContent = reason || '';
      desc.hidden = !reason;
      if (!desc.parentNode) {
        desc.id = item.field.id + '-condition';
        item.row.querySelector('.cfg-copy').append(desc);
        item.field.setAttribute('aria-describedby', item.field.id + '-help ' + desc.id);
      }
    };
    const off = data.memory?.enabled === false, paused = !!data.memory?.temporary;
    for (const [key,item] of byPath) {
      if (key.startsWith('memory.') && key !== 'memory.enabled') {
        set(key, off ? '使用记忆已关闭，保留此设置' : paused && key !== 'memory.temporary' ? '临时模式中暂停使用' : '');
      }
      if (securityDefaults[key]) {
        const fixed = !open && (key !== 'security.bash_policy' || profile === 'read-only');
        if (fixed || get(data,key) === undefined) {
          if (item.spec.type === 'toggle') item.field.checked = defaultOf(item.spec);
          else item.field.value = defaultOf(item.spec);
        } else if (item.spec.type === 'toggle') item.field.checked = get(data,key) === true;
        else item.field.value = get(data,key);
      }
    }
    for (const key of ['security.allowed_roots','security.allow_sensitive_paths','security.approval_mode']) {
      set(key,open ? '' : '仅开放档位可改。' + (get(data,key) === undefined ? '' : '此处保存的值暂不生效。'));
    }
    const bash = byPath.get('security.bash_policy').field;
    bash.querySelector('[value=unrestricted]').disabled = !open;
    if (!open && bash.value === 'unrestricted') bash.value = 'safe';
    set('security.bash_policy', profile === 'read-only' ? '只读档位禁止执行命令' : '');
    $('settings-security-note').textContent = '所选档位 · ' + policyNames[profile] + '。' + policies[profile] +
      (open ? '' : ' 命令只能使用默认清单内的环境变量。');
    const stored = state.has_deepseek_api_key || state.config.has_deepseek_api_key;
    const oldOrigin = state.config.interfaces?.web?.deepseek_base_url || 'https://api.deepseek.com';
    const newOrigin = data.interfaces?.web?.deepseek_base_url || 'https://api.deepseek.com';
    const clearKey = form().elements.clear_deepseek_api_key;
    const moved = URL.canParse(oldOrigin) && URL.canParse(newOrigin) && new URL(oldOrigin).origin !== new URL(newOrigin).origin;
    $('web-key-state').textContent = clearKey.checked ? '保存后清除' :
      stored && moved ? '来源已改变，保存后原密钥会被清除' : stored ? '已加密保存，留空保留' :
      state.config.has_deepseek_env_key ? '检测到环境密钥，仅用于官方端点' : '尚未保存';
    form().elements.deepseek_api_key.disabled = clearKey.checked;
    clearKey.closest('label').hidden = !stored;
  }
  function sync() {
    let data;
    try { data = read(); }
    catch (e) { jsonError = e.message; refresh(); return; }
    jsonError = '';
    for (const {spec,field} of byPath.values()) if (!spec.direct) display(field,spec,data);
    renderCommands(data.interfaces?.custom_tools);
    dependencies(data);
    refresh();
  }
  function buttonLink(text, page) {
    const button = btn(text,'cfg-link');
    button.addEventListener('click', () => selectSettingsPage(page));
    return button;
  }
  function addWebCredential(group) {
    const row = element('div','cfg-row cfg-wide');
    const field = element('input');
    field.name = 'deepseek_api_key'; field.type = 'password'; field.autocomplete = 'new-password';
    field.id = 'cfg-web-key'; field.maxLength = 16384; field.placeholder = '输入新密钥，留空保留';
    const label = element('label','cfg-title','搜索 API 密钥'); label.htmlFor = field.id;
    const copy = element('div','cfg-copy');
    const hint = element('p','field-hint','独立于对话密钥，使用 Windows 加密保存。也可在便携版 .env 中配置 DEEPSEEK_API_KEY。');
    hint.id = 'web-key-hint';
    field.setAttribute('aria-describedby','web-key-hint web-key-state');
    const line = element('label','cfg-unlimited','清除已保存的搜索密钥');
    const clear = element('input'); clear.name='clear_deepseek_api_key';clear.type='checkbox';
    clear.addEventListener('change', () => {
      try { dependencies(read()); }
      catch { clear.checked = !clear.checked; error('请先修正高级配置的 JSON。'); }
    });
    line.prepend(clear);
    copy.append(label,hint,element('span','cfg-restart','修改 .env 后需重启'));
    const container = element('div','cfg-control');
    const flag = element('span','field-hint'); flag.id='web-key-state';
    container.append(field,flag,line);
    row.append(copy,container);
    group.append(row);
  }
  function renderCommands(items) {
    const root = $('cfg-commands');
    root.replaceChildren();
    if (!Array.isArray(items) || !items.length) {
      root.append(element('p','cfg-empty','暂无自定义工具。添加后，模型可按工具说明请求运行你信任的程序。'));
      return;
    }
    const commit = () => {
      const commands = [];
      for (const card of root.children) {
        const value = { ...items[Number(card.dataset.index)] };
        for (const field of card.querySelectorAll('[data-cmd-field]')) {
          const key = field.dataset.cmdField;
          field.setCustomValidity('');
          if (key === 'parameters') {
            try {
              value[key] = JSON.parse(field.value);
              if (!value[key] || typeof value[key] !== 'object' || Array.isArray(value[key])) throw Error();
            } catch {
              field.setCustomValidity('请填写有效的 JSON 参数对象。');
              return;
            }
          } else if (key === 'command') value[key] = parseLines(field);
          else if (key === 'enabled') value[key] = field.checked;
          else if (key === 'timeout_seconds') value[key] = Number(field.value);
          else value[key] = field.value.trim();
        }
        commands.push(value);
      }
      patch('interfaces.custom_tools', commands);
    };
    items.forEach((tool, i) => {
      const card = element('div','cfg-command'); card.dataset.index = String(i);
      const remove = btn('移除','text-button cfg-remove');
      remove.addEventListener('click', () => {
        let current;
        try { current = read().interfaces.custom_tools; }
        catch { error('请先修正高级配置的 JSON。'); return; }
        current.splice(i,1);
        if (patch('interfaces.custom_tools', current.length ? current : undefined)) renderCommands(current);
      });
      card.append(remove);
      for (const [key,title,type,hint] of [
        ['name','工具标识','text','以字母或下划线开头，最多 64 位，不能与已有工具重名。'],
        ['description','用途说明','text','发送给模型，帮助它判断何时调用。'],
        ['enabled','启用工具','checkbox','关闭时保留配置，模型无法调用。'],
        ['command','运行命令','lines', settingsCatalog.cmd],
        ['timeout_seconds','工具超时（秒）','number','超过指定时长后终止工具。'],
        ['parameters','参数结构','json','使用 JSON Schema 描述工具接受的参数。没有参数时保留默认对象。'],
      ]) {
        const label = element('label','cfg-command-field',title);
        const field = element(['lines','json'].includes(type) ? 'textarea' : 'input');
        field.dataset.cmdField = key;
        if (type === 'lines' || type === 'json') field.rows = type === 'json' ? 3 : 2;
        else field.type = type;
        if (type === 'number') {field.min='0.01';field.step='any';}
        if (type === 'checkbox') { field.checked = tool?.enabled !== false; field.className = 'setting-switch'; }
        else if (type === 'json') field.value = JSON.stringify(tool?.parameters || { type:'object',properties:{} },null,2);
        else if (type === 'lines') field.value = Array.isArray(tool?.command) ? tool.command.join('\n') : tool?.command || '';
        else field.value = tool?.[key] ?? (key === 'timeout_seconds' ? '120' : '');
        if (key === 'name') {field.pattern='[a-zA-Z_][a-zA-Z_0-9]{0,63}';field.required=true;}
        if (key === 'command' || type === 'number') field.required = true;
        field.addEventListener('input',commit);
        label.append(field,element('span','field-hint',hint));
        card.append(label);
      }
      root.append(card);
    });
  }
  const names = {
    provider:'接口类型', model:'模型名称', base_url:'端点地址', api_path:'接口路径', api_key:'API 密钥',
    clear_api_key:'清除模型密钥', thinking_mode:'思考模式', reasoning_effort:'思考强度', thinking_budget:'思考预算',
    security_profile:'执行权限', system_prompt:'自定义工程指引', enable_native_tools:'启用原生工具调用',
    deepseek_api_key:'搜索 API 密钥', clear_deepseek_api_key:'清除搜索密钥',
  };
  const hints = {
    provider:'按服务商文档选接口格式。',
    model:'照抄服务商给出的模型 ID。',
    base_url:'填服务地址，换站要重填密钥。',
    api_path:'服务商另给路径时才填，以 / 开头。',
    thinking_mode:'决定是否显式指定模型的推理强度。',
    reasoning_effort:'更高档位通常需要更多时间和推理 token。',
    clear_api_key:'勾选并保存后移除本机加密的模型密钥。',
    system_prompt:'替换内置指引，影响模型的工程习惯与回答方式。',
  };
  function addPanel(key,title,description,category) {
    const nav = form().querySelector('.settings-nav');
    let tab = $('settings-nav-' + key), page = $('settings-' + key);
    if (!tab) {
      tab = btn(title,'');
      tab.id = 'settings-nav-' + key;
      tab.dataset.settingsPage = key;
      tab.setAttribute('role','tab');
      tab.setAttribute('aria-selected','false');
      tab.tabIndex = -1;
      page = element('section','settings-page');
      page.id = 'settings-' + key;
      page.setAttribute('role','tabpanel');
      page.setAttribute('aria-labelledby',tab.id);
      tab.setAttribute('aria-controls',page.id);
      page.hidden = true;
      const header = element('div','settings-page-heading');
      header.append(element('h2','',title));
      page.append(header);
      form().querySelector('.settings-content').append(page);
    }
    if (category) {
      const section = element('span','settings-nav-group',category);
      section.setAttribute('aria-hidden','true');
      nav.append(section);
    }
    tab.textContent = title;
    nav.append(tab);
    const heading = page.querySelector('.settings-page-heading');
    const h2 = heading.querySelector('h2');
    const intro = element('div', 'cfg-intro');
    h2.textContent = title;
    intro.append(h2,element('p','', description));
    heading.prepend(intro);
    if (key === 'connection') page.prepend(heading);
    const timing = element('span','cfg-timing',key === 'appearance' ? '仅本机 · 立即保存' : '全部工作区 · 保存后生效');
    if (key !== 'connection' && key !== 'memory') heading.append(timing);
    let anchor = (key === 'skills' || key === 'extensions') ? page.querySelector('.catalog-filters') : null;
    if (key === 'security') {
      const current = note('权限范围','','cfg-policy');
      current.querySelector('span').id='settings-security-note';
      current.append(buttonLink('切换权限档位','tools'));
      page.append(current);
    }
    for (const group of settingsCatalog.groups[key] || []) {
      const first = group.fields[0].key;
      const advanced = ['compaction.keep_recent_tokens', 'memory.files', 'tool_protocol.allow_legacy_tags', 'prompt_cache_key'].includes(first);
      const box = element(advanced ? 'details' : 'section','settings-group cfg-group');
      const groupTitle = element(advanced ? 'summary' : 'h3','cfg-section-title',group.title);
      box.append(groupTitle);
      const summaryId = {max_tokens:'cfg-limit-summary','compaction.enabled':'cfg-compaction-summary',
        'memory.enabled':'cfg-memory-summary'}[first];
      if (summaryId) {
        const status = element('span','cfg-summary');
        status.id = summaryId;
        groupTitle.append(status);
      }
      if (key === 'memory') groupTitle.append(element('small','cfg-scope','全部工作区 · 保存后生效'));
      for (const spec of group.fields) box.append(makeRow(spec));
      if (first === 'interfaces.web.enabled') addWebCredential(box);
      page.insertBefore(box,anchor);
    }
    if (key === 'security') {
      page.append(note('环境变量的生效时间','变量清单保存后适用于新命令。修改 Windows 环境变量的值后，请完全退出并重新打开应用。已有终端请重新创建。','restart-info'));
    }
    if (key === 'extensions') {
      const custom = element('section','settings-group cfg-group');
      const top = element('div','cfg-subhead');
      const add = btn('＋ 添加工具');
      add.id = 'custom-tool-add';
      add.addEventListener('click', () => {
        try {
          const current = read().interfaces?.custom_tools ?? [];
          if (!Array.isArray(current)) throw Error('自定义工具应为数组');
          if (!custom.querySelector('input:invalid,textarea:invalid')) {
            current.push({name:'',description:'',command:[],enabled:true,timeout_seconds:120,parameters:{type:'object',properties:{}}});
            if (patch('interfaces.custom_tools',current)) renderCommands(current);
          }
          custom.querySelector('input:invalid,textarea:invalid')?.focus();
        } catch (e) { error('请先检查高级配置。' + e.message); }
      });
      top.append(element('h3','','自定义命令工具'), add);
      const commands = element('div'); commands.id='cfg-commands';
      custom.append(top,commands);
      page.insertBefore(custom,anchor);
    }
    if (key === 'memory' || key === 'cache') {
      const jump = btn(key === 'memory' ? '打开记忆管理 ↗' : '查看实际命中率 ↗','cfg-link');
      jump.addEventListener('click', () => {
        if (!state.session_id) {error('请先选择工作区。');return;}
        if (changeList.length) {error('请先保存或取消修改，再查看当前会话的设置。');return;}
        closeSettings();
        $('open-memory').click();
        document.querySelector('#memory-tabs [data-page=options]').click();
      });
      heading.insertBefore(jump,key === 'memory' ? null : timing);
    }
    if (anchor) {
      const label = element('div','cfg-catalog-title');
      label.append(element('h3','',key === 'skills'?'已发现的技能':'可用工具目录'),
        element('span','field-hint','目录反映上次保存的设置'));
      anchor.before(label);
    }
  }
  function connection() {
    for (const [name, hint] of Object.entries(hints)) {
      const field = form().elements.namedItem(name);
      const label = field.labels[0];
      const description = element('span','field-hint',hint);
      description.id = 'hint-'+name;
      label.append(description);
      field.setAttribute('aria-describedby',description.id);
    }
    const secret = $('connection-api-key');
    secret.closest('.wide').querySelector('p').id = 'model-key-description';
    secret.setAttribute('aria-describedby','model-key-description key-state');
    const current = element('span','connection-state');
    current.id = 'connection-state';
    $('settings-connection').querySelector('.settings-page-heading').append(current);
    const editor = form().querySelector('.connection-editor');
    const card = editor.querySelector('.settings-group');
    const block = element('div','cfg-subhead');
    const fill = $('deepseek-preset');
    block.append(element('h3','','服务参数'),fill);
    card.prepend(block);
    const reasoning = editor.querySelector('.connection-reasoning');
    reasoning.prepend(element('h3','','推理设置'));
    const right = form().querySelector('.preset-manager');
    const probes = editor.querySelector('.model-probe-tools');
    const catalog = $('model-catalog-list');
    probes.prepend(element('h3','','连接诊断'));
    probes.append(catalog);
    right.append(probes);
    $('preset-label').closest('label').setAttribute('title','此名称只在本机显示');
    const security = element('details','cfg-effective');
    security.append(element('summary','','查看正在生效的权限'));
    $('settings-security-note').after(security);
    $('settings-tools').querySelector('.settings-group').append(buttonLink('查看文件与命令权限细则','security'));
    $('runtime-config-hint').textContent = '这里只列出你改过的运行参数。删除一项会恢复该项默认值，填 {} 会重置整份运行配置。连接、外观与密钥另行管理。请勿在这里填写密钥。';
    const format = btn('格式化 JSON');
    format.addEventListener('click', () => {
      try { runtime().value = JSON.stringify(read(),null,2); runtime().dispatchEvent(new Event('input',{bubbles:true})); }
      catch (e) { error('JSON 格式有误。' + e.message);runtime().focus(); }
    });
    $('settings-advanced').querySelector('.settings-page-heading').append(format);
    const paths = element('details','cfg-paths');
    paths.append(element('summary','','查看可用的参数名'), $('runtime-config-fields'));
    $('runtime-config-section').append(paths);
    $('settings-advanced').append(note('哪些改动需要重启？','保存后，下一次请求就会使用新设置，当前对话保留。修改便携版 .env 或系统环境变量的值后，请完全退出并重新打开应用。','restart-info'));
    const jsonState = element('span','cfg-json-state');
    jsonState.id='cfg-json-state'; runtime().before(jsonState);
  }
  let sessionRead = 0;
  function sessionOptions() {
    const section = element('section','settings-group cfg-group cfg-session');
    const head = element('div','cfg-subhead');
    const stateLabel = element('span','cfg-timing','仅此会话 · 立即保存');
    stateLabel.id = 'cfg-access-state';
    head.append(element('h3','','当前会话'),stateLabel);
    section.append(head);
    for (const [key,title,hint] of [
      ['use','允许模型使用已有记忆','关闭后不再向该会话提供记忆，历史消息保持原样。你仍可手动管理记录。'],
      ['contribute','允许产生新记忆','关闭后本会话不再自动写入新记录，不影响使用已有记忆或手动添加。'],
    ]) {
      const row = element('div','cfg-row');
      const info = element('div','cfg-copy');
      const label = element('label','cfg-title',title);
      const field = element('input','setting-switch');
      field.id = 'cfg-session-'+key;
      label.htmlFor = field.id;
      field.type = 'checkbox'; field.disabled = true; field.setAttribute('role','switch');
      const help = element('p','field-hint',hint);
      help.id=field.id+'-hint';
      field.setAttribute('aria-describedby',help.id);
      info.append(label,help);
      const input = element('div','cfg-input');
      input.append(field);
      addSwitchState(input);
      row.append(info,input);
      section.append(row);
      field.addEventListener('change', async ()=>{
        const session_id = state.session_id;
        const next = {session_id, use:$('cfg-session-use').checked, contribute:$('cfg-session-contribute').checked};
        field.checked = !field.checked;
        if (!session_id || busy) return;
        const result = await perform(()=>api.request('memory_access',next),{settings:true});
        if (result && $('settings-dialog').open && session_id === state.session_id) {
          field.checked = next[key]; toast('本会话权限已保存');
        }
      });
    }
    $('settings-memory').querySelector('.cfg-group').after(section);
  }
  async function loadAccess() {
    const ticket = ++sessionRead;
    const session_id = state.session_id;
    const info = $('cfg-access-state');
    const fields = ['use','contribute'];
    for (const key of fields) {
      const el = $('cfg-session-'+key);
      el.disabled = true; el.checked = false;
    }
    info.textContent = session_id ? '读取中…' : '选择工作区后可用';
    if (!session_id) return;
    try {
      const access = await api.request('memory_access',{session_id});
      if (ticket !== sessionRead || session_id !== state.session_id || !$('settings-dialog').open) return;
      for (const key of fields) {
        const field = $('cfg-session-'+key);
        field.disabled = false;
        field.checked = access[key];
      }
      info.textContent = '仅此会话 · 立即保存 · 受总开关限制';
    } catch (e) {
      if (ticket === sessionRead) info.textContent = e.message;
    }
  }
  function currentPolicy() {
    const root = form().querySelector('.cfg-effective');
    const policy = state.effective_security;
    root.hidden = !policy;
    if (!policy) return;
    const roots = policy.allowed_roots;
    const shell = {off:'禁用',safe:'安全',unrestricted:'不限制'};
    const allowed = policy.env_passthrough;
    root.replaceChildren(root.querySelector('summary'),
      element('p','','文件范围　' + (roots == null ? '不限目录' : roots.join('、') || '禁止访问')),
      element('p','','命令策略　' + shell[policy.bash_policy] + '　·　高风险工具' +
        (policy.approval_mode === 'request_all' ? '需确认' : '无需逐次确认') +
        '　·　' + (policy.allow_sensitive_paths ? '允许' : '禁止') + '读取敏感文件'),
      element('p','','传递变量　' + (allowed.includes('*') ? '全部' : allowed.join('、') || '无')));
  }
  function values(data) {
    const records = new Map();
    const register = (page,key,title,val) => records.set(key, {page,title,value:JSON.stringify(val)});
    for (const [key, title] of Object.entries(names)) {
      const field = form().elements.namedItem(key);
      register(field.closest('.settings-page').id.slice(9),key,title,
        field.type === 'password' ? Boolean(field.value) : field.type === 'checkbox' ? field.checked :
          connectionBeforeEdit?.[key] ?? field.value);
    }
    register('tools','guidance','工程指引',$('engineering-guidance').value);
    for (const [key, {field,spec}] of byPath) {
      register(field.closest('.settings-page').id.slice(9), key, spec.title, spec.direct
        ? (field.type === 'checkbox' ? field.checked : field.value) : get(data, key));
    }
    register('extensions','interfaces.custom_tools','自定义命令工具',data?.interfaces?.custom_tools);
    return records;
  }
  function refresh() {
    if (!baseline) return;
    const data = jsonError ? null : read();
    const now = values(data);
    if (data) updateSummary(data);
    changeList = [...now].filter(([key, item])=>baseline.get(key)?.value !== item.value);
    if (jsonError || (!changeList.length && runtime().value !== runtime().defaultValue)) {
      changeList.push(['runtime_config',{page:'advanced',title:'高级配置'}]);
    }
    const pages = new Set(changeList.map(([,v])=>v.page));
    for (const tab of form().querySelectorAll('[data-settings-page]')) {
      tab.classList.toggle('cfg-dirty',pages.has(tab.dataset.settingsPage));
    }
    const link = $('settings-changes');
    link.hidden = !changeList.length;
    link.textContent = changeList.length + ' 项待保存';
    link.title = changeList.map(([,item])=>item.title).join('、');
    const envChanged = changeList.some(([key]) =>
      key === 'security.env_passthrough' || key === 'interfaces.image_generation.bearer_token_env');
    if (editingPreset === null) $('settings-save-hint').textContent = jsonError ? '请先修正高级配置的 JSON' :
      envChanged ? '变量名保存后生效。若改了系统变量值，请重启应用。' :
      changeList.length ? '保存后应用到后续请求，无需重启' : '本机设置 · 外观和会话开关立即保存';
    const json = $('cfg-json-state');
    json.textContent = jsonError ? 'JSON 格式有误' : '已与表单同步';
    json.classList.toggle('invalid',!!jsonError);
    const complete = state.config.base_url && state.config.model;
    const current = $('connection-state');
    const edited = changeList.some(([id])=>['model','base_url','api_path','provider'].includes(id));
    current.textContent = edited ? '连接待保存' : complete ? '已配置' : '尚未配置';
    current.classList.toggle('saved',Boolean(!edited && complete));
    const connection = form().elements;
    const address = connection.base_url.value.trim();
    const oldURL = state.config.base_url || '';
    const moved = state.config.has_api_key && URL.canParse(oldURL) &&
      (!address || (URL.canParse(address) && new URL(address).origin !== new URL(oldURL).origin));
    const hint = $('key-state');
    hint.classList.toggle('cfg-warning',!!moved && !connection.api_key.value);
    hint.textContent = connection.clear_api_key.checked ? '保存后清除' :
      connection.api_key.value ? '保存后加密更新' :
      moved ? '端点已变更，保存后清除原密钥' :
      state.config.has_api_key ? '已加密保存 · 留空保留' :
      state.settings_warning ? '未解锁 · 请替换或清除密钥' : '尚未保存';
  }
  function reset() {
    const f = form().elements;
    f.stream_options_include_usage.checked = state.config.stream_options_include_usage !== false;
    f.deepseek_api_key.value = '';
    f.clear_deepseek_api_key.checked = false;
    baseline = null;
    currentPolicy();
    loadAccess();
    sync();
    baseline = values(read());
    refresh();
  }
  function resetConnection() {
    if (!baseline) return;
    for (const [key,item] of values(jsonError ? null : read())) {
      if (item.page !== 'connection') continue;
      const value = key === 'api_key' || key === 'clear_api_key' ? false : String(state.config[key] ?? '');
      baseline.set(key, { ...item, value: JSON.stringify(value) });
    }
    refresh();
  }
  function init() {
    for (const args of settingsCatalog.pages) addPanel(...args);
    sessionOptions();
    connection();
    runtime().addEventListener('input',sync);
    $('permission-policy').addEventListener('change', () => {
      try { dependencies(read()); } catch { error('请先修正高级配置的 JSON。'); }
    });
    for (const event of ['input','change']) form().addEventListener(event, e=>{
      if (!e.target.closest('.settings-page')) return;
      refresh();
    });
    $('settings-changes').addEventListener('click',()=>{
      const i = changeList.findIndex(([,item])=>!$('settings-'+item.page).hidden);
      const next = changeList.find(([,item],n)=>n>i && $('settings-'+item.page).hidden) || changeList[0];
      if (!next) return;
      selectSettingsPage(next[1].page);
      const field = byPath.get(next[0])?.field || form().elements.namedItem(next[0]) ||
        ({guidance:$('engineering-guidance'),runtime_config:runtime(),'interfaces.custom_tools':$('custom-tool-add')})[next[0]];
      if (field) {
        const group = field.closest('details');
        if (group) group.open = true;
        field.focus({preventScroll:true});
        field.scrollIntoView({block:'center'});
      }
    });
  }
  return { init, sync, refresh, reset, resetConnection, names };
})();
