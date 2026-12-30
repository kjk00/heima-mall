"use strict";

const paths = {
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
  user: '<circle cx="12" cy="8" r="3.5"/><path d="M5 21v-2a7 7 0 0 1 14 0v2"/>',
  settings: '<path d="M3 7h7m4 0h7M3 17h11m4 0h3"/><circle cx="12" cy="7" r="2"/><circle cx="16" cy="17" r="2"/>',
  bag: '<path d="M5 7h14l1 14H4L5 7Z"/><path d="M8 8V6a4 4 0 0 1 8 0v2"/>',
  'arrow-right': '<path d="M4 12h16m-6-6 6 6-6 6"/>',
  'arrow-up-right': '<path d="M6 18 18 6M6 6h12v12"/>',
  'check-circle': '<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>',
  shield: '<path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Z"/><path d="m8 12 3 3 5-6"/>',
  truck: '<path d="M2 5h12v12H2V5Zm12 4h4l4 5v3h-8"/><circle cx="6" cy="18" r="2"/><circle cx="18" cy="18" r="2"/>',
  package: '<path d="m12 3 9 5v9l-9 5-9-5V8l9-5ZM3 8l9 5 9-5M12 13v9M7.5 5.5l9 5"/>',
  heart: '<path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1.1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21l8.8-8.6a5.5 5.5 0 0 0 0-7.8Z"/>',
  x: '<path d="m6 6 12 12M6 18 18 6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  trash: '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/>',
  sparkles: '<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5L12 3Z"/>',
};
const icon = name => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${paths[name] || paths.bag}</svg>`;
const $ = selector => document.querySelector(selector);
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, character => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[character]));
const money = cents => window.MallPreferences ? window.MallPreferences.formatAmount(cents) : (cents / 100).toLocaleString(typeof state !== 'undefined' && state?.systemSettings?.language === 'en-US' ? 'en-US' : 'zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
const price = cents => Number.isInteger(cents / 100) ? (window.MallPreferences ? window.MallPreferences.formatNumber(cents / 100) : String(cents / 100)) : money(cents);
const image = (product, size = 'thumb') => {
  const value = product.image || '';
  if (/^\/media\/[a-f0-9]{64}\.(png|jpg|webp)$/.test(value)) return value + (size === 'original' ? '' : '?size=' + size);
  return '/static/images/' + encodeURIComponent(value) + (/\.(png|jpg|webp)$/.test(value) ? '' : '.svg');
};
const PRODUCT_PAGE_SIZE = 24;
const DEFAULT_SYSTEM_SETTINGS = Object.freeze({
  site_name: '黑马商城', announcement: '给日常多一点灵感',
  catalog_page_size: PRODUCT_PAGE_SIZE, footer_text: '学习演示项目 · 商品与支付仅用于演示',
  language: 'zh-CN',
});
const state = {user: null, cart: {items: [], count: 0, subtotal: 0, shipping_fee: 0, total: 0}, products: [], category: '', q: '', sort: 'recommended', page: 1, authMode: 'login', pendingAdd: null, afterAuth: null, ordersPage: 1, checkoutKey: null,checkoutStoreId:null,storeId:null};
state.systemSettings = {...DEFAULT_SYSTEM_SETTINGS};
state.globalSystemSettings = {...DEFAULT_SYSTEM_SETTINGS};
state.pagePreferences = {};
let pagePreferencesOwner = null;
let pagePreferencesDraftOwner = null;
let pagePreferencesSnapshot = '';
const pagePreferencesMemory = new Map();
const siteName = () => state.systemSettings.site_name;
const language = () => state.systemSettings.language === 'en-US' ? 'en-US' : 'zh-CN';
const storefrontTranslations = {
  '[data-nav="home"]':['首页精选','Featured'], '[data-nav="new"]':['新品上架','New arrivals'],
  '[data-nav="popular"]':['人气榜单','Popular'], '[data-nav="lifestyle"]':['生活灵感','Lifestyle'],
  '[data-nav="discount"]':['折扣专区','Deals'], '[data-feature="coupons"]':['领券中心','Coupons'],
  '.nav-note':['用心挑选每一件好物','Thoughtfully picked for everyday'],
  '.announcement-right':['精选好物 · 认真生活','Good things · Better days'],
  '.announcement-offer':['各店满额包邮 ','Free shipping at participating stores '],
  '#explore-button':['探索精选好物 ','Explore featured items '], '.hero-footnote':['为你的日常，认真挑选','Thoughtfully picked for your day'],
  '.benefits>div:nth-child(1)':['精选品质','Curated quality'], '.benefits>div:nth-child(2)':['满额包邮','Free shipping'],
  '.benefits>div:nth-child(3)':['丰富品类','Many categories'], '.benefits>div:nth-child(4)':['用心服务','Careful service'],
  '.catalog-number':['件精选好物','featured items'],
  '.sort-control:nth-of-type(1)':['店铺 ','Store '], '.sort-control:nth-of-type(2)':['排序 ','Sort '],
  '#footer-store-login-link':['店铺管理登录','Store admin login'], '#footer-super-login-link':['超级管理员登录','Super admin login'],
  '#footer-admin-link':['管理后台 ↗','Admin ↗'], 'footer .footer-main>p':['让好物走进日常，让生活多一点喜欢。','Bring good things into everyday life.'],
  'footer .footer-main>span':['一个认真选好物的地方','A thoughtful place to shop'],
  '#cart-dialog-title':['我的购物车 ','My cart '],
  '#checkout-dialog-title':['确认你的订单','Confirm your order'], '#orders-dialog-title':['我的订单','My orders'],
  '#my-orders':['查看我的订单 ','View my orders '], '#logout-button':['退出登录','Sign out'],
  '#product-page .page-breadcrumb button':['返回商品列表','Back to products'],
  '#account-dialog #my-orders':['查看我的订单 ','View my orders '],
  '#account-dialog #logout-button':['退出登录','Sign out'],
  '#account-dialog .account-tools [data-feature="support"]':['店铺客服','Store support'],
  '#account-dialog .account-tools [data-feature="addresses"]':['地址管理','Addresses'],
  '#account-dialog .account-tools [data-feature="coupons"]':['我的优惠券','My coupons'],
  '#account-dialog .account-tools [data-feature="history"]':['浏览历史','Browsing history'],
  '#account-dialog .account-tools [data-feature="settings"]':['账号设置','Account settings'],
  '#checkout-form>label:nth-of-type(1)':['已保存的地址','Saved address'],
  '#checkout-form .form-row label:nth-of-type(1)':['收货人','Recipient'],
  '#checkout-form .form-row label:nth-of-type(2)':['联系电话','Phone'],
  '#checkout-form>label:nth-of-type(3)':['详细地址','Address'],
  '#checkout-form>label:nth-of-type(4)':['使用优惠券','Coupon'],
  '#checkout-form [type=submit]':['提交订单 ','Place order '],
  '#auth-form label:nth-of-type(1)':['你的昵称','Your name'],
  '#auth-form label:nth-of-type(2)':['手机号','Phone'],
  '#auth-form #password-field':['密码','Password'],
  '#auth-form #sms-code-field':['短信验证码','SMS code'],
  '#auth-form #captcha-field':['图形验证码','Security code'],
  '#address-form label:nth-of-type(1)':['收货人','Recipient'],
  '#address-form label:nth-of-type(2)':['联系电话','Phone'],
  '#address-form label:nth-of-type(3)':['详细地址','Address'],
  '#address-form label:nth-of-type(4)':['标签','Label'],
  '#address-form [type=submit]':['保存地址','Save address'],
  '#support-title':['店铺客服','Store support'],
  '#support-dialog>p.muted':['选择商品所属店铺，在对应会话中咨询。','Choose a store to contact its support team.'],
  '#support-dialog>label':['咨询店铺','Contact store'],
  '#support-form>label':['你的消息','Your message'],
  '#support-form [type=submit]':['发送消息','Send message'],
  '#refund-title':['申请退款','Request a refund'],
  '#refund-form>label':['退款原因','Reason for refund'],
  '#refund-form [type=submit]':['提交退款申请','Submit refund request'],
};
const storefrontHtmlTranslations = {
  '#hero-title':['好物，<br>恰好适合你<span>。</span>','Good things,<br>just right for you<span>.</span>'],
  '.hero-copy>p':['不必追赶生活，找到自己的节奏。<br>从一件喜欢的好物，开启更好的日常。','Find your own rhythm.<br>Start with one thing you love.'],
  '.collection-banner h3':['生活的小确幸，藏在日常里。','Little joys are part of everyday life.'],
  '.collection-banner p':['一杯咖啡，一盏暖灯，一个属于自己的舒服角落。','A cup of coffee, a warm light, a corner of your own.'],
  '.benefits>div:nth-child(1)>span:last-child':['精选品质<small>认真挑选，安心入手</small>','Curated quality<small>Thoughtfully selected</small>'],
  '.benefits>div:nth-child(2)>span:last-child':['满额包邮<small>配送规则详见店铺</small>','Free shipping<small>See each store for details</small>'],
  '.benefits>div:nth-child(3)>span:last-child':['丰富品类<small>一站找到生活所需</small>','Many categories<small>Find what you need in one place</small>'],
  '.benefits>div:nth-child(4)>span:last-child':['用心服务<small>让每次选购都更舒心</small>','Careful service<small>A comfortable shopping experience</small>'],
};
const languageText = key => ({
  'zh-CN': {login:'登录 / 注册', cart:'购物车', search:'搜索', language:'中文'},
  'en-US': {login:'Sign in / Register', cart:'Cart', search:'Search', language:'EN'},
}[language()]?.[key] || key);
function setDirectText(element, text) {
  const node = Array.from(element.childNodes || []).find(child => child.nodeType === 3 && child.nodeValue.trim());
  if (node) {
    if (element.dataset.i18nText === undefined) element.dataset.i18nText = node.nodeValue;
    node.nodeValue = language() === 'en-US' ? text[1] : element.dataset.i18nText;
  } else if (!element.children?.length) {
    if (element.dataset.i18nText === undefined) element.dataset.i18nText = element.textContent;
    element.textContent = language() === 'en-US' ? text[1] : element.dataset.i18nText;
  }
}
function applyCatalogLanguageUI() {
  const title = $('#catalog-title');
  if (state.storeId) {
    title.innerHTML = language() === 'en-US' ? 'Store products' : '店内商品';
    return;
  }
  if (title.dataset.i18nZh === undefined) title.dataset.i18nZh = title.innerHTML;
  title.innerHTML = language() === 'en-US'
    ? 'Find something you love<span>Something new every day</span>' : title.dataset.i18nZh;
}
function applyLanguageUI() {
  const locale = language(); document.documentElement.lang = locale;
  const indicator = $('#language-indicator'); if (indicator) { indicator.textContent = languageText('language'); indicator.title = locale; }
  for (const [selector, text] of Object.entries(storefrontTranslations)) document.querySelectorAll(selector).forEach(element => setDirectText(element, text));
  for (const [selector, text] of Object.entries(storefrontHtmlTranslations)) document.querySelectorAll(selector).forEach(element => {
    if (!element.dataset.i18nZh) element.dataset.i18nZh = element.innerHTML;
    element.innerHTML = locale === 'en-US' ? text[1] : element.dataset.i18nZh;
  });
  document.querySelectorAll('[data-i18n="tagline"]').forEach(element => setDirectText(element, storefrontTranslations['.announcement-right']));
  const searchButton = document.querySelector('#search-form button[type=submit]'); if (searchButton) searchButton.textContent = languageText('search');
  const cartText = document.querySelector('.cart-text'); if (cartText) cartText.textContent = languageText('cart');
  const search = $('#search-input'); if (search) { search.placeholder = locale === 'en-US' ? 'Search products or stores' : '搜索商品或店铺'; search.setAttribute('aria-label', search.placeholder); }
  document.querySelectorAll('#sort-select option').forEach(option => {
    const english = {recommended:'Recommended',newest:'Newest',popular:'Popular','price_asc':'Price: low to high','price_desc':'Price: high to low'}[option.value];
    if (!option.dataset.i18nOriginal) option.dataset.i18nOriginal = option.textContent;
    option.textContent = locale === 'en-US' ? english : option.dataset.i18nOriginal;
  });
  document.querySelectorAll('#category-tabs [data-category=""]').forEach(element => { element.textContent = locale === 'en-US' ? 'All items' : '全部好物'; });
  document.querySelectorAll('#search-suggestions').forEach(element => element.setAttribute('aria-label', locale === 'en-US' ? 'Recent searches and product or store recommendations' : '最近搜索与商品店铺推荐'));
  const photoSearch = $('#photo-search-open'); if (photoSearch) { const label = locale === 'en-US' ? 'Search products by photo' : '图片搜索商品'; photoSearch.setAttribute('aria-label', label); photoSearch.title = label; }
  updateAuthLanguageUI();
  applyCatalogLanguageUI();
}
window.mallApplyLanguageUI = applyLanguageUI;
window.mallApplyCatalogLanguageUI = applyCatalogLanguageUI;
let systemSettingsRequest = 0;
let productRequest = 0;
let toastTimer;
let syncingStorefront = false;
let heroProductId = 1;
let heroRotationInterval = null;
let heroProducts = [];
const shopChannel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('heima-mall') : null;
const publishShopChange = resource => shopChannel?.postMessage({resource});

function mountIcons(root = document) {
  root.querySelectorAll('[data-icon]').forEach(element => { element.innerHTML = icon(element.dataset.icon); });
}

function toast(message) {
  const element = $('#toast');
  element.textContent = message;
  clearTimeout(toastTimer);
  if (!element.matches(':popover-open')) element.showPopover();
  requestAnimationFrame(() => element.classList.add('visible'));
  toastTimer = setTimeout(() => { element.classList.remove('visible'); setTimeout(() => { if (element.matches(':popover-open')) element.hidePopover(); }, 200); }, 3200);
}

function showDialog(id) {
  const dialog = document.getElementById(id);
  if (!dialog.open) dialog.showModal();
  document.body.style.overflow = 'hidden';
}

function closeDialog(id) { document.getElementById(id).close(); }

let authRefreshPromise = null;
async function api(path, options = {}, retryAuth = true) {
  const identity = state.user;
  const {response,data} = await window.MallRequest.json(`/api${path}`, {
    ...options,
    credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'X-Requested-With': 'HeimaMall', ...options.headers},
  });
  if (response.status === 401 && state.user === identity && retryAuth && state.authOptions?.jwt &&
      (path === '/auth/me' || !path.startsWith('/auth/'))) {
    if (!authRefreshPromise) {
      authRefreshPromise = window.MallRequest.json('/api/auth/refresh', {
        method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-Requested-With': 'HeimaMall'}, body: '{}',
      }).then(result => result.response.ok, () => false).finally(() => { authRefreshPromise = null; });
    }
    if (await authRefreshPromise && state.user === identity) return api(path, options, false);
  }
  if (!response.ok) {
    let message = data.detail;
    if (Array.isArray(message)) message = '请检查输入：手机号需为 11 位，密码至少 8 位，地址至少 5 个字符。';
    const error = new Error(message || '操作失败，请稍后重试');
    window.MallRequest.markHttpError(error,response,options);
    if (state.user === identity && (response.status === 401 || (response.status === 403 && String(message).includes('账号已停用'))) && path !== '/auth/login') {
      resetBuyer(null);
    }
    throw error;
  }
  return data;
}

function pagePreferencesStorageKey() {
  const id = state.user?.id;
  return 'heima-mall:page-preferences:v1:' + (Number.isSafeInteger(id) && id > 0 ? 'user:' + id : 'guest');
}

function readPagePreferences(key) {
  if (window.MallPreferences) {
    const saved = window.MallPreferences.readOverrides(key);
    pagePreferencesMemory.set(key,saved);
    return {...saved};
  }
  if (pagePreferencesMemory.has(key)) return {...pagePreferencesMemory.get(key)};
  const preferences = {};
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (saved && typeof saved === 'object' && !Array.isArray(saved)) {
      if (['zh-CN', 'en-US'].includes(saved.language)) preferences.language = saved.language;
      if ([12, 24, 36, 48].includes(saved.catalog_page_size)) preferences.catalog_page_size = saved.catalog_page_size;
    }
  } catch {}
  pagePreferencesMemory.set(key, preferences);
  return {...preferences};
}

function syncPagePreferences() {
  const key = pagePreferencesStorageKey();
  if (key === pagePreferencesOwner) return false;
  pagePreferencesOwner = key;
  state.pagePreferences = readPagePreferences(key);
  pagePreferencesDraftOwner = null;
  pagePreferencesSnapshot = '';
  $('#page-settings-preference-status').textContent = '';
  return true;
}

function applyEffectiveSystemSettings() {
  const previous = state.systemSettings;
  const settings = {...state.globalSystemSettings, ...state.pagePreferences};
  state.systemSettings = settings;
  window.MallPreferences?.setContext(state.user,state.globalSystemSettings,state.pagePreferences);
  applyLanguageUI();
  $('#account-label').textContent = state.user ? state.user.name : languageText('login');
  document.querySelectorAll('[data-system-site-name]').forEach(element => {
    element.textContent = settings.site_name;
    element.title = settings.site_name;
  });
  document.querySelectorAll('[data-system-announcement]').forEach(element => {
    element.textContent = settings.announcement;
    element.hidden = !settings.announcement;
  });
  document.querySelectorAll('[data-system-footer]').forEach(element => {
    element.textContent = settings.footer_text;
    element.hidden = !settings.footer_text;
  });
  document.querySelectorAll('[data-system-brand]').forEach(element => { element.setAttribute('aria-label', settings.site_name + '首页'); });
  if (document.title.endsWith(' · ' + previous.site_name)) {
    document.title = document.title.slice(0, -previous.site_name.length) + settings.site_name;
  } else if (document.title.startsWith(previous.site_name)) {
    document.title = settings.site_name + document.title.slice(previous.site_name.length);
  }
  const pageSizeChanged = previous.catalog_page_size !== settings.catalog_page_size;
  if (pageSizeChanged) { state.page = 1; ++productRequest; }
  if ($('#page-settings-dialog')?.open) renderPageSettings();
  return pageSizeChanged;
}

async function refreshPreferenceCatalog(pageSizeChanged) {
  if (pageSizeChanged && !window.mallPages?.isProduct()) await loadProducts();
}

async function loadSystemSettings() {
  const requestId = ++systemSettingsRequest;
  let loaded = false;
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), 3000) : null;
  try {
    const settings = await api('/system/settings', controller ? {signal: controller.signal} : {});
    if (requestId !== systemSettingsRequest) return false;
    if (typeof settings.site_name !== 'string' || !settings.site_name.trim() ||
        typeof settings.announcement !== 'string' || typeof settings.footer_text !== 'string' ||
        ![12, 24, 36, 48].includes(settings.catalog_page_size) ||
        (settings.language !== undefined && !['zh-CN', 'en-US'].includes(settings.language))) return false;
    state.globalSystemSettings = {
      site_name: settings.site_name, announcement: settings.announcement,
      catalog_page_size: settings.catalog_page_size, footer_text: settings.footer_text,
      language: settings.language === undefined ? 'zh-CN' : settings.language,
    };
    syncPagePreferences();
    applyEffectiveSystemSettings();
    loaded = true;
    return true;
  } catch {
    // Keep the last known settings (or defaults) if this optional read fails.
    return false;
  } finally {
    if (timer !== null) clearTimeout(timer);
    if (requestId === systemSettingsRequest && $('#page-settings-dialog')?.open) finishPageSettingsLoad(loaded);
  }
}

function friendlyError(error) { return error instanceof TypeError ? '连接失败，请检查网络后重试' : error.message; }

function applyCatalogAvailability(result) {
  const fallback = result?._fallback;
  state.catalogReadOnly = Boolean(fallback?.read_only || result?.read_only);
  const notice = $('#catalog-snapshot-notice');
  if (notice) {
    notice.hidden = !state.catalogReadOnly;
    notice.textContent = state.catalogReadOnly
      ? `当前为只读快照${fallback?.snapshot_at ? '（' + fallback.snapshot_at + '）' : ''}，暂不可加购或结算。价格库存请在服务恢复后确认。` : '';
  }
  renderCart();
  if ($('#checkout-dialog').open) window.mallFeatures?.checkoutCartChanged();
}

let buyerSession = {ownerId: null, read: 0};
function resetBuyer(user) {
  state.user = user;
  for (const id of ['cart-dialog','checkout-dialog','orders-dialog','account-dialog']) closeDialog(id);
  window.mallFeatures?.reset();
  state.ordersPage = 1;
  $('#orders-list').innerHTML = '';
  $('#orders-pagination').innerHTML = '';
  $('#checkout-form').reset();
  state.checkoutStoreId = null;
  state.checkoutRevision = null;
  applyCart({items: [], groups: [], count: 0, subtotal: 0, shipping_fee: 0, total: 0});
}
function renderCheckoutIntent(message = '') {
  const notice = $('#pending-checkout-notice');
  if (!notice) return;
  notice.hidden = !state.user || !(state.checkoutIntent || state.checkoutIntentError);
  $('#pending-checkout-message').textContent = message || state.checkoutIntentError || '你有一笔结果待确认的订单。请先查询，避免重复下单；重试时将使用原订单标识。';
  $('#pending-checkout-query').disabled = !state.checkoutIntent;
}
function syncBuyerSession() {
  const ownerId = state.user?.id || null;
  if (ownerId === buyerSession.ownerId) return;
  buyerSession = {ownerId, read: 0};
  state.checkoutSubmitting = false;
  state.checkoutIntent = null; state.checkoutIntentError = ''; state.checkoutKey = null;
  try { state.checkoutIntent = window.MallCheckoutIntent?.read(ownerId) || null; }
  catch (error) { state.checkoutIntentError = error.message || '无法读取待确认订单，请检查本地存储后再结算。'; }
  if (state.checkoutIntent) state.checkoutKey = state.checkoutIntent.key;
  renderCheckoutIntent();
  if (state.checkoutIntent) Promise.resolve().then(() => recoverPendingCheckout());
}
function checkoutPayloadChanged() {
  if (!state.checkoutIntent) state.checkoutKey = null;
  else {
    state.checkoutKey = state.checkoutIntent.key;
    if ($('#checkout-dialog').open) $('#checkout-error').textContent = '待确认订单的信息已变化，请先查询原订单。重试须保持原商品及收货信息，原订单标识将保留。';
  }
}
function acceptCreatedOrder(order, intent, submittedCart = null) {
  const session = buyerSession;
  if (state.user?.id !== intent.userId || state.checkoutIntent?.key !== intent.key) return;
  if (!order || typeof order.id !== 'string' || !Array.isArray(order.items) || order.store_id !== intent.storeId) {
    const error = new Error('订单响应异常，结果待确认，请先查询原订单。'); error.resultUnknown = true; throw error;
  }
  const status = order.is_expired ? 'expired' : order.status;
  let message = status === 'paid' ? '订单已支付' : '订单' + (statusLabel[status] || '已确认');
  if (status === 'pending' && submittedCart) message = '订单已创建，待支付，点击「演示支付」完成体验';
  try { window.MallCheckoutIntent.clear(intent.userId,intent.key); }
  catch { message += '，本地恢复记录清理失败，再次查询只会返回同一订单。'; }
  state.checkoutIntent = null; state.checkoutKey = null; renderCheckoutIntent();
  publishShopChange('orders'); publishShopChange('products');
  closeDialog('checkout-dialog'); state.ordersPage = 1;
  // A recovered order may predate new purchases from the same store.
  if (submittedCart?.groups && submittedCart === state.cart && status === 'pending') {
    const groups = submittedCart.groups.filter(group => group.store_id !== order.store_id);
    const sum = field => groups.reduce((total, group) => total + group[field], 0);
    applyCart({groups, items: groups.flatMap(group => group.items), count: sum('count'),
      subtotal: sum('subtotal'), shipping_fee: sum('shipping_fee'), total: sum('total')});
  }
  $('#orders-list').innerHTML = renderOrder(order); $('#orders-pagination').hidden = true; showDialog('orders-dialog');
  toast(message);
  function reportFailure(resource, error) {
    if (session === buyerSession) toast(message + '，' + resource + '刷新失败：' + friendlyError(error));
  }
  refreshCart().catch(error => reportFailure('购物车', error));
  loadOrders().catch(error => reportFailure('列表', error));
  loadProducts().catch(error => reportFailure('商品', error));
}
async function recoverPendingCheckout() {
  const intent = state.checkoutIntent;
  if (!intent || state.user?.id !== intent.userId) return;
  const session = buyerSession;
  if (session.recovery?.key === intent.key) return session.recovery.promise;
  const isCurrent = () => session === buyerSession && state.checkoutIntent?.key === intent.key;
  const pending = {key:intent.key};
  pending.promise = (async () => {
    renderCheckoutIntent('正在查询待确认订单…');
    try {
      const order = await api('/orders/by-idempotency/' + encodeURIComponent(intent.key));
      if (!isCurrent()) return;
      acceptCreatedOrder(order,intent);
      return order;
    } catch (error) {
      if (!isCurrent()) return;
      renderCheckoutIntent(error.status === 404
        ? '尚未查到原订单，原请求仍可能正在处理。请稍后再查询；如需重试，须用原信息和原订单标识提交，勿另建订单。'
        : '订单结果仍待确认：' + friendlyError(error));
    } finally { if (session.recovery === pending) session.recovery = null; }
  })();
  session.recovery = pending; return pending.promise;
}

function updatePageSettingsPermissions() {
  const link = $('#page-settings-admin-link');
  if (link) link.hidden = !(state.user?.role === 'admin' && state.user?.is_active && state.user?.is_super_admin);
}

function pagePreferencesDraft() {
  return {language: $('#page-settings-language-select').value,
    catalog_page_size: Number($('#page-settings-page-size-select').value)};
}

function pagePreferencesAreDirty() {
  return pagePreferencesDraftOwner === pagePreferencesOwner
    && JSON.stringify(pagePreferencesDraft()) !== pagePreferencesSnapshot;
}

function setPagePreferencesEnabled(enabled) {
  for (const selector of ['#page-settings-language-select', '#page-settings-page-size-select',
    '#page-settings-save-preferences', '#page-settings-reset-preferences']) $(selector).disabled = !enabled;
}

function renderPageSettings({resetPreferences = false} = {}) {
  const settings = state.systemSettings;
  $('#page-settings-site-name').textContent = settings.site_name;
  $('#page-settings-announcement').textContent = settings.announcement || '未设置（公告已隐藏）';
  $('#page-settings-footer-text').textContent = settings.footer_text || '未设置（页脚说明已隐藏）';
  if (resetPreferences || !pagePreferencesAreDirty()) {
    $('#page-settings-page-size-select').value = String(settings.catalog_page_size);
    $('#page-settings-language-select').value = settings.language;
    pagePreferencesDraftOwner = pagePreferencesOwner;
    pagePreferencesSnapshot = JSON.stringify(pagePreferencesDraft());
  }
  updatePageSettingsPermissions();
}

function finishPageSettingsLoad(loaded) {
  const dialog = $('#page-settings-dialog');
  dialog.removeAttribute('aria-busy');
  $('#page-settings-retry').disabled = false;
  if (loaded) {
    renderPageSettings();
    setPagePreferencesEnabled(true);
    $('#page-settings-error').textContent = '';
    $('#page-settings-error').hidden = true;
    $('#page-settings-retry').hidden = true;
    $('#page-settings-values').hidden = false;
    $('#page-settings-status').textContent = '可保存个人语言和每页数量，其余信息为全站公开设置。';
  } else {
    setPagePreferencesEnabled(false);
    $('#page-settings-values').hidden = true;
    $('#page-settings-status').textContent = '';
    $('#page-settings-error').textContent = '页面设置加载失败，请重新加载后重试。';
    $('#page-settings-error').hidden = false;
    $('#page-settings-retry').hidden = false;
  }
  updatePageSettingsPermissions();
}

async function loadPageSettings() {
  const pageSize = state.systemSettings.catalog_page_size;
  updatePageSettingsPermissions();
  setPagePreferencesEnabled(false);
  $('#page-settings-dialog').setAttribute('aria-busy', 'true');
  $('#page-settings-values').hidden = true;
  $('#page-settings-error').hidden = true;
  $('#page-settings-error').textContent = '';
  $('#page-settings-retry').hidden = true;
  $('#page-settings-retry').disabled = true;
  $('#page-settings-status').textContent = '正在加载全站公开设置…';
  const loaded = await loadSystemSettings();
  await refreshPreferenceCatalog(loaded && pageSize !== state.systemSettings.catalog_page_size);
}

async function openPageSettings() {
  const changedOwner = syncPagePreferences();
  const pageSizeChanged = changedOwner && applyEffectiveSystemSettings();
  renderPageSettings({resetPreferences: true});
  $('#page-settings-preference-status').textContent = '';
  updatePageSettingsPermissions();
  showDialog('page-settings-dialog');
  await Promise.all([loadPageSettings(), refreshPreferenceCatalog(pageSizeChanged)]);
}

function updatePagePreferencesDraftStatus() {
  $('#page-settings-preference-status').textContent = pagePreferencesAreDirty()
    ? '有尚未保存的个人偏好，点击“保存个人偏好”后生效。' : '';
}

async function savePagePreferences(event) {
  event.preventDefault();
  if ($('#page-settings-save-preferences').disabled) return;
  if (syncPagePreferences()) {
    const changed = applyEffectiveSystemSettings();
    renderPageSettings({resetPreferences: true});
    $('#page-settings-preference-status').textContent = '账号已切换，请重新选择当前账号的个人偏好。';
    await refreshPreferenceCatalog(changed);
    return;
  }
  const preferences = {...(window.MallPreferences ? window.MallPreferences.readOverrides(pagePreferencesOwner) : {}),...pagePreferencesDraft()};
  if (!['zh-CN', 'en-US'].includes(preferences.language) || ![12, 24, 36, 48].includes(preferences.catalog_page_size)) {
    $('#page-settings-preference-status').textContent = '请选择支持的界面语言和每页商品数量。';
    return;
  }
  let persisted = true;
  try { localStorage.setItem(pagePreferencesOwner, JSON.stringify(preferences)); } catch { persisted = false; }
  window.MallPreferences?.rememberOverrides(pagePreferencesOwner,preferences,persisted);
  pagePreferencesMemory.set(pagePreferencesOwner, {...preferences});
  state.pagePreferences = {...preferences};
  const changed = applyEffectiveSystemSettings();
  renderPageSettings({resetPreferences: true});
  $('#page-settings-preference-status').textContent = persisted
    ? '个人偏好已保存，仅影响当前账号在此浏览器的显示。'
    : '个人偏好已应用于本次页面，但浏览器存储不可用，无法持久保存，刷新后可能丢失。';
  await refreshPreferenceCatalog(changed);
}

async function resetPagePreferences() {
  if ($('#page-settings-reset-preferences').disabled) return;
  syncPagePreferences();
  const remaining = window.MallPreferences ? window.MallPreferences.readOverrides(pagePreferencesOwner) : {};
  delete remaining.language; delete remaining.catalog_page_size;
  let persisted = true;
  try { if (Object.keys(remaining).length) localStorage.setItem(pagePreferencesOwner,JSON.stringify(remaining)); else localStorage.removeItem(pagePreferencesOwner); } catch { persisted = false; }
  window.MallPreferences?.rememberOverrides(pagePreferencesOwner,remaining,persisted);
  pagePreferencesMemory.set(pagePreferencesOwner, {...remaining});
  state.pagePreferences = {...remaining};
  const changed = applyEffectiveSystemSettings();
  renderPageSettings({resetPreferences: true});
  $('#page-settings-preference-status').textContent = persisted
    ? '已恢复全站默认语言和每页数量，后续将跟随全站设置。'
    : '本次页面已恢复全站默认，但浏览器存储不可用，无法持久移除已保存偏好，刷新后可能恢复原偏好。';
  await refreshPreferenceCatalog(changed);
}

function updateAccount() {
  if (syncPagePreferences()) refreshPreferenceCatalog(applyEffectiveSystemSettings());
  window.MallPreferences?.setContext(state.user,state.globalSystemSettings,state.pagePreferences);
  $('#account-label').textContent = state.user ? state.user.name : languageText('login');
  $('#cart-count').textContent = state.cart.count;
  $('#cart-button').setAttribute('aria-label', `购物车，${state.cart.count} 件商品`);
  const canManage = state.user?.role === 'admin' && Boolean(state.user?.is_active) && Boolean(state.user?.is_super_admin || state.user?.store_id);
  $('#footer-admin-link').hidden = !canManage;
  $('#profile-admin-link').hidden = !canManage;
  updatePageSettingsPermissions();
  window.mallFeatures?.accountChanged();
  syncBuyerSession();
}

async function refreshCaptcha() {
  const image = $('#captcha-image');
  try {
    const captcha = await api('/auth/captcha');
    image.src = captcha.image;
    $('#auth-form [name="captcha_id"]').value = captcha.captcha_id;
    $('#auth-form [name="captcha_code"]').value = '';
  } catch (error) { image.removeAttribute('src'); image.alt = '验证码加载失败，点击重试'; }
}

function updateAuthLanguageUI() {
  const register = state.authMode === 'register';
  const english = language() === 'en-US';
  $('#auth-title').textContent = english
    ? register ? 'Create your account' : state.authMode === 'sms' ? 'Sign in with code' : 'Welcome back'
    : register ? '遇见你的新喜欢' : '欢迎回来';
  $('#auth-description').textContent = english
    ? register ? 'Create an account and find something you love.' : 'Sign in to save the things you love.'
    : register ? '注册账号，从一件好物开始。' : '登录，收藏生活里的每一份喜欢。';
  $('#auth-submit').textContent = english ? register ? 'Create account' : 'Sign in' : register ? '创建账号' : '登录';
}

function setAuthMode(mode) {
  state.authMode = mode;
  const register = mode === 'register';
  const sms = mode === 'sms';
  $('#name-field').hidden = !register;
  $('#name-field input').required = register;
  $('#password-field').hidden = sms;
  $('#auth-form [name="password"]').disabled = sms;
  $('#sms-code-field').hidden = !sms;
  $('#auth-form [name="sms_code"]').disabled = !sms;
  $('#auth-form [name="sms_code"]').required = sms;
  $('#captcha-field').hidden = register || sms;
  $('#captcha-field [name="captcha_code"]').required = !register && !sms;
  $('#captcha-field [name="captcha_code"]').disabled = register || sms;
  $('#auth-form [name="captcha_id"]').disabled = register || sms;
  $('#auth-form [name="password"]').autocomplete = register ? 'new-password' : 'current-password';
  $('#auth-error').textContent = '';
  document.querySelectorAll('[data-auth]').forEach(button => button.classList.toggle('active', button.dataset.auth === mode));
  updateAuthLanguageUI();
  if (!register && !sms) refreshCaptcha();
}

function requestLogin(productId = null, afterAuth = null) {
  state.pendingAdd = productId;
  state.afterAuth = afterAuth;
  setAuthMode(state.authOptions?.sms ? 'sms' : 'login');
  showDialog('auth-dialog');
}

function emptyState(title, description, action = '') {
  return `<div class="empty-state">${icon('bag')}<h3>${escapeHTML(title)}</h3><p>${escapeHTML(description)}</p>${action}</div>`;
}

function productCard(product) {
  return `<article class="product-card">
    <button class="product-picture" style="background:${escapeHTML(product.color)}" data-action="detail" data-id="${product.id}" aria-label="查看 ${escapeHTML(product.name)}">
      <img src="${image(product)}" alt="${escapeHTML(product.name)}" loading="lazy" width="280" height="225">
      ${product.badge ? `<span class="product-badge">${escapeHTML(product.badge)}</span>` : ''}
    </button>
    <div class="product-card-body"><button class="product-name" data-action="detail" data-id="${product.id}">${escapeHTML(product.name)}</button><p class="product-subtitle">${escapeHTML(product.subtitle)}</p><button class="product-store-link" data-feature="support" data-store="${product.store_id}">${escapeHTML(product.store_name)} · 联系客服</button>
      <div class="product-bottom"><div class="product-price"><span class="currency">¥</span>${price(product.price)}<span class="original-price">¥${price(product.original_price)}</span></div><button class="add-button" data-action="add" data-id="${product.id}" aria-label="将 ${escapeHTML(product.name)} 加入购物车" ${product.stock && !state.catalogReadOnly && !product.read_only ? '' : 'disabled'}>${icon('plus')}</button></div>
      <div class="product-sales">${icon('sparkles')}${state.catalogReadOnly || product.read_only ? '只读快照 · 价格库存待确认' : product.stock ? `${(product.sales / 1000).toFixed(1)}k 人已入手` : '暂时售罄'}</div>
    </div></article>`;
}

function renderPagination(id, total, page, pageSize, action) {
  const element = document.getElementById(id);
  const pages = Math.ceil(total / pageSize);
  element.hidden = pages <= 1;
  element.innerHTML = pages > 1 ? `<button data-action="${action}" data-page="${page - 1}" ${page === 1 ? 'disabled' : ''}>上一页</button><span>第 ${page} / ${pages} 页</span><button data-action="${action}" data-page="${page + 1}" ${page === pages ? 'disabled' : ''}>下一页</button>` : '';
}

async function loadProducts() {
  const requestId = ++productRequest;
  $('#product-grid').setAttribute('aria-busy', 'true');
  const parameters = new URLSearchParams({q: state.q, category: state.category, sort: state.sort, page: state.page, page_size: state.systemSettings.catalog_page_size,on_sale:state.onSale?'true':'false'});
  if(state.storeId)parameters.set('store_id',state.storeId);
  try {
    const stores = state.q ? api('/stores?q='+encodeURIComponent(state.q)) : Promise.resolve([]);
    stores.then(rows => { if (requestId === productRequest) window.mallSearch?.renderStores(rows); },
      error => { if (requestId === productRequest) window.mallSearch?.renderStores([],friendlyError(error)); });
    const result = await api(`/products?${parameters}`);
    if (requestId !== productRequest) return;
    applyCatalogAvailability(result);
    state.products = result.items;
    if (!state.q && !state.category && state.sort === 'recommended' && state.page === 1) {
      const featured = result.items[0];
      $('#hero-detail').disabled = !featured;
      $('.hero-product').hidden = !featured;
      if (featured) {
        heroProductId = featured.id;
        $('.hero-product').src = image(featured);
        $('.hero-product').alt = featured.name;
        $('#hero-product-name').textContent = featured.name;
        $('#hero-product-subtitle').textContent = featured.subtitle;
        // 保存所有商品用于轮动效果
        heroProducts = result.items;
        // 启动轮动效果
        startHeroRotation();
      } else {
        $('#hero-product-name').textContent = '更多好物，敬请期待';
        $('#hero-product-subtitle').textContent = '新的喜欢正在准备中';
        stopHeroRotation();
      }
    }
    $('#product-grid').innerHTML = result.items.length ? result.items.map(productCard).join('') : emptyState('暂时没有找到好物', '试试其他关键词，或看看全部精选。', '<button class="button outline" data-action="reset-search">查看全部好物</button>');
    $('#product-total').textContent = `${result.total} 件精选好物`;
    $('#search-summary').hidden = !state.q;
    $('#search-summary').innerHTML = state.q ? `<span>“${escapeHTML(state.q)}” 的搜索结果</span><button data-action="reset-search">清除搜索 ×</button>` : '';
    renderPagination('pagination', result.total, state.page, result.page_size, 'product-page');
  } catch (error) {
    if (requestId !== productRequest) return;
    $('#product-grid').innerHTML = emptyState('好物暂时没有加载成功', friendlyError(error), '<button class="button outline" data-action="retry-products">重新加载</button>');
  } finally {
    if (requestId === productRequest) $('#product-grid').removeAttribute('aria-busy');
  }
}

// 轮动效果相关函数
function startHeroRotation() {
  if (heroRotationInterval) return;
  if (heroProducts.length < 2) return;

  let currentIndex = 0;
  heroRotationInterval = setInterval(() => {
    currentIndex = (currentIndex + 1) % heroProducts.length;
    const product = heroProducts[currentIndex];
    if (product) {
      heroProductId = product.id;
      $('.hero-product').src = image(product);
      $('.hero-product').alt = product.name;
      $('#hero-product-name').textContent = product.name;
      $('#hero-product-subtitle').textContent = product.subtitle;
      // 更新轮动指示器
      updateHeroPagination(currentIndex);
    }
  }, 3000); // 每3秒轮动一次
}

function stopHeroRotation() {
  if (heroRotationInterval) {
    clearInterval(heroRotationInterval);
    heroRotationInterval = null;
  }
}

function updateHeroPagination(currentIndex) {
  const pagination = $('.hero-pagination');
  if (!pagination) return;

  const spans = pagination.querySelectorAll('span');
  spans.forEach((span, index) => {
    if (index === currentIndex) {
      span.classList.add('current');
    } else {
      span.classList.remove('current');
    }
  });
}

// 轮动指示器点击处理
function handleHeroPaginationClick(event) {
  const span = event.target.closest('.hero-pagination span');
  if (!span) return;

  const index = Array.from(span.parentNode.children).indexOf(span);
  if (index >= 0 && index < heroProducts.length) {
    const product = heroProducts[index];
    if (product) {
      heroProductId = product.id;
      $('.hero-product').src = image(product);
      $('.hero-product').alt = product.name;
      $('#hero-product-name').textContent = product.name;
      $('#hero-product-subtitle').textContent = product.subtitle;
      updateHeroPagination(index);
    }
  }
}

// 轮动效果相关函数
function startHeroRotation() {
  if (heroRotationInterval) return;
  if (heroProducts.length < 2) return;

  let currentIndex = 0;
  heroRotationInterval = setInterval(() => {
    currentIndex = (currentIndex + 1) % heroProducts.length;
    const product = heroProducts[currentIndex];
    if (product) {
      heroProductId = product.id;
      $('.hero-product').src = image(product);
      $('.hero-product').alt = product.name;
      $('#hero-product-name').textContent = product.name;
      $('#hero-product-subtitle').textContent = product.subtitle;
      // 更新轮动指示器
      updateHeroPagination(currentIndex);
    }
  }, 3000); // 每3秒轮动一次
}

function stopHeroRotation() {
  if (heroRotationInterval) {
    clearInterval(heroRotationInterval);
    heroRotationInterval = null;
  }
}

function updateHeroPagination(currentIndex) {
  const pagination = $('.hero-pagination');
  if (!pagination) return;

  const spans = pagination.querySelectorAll('span');
  spans.forEach((span, index) => {
    if (index === currentIndex) {
      span.classList.add('current');
    } else {
      span.classList.remove('current');
    }
  });
}

// 轮动指示器点击处理
function handleHeroPaginationClick(event) {
  const span = event.target.closest('.hero-pagination span');
  if (!span) return;

  const index = Array.from(span.parentNode.children).indexOf(span);
  if (index >= 0 && index < heroProducts.length) {
    const product = heroProducts[index];
    if (product) {
      heroProductId = product.id;
      $('.hero-product').src = image(product);
      $('.hero-product').alt = product.name;
      $('#hero-product-name').textContent = product.name;
      $('#hero-product-subtitle').textContent = product.subtitle;
      updateHeroPagination(index);
    }
  }
}

function setCategory(category) {
  state.category = category;
  state.page = 1;
  document.querySelectorAll('[data-category]').forEach(button => button.classList.toggle('active', button.dataset.category === category));
  return loadProducts();
}

function scrollCatalog() { window.mallPages?.catalog(); $('#catalog').scrollIntoView({behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start'}); }

async function showProduct(productId) {
  return window.mallPages.product(productId);
}

function applyCart(cart) {
  ++buyerSession.read;
  const signature = items => JSON.stringify(items.map(item => [item.id,item.quantity,item.price,item.is_active,item.store_id,item.store_version,item.store_active]));
  if (signature(state.cart.items) !== signature(cart.items)) checkoutPayloadChanged();
  state.cart = cart; updateAccount(); renderCart();
  if ($('#checkout-dialog').open) { window.mallFeatures?.checkoutCartChanged(); }
}

async function refreshCart() {
  const session = buyerSession;
  const request = ++session.read;
  const cart = await api('/cart');
  if (session !== buyerSession) return false;
  // A newer read or a completed write supersedes this snapshot.
  if (request === session.read) applyCart(cart);
  return true;
}

async function changeCart(path, options) {
  const session = buyerSession;
  const ownerId = state.user?.id;
  const isCurrent = () => session === buyerSession && state.user?.id === ownerId;
  async function send() {
    if (!ownerId || !isCurrent()) return false;
    const cart = await api(path, options);
    if (!isCurrent()) return false;
    applyCart(cart);
    return true;
  }
  // Each mutation returns the entire cart. Send them in click order, even after a rejection.
  const write = session.pending ? session.pending.then(send, send) : send();
  session.pending = write;
  try { return await write; }
  finally { if (session.pending === write) session.pending = null; }
}

async function addToCart(productId) {
  if (state.catalogReadOnly) { toast('当前为只读快照，恢复实时商品信息后才能加购。'); return; }
  if (!state.user) { requestLogin(productId); return; }
  try {
    const desired = window.MallPreferences?.get().default_quantity || 1;
    const knownProduct = state.products.find(product => product.id === productId) || window.mallPages?.currentProduct?.();
    const quantity = knownProduct?.id === productId && Number.isSafeInteger(knownProduct.stock) && knownProduct.stock > 0 ? Math.min(desired,knownProduct.stock) : desired;
    const added = await changeCart('/cart', {method: 'POST', body: JSON.stringify({product_id: productId, quantity})});
    if (added) toast('已加入购物车，离喜欢又近了一步');
  } catch (error) {
    if (error.status === 401) { if (!state.user) requestLogin(productId); }
    else throw error;
  }
}

function summaryHTML(cart) {
  return `<div class="summary-row"><span>商品金额</span><span>¥${money(cart.subtotal)}</span></div><div class="summary-row"><span>运费</span><span>${cart.shipping_fee ? `¥${money(cart.shipping_fee)}` : '免运费'}</span></div><div class="summary-row total"><span>合计</span><b>¥${money(cart.total)}</b></div>`;
}

function checkoutCart() {
  return state.cart.groups?.find(g=>g.store_id===state.checkoutStoreId) || {items:[],count:0,subtotal:0,shipping_fee:0,total:0};
}
const cartUpdating = '购物车正在更新，请稍后核对商品再结算。';
function checkoutCartError(cart) {
  if (!cart.items.length || cart.cart_revision !== state.checkoutRevision) return '本店购物车已变化，请重新打开购物车核对后再结算。';
  if (!cart.store_active) return '店铺已暂停营业';
  if (cart.items.some(item => !item.is_active || item.quantity > item.stock)) return '请先处理已下架或库存不足的商品。';
  return '';
}

function updateCheckoutButton() {
  const message = checkoutCartError(checkoutCart());
  $('#checkout-form [type="submit"]').disabled = Boolean(state.catalogReadOnly || state.checkoutSubmitting || state.checkoutLoading || message);
  if (message) $('#checkout-error').textContent = message;
}

function renderCart() {
  const bulk = $('#cart-bulk-actions'); if (bulk) bulk.hidden = !state.cart.items.length;
  const selectAll = $('#cart-select-all'); if (selectAll) selectAll.checked = false;
  $('#drawer-count').textContent = state.cart.count;
  const row=product=>{
    const inactive=!product.is_active||!product.store_active;
    const availability=!product.store_active?'店铺暂停营业':!product.is_active?'商品已下架，请移除后结算':product.quantity>product.stock?`库存仅剩 ${product.stock} 件，请调整数量`:escapeHTML(product.category);
    return `<div class="cart-item"><input class="cart-select" type="checkbox" data-cart-select="${product.id}" aria-label="选择 ${escapeHTML(product.name)}"><div class="cart-item-picture" style="background:${escapeHTML(product.color)}"><img src="${image(product)}" alt="${escapeHTML(product.name)}"></div><div class="cart-item-info"><h3>${escapeHTML(product.name)}</h3><p class="muted ${inactive||product.quantity>product.stock?'cart-unavailable':''}">${availability}</p><div class="product-price"><span class="currency">¥</span>${price(product.price)}</div><div class="cart-item-actions"><div class="quantity-control"><button data-action="quantity" data-id="${product.id}" data-quantity="${Math.max(1,Math.min(product.quantity-1,product.stock))}" aria-label="减少 ${escapeHTML(product.name)} 数量" ${product.quantity===1||product.stock===0||inactive?'disabled':''}>−</button><span>${product.quantity}</span><button data-action="quantity" data-id="${product.id}" data-quantity="${product.quantity+1}" aria-label="增加 ${escapeHTML(product.name)} 数量" ${inactive||product.quantity>=Math.min(product.stock,99)?'disabled':''}>+</button></div><button class="icon-button remove-button" data-action="remove" data-id="${product.id}" aria-label="移除 ${escapeHTML(product.name)}">${icon('trash')}</button></div></div></div>`;
  };
  const groups=state.cart.groups||[];
  $('#cart-items').innerHTML=groups.length?groups.map(g=>{
    const unavailable=!g.store_active||g.items.some(p=>!p.is_active||p.quantity>p.stock);
    return `<section class="cart-store"><div class="cart-store-heading"><strong>${escapeHTML(g.store_name)}</strong><button data-feature="support" data-store="${g.store_id}">客服</button></div>${g.items.map(row).join('')}<div class="cart-store-summary"><p>${g.shipping_fee?`本店再购 ¥${money(Math.max(0,g.free_shipping_threshold-g.subtotal))} 可包邮 · 运费 ¥${money(g.shipping_fee)}`:'本店免运费'} · 合计 ¥${money(g.total)}</p><button class="button primary full" data-action="checkout" data-store="${g.store_id}" ${unavailable||state.catalogReadOnly?'disabled':''}>${state.catalogReadOnly?'只读快照，暂不可结算':unavailable?'请先处理暂停营业、下架或缺货商品':`结算本店（${g.count} 件）`}</button></div></section>`;
  }).join(''):emptyState('购物车还空着','把喜欢的好物带回家吧。','<button class="button primary" data-close="cart-dialog">去逛逛</button>');
  $('#cart-summary').hidden=!groups.length;
  $('#cart-summary').innerHTML=groups.length?`${summaryHTML(state.cart)}<p class="modal-hint">按店铺分别结算，包邮与优惠券门槛按本店商品金额计算。</p>`:'';
}

async function openCart() {
  if (!state.user) { requestLogin(null, 'cart'); return; }
  if (await refreshCart()) showDialog('cart-dialog');
}

let bulkCartBusy = false;
async function removeSelectedCartItems() {
  if (bulkCartBusy || !state.user) return;
  const selected = Array.from(document.querySelectorAll('[data-cart-select]:checked')).map(element => Number(element.dataset.cartSelect));
  const items = state.cart.items.filter(item => selected.includes(item.id));
  const status = $('#cart-bulk-status');
  if (!items.length) { if (status) status.textContent = '请先选择要移除的商品。'; return; }
  if ((window.MallPreferences?.get().confirm_bulk_delete ?? true) && !window.confirm(`确定从购物车移除选中的 ${items.length} 种商品？`)) return;
  const ownerId = state.user.id, session = buyerSession, failures = [];
  let removed = 0;
  bulkCartBusy = true; $('#cart-remove-selected').disabled = true;
  if (status) status.textContent = '正在移除选中商品…';
  try {
    for (const item of items) {
      if (session !== buyerSession || state.user?.id !== ownerId) return;
      try {
        if (!await changeCart('/cart/' + item.id, {method:'DELETE'})) return;
        ++removed;
      } catch (error) { if (state.user?.id === ownerId) failures.push(`${item.name}：${friendlyError(error)}`); }
    }
    if (session !== buyerSession || state.user?.id !== ownerId) return;
    if (status) status.textContent = `已移除 ${removed} 种商品。` + (failures.length ? `失败 ${failures.length} 种：${failures.join('；')}。可重新选择重试。` : '');
  } finally { bulkCartBusy = false; $('#cart-remove-selected').disabled = false; }
}

function openCheckout(storeId=null) {
  if (state.checkoutSubmitting) { toast('订单正在提交，请等待结果后再切换结算店铺。'); return; }
  if (state.catalogReadOnly) { toast('当前为只读快照，价格库存恢复确认后才能结算。'); return; }
  syncBuyerSession();
  if (buyerSession.pending) { toast(cartUpdating); return; }
  if (state.checkoutIntentError) { toast(state.checkoutIntentError); return; }
  if (!state.cart.items.length) return;
  const groups=state.cart.groups||[];
  const group = storeId === null && groups.length === 1 ? groups[0] : groups.find(g => g.store_id === storeId);
  if(!group){toast('请选择店铺分别结算');return;}
  if (state.checkoutIntent && state.checkoutIntent.storeId !== group.store_id) { toast('请先查询原店铺的待确认订单，再结算其他店铺。'); return; }
  if(state.checkoutStoreId!==group.store_id)checkoutPayloadChanged();
  state.checkoutStoreId=group.store_id;
  state.checkoutRevision = group.cart_revision;
  $('#checkout-store-name').textContent=`${group.store_name} · 本次只结算该店铺的 ${group.count} 件商品`;
  closeDialog('cart-dialog');
  if (!state.checkoutKey) state.checkoutKey = crypto.randomUUID();
  $('#checkout-form [name="recipient"]').value ||= state.user.name;
  $('#checkout-form [name="phone"]').value ||= state.user.phone;
  $('#checkout-summary').innerHTML = summaryHTML(checkoutCart());
  $('#checkout-error').textContent = state.checkoutIntent ? '已有待确认订单。本次提交将使用原订单标识，收货信息与商品须保持一致。' : '';
  updateCheckoutButton();
  showDialog('checkout-dialog');
  const session = buyerSession;
  window.mallFeatures?.checkoutOpened().catch(error => {
    if (session === buyerSession && state.checkoutStoreId === group.store_id) $('#checkout-error').textContent = friendlyError(error);
  });
}

const statusLabel = {pending: '待支付', unfulfilled: '待发货', shipped: '已发货', completed: '已完成', cancelled: '已取消', expired: '已过期'};
let orderRequest = 0;

function paymentTime(seconds) {
  return `${String(Math.floor(seconds / 60)).padStart(2,'0')}:${String(seconds % 60).padStart(2,'0')}`;
}

function orderPaymentDeadline(order) {
  if (order.is_expired) return '<p class="order-date">超过15分钟未支付，订单已自动取消。</p>';
  if (order.status !== 'pending' || !order.payment_expires_at) return '';
  const offset = order.server_time ? Date.parse(order.server_time) - Date.now() : 0;
  const seconds = Math.max(0,Math.ceil((Date.parse(order.payment_expires_at) - Date.now() - offset) / 1000));
  return `<p class="order-date" data-payment-deadline="${escapeHTML(order.payment_expires_at)}" data-clock-offset="${offset}">剩余支付时间 ${paymentTime(seconds)} · 超时自动取消</p>`;
}

function updateOrderCountdowns() {
  if (!$('#orders-dialog').open || document.hidden) return;
  let due = false;
  document.querySelectorAll('[data-payment-deadline]').forEach(element => {
    const seconds = Math.max(0,Math.ceil((Date.parse(element.dataset.paymentDeadline) - Date.now() - Number(element.dataset.clockOffset || 0)) / 1000));
    element.textContent = seconds ? `剩余支付时间 ${paymentTime(seconds)} · 超时自动取消` : '支付时间已到，正在关闭订单…';
    const button = element.closest('.order-card')?.querySelector('[data-action="pay-order"]');
    if (!seconds) { due = true; if (button) button.disabled = true; }
  });
  const session = buyerSession;
  if (due && !session.refreshingExpiry && Date.now() - (session.lastExpiryRefresh || 0) >= 5000) {
    session.refreshingExpiry = true;
    session.lastExpiryRefresh = Date.now();
    loadOrders().then(updated => { if (updated) publishShopChange('products'); })
      .catch(() => {}).finally(() => { session.refreshingExpiry = false; });
  }
}

function renderOrder(order) {
  const displayStatus = order.is_expired ? 'expired' : order.status === 'paid' ? order.fulfillment_status || 'unfulfilled' : order.status;
  const shipping = order.carrier ? `<div class="order-shipping">${icon('truck')}<span>${escapeHTML(order.carrier)} · ${escapeHTML(order.tracking_no)}${order.completed_at ? '<small>已确认收货</small>' : ''}</span></div>` : '';
  const actions = order.status === 'pending' ? `<div><button class="button outline" data-action="cancel-order" data-order="${escapeHTML(order.id)}">取消订单</button><button class="button primary" data-action="pay-order" data-order="${escapeHTML(order.id)}">演示支付</button></div>` : displayStatus === 'shipped' && !['pending','approved'].includes(order.refund?.status) ? `<button class="button primary" data-action="receive-order" data-order="${escapeHTML(order.id)}">确认收货</button>` : '';
  return `<article class="order-card"><div class="order-heading"><span>${escapeHTML(order.id)}</span><span class="order-status ${displayStatus}">${statusLabel[displayStatus]}</span></div>${order.items.map(item => `<div class="order-line"><img src="${image(item)}" alt="${escapeHTML(item.name)}"><span>${escapeHTML(item.name)}<small>¥${money(item.price)} × ${item.quantity}</small></span><b>¥${money(item.price * item.quantity)}</b></div>`).join('')}<p class="order-address">${escapeHTML(order.recipient)} · ${escapeHTML(order.phone)}<br>${escapeHTML(order.address)}</p><div class="order-store"><strong>${escapeHTML(order.store_name)}</strong><button data-feature="support" data-store="${order.store_id}">联系本店客服</button></div>${shipping}${window.mallFeatures?.orderExtras(order) || ''}${orderPaymentDeadline(order)}<div class="order-footer"><span class="order-total">合计<strong>¥${money(order.total)}</strong></span>${actions}</div><div class="order-date">${window.MallPreferences ? window.MallPreferences.formatDate(order.created_at) : new Date(order.created_at).toLocaleString('zh-CN')} · ${order.shipping_fee ? `运费 ¥${money(order.shipping_fee)}` : '免运费'}</div></article>`;
}

async function loadOrders() {
  const request = ++orderRequest, page = state.ordersPage, session = buyerSession;
  const result = await api(`/orders?page=${page}${window.MallPreferences ? '&page_size=' + window.MallPreferences.get().catalog_page_size : ''}`);
  if (request !== orderRequest || page !== state.ordersPage || session !== buyerSession) return false;
  $('#orders-list').innerHTML = result.items.length ? result.items.map(renderOrder).join('') : emptyState('还没有订单', '喜欢的好物，正等着与你相遇。');
  renderPagination('orders-pagination', result.total, page, result.page_size, 'orders-page');
  updateOrderCountdowns();
  return true;
}

async function openOrders() {
  if (!state.user) { requestLogin(null, 'orders'); return; }
  state.ordersPage = 1;
  if (await loadOrders()) showDialog('orders-dialog');
}

async function handleAction(button) {
  const action = button.dataset.action;
  const id = Number(button.dataset.id);
  if (action === 'detail') await showProduct(id);
  else if (action === 'add') await addToCart(id);
  else if (action === 'quantity') await changeCart('/cart/' + id, {method: 'PATCH', body: JSON.stringify({quantity: Number(button.dataset.quantity)})});
  else if (action === 'remove') await changeCart('/cart/' + id, {method: 'DELETE'});
  else if (action === 'checkout') openCheckout(Number(button.dataset.store)||null);
  else if (action === 'reset-search') {
    window.mallPages?.catalog({home:true});
    state.storeId=null;$('#store-filter').value='';state.onSale=false; state.q = ''; state.sort = 'recommended'; $('#search-input').value = ''; $('#sort-select').value = state.sort; await setCategory('');
  } else if (action === 'retry-products') await loadProducts();
  else if (action === 'product-page') { state.page = Number(button.dataset.page); await loadProducts(); scrollCatalog(); }
  else if (action === 'orders-page') { state.ordersPage = Number(button.dataset.page); await loadOrders(); }
  else if (['pay-order','cancel-order','receive-order'].includes(action)) {
    const session = buyerSession;
    const operation = {'pay-order':'pay','cancel-order':'cancel','receive-order':'receive'}[action];
    const order = await api(`/orders/${button.dataset.order}/${operation}`, {method: 'POST'});
    if (session !== buyerSession) return;
    toast({'pay-order':'演示支付成功，未发生真实扣款','cancel-order':'订单已取消，库存已恢复','receive-order':'已确认收货，谢谢你的喜欢'}[action]);
    publishShopChange('orders');publishShopChange('products');
    await loadOrders();
    if (session === buyerSession) await loadProducts();
    return order;
  }
}

document.addEventListener('click', async event => {
  const button = event.target.closest('button');
  if (!button || button.disabled) return;
  if (button.dataset.close) { closeDialog(button.dataset.close); return; }
  if (button.dataset.auth) { setAuthMode(button.dataset.auth); return; }
  if (button.hasAttribute('data-category')) { await setCategory(button.dataset.category); return; }
  if (!button.dataset.action) return;
  const session = buyerSession;
  button.disabled = true;
  try { await handleAction(button); }
  catch (error) { if (session === buyerSession || !state.user) toast(friendlyError(error)); }
  finally { button.disabled = false; }
});

// 轮动指示器点击处理
document.addEventListener('click', event => {
  handleHeroPaginationClick(event);
});

document.querySelectorAll('dialog').forEach(dialog => {
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const rectangle = dialog.getBoundingClientRect();
    if (event.clientX < rectangle.left || event.clientX > rectangle.right || event.clientY < rectangle.top || event.clientY > rectangle.bottom) dialog.close();
  });
  dialog.addEventListener('close', () => {
    if (!document.querySelector('dialog[open]')) document.body.style.overflow = '';
    if (dialog.id === 'auth-dialog') { state.pendingAdd = null; $('#auth-form [name="password"]').value = ''; }
  });
});

async function submitAuth(event) {
  event.preventDefault();
  const button = $('#auth-submit');
  if (button.disabled) return;
  button.disabled = true;
  $('#auth-error').textContent = '';
  const values = Object.fromEntries(new FormData(event.target));
  if (state.authMode !== 'register') delete values.name;
  if (state.authMode === 'sms') { values.code = values.sms_code; delete values.sms_code; }
  else delete values.sms_code;
  if (state.authMode !== 'login') { delete values.captcha_id; delete values.captcha_code; }
  try {
    const endpoint = state.authMode === 'sms' ? 'sms/login' : state.authMode;
    state.user = await api('/auth/' + endpoint, {method: 'POST', body: JSON.stringify(values)});
    publishShopChange('session');
    const pendingAdd = state.pendingAdd;
    const afterAuth = state.afterAuth;
    state.pendingAdd = null;
    state.afterAuth = null;
    updateAccount();
    closeDialog('auth-dialog');
    event.target.reset();
    toast(`欢迎你，${state.user.name}`);
    try {
      if (!await refreshCart()) return;
      if (pendingAdd) await addToCart(pendingAdd);
      else if (afterAuth === 'cart') await openCart();
      else if (afterAuth === 'orders') await openOrders();
    } catch (error) { toast(friendlyError(error)); }
  } catch (error) {
    $('#auth-error').textContent = friendlyError(error);
    if (state.authMode === 'login') refreshCaptcha();
  }
  finally { button.disabled = false; }
}
$('#auth-form').addEventListener('submit', submitAuth);

$('#captcha-image').addEventListener('click', refreshCaptcha);

let smsRetryAt = 0;
let smsRetryTimer = null;
function updateSmsCountdown() {
  const seconds = Math.max(0, Math.ceil((smsRetryAt - Date.now()) / 1000));
  const button = $('#sms-send-button');
  button.disabled = seconds > 0 || !state.authOptions?.sms;
  button.textContent = seconds > 0 ? seconds + ' 秒后重试' : '获取验证码';
  if (!seconds && smsRetryTimer) { clearInterval(smsRetryTimer); smsRetryTimer = null; }
}

async function sendSmsCode() {
  const phone = $('#auth-form [name="phone"]').value.trim();
  if (!/^1[3-9][0-9]{9}$/.test(phone)) { $('#auth-error').textContent = '请输入正确的 11 位手机号'; return; }
  $('#sms-send-button').disabled = true;
  $('#auth-error').textContent = '';
  try {
    const result = await api('/auth/sms/send', {method: 'POST', body: JSON.stringify({phone})});
    smsRetryAt = Date.now() + result.retry_after * 1000;
    updateSmsCountdown();
    if (!smsRetryTimer) smsRetryTimer = setInterval(updateSmsCountdown, 1000);
    toast('验证码已发送，请查看手机短信');
    $('#auth-form [name="sms_code"]').focus();
  } catch (error) { $('#auth-error').textContent = friendlyError(error); updateSmsCountdown(); }
}
$('#sms-send-button').addEventListener('click', sendSmsCode);

$('#wechat-login-button').addEventListener('click', async () => {
  const button = $('#wechat-login-button');
  button.disabled = true;
  $('#auth-error').textContent = '';
  try {
    const result = await api('/auth/wechat/start', {method: 'POST', body: '{}'});
    const target = new URL(result.authorize_url);
    if (target.protocol !== 'https:' || target.hostname !== 'open.weixin.qq.com') throw new Error('微信授权地址无效');
    window.location.assign(target.href);
  } catch (error) { $('#auth-error').textContent = friendlyError(error); button.disabled = !state.authOptions?.wechat; }
});

async function loadAuthOptions() {
  try { state.authOptions = await api('/auth/options'); }
  catch (_error) { state.authOptions = {sms: false, wechat: false, jwt: false}; }
  const options = state.authOptions;
  const smsTab = document.querySelector('[data-auth="sms"]');
  smsTab.disabled = !options.sms;
  smsTab.title = options.sms ? '使用已验证的手机号登录' : '短信服务尚未配置';
  $('#wechat-login-button').disabled = !options.wechat;
  $('#wechat-login-button').title = options.wechat ? '前往微信扫码授权' : '微信登录尚未配置';
  $('#auth-provider-hint').textContent = options.sms || options.wechat
    ? '验证后安全登录；验证码 5 分钟有效。'
    : '短信与微信登录尚未配置，可使用账号密码登录。';
  updateSmsCountdown();
}

async function completeWechatLogin() {
  const url = new URL(window.location.href);
  const code = url.searchParams.get('code');
  const oauthState = url.searchParams.get('state');
  if (!code && !oauthState) return;
  url.searchParams.delete('code'); url.searchParams.delete('state');
  history.replaceState(null, '', url.pathname + url.search + url.hash);
  if (!code || !oauthState) { toast('微信授权信息不完整，请重新扫码'); return; }
  try {
    state.user = await api('/auth/wechat/login', {method: 'POST', body: JSON.stringify({code, state: oauthState})});
    publishShopChange('session');
    updateAccount();
    toast('欢迎你，' + state.user.name);
  } catch (error) { requestLogin(); $('#auth-error').textContent = friendlyError(error); }
}

$('#checkout-form').addEventListener('submit', async event => {
  event.preventDefault();
  const button = event.target.querySelector('[type="submit"]');
  if (button.disabled || state.checkoutSubmitting || state.checkoutLoading || state.catalogReadOnly || !state.user) return;
  button.disabled = true;
  state.checkoutSubmitting = true;
  $('#checkout-error').textContent = '';
  const ownerId = state.user.id, session = buyerSession;
  const isCurrent = () => session === buyerSession && state.user?.id === ownerId;
  let intent, previous;
  try {
    await window.MallCheckoutIntent.withLock(ownerId, async () => {
      if (!isCurrent()) return;
      if (state.checkoutIntentError) throw new Error(state.checkoutIntentError);
      if (session.pending) throw new Error(cartUpdating);
      const group = checkoutCart();
      const cartError = checkoutCartError(group);
      if (cartError) throw new Error(cartError);
      const payload = {...Object.fromEntries(new FormData(event.target)), ...window.mallFeatures?.checkoutPayload(), store_id:state.checkoutStoreId};
      const storeId = payload.store_id;
      const submittedCart = state.cart;
      const cartItems = group.items.map(item => ({id:item.id,quantity:item.quantity}));
      previous = window.MallCheckoutIntent.read(ownerId);
      if (previous) { state.checkoutIntent = previous; state.checkoutKey = previous.key; renderCheckoutIntent(); }
      const fingerprint = await window.MallCheckoutIntent.fingerprint(payload,cartItems);
      if (!isCurrent()) return;
      if (previous && (previous.storeId !== storeId || previous.fingerprint !== fingerprint))
        throw new Error('待确认订单的商品或收货信息已变化。请先查询原订单；如需重试，请恢复原信息，原订单标识将保留。');
      state.checkoutKey = previous?.key || state.checkoutKey || crypto.randomUUID();
      intent = window.MallCheckoutIntent.save({userId:ownerId,key:state.checkoutKey,fingerprint,storeId});
      state.checkoutIntent = intent; renderCheckoutIntent();
      const body = {...payload, idempotency_key: intent.key, cart_revision: group.cart_revision};
      const order = await api('/orders', {method: 'POST', body: JSON.stringify(body)});
      if (!isCurrent()) return;
      acceptCreatedOrder(order, intent, previous ? null : submittedCart);
    });
  } catch (error) {
    if (!isCurrent()) return;
    if (intent && !previous && !error.resultUnknown) {
      try { window.MallCheckoutIntent.clear(ownerId,intent.key); state.checkoutIntent = null; state.checkoutKey = null; } catch {}
    }
    $('#checkout-error').textContent = friendlyError(error);
    renderCheckoutIntent(error.resultUnknown ? '订单提交结果待确认，请先查询订单。重新提交将保留原订单标识。' : '');
    if (intent && error.status === 409) {
      try { await refreshCart(); }
      catch { if (isCurrent()) $('#checkout-error').textContent += '。购物车刷新失败，请稍后重新打开。'; }
    }
  } finally {
    if (session === buyerSession) {
      state.checkoutSubmitting = false;
      if ($('#checkout-dialog').open) updateCheckoutButton();
      else button.disabled = false;
    }
  }
});
$('#pending-checkout-query')?.addEventListener('click', () => recoverPendingCheckout());

$('#account-button').addEventListener('click', () => {
  if (!state.user) { requestLogin(); return; }
  $('#profile-name').textContent = state.user.name;
  $('#profile-phone').textContent = state.user.phone ? state.user.phone.replace(/(\d{3})\d{4}(\d{4})/, '$1 **** $2') : '未绑定手机号';
  showDialog('account-dialog');
});
$('#cart-button').addEventListener('click', () => openCart().catch(error => toast(friendlyError(error))));
$('#cart-select-all')?.addEventListener('change',event => { document.querySelectorAll('[data-cart-select]').forEach(element => { element.checked = event.target.checked; }); });
$('#cart-remove-selected')?.addEventListener('click',removeSelectedCartItems);
$('#page-settings-button')?.addEventListener('click', openPageSettings);
$('#page-settings-retry').addEventListener('click', loadPageSettings);
$('#page-settings-preferences-form').addEventListener('submit', savePagePreferences);
$('#page-settings-reset-preferences').addEventListener('click', resetPagePreferences);
for (const selector of ['#page-settings-language-select', '#page-settings-page-size-select']) {
  $(selector).addEventListener('input', updatePagePreferencesDraftStatus);
  $(selector).addEventListener('change', updatePagePreferencesDraftStatus);
}
$('#page-settings-admin-link').addEventListener('click', event => {
  updatePageSettingsPermissions();
  if ($('#page-settings-admin-link').hidden) event.preventDefault();
});
$('#hero-detail').addEventListener('click', () => showProduct(heroProductId).catch(error => toast(friendlyError(error))));
$('#my-orders').addEventListener('click', async () => { closeDialog('account-dialog'); try { await openOrders(); } catch (error) { toast(friendlyError(error)); } });
$('#logout-button').addEventListener('click', async () => {
  const session = buyerSession;
  try {
    await api('/auth/logout', {method: 'POST'});
    if (session !== buyerSession) return;
    publishShopChange('session');
    resetBuyer(null);
    toast('已退出登录');
  } catch (error) { toast(friendlyError(error)); }
});
$('#search-form').addEventListener('submit', event => {
  event.preventDefault(); window.mallPages?.catalog({home:true}); state.storeId=null;$('#store-filter').value='';state.q = $('#search-input').value.trim(); state.page = 1; loadProducts(); scrollCatalog();
});
$('#search-input').addEventListener('search', () => { if (!$('#search-input').value) { state.q = ''; state.page = 1; loadProducts(); } });
$('#store-filter').addEventListener('change',event=>{const id=Number(event.target.value);if(id)window.mallPages.store(id).catch(error=>toast(friendlyError(error)));else{state.storeId=null;window.mallPages.catalog({home:true});state.page=1;loadProducts();scrollCatalog();}});
$('#sort-select').addEventListener('change', event => { state.sort = event.target.value; state.page = 1; loadProducts(); });
$('#explore-button').addEventListener('click', scrollCatalog);
$('#home-collection').addEventListener('click', async () => { state.q = ''; $('#search-input').value = ''; await setCategory('家居生活'); scrollCatalog(); });
document.querySelectorAll('[data-nav]').forEach(button => button.addEventListener('click', async () => {
  window.mallPages?.catalog({home:true});state.storeId=null;$('#store-filter').value='';
  document.querySelectorAll('[data-nav]').forEach(item => item.classList.toggle('active', item === button));
  state.onSale = button.dataset.nav === 'discount';
  state.q = ''; $('#search-input').value = '';
  state.sort = button.dataset.nav === 'popular' ? 'popular' : button.dataset.nav === 'new' ? 'newest' : 'recommended';
  $('#sort-select').value = state.sort;
  await setCategory(button.dataset.nav === 'lifestyle' ? '家居生活' : '');
  if (button.dataset.nav === 'home') window.scrollTo({top: 0, behavior: 'smooth'}); else scrollCatalog();
}));

async function initialize() {
  mountIcons();
  if (window.MallPreferences) { syncPagePreferences(); applyEffectiveSystemSettings(); }
  await Promise.allSettled([loadAuthOptions(), loadSystemSettings()]);
  await completeWechatLogin();
  window.mallFeatures?.loadStores().catch(()=>{});
  $('#year').textContent = new Date().getFullYear();
  const session = buyerSession;
  const results = await Promise.allSettled([loadProducts(), api('/categories'), api('/auth/me')]);
  if (results[1].status === 'fulfilled') {
    renderCategories(results[1].value);
  }
  if (results[2].status === 'fulfilled' && session === buyerSession) {
    state.user = results[2].value;
    updateAccount();
    try { await refreshCart(); } catch (error) { toast(friendlyError(error)); }
  }
  await window.mallPages?.initialize();
  if (window.MallPreferences && location.pathname === '/' && !location.hash) {
    const requested = new URLSearchParams(location.search).get('open');
    const entry = ['cart','orders'].includes(requested) ? requested : !location.search ? window.MallPreferences.get().default_entry : 'home';
    if (entry !== 'home') { try { await personalPreferenceAction(entry); } catch (error) { toast(friendlyError(error)); } }
  }
}

function renderCategories(categories) {
  if (state.category && !categories.some(category => category.name === state.category)) { state.category = '';state.page = 1; }
  const all = [{name:''},...categories];
  $('#category-tabs').innerHTML = all.map(category => `<button class="category ${state.category === category.name ? 'active' : ''}" data-category="${escapeHTML(category.name)}">${escapeHTML(category.name || (language() === 'en-US' ? 'All items' : '全部好物'))}</button>`).join('');
}

async function syncStorefront() {
  if (syncingStorefront || document.hidden) return;
  syncingStorefront = true;
  try {
    const session = buyerSession;
    const results = await Promise.allSettled([api('/categories'),api('/auth/me'),loadSystemSettings()]);
    if (results[0].status === 'fulfilled') renderCategories(results[0].value);
    if (results[1].status === 'fulfilled' && session === buyerSession) {
      const user = results[1].value;
      if (state.user && state.user.id !== user.id) resetBuyer(user);
      else { state.user = user; updateAccount(); }
    }
    const tasks = [loadProducts(),window.mallFeatures?.sync(),window.mallFeatures?.loadStores()];
    if (state.user) {
      tasks.push(refreshCart());
      if ($('#orders-dialog').open) tasks.push(loadOrders());
    }
    await Promise.allSettled(tasks);
  } finally { syncingStorefront = false; }
}

window.addEventListener('focus',syncStorefront);
document.addEventListener('visibilitychange',() => { if (!document.hidden) syncStorefront(); });
if (shopChannel) shopChannel.onmessage = event => {
  if (event.data?.resource === 'session' && ['store','super'].includes(event.data.scope)) return;
  return syncStorefront();
};
setInterval(syncStorefront,30000);
setInterval(updateOrderCountdowns,1000);

async function personalPreferenceAction(action) {
  if (action === 'search') { $('#search-input').focus(); return; }
  if (action === 'home') { await handleAction({dataset:{action:'reset-search'}}); window.scrollTo({top:0,behavior:'smooth'}); return; }
  if (action === 'products') { scrollCatalog(); return; }
  if (action === 'orders') return openOrders();
  if (action === 'cart') return openCart();
}

window.MallPreferences?.configure({api,toast,controls:'.header-actions',action:personalPreferenceAction,
  sync:() => { if (syncPagePreferences()) applyEffectiveSystemSettings(); },
  changed:async preferences => {
    pagePreferencesOwner = pagePreferencesStorageKey();
    pagePreferencesMemory.set(pagePreferencesOwner,{...preferences}); state.pagePreferences = {...preferences};
    const changed = applyEffectiveSystemSettings(); renderPageSettings({resetPreferences:false}); renderCart();
    window.mallPages?.refreshPreferences?.();
    if (!changed && state.products.length && !window.mallPages?.isProduct()) $('#product-grid').innerHTML = state.products.map(productCard).join('');
    await refreshPreferenceCatalog(changed);
    if ($('#orders-dialog').open && state.user) { state.ordersPage = 1; await loadOrders(); }
    await window.mallFeatures?.sync();
  },
});
document.addEventListener('DOMContentLoaded',initialize,{once:true});
