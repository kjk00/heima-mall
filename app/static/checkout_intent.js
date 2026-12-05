/* Persist only an owner, a random idempotency key and a non-reversible digest. */
(() => {
  'use strict';
  const prefix = 'heima-mall:checkout-intent:v1:';
  const validOwner = id => Number.isSafeInteger(id) && id > 0;
  function read(userId) {
    if (!validOwner(userId)) return null;
    let raw; try { raw = localStorage.getItem(prefix + userId); }
    catch { throw new Error('浏览器无法读取待确认订单，请允许本站使用本地存储后再结算。'); }
    if (!raw) return null;
    let record; try { record = JSON.parse(raw); } catch { throw new Error('待确认订单记录损坏，请先查看我的订单或联系客服，暂勿再次提交。'); }
    if (record?.version !== 1 || record.userId !== userId || !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(record.key) ||
        !/^[a-f0-9]{64}$/.test(record.fingerprint) || !Number.isSafeInteger(record.storeId) || record.storeId < 1)
      throw new Error('待确认订单记录异常，请先查看我的订单或联系客服，暂勿再次提交。');
    return record;
  }
  function save(record) {
    const safe = {version:1,userId:record.userId,key:record.key,fingerprint:record.fingerprint,storeId:record.storeId};
    try { localStorage.setItem(prefix + safe.userId, JSON.stringify(safe));
      if (read(safe.userId)?.key !== safe.key) throw new Error();
    } catch { throw new Error('浏览器无法保存待确认订单，请允许本站使用本地存储后再提交。'); }
    return safe;
  }
  function clear(userId, key) {
    if (read(userId)?.key === key) localStorage.removeItem(prefix + userId);
  }
  async function fingerprint(payload, items) {
    if (!globalThis.crypto?.subtle || typeof TextEncoder !== 'function') throw new Error('当前浏览器无法安全保存订单恢复信息，请使用 HTTPS 或本机地址访问。');
    const canonical = value => Array.isArray(value) ? value.map(canonical) : value && typeof value === 'object'
      ? Object.fromEntries(Object.keys(value).sort().map(key => [key,canonical(value[key])])) : value;
    const cart = items.map(item => [item.id,item.quantity]).sort((a,b) => a[0] - b[0]);
    const bytes = new TextEncoder().encode(JSON.stringify(canonical({payload,cart})));
    return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)), value => value.toString(16).padStart(2,'0')).join('');
  }
  async function withLock(userId, action) {
    if (!validOwner(userId)) throw new Error('请先登录后再结算。');
    if (!globalThis.navigator?.locks?.request) throw new Error('当前浏览器不支持安全的多页面订单协调，请使用支持 Web Locks 的现代浏览器提交；仍可查询待确认订单。');
    return navigator.locks.request(prefix + userId, {ifAvailable:true}, lock => {
      if (!lock) throw new Error('其他页面正在提交本账号的订单，请等待完成后查询结果。');
      return action();
    });
  }
  window.MallCheckoutIntent = {read,save,clear,fingerprint,withLock};
})();
