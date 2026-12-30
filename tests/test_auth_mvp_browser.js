'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');

function functionSource(name) {
  let start = source.indexOf('async function ' + name + '(');
  if (start < 0) start = source.indexOf('function ' + name + '(');
  assert(start >= 0, 'Expected browser function ' + name);
  return source.slice(start, source.indexOf('\n}', start) + 2);
}

function harness(fetch) {
  const elements = new Map();
  const element = key => {
    if (!elements.has(key)) elements.set(key, {value: '', textContent: '', disabled: false, hidden: false, required: false, focus() {}, reset() {}, classList: {toggle() {}}});
    return elements.get(key);
  };
  const context = vm.createContext({
    fetch, URL, state: {authOptions: {jwt: true}, systemSettings: {language: 'zh-CN'}},
    window: {mallFeatures: {reset() {}}},
    document: {querySelectorAll() { return []; }, querySelector: element, addEventListener(){}},
    $: element, applyCart() {}, closeDialog() {}, refreshCaptcha() {},
    history: {replaceState() {}}, publishShopChange() {}, updateAccount() {}, toast() {}, requestLogin() {}, friendlyError: e => e.message,
    setInterval() { return 1; }, clearInterval() {}, setTimeout(){return 0;},clearTimeout(){},
  });
  vm.runInContext(source.match(/^const language = .*;$/m)[0] + '\n' + functionSource('updateAuthLanguageUI'), context);
  vm.runInContext(fs.readFileSync('app/static/request.js','utf8'), context);
  vm.runInContext('let authRefreshPromise = null;\n' + functionSource('resetBuyer') + '\n' + functionSource('api'), context);
  return {context, element};
}

const response = (status, body = {}) => ({status, ok: status >= 200 && status < 300, json: async () => body});

async function testRefreshIsSharedAndRequestsRetryOnce() {
  let refreshes = 0;
  let requests = 0;
  let release;
  const deferred = new Promise(resolve => { release = resolve; });
  const {context} = harness(async path => {
    if (path === '/api/auth/refresh') { refreshes++; await deferred; return response(200); }
    requests++;
    return requests <= 2 ? response(401, {detail: 'expired'}) : response(200, {ok: true});
  });
  const first = vm.runInContext("api('/cart')", context);
  const second = vm.runInContext("api('/orders')", context);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(refreshes, 1);
  release();
  await Promise.all([first, second]);
  assert.equal(requests, 4);

  let original = 0;
  let retries = 0;
  const failed = harness(async path => {
    if (path === '/api/auth/refresh') { retries++; return response(200); }
    original++;
    return response(401, {detail: 'invalid'});
  });
  await assert.rejects(vm.runInContext("api('/cart')", failed.context), /invalid/);
  assert.equal(original, 2);
  assert.equal(retries, 1);
}

async function testLoginModeFieldsAndOAuthCleanup() {
  const {context, element} = harness(async () => response(200));
  vm.runInContext(functionSource('setAuthMode'), context);
  vm.runInContext("setAuthMode('sms')", context);
  assert.equal(element('#auth-form [name="password"]').disabled, true);
  assert.equal(element('#auth-form [name="sms_code"]').required, true);
  assert.equal(element('#captcha-field [name="captcha_code"]').disabled, true);
  vm.runInContext("setAuthMode('login')", context);
  assert.equal(element('#auth-form [name="password"]').disabled, false);
  assert.equal(element('#auth-form [name="sms_code"]').disabled, true);
  assert.equal(element('#captcha-field [name="captcha_code"]').required, true);

  const events = [];
  context.window.location = {href: 'https://mall.test/?code=test-code&state=test-state&keep=yes'};
  context.history.replaceState = (_a, _b, url) => { events.push('clean'); assert.equal(url, '/?keep=yes'); };
  context.api = async (path, options) => {
    events.push('post');
    assert.equal(path, '/auth/wechat/login');
    assert.deepEqual(JSON.parse(options.body), {code: 'test-code', state: 'test-state'});
    return {name: 'test'};
  };
  vm.runInContext(functionSource('completeWechatLogin'), context);
  await vm.runInContext('completeWechatLogin()', context);
  assert.deepEqual(events, ['clean', 'post']);
}

async function testSmsSendCountdownLoginAndUnavailableFallback() {
  const {context, element} = harness(async () => response(200));
  context.state.authOptions = {sms: true};
  let now = 100000;
  context.Date = {now: () => now};
  const calls = [];
  context.api = async (path, options) => {
    calls.push({path, options});
    if (path === '/auth/sms/send') return {retry_after: 60};
    if (path === '/auth/sms/login') return {id: 1, name: '短信用户'};
    if (path === '/cart') return {items: []};
    throw new Error('Unexpected route ' + path);
  };
  vm.runInContext('let smsRetryAt = 0; let smsRetryTimer = null;\n' +
    functionSource('updateSmsCountdown') + '\n' + functionSource('sendSmsCode'), context);
  element('#auth-form [name="phone"]').value = 'bad';
  await vm.runInContext('sendSmsCode()', context);
  assert.equal(calls.length, 0);
  element('#auth-form [name="phone"]').value = '13900000001';
  await vm.runInContext('sendSmsCode()', context);
  assert.equal(calls[0].path, '/auth/sms/send');
  assert.deepEqual(JSON.parse(calls[0].options.body), {phone: '13900000001'});
  assert.equal(element('#sms-send-button').disabled, true);
  assert.equal(element('#sms-send-button').textContent, '60 秒后重试');
  now += 61000;
  vm.runInContext('updateSmsCountdown()', context);
  assert.equal(element('#sms-send-button').disabled, false);
  assert.equal(element('#sms-send-button').textContent, '获取验证码');

  context.state.authMode = 'sms';
  context.FormData = class { constructor(form) { return form.values; } };
  let reset = false;
  context.event = {preventDefault() {}, target: {values: [['phone', '13900000001'], ['sms_code', '123456'], ['name', '']], reset() { reset = true; }}};
  vm.runInContext('let buyerSession = {read: 0};\n' + functionSource('refreshCart') + '\n' + functionSource('submitAuth'), context);
  await vm.runInContext('submitAuth(event)', context);
  const login = calls.find(call => call.path === '/auth/sms/login');
  assert.deepEqual(JSON.parse(login.options.body), {phone: '13900000001', code: '123456'});
  assert.equal(context.state.user.name, '短信用户');
  assert.equal(calls.at(-1).path, '/cart');
  assert.equal(reset, true);

  context.api = async () => { throw new Error('offline'); };
  vm.runInContext(functionSource('loadAuthOptions'), context);
  await vm.runInContext('loadAuthOptions()', context);
  assert.equal(context.state.authOptions.sms, false);
  assert.equal(context.state.authOptions.wechat, false);
  assert.equal(element('[data-auth="sms"]').disabled, true);
  assert.equal(element('#wechat-login-button').disabled, true);
  assert.match(element('#auth-provider-hint').textContent, /账号密码/);
}

(async () => {
  await testRefreshIsSharedAndRequestsRetryOnce();
  await testLoginModeFieldsAndOAuthCleanup();
  await testSmsSendCountdownLoginAndUnavailableFallback();
  console.log('Browser auth contracts passed: refresh sharing, one retry, fields, OAuth URL cleanup, SMS send/countdown/login, unavailable fallback');
})().catch(error => { console.error(error); process.exitCode = 1; });
