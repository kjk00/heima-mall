/* Bounded JSON requests shared by the storefront and both admin entry points. */
(() => {
  'use strict';
  function isWrite(options) { return !['GET','HEAD','OPTIONS'].includes(String(options.method || 'GET').toUpperCase()); }
  function unknown(error) { error.resultUnknown = true; error.message += '；操作结果待确认，请先刷新或查询状态，勿重复提交。'; return error; }
  async function json(url, options = {}, timeoutMs = 15000) {
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    const signal = options.signal; let timer, abortListener, response, dispatched = false;
    const cancelled = () => { const error = new Error('请求已取消'); error.code = 'cancelled'; return error; };
    if (signal?.aborted) throw cancelled();
    const cancellation = new Promise((resolve, reject) => {
      if (!signal) return;
      abortListener = () => { controller?.abort(); reject(cancelled()); };
      if (signal.aborted) abortListener(); else signal.addEventListener('abort', abortListener, {once:true});
    });
    const timeout = new Promise((resolve, reject) => { timer = setTimeout(() => {
      const error = new Error('请求超时，请检查网络或稍后重试'); error.code = 'timeout';
      reject(error); controller?.abort();
    }, timeoutMs); });
    try {
      const work = (async () => {
        dispatched = true;
        response = await fetch(url, {...options, ...(controller ? {signal:controller.signal} : {})});
        let data, invalidJson = false;
        try { data = response.status === 204 ? {} : await response.json(); } catch {
          if (response.ok) { const error = new Error('服务响应异常，请稍后重试。'); error.code = 'invalid_json'; throw error; }
          invalidJson = true; data = {detail:'服务响应异常，请稍后重试。'};
        }
        if (data == null) data = {};
        const mode = response.headers?.get?.('X-Catalog-Mode');
        if (mode === 'snapshot' && data && typeof data === 'object' && !data._fallback) {
          data._fallback = {read_only:true,snapshot_at:response.headers.get('X-Snapshot-At'),reason:'database_unavailable'};
        }
        return {response,data,invalidJson};
      })();
      return await Promise.race([work, timeout, cancellation]);
    } catch (cause) {
      const error = cause?.code ? cause : new Error('连接失败，请检查网络后重试');
      if (!error.code) error.code = 'network';
      if (response) error.status = response.status;
      if (isWrite(options) && dispatched) unknown(error);
      throw error;
    } finally { clearTimeout(timer); if (abortListener) signal.removeEventListener('abort', abortListener); }
  }
  function markHttpError(error, response, options) {
    error.status = response.status;
    if (isWrite(options) && response.status >= 500) unknown(error);
    return error;
  }
  window.MallRequest = {json,markHttpError};
  if (typeof document !== 'undefined') document.addEventListener('error', event => {
    const element = event.target;
    if (element?.tagName !== 'IMG' || element.dataset.imageFallback) return;
    const source = element.getAttribute('src') || '';
    if (!source.startsWith('/media/') && !source.startsWith('/static/images/')) return;
    element.dataset.imageFallback = 'true'; element.src = '/static/images/image-unavailable.svg';
  }, true);
})();
