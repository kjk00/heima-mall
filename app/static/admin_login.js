"use strict";
(() => {
  const $ = selector => document.querySelector(selector);
  const path = location.pathname.replace(/\/+$/,'');
  const scope = path === '/admin/super-login' ? 'super' : 'store';
  const targetForScope = value => value === 'super' ? '/admin?scope=super#dashboard' : '/admin?scope=store#stores';
  const flag = value => value === true || value === 1;
  function isAuthorized(user, expectedScope = scope) {
    if (!user || user.role !== 'admin' || !flag(user.is_active) || !Number.isSafeInteger(user.id) || user.id < 1) return false;
    return expectedScope === 'super' ? flag(user.is_super_admin) : (user.is_super_admin === false || user.is_super_admin === 0) && Number.isSafeInteger(user.store_id) && user.store_id > 0;
  }
  const state = {checking:false,submitting:false,captchaReady:false,captchaSequence:0,sequence:0,setupRequired:false,redirecting:false};
  function renderScope() {
    document.body.setAttribute('data-login-scope',scope);
    const superAdmin = scope === 'super';
    document.title = (superAdmin ? '超级管理员登录' : '店铺管理登录') + ' · 黑马商城';
    $('#admin-login-title').textContent = superAdmin ? '超级管理员登录' : '店铺管理登录';
    $('#admin-login-eyebrow').textContent = superAdmin ? 'SYSTEM ADMINISTRATION' : 'STORE MANAGEMENT';
    $('#admin-login-description').textContent = superAdmin ? '使用已授权的超级管理员账号，进入整个电商系统管理后台。' : '使用已授权的店铺管理员账号，进入本店管理后台。';
    $('#admin-login-submit').textContent = superAdmin ? '登录电商系统管理' : '登录店铺管理';
    $('#admin-login-note').textContent = superAdmin ? '仅限启用的超级管理员。店铺管理员与普通商城账号无法通过此入口登录。' : '仅限已授权且启用的店铺管理员。普通商城账号无法进入；超级管理员请使用专用入口。';
    $('#admin-login-alternate').href = superAdmin ? '/admin/login' : '/admin/super-login';
    $('#admin-login-alternate').textContent = superAdmin ? '店铺管理登录 ↗' : '超级管理员登录 ↗';
  }
  function updateControls() {
    const busy = state.checking || state.submitting || state.redirecting;
    $('#admin-login-fields').disabled = busy;
    $('#admin-login-submit').disabled = busy || !state.captchaReady;
    $('#admin-login-refresh-captcha').disabled = busy;
    $('#admin-login-retry').disabled = busy;
    if (busy) $('#admin-login-form').setAttribute('aria-busy','true'); else $('#admin-login-form').removeAttribute('aria-busy');
  }
  async function request(path, options = {}) {
    const {response,data} = await window.MallRequest.json('/api' + path,{...options,credentials:'same-origin',headers:{'Content-Type':'application/json','X-Requested-With':'HeimaMall',...options.headers,'X-Admin-Scope':scope}});
    if (!response.ok) {
      const detail = Array.isArray(data.detail) ? '请检查手机号、密码和图形验证码后重试。' : data.detail;
      const error = new Error(detail || '登录失败，请稍后重试。'); window.MallRequest.markHttpError(error,response,options); throw error;
    }
    return data;
  }
  function messageFor(error) { return error instanceof TypeError ? '无法连接服务，请检查网络后重试。' : String(error.message || error); }
  function goToAdmin() {
    state.redirecting = true; $('#admin-login-password').value = ''; $('#admin-login-captcha-code').value = '';
    $('#admin-login-status').textContent = scope === 'super' ? '验证通过，正在进入电商系统管理…' : '验证通过，正在进入店铺管理…';
    updateControls(); location.replace(targetForScope(scope));
  }
  async function refreshCaptcha() {
    if (state.submitting || state.redirecting) return false;
    const sequence = ++state.captchaSequence, expectedSession = state.sequence; state.captchaReady = false;
    $('#admin-login-captcha-id').value = ''; $('#admin-login-captcha-code').value = ''; updateControls();
    try {
      const captcha = await request('/auth/captcha');
      if (sequence !== state.captchaSequence || expectedSession !== state.sequence || state.redirecting) return false;
      if (typeof captcha.captcha_id !== 'string' || !captcha.captcha_id || typeof captcha.image !== 'string' || !/^data:image\/(?:png|svg\+xml|webp|jpeg);base64,/.test(captcha.image)) throw new Error('验证码响应格式异常，请重新获取。');
      $('#admin-login-captcha-id').value = captcha.captcha_id; $('#admin-login-captcha-image').src = captcha.image;
      $('#admin-login-captcha-image').alt = '图形验证码，点击刷新'; state.captchaReady = true;
      if ($('#admin-login-error').textContent.startsWith('验证码加载失败：')) $('#admin-login-error').textContent = '';
      return true;
    } catch (error) {
      if (sequence !== state.captchaSequence || expectedSession !== state.sequence || state.redirecting) return false;
      $('#admin-login-captcha-image').removeAttribute('src'); $('#admin-login-captcha-image').alt = '验证码加载失败';
      $('#admin-login-error').textContent = '验证码加载失败：' + messageFor(error); $('#admin-login-retry').hidden = false; return false;
    } finally { if (sequence === state.captchaSequence && expectedSession === state.sequence) updateControls(); }
  }
  async function initialize() {
    if (state.submitting || state.redirecting) return;
    const sequence = ++state.sequence; ++state.captchaSequence; state.checking = true; state.setupRequired = false; state.captchaReady = false;
    renderScope(); $('#admin-login-error').textContent = ''; $('#admin-login-status').textContent = '正在检查登录状态…';
    $('#admin-login-setup-note').hidden = true; $('#admin-login-retry').hidden = true; $('#admin-login-form').hidden = false; updateControls();
    let failedCheck = null, currentUser = null;
    try { currentUser = await request('/admin/auth/me'); } catch (error) { if (![401,403].includes(error.status)) failedCheck = error; }
    if (sequence !== state.sequence || state.redirecting) return;
    if (isAuthorized(currentUser)) { goToAdmin(); return; }
    if (currentUser) $('#admin-login-status').textContent = scope === 'super' ? '当前账号不是超级管理员，请切换对应入口或使用超级管理员账号登录。' : '当前账号不是店铺管理员，请切换对应入口或使用店铺管理员账号登录。';
    else {
      const reason = new URLSearchParams(location.search).get('reason');
      $('#admin-login-status').textContent = ({expired:'登录状态已失效，请重新登录。',signedout:'已退出管理后台，请重新登录。',forbidden:'当前账号无法访问管理后台，请使用有权限的管理员账号。'})[reason] || '请输入管理员账号和图形验证码。';
    }
    if (failedCheck) { $('#admin-login-error').textContent = '登录状态检查失败：' + messageFor(failedCheck); $('#admin-login-retry').hidden = false; }
    try {
      const setup = await request('/admin/setup');
      if (sequence !== state.sequence || state.redirecting) return;
      if (setup.setup_required === true) {
        state.setupRequired = true; $('#admin-login-setup-note').hidden = false;
        $('#admin-login-status').textContent = '尚未配置管理员，请联系系统管理员授权后使用。'; $('#admin-login-retry').hidden = false;
      }
    } catch { /* An optional setup hint must not prevent an existing admin from signing in. */ }
    if (sequence !== state.sequence || state.redirecting) return;
    state.checking = false; updateControls();
    await refreshCaptcha();
  }
  async function submit(event) {
    event.preventDefault();
    if (state.checking || state.submitting || state.redirecting || !state.captchaReady) return;
    const payload = {phone:$('#admin-login-phone').value.trim(),password:$('#admin-login-password').value,captcha_id:$('#admin-login-captcha-id').value,captcha_code:$('#admin-login-captcha-code').value.trim()};
    if (!/^1[3-9][0-9]{9}$/.test(payload.phone) || payload.password.length < 8 || payload.password.length > 128 || !payload.captcha_id || !/^[a-zA-Z0-9]{4}$/.test(payload.captcha_code)) { $('#admin-login-error').textContent = '请填写正确的手机号、8 至 128 位密码和 4 位图形验证码。'; return; }
    const sequence = ++state.sequence; ++state.captchaSequence; state.submitting = true; state.captchaReady = false;
    $('#admin-login-error').textContent = ''; $('#admin-login-status').textContent = '正在验证管理身份…'; updateControls();
    let success = false;
    try {
      const user = await request(scope === 'super' ? '/admin/auth/super-login' : '/admin/auth/store-login',{method:'POST',body:JSON.stringify(payload)});
      if (sequence !== state.sequence) return;
      if (!isAuthorized(user)) throw new Error('返回的账号不具备此入口所需的管理权限，请使用正确入口。');
      success = true;
      try {
        if (typeof BroadcastChannel === 'function') {
          const channel = new BroadcastChannel('heima-mall');
          try { channel.postMessage({resource:'session',scope}); } finally { channel.close?.(); }
        }
      } catch { /* Cross-tab notification is optional; authentication has already succeeded. */ }
      goToAdmin();
    } catch (error) {
      if (sequence !== state.sequence) return;
      $('#admin-login-error').textContent = messageFor(error); $('#admin-login-status').textContent = '登录未完成，请核对账号及入口后重试。';
    } finally {
      if (sequence === state.sequence) {
        state.submitting = false; $('#admin-login-password').value = ''; updateControls();
        if (!success && !state.redirecting) await refreshCaptcha();
      }
    }
  }
  $('#admin-login-form').addEventListener('submit',submit);
  $('#admin-login-refresh-captcha').addEventListener('click',refreshCaptcha);
  $('#admin-login-retry').addEventListener('click',initialize);
  window.AdminLogin = {initialize,submit,refreshCaptcha,isAuthorized,targetForScope,scope};
  document.addEventListener('DOMContentLoaded',initialize,{once:true});
})();
