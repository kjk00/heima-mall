'use strict';
// Load the complete app/pages/search scripts and exercise their actual listeners.
// This is a DOM/network harness, not a real-browser rendering assertion.
const assert = require('node:assert/strict');
const {environment, response, deferred} = require('./test_pages.js');

function storefront(overrides = async () => undefined) {
  const e = environment();
  const original = e.respond;
  const calls = [];
  // account_features.js supplies this callback in the running storefront.
  e.window.mallFeatures.checkoutCartChanged = () => {};
  e.ctx.clearInterval = () => {};
  e.ctx.fetch = async (url, options = {}) => {
    calls.push({url, options});
    const custom = await overrides(url, options);
    if (custom !== undefined) return custom;
    if (url === '/api/auth/options') return response({sms: true, wechat: true, jwt: true});
    if (url === '/api/auth/me') return response({detail: '请先登录'}, 401);
    if (url === '/api/auth/refresh') return response({detail: '登录已失效'}, 401);
    if (url === '/api/categories') return response([]);
    if (url === '/api/cart') return response({items: [], count: 0, subtotal: 0, shipping_fee: 0, total: 0});
    return original(url);
  };
  e.calls = calls;
  e.fire = async (selector, name, event = {}) => {
    const handlers = e.element(selector).listeners.get(name);
    assert(handlers && handlers.length, 'Missing real event binding: ' + selector + ' ' + name);
    for (const handler of handlers) await handler(event);
  };
  return e;
}

async function initializedOptionsAndBindings() {
  const e = storefront();
  await e.run('initialize()');
  assert.equal(e.state.authOptions.sms, true);
  assert.equal(e.state.authOptions.wechat, true);
  assert.equal(e.element('[data-auth="sms"]').disabled, false);
  assert.equal(e.element('#wechat-login-button').disabled, false);
  assert.equal(e.element('#sms-send-button').disabled, false);
  assert.equal(e.element('#auth-form').listeners.get('submit').length, 1);
  assert.equal(e.element('#sms-send-button').listeners.get('click').length, 1);
  assert.equal(e.element('#wechat-login-button').listeners.get('click').length, 1);
  const optionIndex = e.calls.findIndex(call => call.url === '/api/auth/options');
  const userIndex = e.calls.findIndex(call => call.url === '/api/auth/me');
  assert(optionIndex >= 0 && userIndex > optionIndex);
}

async function unavailableOptionsStillInitializePasswordFallback() {
  const e = storefront(async url => url === '/api/auth/options' ? response({detail: 'temporarily unavailable'}, 503) : undefined);
  await e.run('initialize()');
  assert.equal(e.state.authOptions.jwt, false);
  assert.equal(e.element('[data-auth="sms"]').disabled, true);
  assert.equal(e.element('#wechat-login-button').disabled, true);
  assert.match(e.element('#auth-provider-hint').textContent, /账号密码/);
  assert(e.calls.some(call => call.url.startsWith('/api/products')));
  assert.equal(e.calls.some(call => call.url === '/api/auth/refresh'), false);
  assert.equal(e.element('#year').textContent, new Date().getFullYear());
}

async function smsFailureReenablesSendAndReportsTheFailure() {
  const e = storefront(async url => url === '/api/auth/sms/send' ? response({detail: '短信服务暂时不可用'}, 503) : undefined);
  await e.run('loadAuthOptions()');
  e.element('#auth-form [name="phone"]').value = '13900000001';
  await e.fire('#sms-send-button', 'click');
  assert.match(e.element('#auth-error').textContent, /短信服务暂时不可用/);
  assert.equal(e.element('#sms-send-button').disabled, false);
  assert.equal(e.element('#sms-send-button').textContent, '获取验证码');
  assert.equal(e.calls.filter(call => call.url === '/api/auth/sms/send').length, 1);
}

async function rejectedOtpKeepsTheFormOpenAndCanBeRetried() {
  const e = storefront(async url => url === '/api/auth/sms/login' ? response({detail: '验证码不正确或已过期'}, 401) : undefined);
  await e.run('loadAuthOptions()');
  e.run("setAuthMode('sms'); showDialog('auth-dialog');");
  e.ctx.FormData = class { constructor(form) { return form.testValues; } };
  const form = e.element('#auth-form');
  let resets = 0;
  form.reset = () => { resets++; };
  form.testValues = [['phone', '13900000001'], ['sms_code', '123456']];
  await e.fire('#auth-form', 'submit', {preventDefault() {}, target: form});
  assert.equal(e.element('#auth-submit').disabled, false);
  assert.equal(e.element('#auth-dialog').open, true);
  assert.equal(e.element('#auth-form [name="sms_code"]').disabled, false);
  assert.match(e.element('#auth-error').textContent, /验证码不正确或已过期/);
  assert.equal(resets, 0);
  assert.equal(e.state.user, null);
  assert.equal(e.calls.some(call => call.url === '/api/auth/refresh'), false);
}

async function unsafeWechatRedirectIsBlockedByTheBoundHandler() {
  for (const target of ['https://attacker.invalid/steal', 'http://open.weixin.qq.com/']) {
    const e = storefront(async url => url === '/api/auth/wechat/start' ? response({authorize_url: target}) : undefined);
    const navigations = [];
    e.window.location.assign = value => navigations.push(value);
    await e.run('loadAuthOptions()');
    await e.fire('#wechat-login-button', 'click');
    assert.deepEqual(navigations, []);
    assert.match(e.element('#auth-error').textContent, /微信授权地址无效/);
    assert.equal(e.element('#wechat-login-button').disabled, false);
  }
}

async function incompleteOAuthCallbackCleansTheUrlWithoutPosting() {
  const e = storefront();
  e.location.href = 'https://mall.test/?code=stub-code&keep=yes#section';
  const cleaned = [];
  e.ctx.history.replaceState = (_state, _unused, url) => cleaned.push(url);
  await e.run('completeWechatLogin()');
  assert.deepEqual(cleaned, ['/?keep=yes#section']);
  assert.equal(e.calls.length, 0);
  assert.match(e.element('#toast').textContent, /微信授权信息不完整/);
}

async function rejectedOAuthCallbackCleansFirstAndShowsTheRealLoginForm() {
  const events = [];
  const e = storefront(async url => {
    if (url === '/api/auth/wechat/login') {
      events.push('exchange');
      return response({detail: '微信登录状态无效或已过期'}, 401);
    }
  });
  await e.run('loadAuthOptions()');
  e.location.href = 'https://mall.test/?code=stub-code&state=stub-state';
  e.ctx.history.replaceState = () => events.push('clean');
  await e.run('completeWechatLogin()');
  assert.deepEqual(events, ['clean', 'exchange']);
  assert.equal(e.element('#auth-dialog').open, true);
  assert.equal(e.state.authMode, 'sms');
  assert.match(e.element('#auth-error').textContent, /微信登录状态无效或已过期/);
  assert.equal(e.state.user, null);
}

async function rejectedRefreshClearsOldAccountUi() {
  const e = storefront(async url => url === '/api/private-route' ? response({detail: 'expired'}, 401) : undefined);
  await e.run('initialize()');
  const privateCache = seedOldAccountUi(e);
  await assert.rejects(e.run("api('/private-route')"), /expired/);
  assertOldAccountUiCleared(e, privateCache);
}

function seedOldAccountUi(e) {
  e.state.user = {id: 42, name: '旧账号'};
  e.state.cart = {items: [{id: 1}], count: 1};
  e.element('#orders-list').innerHTML = 'private old orders';
  for (const name of ['cart', 'checkout', 'orders', 'account']) e.element('#' + name + '-dialog').open = true;
  const privateCache = new Map([['addresses', ['old private address']], ['orders', ['old private order']]]);
  // Observe the real api() cleanup calling the account feature reset contract.
  e.window.mallFeatures.reset = () => privateCache.clear();
  return privateCache;
}

function assertOldAccountUiCleared(e, privateCache) {
  assert.equal(e.state.user, null);
  assert.equal(e.state.cart.count, 0);
  assert.equal(e.state.cart.items.length, 0);
  assert.equal(e.element('#orders-list').innerHTML, '');
  for (const name of ['cart', 'checkout', 'orders', 'account']) assert.equal(e.element('#' + name + '-dialog').open, false);
  assert.equal(privateCache.size, 0, 'Expired authentication must call account feature reset');
}

async function refreshNetworkFailureClearsOldAccountUi() {
  let initialized = false, refreshAttempts = 0, authorized = false, rejectRefresh;
  const pendingRefresh = new Promise((_resolve, reject) => { rejectRefresh = reject; });
  const e = storefront(async url => {
    if (!initialized) return undefined;
    if (url === '/api/auth/refresh') {
      if (++refreshAttempts === 1) return pendingRefresh;
      authorized = true;
      return response({ok: true});
    }
    if (url.startsWith('/api/private-route')) return authorized ? response({recovered: true}) : response({detail: 'expired'}, 401);
  });
  await e.run('initialize()');
  initialized = true;
  e.calls.length = 0;
  const privateCache = seedOldAccountUi(e);
  const results = Promise.allSettled([e.run("api('/private-route-one')"), e.run("api('/private-route-two')")]);
  await new Promise(setImmediate);
  assert.equal(refreshAttempts, 1, 'Concurrent 401 responses must share the in-flight refresh');
  rejectRefresh(new TypeError('stub network unavailable'));
  for (const result of await results) {
    assert.equal(result.status, 'rejected');
    assert.equal(result.reason.status, 401);
    assert.match(result.reason.message, /expired/);
  }
  assertOldAccountUiCleared(e, privateCache);
  const recovered = await e.run("api('/private-route-again')");
  assert.equal(recovered.recovered, true);
  assert.equal(refreshAttempts, 2, 'A later request must be able to refresh again after network failure');
  assert.equal(e.calls.filter(call => call.url === '/api/private-route-one').length, 1);
  assert.equal(e.calls.filter(call => call.url === '/api/private-route-two').length, 1);
  assert.equal(e.calls.filter(call => call.url === '/api/private-route-again').length, 2);
}

async function concurrent401RequestsShareSuccessfulRefreshAndRetryTheirOwnRequests() {
  let initialized = false, refreshAttempts = 0, authorized = false;
  const gate = deferred();
  const e = storefront(async (url, options) => {
    if (!initialized) return undefined;
    if (url === '/api/auth/refresh') {
      refreshAttempts++;
      await gate.promise;
      authorized = true;
      return response({ok: true});
    }
    if (url.startsWith('/api/private-route')) return authorized ? response({url, method: options.method || 'GET'}) : response({detail: 'expired'}, 401);
  });
  await e.run('initialize()');
  initialized = true;
  e.calls.length = 0;
  e.state.user = {id: 42, name: '原账号'};
  const pending = Promise.all([
    e.run("api('/private-route-one', {method: 'POST', body: '{\"quantity\":2}'})"),
    e.run("api('/private-route-two')"),
  ]);
  await new Promise(setImmediate);
  assert.equal(refreshAttempts, 1);
  gate.resolve();
  const results = await pending;
  assert.equal(results[0].url, '/api/private-route-one');
  assert.equal(results[0].method, 'POST');
  assert.equal(results[1].url, '/api/private-route-two');
  assert.equal(refreshAttempts, 1);
  assert.equal(e.state.user.id, 42);
  for (const url of ['/api/private-route-one', '/api/private-route-two']) assert.equal(e.calls.filter(call => call.url === url).length, 2);
  const postCalls = e.calls.filter(call => call.url === '/api/private-route-one');
  assert.equal(postCalls[0].options.body, postCalls[1].options.body);
  assert.equal(postCalls[1].options.credentials, 'same-origin');
  assert.equal(postCalls[1].options.headers['X-Requested-With'], 'HeimaMall');
}

async function successfulRefreshDoesNotLoopWhenRetriedRequestStillReturns401() {
  let initialized = false;
  const e = storefront(async url => {
    if (!initialized) return undefined;
    if (url === '/api/auth/refresh') return response({ok: true});
    if (url === '/api/private-route') return response({detail: 'still expired'}, 401);
  });
  await e.run('initialize()');
  initialized = true;
  e.calls.length = 0;
  const privateCache = seedOldAccountUi(e);
  await assert.rejects(e.run("api('/private-route')"), /still expired/);
  assert.equal(e.calls.filter(call => call.url === '/api/auth/refresh').length, 1);
  assert.equal(e.calls.filter(call => call.url === '/api/private-route').length, 2);
  assertOldAccountUiCleared(e, privateCache);
}

(async () => {
  assert(process.argv.slice(2).every(argument => argument === '--refresh-network-failure'), 'Unknown auth regression option');
  if (process.argv.includes('--refresh-network-failure')) {
    await refreshNetworkFailureClearsOldAccountUi();
    console.log('Refresh network failure, concurrent cleanup, and recovery regression passed');
    return;
  }
  for (const scenario of [initializedOptionsAndBindings, unavailableOptionsStillInitializePasswordFallback,
      smsFailureReenablesSendAndReportsTheFailure, rejectedOtpKeepsTheFormOpenAndCanBeRetried,
      unsafeWechatRedirectIsBlockedByTheBoundHandler, incompleteOAuthCallbackCleansTheUrlWithoutPosting,
      rejectedOAuthCallbackCleansFirstAndShowsTheRealLoginForm, rejectedRefreshClearsOldAccountUi,
      refreshNetworkFailureClearsOldAccountUi, concurrent401RequestsShareSuccessfulRefreshAndRetryTheirOwnRequests,
      successfulRefreshDoesNotLoopWhenRetriedRequestStillReturns401]) {
    await scenario();
  }
  console.log('Independent complete-script auth checks: 11 scenarios passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
