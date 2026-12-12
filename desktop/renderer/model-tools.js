
'use strict';
let modelRequest = null;
function resetModelTools() {
  modelRequest = null;
  $('model-probe').disabled = $('model-catalog').disabled = false;
  $('model-catalog-list').replaceChildren();
  $('model-probe-result').textContent = '当前连接尚未测试。仅使用已保存的连接，测试最多输出 64 token，可能计费。获取列表仅查询模型目录。';
}
function initializeModelTools() {
  const form = $('settings-form');
  const { base_url: address, api_key: secret } = form.elements;
  const origin = () => URL.canParse(address.value) ? new URL(address.value).origin : '';
  let draftOrigin = '';
  secret.addEventListener('input', () => { draftOrigin = origin(); });
  function endpointChanged() {
    if (editingPreset !== null) return;
    resetModelTools();
    if (secret.value && draftOrigin && origin() !== draftOrigin) {
      secret.value = '';
      toast('端点来源已变更，请重新填写密钥。');
    }
    draftOrigin = origin();
  }
  address.addEventListener('change', endpointChanged);
  $('deepseek-preset').addEventListener('click', () => {
    for (const [name,value] of Object.entries({provider:'openai',base_url:'https://api.deepseek.com',model:'deepseek-flash',api_path:'',thinking_mode:'disabled',reasoning_effort:'high'})) form.elements.namedItem(name).value = value;
    endpointChanged();
    updateThinkingSettings();
    settingsFields.refresh();
    $('model-probe-result').textContent = 'DeepSeek 配置已填入，尚未保存。请填写密钥并保存后再测试。';
    secret.focus();
  });
  $('model-probe').addEventListener('click', () => runModelTool('model_probe'));
  $('model-catalog').addEventListener('click', () => runModelTool('model_catalog'));
}
async function runModelTool(method) {
  if (modelRequest || busy || running() || editingPreset !== null) return;
  const request = { endpoint: modelEndpointKey(), model: state.config.model, path: state.config.api_path };
  const current = () => modelRequest === request && $('settings-dialog').open &&
    request.endpoint === modelEndpointKey() && request.model === state.config.model && request.path === state.config.api_path;
  modelRequest = request;
  $('model-probe').disabled = $('model-catalog').disabled = true;
  $('model-probe-result').textContent = method === 'model_probe' ? '正在测试已保存连接…' : '正在获取已保存端点的模型列表…';
  try {
    const result = await api.request(method);
    if (current()) renderModelToolResult(result, method);
  } catch (error) {
    if (current()) $('model-probe-result').textContent = `请求失败：${error.message}。请检查已保存的端点、模型和密钥。`;
  } finally {
    if (modelRequest === request) {
      modelRequest = null;
      $('model-probe').disabled = $('model-catalog').disabled = false;
    }
  }
}
function renderModelToolResult(result, method) {
  const duration = result.latency_ms ?? result.elapsed_ms ?? result.duration_ms, model = result.model || state.config.model || '未提供模型名称';
  $('model-probe-result').textContent = `${result.ok === false ? '失败' : method === 'model_probe' ? '连接测试通过' : '模型列表已获取'} · ${model}${duration != null ? ` · ${number(duration)} 毫秒` : ''}${result.error ? ` · ${result.error}` : ''}`;
  if (method !== 'model_catalog') {
    if (result.usage?.total_tokens != null) $('model-probe-result').textContent += ` · 用量 ${number(result.usage.total_tokens)} token`;
    return;
  }
  const list = $('model-catalog-list'); list.replaceChildren();
  rememberCatalog(result);
  for (const item of result.models || []) {
    const name = typeof item === 'string' ? item : item.id || item.name;
    if (!name) continue;
    const button = element('button','model-option',name); button.type = 'button';
    button.addEventListener('click', () => {
      $('settings-form').elements.namedItem('model').value = name;
      updateThinkingSettings();
      settingsFields.refresh();
      $('model-probe-result').textContent = `已选择 ${name}，请保存后使用。`;
    });
    list.append(button);
  }
  if (!list.childElementCount && result.ok !== false) list.append(element('p','field-hint','端点没有返回可选模型。可手动填写模型名称。'));
}
