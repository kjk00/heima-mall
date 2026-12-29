// Real browser acceptance for N4 admin logs/audit UX; invoked by test_admin_logs_browser.py.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn, execFileSync} = require('node:child_process');

const [origin, dbPath, directory, chromePath, pythonBin, prefix, phone, password, storeId] = process.argv.slice(2);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let chrome, socket, send;
const violations = [], errors = [], apiRequests = [];
let failLogs = false, failAudit = false;

function runDb(action, ...values) {
  const source = [
    'import sqlite3, sys',
    'db = sqlite3.connect(sys.argv[1], timeout=10)',
    'action = sys.argv[2]',
    'if action == "captcha":',
    '    row = db.execute("SELECT code FROM login_captchas WHERE id=?", (sys.argv[3],)).fetchone()',
    '    print(row[0] if row else "")',
    'elif action == "permission":',
    '    db.execute("UPDATE users SET role=?, is_super_admin=?, store_id=? WHERE phone=?", (sys.argv[3], int(sys.argv[4]), None if sys.argv[5] == "none" else int(sys.argv[5]), sys.argv[6]))',
    '    db.commit()',
    '    print("ok")',
    'elif action == "expire":',
    '    db.execute("DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE phone=?)", (sys.argv[3],))',
    '    db.commit()',
    '    print("ok")',
  ].join('\n');
  return execFileSync(pythonBin, ['-c', source, dbPath, action, ...values.map(String)], {encoding: 'utf8'}).trim();
}

async function main() {
  assert.equal(typeof WebSocket, 'function', 'Use Node.js with built-in WebSocket support');
  const profile = path.join(directory, 'chrome-profile');
  const sandboxArgs = process.env.CHROME_NO_SANDBOX === '1' ? ['--no-sandbox'] : [];
  chrome = spawn(chromePath, [...sandboxArgs, '--headless=new', '--disable-gpu', '--no-first-run',
    '--no-default-browser-check', '--remote-debugging-port=0', '--window-size=1365,1000',
    '--user-data-dir=' + profile, 'about:blank'], {stdio: 'ignore'});
  let port;
  for (let i = 0; i < 150; i++) {
    try { port = Number(fs.readFileSync(path.join(profile, 'DevToolsActivePort'), 'utf8').split('\n')[0]); break; }
    catch { await sleep(100); }
  }
  assert(port, 'Chrome debugging port unavailable');
  const pages = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
  socket = new WebSocket(pages.find(page => page.type === 'page').webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    socket.addEventListener('open', resolve, {once: true});
    socket.addEventListener('error', reject, {once: true});
  });
  let serial = 0;
  const pending = new Map();
  const failPending = reason => {
    for (const promise of pending.values()) promise.reject(reason);
    pending.clear();
  };
  socket.addEventListener('close', () => failPending(Error('Chrome CDP WebSocket closed before completion')));
  socket.addEventListener('error', event => failPending(Error('Chrome CDP WebSocket error: ' + (event.message || 'unknown'))));
  chrome.on('exit', code => failPending(Error('Chrome exited early with status ' + code)));
  socket.addEventListener('message', event => {
    const message = JSON.parse(event.data);
    if (message.id) {
      const promise = pending.get(message.id);
      pending.delete(message.id);
      if (!promise) return;
      if (message.error) promise.reject(Error(JSON.stringify(message.error)));
      else promise.resolve(message.result);
    } else if (message.method === 'Runtime.exceptionThrown') {
      errors.push(message.params.exceptionDetails);
    } else if (message.method === 'Log.entryAdded' && message.params.entry.source === 'security') {
      violations.push(message.params.entry.text);
    } else if (message.method === 'Network.requestWillBeSent' && message.params.request.url.includes('/api/admin/')) {
      apiRequests.push(message.params.request.url);
    } else if (message.method === 'Fetch.requestPaused') {
      const {requestId, request} = message.params;
      const logsMatch = request.url.includes('/api/admin/logs?');
      const auditMatch = request.url.includes('/api/admin/audit-logs?');
      if ((logsMatch && failLogs) || (auditMatch && failAudit)) {
        const detail = logsMatch ? '浏览器演练：日志服务暂不可用' : '浏览器演练：审计服务暂不可用';
        send('Fetch.fulfillRequest', {requestId, responseCode: 503,
          responseHeaders: [{name: 'Content-Type', value: 'application/json; charset=utf-8'}],
          body: Buffer.from(JSON.stringify({detail})).toString('base64')}).catch(() => {});
      } else {
        send('Fetch.continueRequest', {requestId}).catch(() => {});
      }
    }
  });
  send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++serial;
    pending.set(id, {resolve, reject});
    socket.send(JSON.stringify({id, method, params}));
  });
  const evaluate = async expression => {
    const result = await send('Runtime.evaluate', {expression, awaitPromise: true, returnByValue: true});
    if (result.exceptionDetails) throw Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  const until = async (expression, label = expression) => {
    for (let i = 0; i < 160; i++) {
      if (await evaluate(expression)) return;
      await sleep(50);
    }
    const snapshot = await evaluate('({url:location.href,text:document.body.innerText.slice(0,500)})');
    throw Error('Timed out: ' + label + '; snapshot=' + JSON.stringify(snapshot) + '; CSP=' + JSON.stringify(violations));
  };
  const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const idle = section => `!document.querySelector('#admin-refresh').disabled && !document.querySelector('#${section}-table').textContent.includes('正在加载')`;

  await send('Runtime.enable');
  await send('Log.enable');
  await send('Network.enable');
  await send('Page.enable');
  await send('Fetch.enable', {patterns: [{urlPattern: '*/api/admin/logs?*'}, {urlPattern: '*/api/admin/audit-logs?*'}]});

  const loginAs = async (loginPath, scope) => {
    await send('Page.navigate', {url: origin + loginPath});
    await until('document.querySelector("#admin-login-captcha-id")?.value && !document.querySelector("#admin-login-submit")?.disabled', 'login captcha ready');
    const captchaId = await evaluate('document.querySelector("#admin-login-captcha-id").value');
    const code = runDb('captcha', captchaId);
    assert.match(code, /^[A-Za-z0-9]{4}$/, 'Captcha code stored for the browser form');
    await evaluate(`(() => {
      document.querySelector('#admin-login-phone').value = ${JSON.stringify(phone)};
      document.querySelector('#admin-login-password').value = ${JSON.stringify(password)};
      document.querySelector('#admin-login-captcha-code').value = ${JSON.stringify(code)};
      document.querySelector('#admin-login-submit').click();
    })()`);
    await until(`location.pathname === '/admin' && location.search.includes('scope=${scope}') && !document.querySelector('#admin-app')?.hidden`, scope + ' admin console loaded');
  };

  // 1. Real super-admin login through the standalone login page and captcha storage.
  await loginAs('/admin/super-login', 'super');
  await until('!document.querySelector(\'[data-section="logs"]\')?.hidden', 'super-only navigation visible');

  // 2. Logs: real form filtering, page buttons, page-4 -> filtered-page-1 fallback, refresh and 503 recovery.
  await click('[data-section="logs"]');
  await until(`!document.querySelector('#logs-section').hidden && ${idle('logs')}`);
  await evaluate(`state.filters.logs.page_size = 5; document.querySelector('#logs-filter [name="q"]').value = ${JSON.stringify(prefix)}; document.querySelector('#logs-filter').requestSubmit()`);
  await until(`document.querySelector('#logs-total').textContent === '23' && ${idle('logs')}`);
  assert.match(await evaluate('document.querySelector("#logs-pagination").textContent'), /1 \/ 5/);

  await click('[data-section-name="logs"][data-page="2"]');
  await until(`state.filters.logs.page === 2 && document.querySelector('#logs-pagination').textContent.includes('2 / 5') && ${idle('logs')}`);
  await click('[data-section-name="logs"][data-page="3"]');
  await until(`state.filters.logs.page === 3 && document.querySelector('#logs-pagination').textContent.includes('3 / 5') && ${idle('logs')}`);
  await click('[data-section-name="logs"][data-page="4"]');
  await until(`state.filters.logs.page === 4 && document.querySelector('#logs-pagination').textContent.includes('4 / 5') && ${idle('logs')}`);

  // Simulate a narrowed search retained at page 4 (e.g. browser state restore); client must recover to page 1.
  let start = apiRequests.filter(url => url.includes('/api/admin/logs?')).length;
  await evaluate(`(() => { state.filters.logs.q = ${JSON.stringify(prefix + '-log-016')}; return loadCurrent(); })()`);
  await until(`state.filters.logs.page === 1 && document.querySelector('#logs-total').textContent === '1' && ${idle('logs')}`);
  const fallbackQueries = apiRequests.filter(url => url.includes('/api/admin/logs?')).slice(start).slice(-2).map(url => new URL(url).searchParams.get('page'));
  assert.deepEqual(fallbackQueries, ['4', '1']);
  assert.match(await evaluate('document.querySelector("#logs-table").textContent'), new RegExp(prefix + '-log-016'));

  // Reset via real search input and jump to page 2, then refresh keeps valid page 2.
  await evaluate(`document.querySelector('#logs-filter [name="q"]').value = ${JSON.stringify(prefix)}; document.querySelector('#logs-filter').requestSubmit()`);
  await until(`state.filters.logs.q === ${JSON.stringify(prefix)} && document.querySelector('#logs-total').textContent === '23' && ${idle('logs')}`);
  await click('[data-section-name="logs"][data-page="2"]');
  await until(`state.filters.logs.page === 2 && ${idle('logs')}`);
  await click('#admin-refresh');
  await until(`state.filters.logs.page === 2 && document.querySelector('#logs-total').textContent === '23' && ${idle('logs')}`);

  failLogs = true;
  await click('#admin-refresh');
  await until(`document.querySelector('#logs-table').textContent.includes('浏览器演练：日志服务暂不可用') && !!document.querySelector('#logs-table [data-action="refresh"]') && !document.querySelector('#admin-refresh').disabled`, 'logs 503 rendered');
  assert.equal(await evaluate('!!state.user && !document.querySelector("#admin-app").hidden'), true, '503 keeps session identity');
  failLogs = false;
  await click('#logs-table [data-action="refresh"]');
  await until(`document.querySelector('#logs-table').textContent.includes(${JSON.stringify(prefix + '-log-')}) && !document.querySelector('#logs-table [data-action="refresh"]') && ${idle('logs')}`);

  // 3. Audit: form action filter, jump pages, fallback and Trace ID column rendering.
  await click('[data-section="audit"]');
  await until(`!document.querySelector('#audit-section').hidden && ${idle('audit')}`);
  await evaluate(`state.filters.audit.page_size = 5; document.querySelector('#audit-filter [name="q"]').value = ${JSON.stringify(prefix)}; document.querySelector('#audit-filter').requestSubmit()`);
  await until(`document.querySelector('#audit-total').textContent === '24' && ${idle('audit')}`);
  assert.match(await evaluate('document.querySelector("#audit-pagination").textContent'), /1 \/ 5/);
  await click('[data-section-name="audit"][data-page="2"]');
  await until(`state.filters.audit.page === 2 && document.querySelector('#audit-pagination').textContent.includes('2 / 5') && ${idle('audit')}`);
  await click('[data-section-name="audit"][data-page="3"]');
  await until(`state.filters.audit.page === 3 && document.querySelector('#audit-pagination').textContent.includes('3 / 5') && ${idle('audit')}`);
  await click('[data-section-name="audit"][data-page="4"]');
  await until(`state.filters.audit.page === 4 && ${idle('audit')}`);

  await evaluate(`(() => { state.filters.audit.q = ${JSON.stringify(prefix + '-entity-019')}; return loadCurrent(); })()`);
  await until(`state.filters.audit.page === 1 && document.querySelector('#audit-total').textContent === '1' && ${idle('audit')}`);
  assert.equal(await evaluate('document.querySelector("#audit-table").children.length'), 1);
  assert.doesNotMatch(await evaluate('document.querySelector("#audit-table tr").children[4].textContent'), /—|^\s*$/);

  // Action select change applies a real form filter and resets to page 1.
  await evaluate(`(() => { state.filters.audit.q = ${JSON.stringify(prefix)}; const select = document.querySelector('#audit-filter [name="action"]'); select.value = 'order_cancel'; select.dispatchEvent(new Event('change', {bubbles: true})); })()`);
  await until(`state.filters.audit.action === 'order_cancel' && state.filters.audit.page === 1 && document.querySelector('#audit-total').textContent === '6' && ${idle('audit')}`);

  failAudit = true;
  await click('#admin-refresh');
  await until(`document.querySelector('#audit-table').textContent.includes('浏览器演练：审计服务暂不可用') && !!document.querySelector('#audit-table [data-action="refresh"]') && !document.querySelector('#admin-refresh').disabled`, 'audit 503 rendered');
  failAudit = false;
  await click('#audit-table [data-action="refresh"]');
  await until(`document.querySelector('#audit-total').textContent === '6' && document.querySelector('#audit-table').textContent.includes('order_cancel') && ${idle('audit')}`);

  // 4. Losing super scope redirects to the super login entry; store-only scope and 403 keep identity.
  runDb('permission', 'admin', 0, storeId, phone);
  await click('#admin-refresh');
  await until('location.pathname === "/admin/super-login" && location.search.includes("reason=forbidden") && !!document.querySelector("#admin-login-form")', 'super scope downgrade redirects to super login');

  await loginAs('/admin/login', 'store');
  assert.equal(await evaluate('document.querySelector(\'[data-section="logs"]\').hidden && document.querySelector(\'[data-section="audit"]\').hidden'), true, 'store admin cannot see super-only nav');
  await evaluate('navigate("audit")');
  assert.equal(await evaluate('state.section'), 'stores', 'store admin navigation to audit blocked');
  assert.match(await evaluate('document.querySelector("#admin-toast").textContent'), /需要终端管理员权限/);
  const denied = await evaluate("api('/admin/audit-logs').then(() => ({status:200}), error => ({status:error.status, detail:error.message}))");
  assert.equal(denied.status, 403);
  assert.equal(denied.detail, '需要终端管理员权限');
  assert.equal(await evaluate('!!state.user && state.user.is_super_admin === 0 && !document.querySelector("#admin-app").hidden'), true, 'endpoint permission 403 keeps store identity');
  assert.equal(await evaluate('location.pathname'), '/admin');

  // 5. Session expiry redirects to the store login entry with reason=expired.
  runDb('expire', phone);
  await click('#admin-refresh');
  await until('location.pathname === "/admin/login" && location.search.includes("reason=expired") && !!document.querySelector("#admin-login-form")', 'expired session redirected to store login');

  assert.deepEqual(violations, []);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({browser: 'chrome', logs_and_audit_flows: 5, csp_violations: violations.length, script_errors: errors.length}));
}

main().catch(error => { console.error(error, '\nLast API URLs:', apiRequests.slice(-10)); process.exitCode = 1; }).finally(async () => {
  socket?.close();
  if (chrome && chrome.exitCode === null) {
    const exited = new Promise(resolve => chrome.once('exit', resolve));
    chrome.kill();
    await exited;
  }
});
