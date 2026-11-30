import {TRANSLATION_PROVIDERS} from './translation_contract.js';
const PATH = '/paper/api/reader/translation';
// Fast initial observation, bounded steady-state load (at most one GET/2s).
export const translationPollDelay = elapsed => elapsed < 2000 ? 250 : elapsed < 10000 ? 700 : 2000;

// Aborting observation never cancels a shared server task or resubmits it.
export async function translateSelection({selection, mode, operationId, principal, signal, operations}) {
  const call = async (url, body) => {
    const response = await fetch(url, {method: body ? 'POST' : 'GET', credentials: 'same-origin', cache: 'no-store', signal,
      headers: {'X-Reader-Principal': principal, ...(body ? {'Content-Type': 'application/json'} : {})},
      ...(body ? {body: JSON.stringify(body)} : {}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(`翻译请求失败（${response.status}）`);
    return result;
  };
  const request = {operation_id: operationId, text: selection.text,
    source_language: 'auto', target_language: 'zh-CN', mode, document: selection.document};
  let result = operations ? await operations.translate(request, signal) : await call(PATH, request);
  const cache = result.cache;
  const taskId = result.task_id;
  if (typeof taskId !== 'string' || !taskId) throw new Error('翻译服务未返回任务编号');
  const pollingStarted = performance.now();
  while (['queued', 'running'].includes(result.status)) {
    await new Promise((resolve, reject) => {
      const abort = () => {clearTimeout(timer); reject(new DOMException('Aborted', 'AbortError'));};
      const timer = setTimeout(() => {signal.removeEventListener('abort', abort); resolve();}, translationPollDelay(performance.now() - pollingStarted));
      signal.addEventListener('abort', abort, {once: true});
      if (signal.aborted) abort();
    });
    result = operations ? await operations.translation(taskId, signal) : await call(`${PATH}?task_id=${encodeURIComponent(taskId)}`);
    if (result.task_id !== taskId) throw new Error('翻译任务编号发生变化');
  }
  if (result.status !== 'succeeded') throw new Error(result.error?.message || '翻译已取消或失败');
  if (typeof result.text !== 'string' || !TRANSLATION_PROVIDERS.includes(result.provider)) throw new Error('翻译服务返回了无效结果');
  return {...result, cache};
}
