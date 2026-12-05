"use strict";
// Local display preferences. All amounts crossing the API remain CNY cents.
(() => {
  const DEFAULTS = Object.freeze({
    language:'zh-CN',catalog_page_size:24,font_size:'standard',theme:'system',density:'comfortable',
    home_hero:true,home_benefits:true,home_collection:true,notifications_in_app:true,notifications_browser:false,
    dnd_enabled:false,dnd_start:'22:00',dnd_end:'08:00',stock_threshold:10,order_min_total:0,
    notification_events:['order','inventory','security'],timezone:'Asia/Shanghai',currency:'CNY',weight_unit:'kg',
    date_format:'ymd',number_format:'zh-CN',default_entry:'home',shortcuts_enabled:false,confirm_bulk_delete:true,default_quantity:1,
  });
  const enums = {language:['zh-CN','en-US'],catalog_page_size:[12,24,36,48],font_size:['small','standard','large'],
    theme:['system','light','dark'],density:['comfortable','compact'],currency:['CNY','USD'],weight_unit:['kg','lb'],
    date_format:['ymd','dmy','mdy'],number_format:['zh-CN','en-US','de-DE'],default_entry:['home','products','orders','cart']};
  const booleans = ['home_hero','home_benefits','home_collection','notifications_in_app','notifications_browser','dnd_enabled','shortcuts_enabled','confirm_bulk_delete'];
  const bounds = {stock_threshold:[0,1000000],order_min_total:[0,100000000],default_quantity:[1,99]};
  const clock = /^([01]\d|2[0-3]):[0-5]\d$/;
  const clone = value => ({...value, ...(value.notification_events ? {notification_events:[...value.notification_events]} : {})});
  const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  function normalizeOverrides(raw) {
    const result = {};
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return result;
    for (const [field, values] of Object.entries(enums)) if (values.includes(raw[field])) result[field] = raw[field];
    for (const field of booleans) if (typeof raw[field] === 'boolean') result[field] = raw[field];
    for (const [field, [min,max]] of Object.entries(bounds)) if (Number.isSafeInteger(raw[field]) && raw[field] >= min && raw[field] <= max) result[field] = raw[field];
    for (const field of ['dnd_start','dnd_end']) if (typeof raw[field] === 'string' && clock.test(raw[field])) result[field] = raw[field];
    if (typeof raw.timezone === 'string' && raw.timezone.length <= 64) {
      try {
        const canonical = new Intl.DateTimeFormat('en-US',{timeZone:raw.timezone}).resolvedOptions().timeZone;
        if (!/^[+-]/.test(canonical)) result.timezone = canonical;
      } catch {}
    }
    if (Array.isArray(raw.notification_events) && raw.notification_events.every(value => ['order','inventory','security'].includes(value))) result.notification_events = [...new Set(raw.notification_events)];
    return result;
  }
  function effective(raw, globals = {}) {
    const server = {};
    if (enums.language.includes(globals.language)) server.language = globals.language;
    if (enums.catalog_page_size.includes(globals.catalog_page_size)) server.catalog_page_size = globals.catalog_page_size;
    return clone({...DEFAULTS,...server,...normalizeOverrides(raw)});
  }
  const ownerKey = user => 'heima-mall:page-preferences:v1:' + (Number.isSafeInteger(user?.id) && user.id > 0 ? 'user:' + user.id : 'guest');
  const memory = new Map();
  const transientOwners = new Set();
  let owner = ownerKey(null), user = null, globals = {}, overrides = {}, preferences = effective({});
  let adapter = {}, mounted = false, generation = 0, requestSequence = 0, notificationItems = [], notificationError = '';
  let notificationsLoaded = false, notificationBusy = false, formOwner = null, formSnapshot = '', pendingPermission = false;
  let seen = new Set(), readIds = new Set(), channelInfo = {}, interval = null;
  const $ = selector => typeof document !== 'undefined' ? document.querySelector(selector) : null;
  function readOverrides(key = owner) {
    if (transientOwners.has(key)) return clone(memory.get(key) || {});
    try {
      const value = normalizeOverrides(JSON.parse(localStorage.getItem(key)));
      memory.set(key,value); return clone(value);
    } catch { return clone(memory.get(key) || {}); }
  }
  function rememberOverrides(key, raw, persisted = true) {
    memory.set(key,normalizeOverrides(raw));
    if (persisted) transientOwners.delete(key); else transientOwners.add(key);
  }
  function writeOverrides(raw, remove = false) {
    const value = normalizeOverrides(raw);
    let persisted = true;
    try { if (remove) localStorage.removeItem(owner); else localStorage.setItem(owner,JSON.stringify(value)); } catch { persisted = false; }
    rememberOverrides(owner,value,persisted); overrides = value;
    return persisted;
  }
  function formatNumber(value, prefs = preferences, options = {}) {
    const p = effective(prefs);
    return new Intl.NumberFormat(p.number_format,options).format(Number(value));
  }
  function formatAmount(cents, prefs = preferences) {
    return formatNumber(Number(cents) / 100,prefs,{minimumFractionDigits:2,maximumFractionDigits:2});
  }
  function formatMoney(cents, prefs = preferences) {
    // USD is intentionally unavailable without an actual reference exchange rate.
    return 'CNY ' + formatAmount(cents,prefs);
  }
  function utcDate(value) {
    if (value instanceof Date) return value;
    if (typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d(\.\d+)?)?$/.test(value)) return new Date(value + 'Z');
    return new Date(value);
  }
  function formatDate(value, prefs = preferences) {
    if (!value) return '—';
    const date = utcDate(value), p = effective(prefs);
    if (!Number.isFinite(date.getTime())) return '—';
    const parts = new Intl.DateTimeFormat('en-GB',{timeZone:p.timezone,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(date);
    const values = Object.fromEntries(parts.map(part => [part.type,part.value]));
    const fields = p.date_format === 'dmy' ? ['day','month','year'] : p.date_format === 'mdy' ? ['month','day','year'] : ['year','month','day'];
    return fields.map(field => values[field]).join(p.date_format === 'ymd' ? '-' : '/') + ` ${values.hour}:${values.minute}`;
  }
  function convertWeight(kg, unit = preferences.weight_unit) { return unit === 'lb' ? Number(kg) * 2.2046226218487757 : Number(kg); }
  function formatWeight(kg, prefs = preferences) { const p = effective(prefs); return formatNumber(convertWeight(kg,p.weight_unit),p,{maximumFractionDigits:3}) + ' ' + p.weight_unit; }
  function weightParameter(name,value) {
    if (!/weight|重量|净重|毛重/i.test(String(name))) return String(value);
    const match = String(value).trim().match(/^(\d+(?:\.\d+)?)\s*(kg|g|lb|lbs|千克|公斤|克|磅)$/i);
    if (!match) return String(value);
    const amount = Number(match[1]), unit = match[2].toLowerCase();
    const kg = ['g','克'].includes(unit) ? amount / 1000 : ['lb','lbs','磅'].includes(unit) ? amount / 2.2046226218487757 : amount;
    return formatWeight(kg);
  }
  function isQuietTime(prefs = preferences, date = new Date()) {
    const p = effective(prefs);
    if (!p.dnd_enabled || p.dnd_start === p.dnd_end) return false;
    const parts = new Intl.DateTimeFormat('en-GB',{timeZone:p.timezone,hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).formatToParts(utcDate(date));
    const value = Object.fromEntries(parts.map(part => [part.type,part.value]));
    const now = value.hour + ':' + value.minute;
    return p.dnd_start < p.dnd_end ? now >= p.dnd_start && now < p.dnd_end : now >= p.dnd_start || now < p.dnd_end;
  }
  function shouldNotify(item, prefs = preferences, date = new Date()) {
    const p = effective(prefs);
    return !item.is_read && p.notification_events.includes(item.kind) && ((item.kind === 'security' && item.critical === true) || !isQuietTime(p,date));
  }
  function shortcutAction(event, prefs = preferences) {
    if (!effective(prefs).shortcuts_enabled || event.defaultPrevented || event.isComposing || event.repeat || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return null;
    const target = event.target;
    if (target?.isContentEditable || /^(INPUT|TEXTAREA|SELECT|BUTTON)$/.test(String(target?.tagName).toUpperCase()) || target?.closest?.('[contenteditable]:not([contenteditable="false"])')) return null;
    return {'/':'search',h:'home',p:'products',o:'orders',c:'cart',',':'settings',n:'notifications'}[String(event.key).toLowerCase()] || null;
  }
  function get() { return clone(preferences); }
  function loadNotificationStorage() {
    seen = new Set(); readIds = new Set();
    try { const value = JSON.parse(localStorage.getItem(owner + ':notifications')); if (Array.isArray(value?.seen)) seen = new Set(value.seen.filter(id => typeof id === 'string').slice(-500)); if (Array.isArray(value?.read)) readIds = new Set(value.read.filter(id => typeof id === 'string').slice(-500)); } catch {}
  }
  function saveNotificationStorage() { try { localStorage.setItem(owner + ':notifications',JSON.stringify({seen:[...seen].slice(-500),read:[...readIds].slice(-500)})); } catch {} }
  function setContext(nextUser, nextGlobals = globals, nextOverrides) {
    const nextOwner = ownerKey(nextUser), ownerChanged = nextOwner !== owner;
    const prior = JSON.stringify(preferences);
    if (ownerChanged) {
      owner = nextOwner; ++generation; ++requestSequence; notificationItems = []; notificationError = '';
      notificationsLoaded = false; notificationBusy = false; formOwner = null; pendingPermission = false; loadNotificationStorage();
    }
    user = nextUser || null; globals = {...nextGlobals}; overrides = normalizeOverrides(nextOverrides === undefined ? readOverrides(owner) : nextOverrides);
    memory.set(owner,overrides); preferences = effective(overrides,globals);
    applyAppearance();
    if (mounted) {
      renderNotifications();
      if ($('#personal-settings-dialog')?.open && (ownerChanged || !formDirty())) fillForm();
      if (user && (ownerChanged || prior !== JSON.stringify(preferences))) pollNotifications();
    }
    return get();
  }
  function applyAppearance() {
    if (typeof document === 'undefined') return;
    const root = document.documentElement;
    if (root?.setAttribute) {
      root.setAttribute('data-personal-theme',preferences.theme); root.setAttribute('data-personal-font',preferences.font_size);
      root.setAttribute('data-personal-density',preferences.density);
      for (const module of ['hero','benefits','collection']) root.setAttribute('data-hide-home-' + module,String(!preferences['home_' + module]));
    }
    const note = $('#personal-currency-notice');
    if (note) { note.hidden = preferences.currency !== 'USD'; note.textContent = 'USD 参考汇率服务未接入，所有标价仍为人民币 CNY（¥）；结算始终使用人民币分。'; }
    const adminLink = $('#personal-admin-settings-link');
    if (adminLink) adminLink.hidden = !(user?.role === 'admin' && user?.is_active && user?.is_super_admin);
  }
  const options = values => values.map(([value,label]) => `<option value="${value}">${label}</option>`).join('');
  const select = (name,label,values) => `<label for="pref-${name}">${label}<select id="pref-${name}" name="${name}">${options(values)}</select></label>`;
  const checkbox = (name,label) => `<label class="personal-check"><input id="pref-${name}" name="${name}" type="checkbox">${label}</label>`;
  const number = (name,label,min,max) => `<label for="pref-${name}">${label}<input id="pref-${name}" name="${name}" type="number" min="${min}" max="${max}" step="1" required></label>`;
  function dialogHTML() {
    return `<div id="personal-currency-notice" class="personal-currency-notice" role="status" hidden></div>
    <dialog id="personal-settings-dialog" class="personal-dialog" aria-labelledby="personal-settings-title"><header><div><small>PERSONAL PREFERENCES</small><h2 id="personal-settings-title">个人设置</h2></div><button type="button" data-personal-close="personal-settings-dialog" aria-label="关闭个人设置">×</button></header>
    <p class="personal-note">偏好只保存在此浏览器，按账号与访客分别保存。前后台共用偏好；英文目前覆盖部分商城导航，商品内容与管理业务文案仍为中文。</p><a id="personal-admin-settings-link" href="/admin#settings" class="button outline" target="_blank" rel="noopener" hidden>修改全站设置 ↗</a>
    <form id="personal-preferences-form"><fieldset><legend>外观与显示</legend><div class="personal-grid">
    ${select('language','界面语言',[['zh-CN','简体中文'],['en-US','English（部分界面）']])}
    ${select('font_size','字体大小（同步缩放界面）',[['small','小'],['standard','标准'],['large','大']])}
    ${select('theme','主题',[['system','跟随系统'],['light','浅色'],['dark','深色']])}
    ${select('density','布局密度',[['comfortable','舒适'],['compact','紧凑']])}</div>
    <div class="personal-checks">${checkbox('home_hero','首页精选展示')}${checkbox('home_benefits','首页服务说明')}${checkbox('home_collection','首页生活灵感')}</div></fieldset>
    <fieldset><legend>通知偏好</legend><div class="personal-checks">${checkbox('notifications_in_app','站内消息提示')}${checkbox('notifications_browser','浏览器桌面通知')}${checkbox('dnd_enabled','启用免打扰')}</div>
    <p class="personal-note">关闭提示或免打扰后仍可打开通知中心查看当前通知。重要安全事件不受免打扰限制。浏览器通知只在页面打开时工作，需主动授权。</p>
    <button id="personal-browser-permission" type="button" class="button outline">授权浏览器通知</button><p id="personal-permission-status" class="personal-note" role="status"></p>
    <div class="personal-grid"><label for="pref-dnd_start">免打扰开始<input id="pref-dnd_start" type="time" required></label><label for="pref-dnd_end">免打扰结束<input id="pref-dnd_end" type="time" required></label>
    ${number('stock_threshold','库存提醒阈值（件，管理员可用）',0,1000000)}${number('order_min_total','订单通知最低金额（人民币分）',0,100000000)}</div>
    <p class="personal-note">金额输入 10000 表示 CNY 100.00；库存只对有管理权限的店铺生效。免打扰按所选时区计算，起止相同表示不限制。</p>
    <div class="personal-checks">${checkbox('event-order','订单事件')}${checkbox('event-inventory','库存事件')}${checkbox('event-security','账号安全事件')}</div>
    <div class="personal-checks"><label><input type="checkbox" disabled> 短信（未实现）</label><label><input type="checkbox" disabled> 邮件（未实现）</label><label><input type="checkbox" disabled> 后台推送（未实现）</label></div></fieldset>
    <fieldset><legend>地区与格式</legend><div class="personal-grid"><label for="pref-timezone">时区（IANA）<input id="pref-timezone" list="personal-timezones" maxlength="64" required><datalist id="personal-timezones"><option>Asia/Shanghai</option><option>UTC</option><option>America/New_York</option><option>Europe/London</option><option>Asia/Tokyo</option></datalist></label>
    ${select('currency','参考货币',[['CNY','人民币 CNY'],['USD','美元 USD（暂无参考汇率）']])}
    ${select('weight_unit','重量单位',[['kg','千克 kg'],['lb','磅 lb']])}${select('date_format','日期格式',[['ymd','年-月-日'],['dmy','日/月/年'],['mdy','月/日/年']])}
    ${select('number_format','数字格式',[['zh-CN','12,345.67（中文）'],['en-US','12,345.67（English）'],['de-DE','12.345,67（Deutsch）']])}</div>
    <p id="personal-format-preview" class="personal-preview" aria-live="polite"></p><label for="personal-weight-input">重量转换预览（千克）<input id="personal-weight-input" type="number" min="0" max="1000000" step="any" value="1"></label><p id="personal-weight-preview" class="personal-note" aria-live="polite"></p>
    <p class="personal-note">商品暂无独立重量字段；可识别商品参数中的 kg/g/lb 重量并换算。未接入参考汇率时 USD 仅保存意愿，实际价格继续显示人民币；订单与结算始终为 CNY。</p></fieldset>
    <fieldset><legend>操作便利性</legend><div class="personal-grid">${select('default_entry','默认进入页面',[['home','首页'],['products','商品列表'],['orders','我的订单（需登录）'],['cart','购物车（需登录）']])}
    ${select('catalog_page_size','每页商品 / 后台记录',[['12','12 条'],['24','24 条'],['36','36 条'],['48','48 条']])}${number('default_quantity','默认加入购物车数量',1,99)}</div>
    <div class="personal-checks">${checkbox('shortcuts_enabled','启用键盘快捷键')}${checkbox('confirm_bulk_delete','批量移除购物车前确认')}</div>
    <p class="personal-note">快捷键：/ 搜索，H 首页，P 商品，O 订单，C 购物车，N 通知，逗号 个人设置。输入文字、组合输入或打开对话框时不会触发导航。默认入口只在直接进入商城首页时应用；访客的订单/购物车入口会提示登录。后台将首页、商品、订单映射至对应管理页面，购物车入口偏好只在商城生效。</p></fieldset>
    <p id="personal-preferences-status" role="status" aria-live="polite"></p><footer><button id="personal-preferences-reset" type="button" class="button outline">恢复默认偏好</button><button id="personal-preferences-save" type="submit" class="button primary">保存个人偏好</button></footer></form></dialog>
    <dialog id="notification-center" class="personal-dialog notification-center" aria-labelledby="notification-title"><header><h2 id="notification-title">通知中心</h2><button type="button" data-personal-close="notification-center" aria-label="关闭通知中心">×</button></header><p class="personal-note">显示最多 100 条有权限查看的当前通知，包括订单/低库存状态摘要及最近安全事件。阈值筛选列表，事件选择影响弹出提示；关闭提示仍可查看当前通知。未读数仅统计本次列表。</p><div class="personal-actions"><button id="notification-refresh" type="button" class="button outline">刷新</button><button id="notification-read-all" type="button" class="button outline">当前列表全部已读</button></div><p id="notification-status" role="status" aria-live="polite"></p><div id="notification-list"></div></dialog>`;
  }
  function draft() {
    const value = {};
    for (const field of Object.keys(DEFAULTS)) {
      if (field === 'notification_events') continue;
      const element = $('#pref-' + field); if (!element) continue;
      value[field] = booleans.includes(field) ? element.checked : (field in bounds || field === 'catalog_page_size') ? Number(element.value) : element.value;
    }
    value.notification_events = ['order','inventory','security'].filter(event => $('#pref-event-' + event)?.checked);
    return value;
  }
  function formDirty() { return formOwner === owner && JSON.stringify(draft()) !== formSnapshot; }
  function fillForm() {
    if (!mounted) return;
    for (const [field,value] of Object.entries(preferences)) {
      const element = $('#pref-' + field); if (!element) continue;
      if (booleans.includes(field)) element.checked = value; else element.value = String(value);
    }
    for (const kind of ['order','inventory','security']) $('#pref-event-' + kind).checked = preferences.notification_events.includes(kind);
    formOwner = owner; formSnapshot = JSON.stringify(draft());
    $('#personal-preferences-status').textContent = ''; renderPreview(); permissionStatus();
  }
  function renderPreview() {
    const p = effective(draft(),globals);
    const currencyNote = p.currency === 'USD' ? '；USD 暂无参考汇率，仍显示 CNY' : '；结算人民币';
    $('#personal-format-preview').textContent = `${formatDate('2026-12-02T06:05:00Z',p)}（${p.timezone}） · ${formatNumber(12345.67,p)} · ${formatMoney(12345,p)}${currencyNote}`;
    const kg = Number($('#personal-weight-input').value);
    $('#personal-weight-preview').textContent = Number.isFinite(kg) && kg >= 0 && kg <= 1000000 ? `${kg} kg = ${formatWeight(kg,p)}（1 kg = 2.204622622 lb）` : '请输入 0 至 1000000 之间的千克数。';
  }
  function openSettings() {
    if (!mounted) return;
    adapter.sync?.(); fillForm();
    for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
    $('#personal-settings-dialog').showModal();
  }
  async function saveForm(event) {
    event.preventDefault();
    const expectedFormOwner = formOwner;
    adapter.sync?.();
    if (expectedFormOwner !== owner) { fillForm(); $('#personal-preferences-status').textContent = '账号已切换，请为当前账号重新选择。'; return; }
    const value = draft(), normalized = normalizeOverrides(value);
    if (Object.keys(DEFAULTS).some(field => !(field in normalized))) { $('#personal-preferences-status').textContent = '请检查时区、时间和数字范围后重试。'; return; }
    const persisted = writeOverrides({...readOverrides(),...normalized});
    const expectedOwner = owner, expectedGeneration = generation;
    preferences = effective(overrides,globals); applyAppearance();
    let refreshError = '';
    try { await adapter.changed?.(clone(overrides)); } catch { refreshError = '部分内容刷新失败，请重新打开对应页面。'; }
    if (owner !== expectedOwner || generation !== expectedGeneration) return;
    fillForm(); renderNotifications(); pollNotifications();
    $('#personal-preferences-status').textContent = (persisted ? '个人偏好已保存，仅影响当前账号在此浏览器的界面。' : '已应用于本页面；浏览器存储不可用，刷新后可能丢失。') + refreshError;
  }
  async function resetForm() {
    const expectedFormOwner = formOwner;
    adapter.sync?.();
    if (expectedFormOwner !== owner) { fillForm(); $('#personal-preferences-status').textContent = '账号已切换，请重新操作当前账号的偏好。'; return; }
    const persisted = writeOverrides({},true); preferences = effective({},globals); applyAppearance();
    const expectedOwner = owner, expectedGeneration = generation; let refreshError = '';
    try { await adapter.changed?.({}); } catch { refreshError = '部分内容刷新失败，请重新打开对应页面。'; }
    if (owner !== expectedOwner || generation !== expectedGeneration) return;
    fillForm(); renderNotifications(); pollNotifications();
    $('#personal-preferences-status').textContent = (persisted ? '已恢复默认；语言和每页数量将跟随全站设置。' : '本页面已恢复默认；浏览器存储不可用，刷新后可能恢复旧偏好。') + refreshError;
  }
  function permissionStatus(message) {
    const supported = typeof window.Notification === 'function';
    const status = message || (!supported ? '此浏览器不支持桌面通知。' : window.Notification.permission === 'granted' ? '浏览器已授权；保存“浏览器桌面通知”开关后对新通知生效。' : window.Notification.permission === 'denied' ? '浏览器已拒绝通知，请在站点权限中手动修改。' : '尚未授权，只有点击授权按钮才会请求权限。');
    if ($('#personal-permission-status')) $('#personal-permission-status').textContent = status;
    if ($('#personal-browser-permission')) $('#personal-browser-permission').disabled = !supported || pendingPermission || window.Notification?.permission === 'denied' || window.Notification?.permission === 'granted';
  }
  async function requestBrowserPermission() {
    if (typeof window.Notification !== 'function' || pendingPermission) return;
    const expectedOwner = owner, expectedGeneration = generation; pendingPermission = true; permissionStatus('正在等待浏览器授权…');
    try {
      await window.Notification.requestPermission();
      if (owner !== expectedOwner || generation !== expectedGeneration) return;
      permissionStatus();
    } catch { if (owner === expectedOwner) permissionStatus('无法请求浏览器通知权限，请检查浏览器设置。'); }
    finally { if (owner === expectedOwner && generation === expectedGeneration) { pendingPermission = false; permissionStatus(); } }
  }
  function renderNotifications() {
    if (!mounted) return;
    const unread = notificationItems.filter(item => !item.is_read).length;
    const badge = $('#notification-unread'); if (badge) { badge.textContent = String(unread); badge.hidden = !unread; }
    $('#notification-status').textContent = !user ? '登录后查看你有权限访问的订单与安全通知。' : notificationError || (notificationBusy ? '正在读取通知…' : `${unread} 条未读 · ${preferences.notifications_in_app ? '站内提示已开启' : '站内提示已关闭'}${isQuietTime() ? ' · 当前免打扰' : ''}`);
    $('#notification-read-all').disabled = !user || !unread || notificationBusy;
    $('#notification-list').innerHTML = notificationItems.length ? notificationItems.map(item => `<article class="notification-item ${item.is_read ? 'is-read' : ''}"><div><h3>${esc(item.title)}${item.critical ? '<span class="notification-critical">重要</span>' : ''}</h3><p>${esc(item.body)}</p><time>${esc(formatDate(item.created_at))} · ${esc({order:'订单',inventory:'库存',security:'安全'}[item.kind] || item.kind)}</time></div>${!item.is_read ? `<button type="button" data-notification-read="${esc(item.id)}">标为已读</button>` : '<span class="personal-note">已读</span>'}</article>`).join('') : '<p class="personal-note">当前没有通知记录。</p>';
  }
  async function pollNotifications() {
    if (!user || !adapter.api) { renderNotifications(); return false; }
    const expectedOwner = owner, expectedGeneration = generation, sequence = ++requestSequence;
    const firstLoad = !notificationsLoaded; notificationBusy = true; renderNotifications();
    try {
      const data = await adapter.api(`/notifications?stock_threshold=${preferences.stock_threshold}&order_min_total=${preferences.order_min_total}&limit=100`);
      if (expectedOwner !== owner || expectedGeneration !== generation || sequence !== requestSequence) return false;
      if (!Array.isArray(data.items)) throw new Error('通知响应格式不正确');
      channelInfo = data.channels || {};
      const items = data.items.filter(item => item && typeof item.id === 'string' && ['order','inventory','security'].includes(item.kind)).slice(0,100).map(item => ({...item,is_read:item.is_read === true || readIds.has(item.id)}));
      for (const item of items) {
        const fresh = !seen.has(item.id); seen.add(item.id);
        if (item.is_read) readIds.add(item.id);
        if (!fresh || (firstLoad && !(item.kind === 'security' && item.critical === true)) || !shouldNotify(item)) continue;
        if (preferences.notifications_in_app && channelInfo.in_app !== false) adapter.toast?.(item.title + '：' + item.body);
        if (preferences.notifications_browser && channelInfo.browser !== false && typeof window.Notification === 'function' && window.Notification.permission === 'granted') {
          try { new window.Notification(String(item.title),{body:String(item.body),tag:owner + ':' + item.id}); } catch {}
        }
      }
      notificationItems = items; notificationsLoaded = true; notificationError = ''; saveNotificationStorage();
      return true;
    } catch (error) {
      if (expectedOwner === owner && expectedGeneration === generation && sequence === requestSequence) notificationError = '通知暂时不可用，请重试：' + String(error.message || error);
      return false;
    } finally { if (expectedOwner === owner && expectedGeneration === generation && sequence === requestSequence) { notificationBusy = false; renderNotifications(); } }
  }
  async function markRead(ids) {
    if (!user || !adapter.api) return false;
    const allowed = new Set(notificationItems.map(item => item.id));
    const values = [...new Set(ids)].filter(id => typeof id === 'string' && allowed.has(id));
    if (!values.length) return false;
    const expectedOwner = owner, expectedGeneration = generation;
    try {
      const result = await adapter.api('/notifications/read',{method:'POST',body:JSON.stringify({ids:values})});
      if (owner !== expectedOwner || generation !== expectedGeneration) return false;
      for (const id of result.read_ids || []) { if (values.includes(id)) readIds.add(id); }
      notificationItems = notificationItems.map(item => ({...item,is_read:item.is_read || readIds.has(item.id)}));
      notificationError = ''; saveNotificationStorage(); renderNotifications(); return true;
    } catch (error) { if (owner === expectedOwner && generation === expectedGeneration) { notificationError = '标记已读失败，请重试：' + String(error.message || error); renderNotifications(); } return false; }
  }
  async function openNotifications() {
    if (!mounted) return; adapter.sync?.();
    for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
    $('#notification-center').showModal(); renderNotifications(); await pollNotifications();
  }
  function configure(options = {}) {
    adapter = options;
    if (!mounted && typeof document !== 'undefined' && typeof document.body?.insertAdjacentHTML === 'function') {
      document.body.insertAdjacentHTML('beforeend',dialogHTML()); mounted = true;
      if (document.body.prepend) document.body.prepend($('#personal-currency-notice'));
      const container = $(options.controls || '.header-actions');
      container?.insertAdjacentHTML('afterbegin','<button id="personal-settings-button" class="personal-toolbar-button" type="button" aria-haspopup="dialog" aria-controls="personal-settings-dialog">个人设置</button><button id="notification-button" class="personal-toolbar-button" type="button" aria-haspopup="dialog" aria-controls="notification-center">通知 <span id="notification-unread" hidden>0</span></button>');
      $('#personal-settings-button')?.addEventListener('click',openSettings); $('#notification-button')?.addEventListener('click',openNotifications);
      $('#personal-preferences-form').addEventListener('submit',saveForm); $('#personal-preferences-reset').addEventListener('click',resetForm);
      $('#personal-preferences-form').addEventListener('input',() => { renderPreview(); $('#personal-preferences-status').textContent = formDirty() ? '有尚未保存的个人偏好。' : ''; });
      $('#personal-browser-permission').addEventListener('click',requestBrowserPermission);
      $('#notification-refresh').addEventListener('click',pollNotifications); $('#notification-read-all').addEventListener('click',() => markRead(notificationItems.filter(item => !item.is_read).map(item => item.id)));
      $('#notification-list').addEventListener('click',event => { const button = event.target.closest('[data-notification-read]'); if (button) markRead([button.dataset.notificationRead]); });
      document.querySelectorAll('[data-personal-close]').forEach(button => button.addEventListener('click',() => $('#' + button.dataset.personalClose).close()));
      for (const id of ['personal-settings-dialog','notification-center']) $('#' + id).addEventListener('close',() => { if (!document.querySelector('dialog[open]')) document.body.style.overflow = ''; });
      document.addEventListener('keydown',event => { const action = shortcutAction(event); if (!action || document.querySelector('dialog[open]')) return; event.preventDefault(); if (action === 'settings') openSettings(); else if (action === 'notifications') openNotifications(); else Promise.resolve(adapter.action?.(action)).catch(error => adapter.toast?.(String(error.message || error))); });
      window.addEventListener('storage',event => {
        if (event.key !== owner && event.key !== null) return;
        transientOwners.delete(owner);
        const value = readOverrides(); overrides = value; preferences = effective(value,globals); applyAppearance();
        Promise.resolve(adapter.changed?.(clone(value))).catch(() => {});
        if ($('#personal-settings-dialog')?.open) { if (!formDirty()) fillForm(); else $('#personal-preferences-status').textContent = '另一页面更新了偏好；保存将采用当前表单。'; }
      });
      if (interval === null) interval = setInterval(() => { if (!document.hidden) pollNotifications(); },30000);
      loadNotificationStorage(); fillForm(); applyAppearance(); renderNotifications();
    }
    return get();
  }
  window.MallPreferences = {defaults:clone(DEFAULTS),normalizeOverrides,effective,ownerKey,readOverrides,rememberOverrides,setContext,configure,get,
    formatNumber,formatAmount,formatMoney,formatDate,convertWeight,formatWeight,weightParameter,isQuietTime,shouldNotify,shortcutAction,
    openSettings,openNotifications,pollNotifications,markRead,requestBrowserPermission,
    notificationSnapshot:() => ({owner,items:notificationItems.map(item => ({...item})),loaded:notificationsLoaded,error:notificationError})};
})();
