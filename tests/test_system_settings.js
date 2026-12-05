'use strict';
// Execute production storefront/admin scripts with local DOM/network fixtures.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {environment, response, product, deferred, memoryStorage} = require('./test_pages.js');

const defaults = {site_name:'黑马商城', announcement:'给日常多一点灵感', catalog_page_size:24,
  footer_text:'学习演示项目 · 商品与支付仅用于演示', language:'zh-CN', version:0, updated_at:null};
const superAdmin = () => ({id:1,name:'终端管理员',role:'admin',is_active:1,is_super_admin:1});
const turn = () => new Promise(resolve => setImmediate(resolve));
const plain = value => JSON.parse(JSON.stringify(value));

function storefront(storage) {
  const e = environment('/',storage);
  const original = e.respond;
  e.settings = {...defaults};
  e.calls = [];
  e.nodes = {
    '[data-system-site-name]':[e.element('site-name-one'),e.element('site-name-two')],
    '[data-system-announcement]':[e.element('site-announcement')],
    '[data-system-footer]':[e.element('site-footer')],
    '[data-system-brand]':[e.element('site-brand')],
    '[data-nav="home"]':[e.element('nav-home')],
    '.announcement-right':[e.element('tagline')],
    '#hero-title':[e.element('hero-title')],
    '#sort-select option':[e.element('sort-recommended'),e.element('sort-newest')],
    '#category-tabs [data-category=""]':[e.element('category-all')],
  };
  e.nodes['[data-nav="home"]'][0].textContent='首页精选';
  e.nodes['.announcement-right'][0].textContent='精选好物 · 认真生活';
  e.nodes['#hero-title'][0].innerHTML='好物，<br>恰好适合你<span>。</span>';
  e.nodes['#sort-select option'][0].value='recommended';e.nodes['#sort-select option'][0].textContent='综合推荐';
  e.nodes['#sort-select option'][1].value='newest';e.nodes['#sort-select option'][1].textContent='新品优先';
  e.nodes['#category-tabs [data-category=""]'][0].textContent='全部好物';
  e.ctx.document.querySelectorAll = selector => e.nodes[selector] || [];
  e.respond = async url => {
    const parsed = new URL(url,'http://testserver');
    if (parsed.pathname === '/api/system/settings') return response(e.settings);
    if (parsed.pathname === '/api/categories') return response([]);
    if (parsed.pathname === '/api/auth/me') return response({detail:'请先登录'},401);
    if (parsed.pathname === '/api/products') return response({items:[product()],total:100,
      page:Number(parsed.searchParams.get('page')),page_size:Number(parsed.searchParams.get('page_size'))});
    return original(url);
  };
  e.ctx.fetch = async (url,options={}) => {e.calls.push({url,options});return e.respond(url,options);};
  return e;
}

function adminEditor({settingsScript = true} = {}) {
  const elements = new Map(), documentEvents = new Map();
  const listen = (events,type,fn) => {if(!events.has(type))events.set(type,[]);events.get(type).push(fn);};
  function element(selector) {
    if(!elements.has(selector)) elements.set(selector,{
      value:'',textContent:'',innerHTML:'',hidden:false,disabled:false,open:false,style:{},dataset:{},
      attributes:{},listeners:new Map(),
      addEventListener(type,fn){listen(this.listeners,type,fn);},
      setAttribute(key,value){this.attributes[key]=value;},removeAttribute(key){delete this.attributes[key];},
      setCustomValidity(message){this.validationMessage=message;},
      classList:{add(){},remove(){},toggle(){}},querySelector:element,querySelectorAll(){return[];},
      matches(){return false;},showPopover(){},hidePopover(){},close(){this.open=false;},
    reset(){if(selector==='#system-settings-form')for(const id of
        ['#system-site-name','#system-announcement','#system-page-size','#system-footer-text','#system-language'])element(id).value='';},
      elements:new Proxy({}, {get:(_,name)=>element(selector+' [name="'+String(name)+'"]')}),
    });
    return elements.get(selector);
  }
  const calls=[], published=[], nav=element('settings-navigation');nav.hidden=true;
  const e={element,calls,published,settings:{...defaults,version:3,updated_at:'2026-12-01T00:00:00Z'}};
  e.respond=async(path,options={})=>{
    if(path==='/api/admin/auth/me')return response(e.currentUser||{...e.state.user});
    if(path==='/api/admin/options')return response({categories:[],images:[],stores:[]});
    if(path==='/api/auth/captcha')return response({captcha_id:'fixture',image:'data:image/png;base64,fixture'});
    assert.equal(path,'/api/admin/system/settings');
    if(options.method==='PUT') {
      const payload=JSON.parse(options.body);
      e.settings={...payload,site_name:payload.site_name.trim(),announcement:payload.announcement.trim(),
        footer_text:payload.footer_text.trim(),version:payload.version+1,updated_at:'2026-12-01T01:00:00Z'};
    }
    return response(e.settings);
  };
  const ctx={document:{querySelector:selector=>selector==='dialog[open]'?null:element(selector),getElementById:id=>element('#'+id),
      querySelectorAll:selector=>selector==='[data-section="settings"]'?[nav]:[],
      addEventListener:(type,fn)=>listen(documentEvents,type,fn),body:{style:{}}},
    window:{addEventListener(){}},location:{hash:'',pathname:'/admin'},history:{replaceState(){}},
    URLSearchParams,setInterval(){},setTimeout(){},clearTimeout(){},
    BroadcastChannel:class{postMessage(message){published.push(message);}},
    fetch:async(path,options={})=>{calls.push({path,options});return e.respond(path,options);},
  };
  vm.createContext(ctx);
  for(const name of ['request','admin','admin_extras','admin_shops',...(settingsScript?['admin_settings']:[])])
    vm.runInContext(fs.readFileSync('app/static/'+name+'.js','utf8'),ctx);
  e.run=code=>vm.runInContext(code,ctx);
  e.state=e.run('state');
  e.state.section='settings';
  e.state.user=superAdmin();
  e.editor=ctx.window.adminSystemSettings;
  e.nav=nav;
  e.fire=async(selector,type)=>{for(const listener of element(selector).listeners.get(type)||[])
    await listener({preventDefault(){},target:element(selector)});};
  e.submit=()=>e.fire('#system-settings-form','submit');
  return e;
}

async function initialSettingsPrecedeCatalogAndUseConfiguredPagination() {
  const e=storefront(), wait=deferred(), base=e.respond;
  e.respond=url=>url==='/api/system/settings'?wait.promise:base(url);
  const pending=e.run('initialize()');
  await turn();
  assert(e.calls.some(call=>call.url==='/api/system/settings'));
  assert(!e.calls.some(call=>call.url.startsWith('/api/products?')),
    'The first catalog request must wait for system settings');
  wait.resolve(response({...defaults,site_name:'新站点',catalog_page_size:36,language:'en-US'}));
  await pending;
  const catalog=e.calls.find(call=>call.url.startsWith('/api/products?'));
  assert.equal(new URL(catalog.url,'http://testserver').searchParams.get('page_size'),'36');
  assert.equal(e.state.systemSettings.catalog_page_size,36);
  assert.equal(e.state.systemSettings.language,'en-US');
  assert.equal(e.documentElement.lang,'en-US');
  assert.equal(e.ctx.document.title,'新站点');
  e.state.page=2;
  await e.run('loadProducts()');
  const latest=e.calls.filter(call=>call.url.startsWith('/api/products?')).at(-1);
  const query=new URL(latest.url,'http://testserver').searchParams;
  assert.equal(query.get('page'),'2');
  assert.equal(query.get('page_size'),'36');
  assert.match(e.element('#pagination').innerHTML,/第 2 \/ 3 页/);
}

async function publicFailuresRetainDefaultsOrLastGoodSettings() {
  const e=storefront(), base=e.respond;
  e.respond=url=>url==='/api/system/settings'?Promise.reject(new TypeError('offline')):base(url);
  assert.equal(await e.run('loadSystemSettings()'),false);
  assert.equal(e.state.systemSettings.catalog_page_size,24);
  await e.run('loadProducts()');
  assert.equal(new URL(e.calls.at(-1).url,'http://testserver').searchParams.get('page_size'),'24');
  e.respond=base;e.settings={...defaults,catalog_page_size:48,site_name:'保留站名'};
  assert.equal(await e.run('loadSystemSettings()'),true);
  const saved=plain(e.state.systemSettings);
  e.respond=url=>url==='/api/system/settings'?response({detail:'busy'},503):base(url);
  assert.equal(await e.run('loadSystemSettings()'),false);
  assert.deepEqual(plain(e.state.systemSettings),saved);
  for(const invalid of [{...defaults,catalog_page_size:true},{...defaults,catalog_page_size:'12'},
    {...defaults,catalog_page_size:13},{...defaults,site_name:' '},{...defaults,announcement:null},
    {...defaults,footer_text:null}]) {
    e.respond=url=>url==='/api/system/settings'?response(invalid):base(url);
    assert.equal(await e.run('loadSystemSettings()'),false);
    assert.deepEqual(plain(e.state.systemSettings),saved);
  }
}

async function languageSettingsSwitchDocumentLocaleAndRejectInvalidPublicPayloads() {
  const e=storefront();
  e.settings={...defaults,language:'en-US'};
  assert.equal(await e.run('loadSystemSettings()'),true);
  assert.equal(e.state.systemSettings.language,'en-US');
  assert.equal(e.documentElement.lang,'en-US');
  assert.equal(e.nodes['[data-nav="home"]'][0].textContent,'Featured');
  assert.equal(e.nodes['.announcement-right'][0].textContent,'Good things · Better days');
  assert.match(e.nodes['#hero-title'][0].innerHTML,/Good things,/);
  assert.equal(e.nodes['#sort-select option'][0].textContent,'Recommended');
  assert.equal(e.nodes['#sort-select option'][1].textContent,'Newest');
  assert.equal(e.nodes['#category-tabs [data-category=""]'][0].textContent,'All items');
  const saved=plain(e.state.systemSettings);
  for(const language of ['en','zh','EN-US','',null,1,true,[]]) {
    e.settings={...defaults,language};
    assert.equal(await e.run('loadSystemSettings()'),false);
    assert.deepEqual(plain(e.state.systemSettings),saved);
    assert.equal(e.documentElement.lang,'en-US');
  }
  e.settings={...defaults,language:'zh-CN'};
  assert.equal(await e.run('loadSystemSettings()'),true);
  assert.equal(e.documentElement.lang,'zh-CN');
  assert.equal(e.nodes['[data-nav="home"]'][0].textContent,'首页精选');
  assert.equal(e.nodes['.announcement-right'][0].textContent,'精选好物 · 认真生活');
  assert.equal(e.nodes['#hero-title'][0].innerHTML,'好物，<br>恰好适合你<span>。</span>');
  assert.equal(e.nodes['#sort-select option'][0].textContent,'综合推荐');
  assert.equal(e.nodes['#category-tabs [data-category=""]'][0].textContent,'全部好物');
}

async function languageRefreshPreservesAuthenticationModeAndDrafts() {
  const e=storefront();
  for(const selector of ['#auth-title','#auth-submit','#auth-form #auth-submit'])
    e.nodes[selector]=[e.element(selector==='#auth-form #auth-submit'?'#auth-submit':selector)];
  e.run('refreshCaptcha = () => { window.captchaRefreshes = (window.captchaRefreshes || 0) + 1; };');
  for(const mode of ['register','sms','login']) {
    e.settings={...defaults,language:'en-US'};
    await e.run('loadSystemSettings()');
    e.run('setAuthMode('+JSON.stringify(mode)+')');
    e.element('#auth-error').textContent='保留验证错误';
    e.element('#auth-form [name="phone"]').value='13900000001';
    const refreshes=e.window.captchaRefreshes||0;
    const passwordDisabled=e.element('#auth-form [name="password"]').disabled;
    for(const language of ['en-US','zh-CN','en-US']) {
      e.settings={...defaults,language};
      assert.equal(await e.run('loadSystemSettings()'),true);
      assert.equal(e.state.authMode,mode);
      const english=language==='en-US', register=mode==='register';
      assert.equal(e.element('#auth-title').textContent,english
        ? register?'Create your account':mode==='sms'?'Sign in with code':'Welcome back'
        : register?'遇见你的新喜欢':'欢迎回来');
      assert.equal(e.element('#auth-submit').textContent,english
        ? register?'Create account':'Sign in':register?'创建账号':'登录');
      assert.equal(e.element('#auth-description').textContent,english
        ? register?'Create an account and find something you love.':'Sign in to save the things you love.'
        : register?'注册账号，从一件好物开始。':'登录，收藏生活里的每一份喜欢。');
      assert.equal(e.element('#auth-error').textContent,'保留验证错误');
      assert.equal(e.element('#auth-form [name="phone"]').value,'13900000001');
      assert.equal(e.element('#auth-form [name="password"]').disabled,passwordDisabled);
      assert.equal(e.window.captchaRefreshes||0,refreshes,'Refreshing settings must not request a new captcha');
    }
  }
}

async function languageFollowsCatalogNavigationAndCategoryRebuilds() {
  const e=storefront();
  e.window.mallFeatures.sync=async()=>{};
  e.nodes['#catalog-title']=[e.element('#catalog-title')];
  e.settings={...defaults,language:'en-US'};
  await e.run('initialize()');
  assert.match(e.element('#category-tabs').innerHTML,/>All items<\/button>/);
  assert.match(e.element('#catalog-title').innerHTML,/Find something you love/);
  await e.pages.store(2);
  assert.equal(e.element('#catalog-title').innerHTML,'Store products');
  await e.run('loadSystemSettings()');
  assert.equal(e.element('#catalog-title').innerHTML,'Store products');
  await e.pages.product(1);
  e.pages.catalog();
  assert.equal(e.element('#catalog-title').innerHTML,'Store products');
  e.settings={...defaults,language:'zh-CN'};
  await e.run('syncStorefront()');
  assert.equal(e.element('#catalog-title').innerHTML,'店内商品');
  assert.match(e.element('#category-tabs').innerHTML,/>全部好物<\/button>/);
  e.pages.catalog({home:true});
  assert.equal(e.element('#catalog-title').innerHTML,'全部好物');
  e.settings={...defaults,language:'en-US'};
  await e.run('syncStorefront()');
  assert.match(e.element('#category-tabs').innerHTML,/>All items<\/button>/);
  await e.pages.store(2);
  e.pages.catalog({home:true});
  assert.match(e.element('#catalog-title').innerHTML,/Find something you love/);
}

async function presentationIsTextOnlyAndTitlesFollowConfiguredName() {
  const e=storefront();
  const name='<img src=x onerror=alert(1)>', announcement='<svg onload=alert(2)>', footer='<script>alert(3)</script>';
  e.settings={...defaults,site_name:name,announcement,footer_text:footer};
  for(const nodes of Object.values(e.nodes))for(const node of nodes)node.innerHTML='untouched markup';
  await e.run('loadSystemSettings()');
  for(const node of e.nodes['[data-system-site-name]'])assert.equal(node.textContent,name);
  assert.equal(e.nodes['[data-system-announcement]'][0].textContent,announcement);
  assert.equal(e.nodes['[data-system-footer]'][0].textContent,footer);
  assert.equal(e.nodes['[data-system-brand]'][0].attributes['aria-label'],name+'首页');
  for(const nodes of Object.values(e.nodes))for(const node of nodes)assert.equal(node.innerHTML,'untouched markup');
  await e.pages.product(1);
  assert.equal(e.ctx.document.title,product().name+' · '+name);
  await e.pages.store(2);
  assert.equal(e.ctx.document.title,'店铺 2<script> · '+name);
  e.settings={...defaults,site_name:'第二站点',announcement:'',footer_text:''};
  await e.run('loadSystemSettings()');
  assert.equal(e.ctx.document.title,'店铺 2<script> · 第二站点');
  assert.equal(e.nodes['[data-system-announcement]'][0].hidden,true);
  assert.equal(e.nodes['[data-system-footer]'][0].hidden,true);
  e.pages.catalog({home:true});
  assert.equal(e.ctx.document.title,'第二站点');
}

async function latePublicRequestsAndOldCatalogPagesCannotOverwriteNewSettings() {
  const e=storefront(), base=e.respond, first=deferred();
  let settingsReads=0;
  e.respond=url=>url==='/api/system/settings'
    ? (++settingsReads===1?first.promise:response({...defaults,catalog_page_size:48,site_name:'最新站点'})):base(url);
  const old=e.run('loadSystemSettings()');
  await e.run('loadSystemSettings()');
  first.resolve(response({...defaults,catalog_page_size:12,site_name:'旧站点'}));
  assert.equal(await old,false);
  assert.equal(e.state.systemSettings.site_name,'最新站点');
  const catalog=deferred();
  e.respond=url=>url.startsWith('/api/products?')?catalog.promise:response({...defaults,catalog_page_size:36});
  e.state.page=4;
  e.element('#product-grid').innerHTML='old page';
  const oldProducts=e.run('loadProducts()');
  await e.run('loadSystemSettings()');
  assert.equal(e.state.page,1);
  catalog.resolve(response({items:[product(99)],total:100,page:4,page_size:48}));
  await oldProducts;
  assert.equal(e.element('#product-grid').innerHTML,'old page');
  e.respond=base;
  await e.run('loadProducts()');
  const query=new URL(e.calls.at(-1).url,'http://testserver').searchParams;
  assert.equal(query.get('page'),'1');assert.equal(query.get('page_size'),'36');
}

async function brandChangesPreserveProductNamesAndLiteralReplacementCharacters() {
  const e=storefront(),base=e.respond;
  e.respond=url=>url==='/api/products/1'?response({...product(),name:'黑马商城联名杯'}):base(url);
  await e.pages.product(1);
  assert.equal(e.ctx.document.title,'黑马商城联名杯 · 黑马商城');
  e.settings={...defaults,site_name:'新商城'};await e.run('loadSystemSettings()');
  assert.equal(e.ctx.document.title,'黑马商城联名杯 · 新商城',
    'Only the title brand suffix may change when a product begins with the old brand');
  for(const name of ['$&',"$'",'$'+String.fromCharCode(96),'$$']) {
    e.settings={...defaults,site_name:name};await e.run('loadSystemSettings()');
    e.pages.catalog({home:true});
    assert.equal(e.ctx.document.title,name,'A legal brand name must be rendered literally');
  }
}

function publicPageSettingsSnapshot(e) {
  return Object.fromEntries(['site-name','announcement','page-size-select','footer-text','language-select','status','error','retry','values']
    .map(name=>{const element=e.element('#page-settings-'+name);return[name,{text:element.textContent,value:element.value,hidden:element.hidden}];}));
}

async function pageSettingsTemplateExposesPublicSettingsAndProtectedGlobalFields() {
  const template=fs.readFileSync('app/templates/index.html','utf8');
  const button=template.match(/<button\b[^>]*id="page-settings-button"[^>]*>[\s\S]*?<\/button>/)?.[0];
  assert.equal(button,undefined,'The replaced page settings header entry must be removed');
  const personalScript=fs.readFileSync('app/static/personal_preferences.js','utf8');
  assert(template.includes('personal_preferences.js'),'The shared personal settings module must be loaded');
  assert.match(personalScript,/id="personal-settings-button"/,'The shared module supplies the personal settings entry');
  const dialog=template.match(/<dialog\b[^>]*id="page-settings-dialog"[^>]*>[\s\S]*?<\/dialog>/)?.[0];
  assert(dialog,'Use the native dialog for the public settings summary');
  for(const field of ['site-name','announcement','footer-text'])
    assert.match(dialog,new RegExp('<dd\\b[^>]*id="page-settings-'+field+'"'));
  assert.match(dialog,/<[^>]*id="page-settings-status"[^>]*role="status"/);
  assert.match(dialog,/<[^>]*id="page-settings-error"[^>]*role="alert"/);
  assert.match(dialog,/<p\b[^>]*id="page-settings-permission"[^>]*>[^<]*终端管理员[^<]*全站/);
  const link=dialog.match(/<a\b[^>]*id="page-settings-admin-link"[^>]*>/)?.[0];
  assert(link);assert.match(link,/href="\/admin#settings"/);assert.match(link,/\bhidden\b/);
}

async function publicPageSettingsAreReadableForEveryRoleAndOnlySuperAdminsCanManage() {
  const identities=[null,{id:2,name:'顾客',role:'customer',is_active:1},
    {id:3,name:'店铺管理员',role:'admin',is_active:1,is_super_admin:0,store_id:2},
    {...superAdmin(),is_active:0},{...superAdmin(),role:'customer'},superAdmin()];
  for(const user of identities) {
    const e=storefront();e.state.user=user;e.run('updateAccount()');
    assert.equal(e.element('#page-settings-button').hidden,false);
    await e.fire('#page-settings-button','click');await turn();
    assert.equal(e.element('#page-settings-dialog').open,true);
    assert.equal(e.element('#page-settings-values').hidden,false);
    assert.equal(e.element('#page-settings-site-name').textContent,defaults.site_name);
    assert.equal(e.element('#page-settings-announcement').textContent,defaults.announcement);
    assert.equal(e.element('#page-settings-page-size-select').value,'24');
    assert.equal(e.element('#page-settings-footer-text').textContent,defaults.footer_text);
    assert.equal(e.element('#page-settings-language-select').value,'zh-CN');
    const canManage=user?.role==='admin'&&Boolean(user?.is_active)&&Boolean(user?.is_super_admin);
    assert.equal(e.element('#page-settings-admin-link').hidden,!canManage);
    assert.equal(e.calls.filter(call=>call.url==='/api/system/settings').length,1);
    assert(e.calls.every(call=>!call.options.method||call.options.method==='GET'),'Opening page settings must be read-only');
    assert(!e.calls.some(call=>call.url.startsWith('/api/admin/')),'The public dialog must use the public endpoint');
    e.element('#page-settings-dialog').close();
    assert.equal(e.element('#page-settings-dialog').open,false);
  }
}

async function publicPageSettingsRenderUntrustedValuesAsText() {
  const e=storefront(),fields=['site-name','announcement','page-size','footer-text','language'];
  for(const field of fields)Object.defineProperty(e.element('#page-settings-'+field),'innerHTML',{
    configurable:true,get(){return 'unchanged markup';},set(){assert.fail('Public settings values must use textContent');},
  });
  e.settings={...defaults,site_name:'<img src=x onerror=alert(1)>',announcement:'<svg onload=alert(2)>',
    catalog_page_size:36,footer_text:'<script>alert(3)</script>',language:'en-US'};
  await e.fire('#page-settings-button','click');await turn();
  assert.equal(e.element('#page-settings-site-name').textContent,e.settings.site_name);
  assert.equal(e.element('#page-settings-announcement').textContent,e.settings.announcement);
  assert.equal(e.element('#page-settings-footer-text').textContent,e.settings.footer_text);
  assert.equal(e.element('#page-settings-page-size-select').value,'36');
  assert.equal(e.element('#page-settings-language-select').value,'en-US');
}

async function publicPageSettingsAcceptLegacyResponsesWithoutLanguage() {
  const e=storefront();e.settings={...defaults,language:'en-US'};
  await e.run('loadSystemSettings()');assert.equal(e.state.systemSettings.language,'en-US');
  delete e.settings.language;
  await e.fire('#page-settings-button','click');await turn();
  assert.equal(e.element('#page-settings-values').hidden,false);
  assert.equal(e.state.systemSettings.language,'zh-CN');
  assert.equal(e.element('#page-settings-language-select').value,'zh-CN');
  assert.equal(e.element('#page-settings-error').textContent,'');
}

async function publicPageSettingsExplainFailuresAndRetryWithoutWriting() {
  const e=storefront(),base=e.respond;
  e.respond=url=>url==='/api/system/settings'?Promise.reject(new TypeError('offline')):base(url);
  await e.fire('#page-settings-button','click');await turn();
  assert.equal(e.element('#page-settings-dialog').open,true);
  assert.equal(e.element('#page-settings-values').hidden,true);
  assert(e.element('#page-settings-error').textContent.trim());
  assert.equal(e.element('#page-settings-retry').hidden,false);
  e.respond=base;e.settings={...defaults,site_name:'重试后当前设置',catalog_page_size:48};
  await e.fire('#page-settings-retry','click');await turn();
  assert.equal(e.element('#page-settings-site-name').textContent,'重试后当前设置');
  assert.equal(e.element('#page-settings-page-size-select').value,'48');
  assert.equal(e.element('#page-settings-values').hidden,false);
  assert.equal(e.element('#page-settings-error').textContent,'');
  assert.equal(e.element('#page-settings-retry').hidden,true);
  assert.equal(e.calls.filter(call=>call.url==='/api/system/settings').length,2);
  assert(e.calls.every(call=>!call.options.method||call.options.method==='GET'));
}

async function closedOrReopenedPageSettingsIgnoreLateSuccessAndFailure() {
  for(const oldResponse of [response({...defaults,site_name:'迟到旧站点'}),response({detail:'迟到失败'},503)]) {
    const e=storefront(),wait=deferred(),base=e.respond;
    e.respond=url=>url==='/api/system/settings'?wait.promise:base(url);
    const opening=e.fire('#page-settings-button','click');await turn();
    assert.equal(e.element('#page-settings-dialog').open,true);
    e.element('#page-settings-dialog').close();
    const closed=publicPageSettingsSnapshot(e);
    wait.resolve(oldResponse);await opening;await turn();
    assert.equal(e.element('#page-settings-dialog').open,false);
    assert.deepEqual(publicPageSettingsSnapshot(e),closed,'Closing the dialog must invalidate pending presentation updates');

    const next=deferred();e.respond=url=>url==='/api/system/settings'?next.promise:base(url);
    const stale=e.fire('#page-settings-button','click');await turn();
    e.element('#page-settings-dialog').close();
    e.respond=base;e.settings={...defaults,site_name:'重新打开后的最新设置'};
    await e.fire('#page-settings-button','click');await turn();
    const latest=publicPageSettingsSnapshot(e);
    assert.equal(e.element('#page-settings-site-name').textContent,'重新打开后的最新设置');
    next.resolve(oldResponse);await stale;await turn();
    assert.deepEqual(publicPageSettingsSnapshot(e),latest,'Old success or failure must not overwrite a reopened dialog');
  }
}

async function publicPageSettingsPermissionsFollowTheCurrentIdentityDuringRequests() {
  const e=storefront();e.state.user=superAdmin();e.run('updateAccount()');
  await e.fire('#page-settings-button','click');await turn();
  assert.equal(e.element('#page-settings-admin-link').hidden,false);
  for(const user of [null,{...superAdmin(),role:'customer'},
    {...superAdmin(),is_super_admin:0,store_id:2},{...superAdmin(),is_active:0},superAdmin()]) {
    e.state.user=user;e.run('updateAccount()');
    assert.equal(e.element('#page-settings-admin-link').hidden,!(user?.role==='admin'&&user?.is_active&&user?.is_super_admin));
  }
  for(const [before,after,visible] of [[superAdmin(),null,false],[null,superAdmin(),true],
    [superAdmin(),{...superAdmin(),is_active:0},false]]) {
    const wait=deferred(),base=e.respond;e.state.user=before;e.run('updateAccount()');
    e.respond=url=>url==='/api/system/settings'?wait.promise:base(url);
    const loading=e.fire('#page-settings-retry','click');await turn();
    e.state.user=after;
    wait.resolve(response({...defaults,site_name:'当前账号读取'}));await loading;await turn();
    assert.equal(e.element('#page-settings-admin-link').hidden,!visible,'Request completion must use the current identity');
    e.respond=base;
  }
}

async function publicPageSettingsFollowTheNewestOverlappingPublicRequest() {
  for(const finishFirst of ['dialog','background'])for(const success of [true,false]) {
    const e=storefront();e.settings={...defaults,site_name:'过去缓存的站点'};
    await e.run('loadSystemSettings()');
    const dialogRead=deferred(),backgroundRead=deferred(),base=e.respond;let reads=0;
    e.respond=url=>url==='/api/system/settings'?(++reads===1?dialogRead.promise:backgroundRead.promise):base(url);
    const opening=e.fire('#page-settings-button','click');await turn();
    const background=e.run('loadSystemSettings()');await turn();
    const oldResponse=response({...defaults,site_name:'已过期的弹窗响应'});
    const latestResponse=success?response({...defaults,site_name:'后台最新配置'}):response({detail:'最新请求失败'},503);
    if(finishFirst==='dialog') {
      dialogRead.resolve(oldResponse);await opening;await turn();
      assert.equal(e.element('#page-settings-error').textContent,'','A superseded response must not prematurely report failure');
      assert.equal(e.element('#page-settings-values').hidden,true,'Wait for the latest public settings request');
      backgroundRead.resolve(latestResponse);await background;await turn();
    } else {
      backgroundRead.resolve(latestResponse);await background;await turn();
      const latest=publicPageSettingsSnapshot(e);
      dialogRead.resolve(oldResponse);await opening;await turn();
      assert.deepEqual(publicPageSettingsSnapshot(e),latest,'A superseded dialog request must not overwrite the latest background result');
    }
    assert.equal(e.element('#page-settings-values').hidden,!success);
    assert.equal(e.element('#page-settings-error').hidden,success);
    assert.equal(e.element('#page-settings-retry').hidden,success);
    if(success) {
      assert.equal(e.element('#page-settings-site-name').textContent,'后台最新配置');
      assert.equal(e.element('#page-settings-error').textContent,'');
    } else {
      assert(e.element('#page-settings-error').textContent.trim(),'A real latest-request failure must not be hidden by old cached settings');
    }
  }
}

async function pageSettingsPaginationRestartsTheCatalogWithoutLosingFiltersOrLeavingItBusy() {
  const e=storefront(),oldRead=deferred(),base=e.respond;let reads=0;
  Object.assign(e.state,{page:3,q:'保持搜索',category:'数码科技',sort:'price_desc',storeId:2});
  e.respond=url=>url.startsWith('/api/products?')?(++reads===1?oldRead.promise:response({
    items:[product(88)],total:100,page:1,page_size:36})):base(url);
  const pending=e.run('loadProducts()');await turn();
  assert.equal(e.element('#product-grid').getAttribute('aria-busy'),'true');
  e.settings={...defaults,catalog_page_size:36};
  await e.fire('#page-settings-button','click');await turn();
  assert.equal(reads,2,'A settings read that changes page size must replace the invalidated catalog request');
  const requests=e.calls.filter(call=>call.url.startsWith('/api/products?'));
  const query=new URL(requests.at(-1).url,'http://testserver').searchParams;
  for(const [key,value] of Object.entries({page:'1',page_size:'36',q:'保持搜索',category:'数码科技',sort:'price_desc',store_id:'2'}))
    assert.equal(query.get(key),value);
  assert.equal(e.state.products[0].id,88);assert.equal(e.state.page,1);
  assert.equal(e.element('#product-grid').getAttribute('aria-busy'),null);
  oldRead.resolve(response({items:[product(99)],total:100,page:3,page_size:24}));await pending;
  assert.equal(e.state.products[0].id,88,'The previous page must not overwrite refreshed results');
  assert.equal(e.element('#product-grid').getAttribute('aria-busy'),null);
  await e.fire('#page-settings-button','click');await turn();
  assert.equal(reads,2,'Reading an unchanged page size must not duplicate catalog requests');
}

async function pageSettingsDoNotRefreshTheHiddenCatalogOnProductDetails() {
  const e=storefront();await e.pages.product(1);
  const detail=e.element('#product-detail').innerHTML,requests=e.calls.filter(call=>call.url.startsWith('/api/products?')).length;
  e.settings={...defaults,catalog_page_size:48};
  await e.fire('#page-settings-button','click');await turn();
  assert.equal(e.pages.isProduct(),true);assert.equal(e.location.pathname,'/products/1');
  assert.equal(e.element('#product-detail').innerHTML,detail);
  assert.equal(e.calls.filter(call=>call.url.startsWith('/api/products?')).length,requests);
}

const preferenceKey=userId=>'heima-mall:page-preferences:v1:'+(userId===undefined?'guest':'user:'+userId);
async function savePagePreferences(e,language='en-US',pageSize=36) {
  e.element('#page-settings-language-select').value=language;
  e.element('#page-settings-page-size-select').value=String(pageSize);
  await e.fire('#page-settings-preferences-form','submit');await turn();
}

async function everyoneCanChangeOnlyPersonalLanguageAndPagination() {
  const template=fs.readFileSync('app/templates/index.html','utf8');
  for(const [field,values] of [['language',['zh-CN','en-US']],['page-size',['12','24','36','48']]]) {
    const select=template.match(new RegExp('<select\\b[^>]*id="page-settings-'+field+'-select"[^>]*>[\\s\\S]*?<\\/select>'))?.[0];
    assert(select,'Personal '+field+' must be an editable select');
    for(const value of values)assert(select.includes('value="'+value+'"'));
  }
  for(const user of [null,{id:7,name:'顾客',role:'customer',is_active:1},
    {id:8,name:'店铺管理员',role:'admin',is_active:1,store_id:2}]) {
    const storage=memoryStorage(),e=storefront(storage);e.state.user=user;e.run('updateAccount()');
    await e.fire('#page-settings-button','click');await turn();
    await savePagePreferences(e);
    assert.equal(e.state.systemSettings.language,'en-US');
    assert.equal(e.state.systemSettings.catalog_page_size,36);
    assert.equal(e.documentElement.lang,'en-US');
    assert.deepEqual(JSON.parse(storage.getItem(preferenceKey(user?.id))),{language:'en-US',catalog_page_size:36});
    assert.equal(e.state.globalSystemSettings.language,'zh-CN');
    assert.equal(e.state.globalSystemSettings.catalog_page_size,24);
    assert.equal(e.element('#page-settings-site-name').textContent,defaults.site_name);
    assert.equal(e.element('#page-settings-announcement').textContent,defaults.announcement);
    assert.equal(e.element('#page-settings-footer-text').textContent,defaults.footer_text);
    assert.equal(e.element('#page-settings-admin-link').hidden,true);
    assert(e.calls.every(call=>!call.options.method||call.options.method==='GET'));
    assert(!e.calls.some(call=>call.url.startsWith('/api/admin/')));
  }
}

async function personalPreferencesPersistAcrossReloadsAndDoNotAffectOtherBrowsers() {
  const storage=memoryStorage(),e=storefront(storage);await e.fire('#page-settings-button','click');await turn();
  await savePagePreferences(e,'en-US',48);
  const reloaded=storefront(storage);await reloaded.run('loadSystemSettings()');
  assert.equal(reloaded.state.systemSettings.language,'en-US');
  assert.equal(reloaded.state.systemSettings.catalog_page_size,48);
  const other=storefront(memoryStorage());await other.run('loadSystemSettings()');
  assert.equal(other.state.systemSettings.language,'zh-CN');assert.equal(other.state.systemSettings.catalog_page_size,24);
}

async function guestAndAccountPreferencesRemainIsolatedOnIdentityChanges() {
  const storage=memoryStorage(),e=storefront(storage);await e.fire('#page-settings-button','click');await turn();
  await savePagePreferences(e,'en-US',12);
  const first={id:7,name:'账号一',role:'customer',is_active:1};
  const second={id:8,name:'账号二',role:'customer',is_active:1};
  e.state.user=first;e.run('updateAccount()');await turn();
  assert.equal(e.state.systemSettings.language,'zh-CN');assert.equal(e.state.systemSettings.catalog_page_size,24);
  await savePagePreferences(e,'zh-CN',48);
  e.state.user=second;e.run('updateAccount()');await turn();
  assert.equal(e.state.systemSettings.language,'zh-CN');assert.equal(e.state.systemSettings.catalog_page_size,24);
  await savePagePreferences(e,'en-US',36);
  for(const [user,language,pageSize] of [[first,'zh-CN',48],[null,'en-US',12],[second,'en-US',36]]) {
    e.state.user=user;e.run('updateAccount()');await turn();
    assert.equal(e.state.systemSettings.language,language);assert.equal(e.state.systemSettings.catalog_page_size,pageSize);
    assert.equal(e.element('#page-settings-language-select').value,language);
    assert.equal(e.element('#page-settings-page-size-select').value,String(pageSize));
  }
  const reloaded=storefront(storage);reloaded.state.user=first;reloaded.run('updateAccount()');
  await reloaded.run('loadSystemSettings()');
  assert.equal(reloaded.state.systemSettings.catalog_page_size,48);
  assert.equal(JSON.parse(storage.getItem(preferenceKey())).catalog_page_size,12);
}

async function globalRefreshPreservesOverridesAndResetAdoptsTheLatestDefaults() {
  const storage=memoryStorage(),e=storefront(storage);await e.fire('#page-settings-button','click');await turn();
  await savePagePreferences(e,'zh-CN',36);
  e.settings={...defaults,site_name:'后台改名',language:'en-US',catalog_page_size:48};
  assert.equal(await e.run('loadSystemSettings()'),true);
  assert.equal(e.state.systemSettings.language,'zh-CN');assert.equal(e.state.systemSettings.catalog_page_size,36);
  assert.equal(e.state.systemSettings.site_name,'后台改名');
  assert.equal(e.state.globalSystemSettings.language,'en-US');assert.equal(e.state.globalSystemSettings.catalog_page_size,48);
  await e.fire('#page-settings-reset-preferences','click');await turn();
  assert.equal(storage.getItem(preferenceKey()),null);
  assert.equal(e.state.systemSettings.language,'en-US');assert.equal(e.state.systemSettings.catalog_page_size,48);
  assert.equal(e.documentElement.lang,'en-US');
  assert(e.calls.every(call=>!call.options.method||call.options.method==='GET'));
}

async function invalidStoredOrSubmittedPreferencesCannotEscapeSupportedValues() {
  for(const stored of ['{broken','null','[]','"en-US"',...
    [{language:[],catalog_page_size:36},{language:'de-DE',catalog_page_size:24},
      {language:'en-US',catalog_page_size:true},{language:'en-US',catalog_page_size:'36'},
      {language:'en-US',catalog_page_size:13}].map(JSON.stringify)]) {
    const storage=memoryStorage();storage.setItem(preferenceKey(),stored);
    const e=storefront(storage);await e.run('loadSystemSettings()');
    assert(['zh-CN','en-US'].includes(e.state.systemSettings.language));
    assert([12,24,36,48].includes(e.state.systemSettings.catalog_page_size));
  }
  const storage=memoryStorage(),e=storefront(storage);await e.fire('#page-settings-button','click');await turn();
  const before=plain(e.state.systemSettings);
  for(const [language,pageSize] of [['de-DE',36],['',24],['en-US',13],['en-US','not-a-number']]) {
    await savePagePreferences(e,language,pageSize);
    assert.deepEqual(plain(e.state.systemSettings),before);
    assert.equal(storage.getItem(preferenceKey()),null);
    assert(e.element('#page-settings-preference-status').textContent.trim());
  }
}

async function storageFailuresKeepPreferencesInMemoryAndExplainTheLimitation() {
  const storage=memoryStorage(),e=storefront(storage);await e.fire('#page-settings-button','click');await turn();
  storage.setItem=()=>{throw new Error('blocked storage');};
  await savePagePreferences(e,'en-US',36);
  assert.equal(e.state.systemSettings.language,'en-US');assert.equal(e.state.systemSettings.catalog_page_size,36);
  assert.match(e.element('#page-settings-preference-status').textContent,/本次|无法|未能|浏览器/);
  await e.run('loadSystemSettings()');
  assert.equal(e.state.systemSettings.language,'en-US');assert.equal(e.state.systemSettings.catalog_page_size,36);
  const reloaded=storefront(storage);await reloaded.run('loadSystemSettings()');
  assert.equal(reloaded.state.systemSettings.language,'zh-CN');assert.equal(reloaded.state.systemSettings.catalog_page_size,24);
  const resetStorage=memoryStorage(),reset=storefront(resetStorage);
  await reset.fire('#page-settings-button','click');await turn();await savePagePreferences(reset,'en-US',48);
  resetStorage.removeItem=()=>{throw new Error('blocked storage');};
  await reset.fire('#page-settings-reset-preferences','click');await turn();
  assert.equal(reset.state.systemSettings.language,'zh-CN');assert.equal(reset.state.systemSettings.catalog_page_size,24);
  assert.match(reset.element('#page-settings-preference-status').textContent,/本次|无法|未能|浏览器/);
  const unreadable=storefront({getItem(){throw new Error('blocked read');},setItem(){},removeItem(){}});
  assert.equal(await unreadable.run('loadSystemSettings()'),true);
  assert.equal(unreadable.state.systemSettings.catalog_page_size,24);
}

async function personalLanguageChangesPreserveAuthenticationStateAndInputs() {
  const e=storefront();await e.fire('#page-settings-button','click');await turn();
  e.run('refreshCaptcha = () => { window.captchaRefreshes = (window.captchaRefreshes || 0) + 1; };');
  for(const mode of ['register','sms','login']) {
    e.run('setAuthMode('+JSON.stringify(mode)+')');
    e.element('#auth-error').textContent='保留错误';e.element('#auth-form [name="phone"]').value='13900000001';
    e.element('#auth-form [name="captcha_code"]').value='ABCD';
    const captchaReads=e.window.captchaRefreshes||0;
    for(const language of ['en-US','zh-CN']) {
      await savePagePreferences(e,language,24);
      assert.equal(e.state.authMode,mode);assert.equal(e.element('#auth-error').textContent,'保留错误');
      assert.equal(e.element('#auth-form [name="phone"]').value,'13900000001');
      assert.equal(e.element('#auth-form [name="captcha_code"]').value,'ABCD');
      assert.equal(e.window.captchaRefreshes||0,captchaReads);
      assert.equal(e.element('#auth-title').textContent,language==='en-US'
        ?mode==='register'?'Create your account':mode==='sms'?'Sign in with code':'Welcome back'
        :mode==='register'?'遇见你的新喜欢':'欢迎回来');
    }
  }
}

async function personalPageSizeRestartsPendingCatalogAndPreservesAllFilters() {
  const e=storefront(),oldRead=deferred(),base=e.respond;let reads=0;
  await e.fire('#page-settings-button','click');await turn();
  Object.assign(e.state,{page:3,q:'个人搜索',category:'数码科技',sort:'price_desc',storeId:2});
  e.respond=url=>url.startsWith('/api/products?')?(++reads===1?oldRead.promise:response({items:[product(77)],total:100,page:1,page_size:36})):base(url);
  const old=e.run('loadProducts()');await turn();
  await savePagePreferences(e,'en-US',36);
  assert.equal(reads,2);
  const latest=e.calls.filter(call=>call.url.startsWith('/api/products?')).at(-1);
  const query=new URL(latest.url,'http://testserver').searchParams;
  for(const [key,value] of Object.entries({q:'个人搜索',category:'数码科技',sort:'price_desc',store_id:'2',page:'1',page_size:'36'}))
    assert.equal(query.get(key),value);
  assert.equal(e.element('#product-grid').getAttribute('aria-busy'),null);assert.equal(e.state.products[0].id,77);
  oldRead.resolve(response({items:[product(99)],total:100,page:3,page_size:24}));await old;
  assert.equal(e.state.products[0].id,77);assert.equal(e.element('#product-grid').getAttribute('aria-busy'),null);
}

async function personalPreferencesDoNotNavigateAwayFromProductDetails() {
  const e=storefront();await e.pages.product(1);await e.fire('#page-settings-button','click');await turn();
  const detail=e.element('#product-detail').innerHTML;
  const reads=e.calls.filter(call=>call.url.startsWith('/api/products?')).length;
  await savePagePreferences(e,'en-US',48);
  assert.equal(e.state.systemSettings.language,'en-US');assert.equal(e.state.systemSettings.catalog_page_size,48);
  assert.equal(e.pages.isProduct(),true);assert.equal(e.location.pathname,'/products/1');
  assert.equal(e.element('#product-detail').innerHTML,detail);
  assert.equal(e.calls.filter(call=>call.url.startsWith('/api/products?')).length,reads);
}

async function sameAccountSyncPreservesPreferenceDraftsAndIdentityChangesDiscardThem() {
  const e=storefront();e.state.user={id:7,name:'当前顾客',role:'customer',is_active:1};e.run('updateAccount()');
  await e.fire('#page-settings-button','click');await turn();
  e.element('#page-settings-language-select').value='en-US';
  await e.fire('#page-settings-language-select','change');
  e.element('#page-settings-page-size-select').value='36';
  await e.fire('#page-settings-page-size-select','input');
  e.state.user={...e.state.user,name:'同账号刷新'};e.run('updateAccount()');
  e.settings={...defaults,announcement:'全站新公告',catalog_page_size:48};
  await e.run('loadSystemSettings()');
  assert.equal(e.element('#page-settings-language-select').value,'en-US');
  assert.equal(e.element('#page-settings-page-size-select').value,'36');
  assert.equal(e.state.systemSettings.language,'zh-CN','An unsaved language draft must not silently apply');
  assert.equal(e.state.systemSettings.catalog_page_size,48,'Global defaults still apply until personal preferences are saved');
  assert.equal(e.element('#page-settings-announcement').textContent,'全站新公告');
  e.state.user={id:8,name:'另一个顾客',role:'customer',is_active:1};e.run('updateAccount()');await turn();
  assert.equal(e.element('#page-settings-language-select').value,'zh-CN');
  assert.equal(e.element('#page-settings-page-size-select').value,'48');
  assert.equal(e.state.systemSettings.language,'zh-CN');assert.equal(e.state.systemSettings.catalog_page_size,48);
}

async function adminRequiresLoadedSettingsAndSuperAdminPermission() {
  const e=adminEditor();
  assert.equal(e.element('#system-settings-fields').disabled,true);
  await e.submit();assert.equal(e.calls.length,0);
  for(const user of [null,{id:2,role:'customer',is_active:1,is_super_admin:1},
    {id:3,role:'admin',is_active:1,is_super_admin:0,store_id:2},
    {id:4,role:'admin',is_active:0,is_super_admin:1}]) {
    e.state.user=user;e.editor.applyPermissions();
    const before=e.calls.length;
    await e.editor.load();await e.submit();
    assert.equal(e.calls.length,before);
    assert.equal(e.nav.hidden,true);
    assert.equal(e.element('#system-settings-fields').disabled,true);
  }
  e.state.user=superAdmin();e.editor.applyPermissions();
  assert.equal(e.nav.hidden,false);
  assert.equal(e.element('#system-settings-save').disabled,true);
  const base=e.respond;e.respond=async()=>response({detail:'load failed'},503);
  await e.editor.load();
  assert.match(e.element('#system-settings-error').textContent,/load failed/);
  assert.equal(e.element('#system-settings-save').disabled,true);
  const count=e.calls.length;await e.submit();assert.equal(e.calls.length,count);
  e.respond=base;await e.editor.load();
  assert.equal(e.element('#system-settings-fields').disabled,false);
  assert.equal(e.element('#system-settings-error').textContent,'');
  assert.equal(e.element('#system-site-name').value,defaults.site_name);
  assert.equal(e.editor.isDirty(),false);
  for(const section of ['settings','stores','support','coupons'])assert.equal(e.run('window.adminFeatures.handles('+JSON.stringify(section)+')'),true);
  assert.equal(e.run('window.adminFeatures.handles("unknown")'),false);
}

async function dirtyFormNeedsExplicitReloadAndSuccessfulSaveUsesLoadedVersion() {
  const e=adminEditor();await e.run('window.adminFeatures.load()');
  e.element('#system-site-name').value='未保存名称';
  assert.equal(e.editor.isDirty(),true);
  const before=e.calls.length;e.settings={...e.settings,site_name:'服务端新值',version:8};
  await e.editor.load();assert.equal(e.calls.length,before);
  assert.equal(e.element('#system-site-name').value,'未保存名称');
  await e.fire('#system-settings-reload','click');
  assert.equal(e.element('#system-site-name').value,'服务端新值');
  assert.equal(e.editor.isDirty(),false);
  e.element('#system-site-name').value='  新名称  ';
  e.element('#system-page-size').value='48';
  e.element('#system-language').value='en-US';
  await e.submit();
  const saved=e.calls.find(call=>call.options.method==='PUT');
  assert.deepEqual(JSON.parse(saved.options.body),{site_name:'  新名称  ',announcement:defaults.announcement,
    catalog_page_size:48,footer_text:defaults.footer_text,language:'en-US',version:8});
  assert.equal(e.element('#system-site-name').value,'新名称');
  assert.equal(e.editor.isDirty(),false);
  assert.equal(e.element('#system-settings-save').disabled,false);
  assert.deepEqual(plain(e.published),[{resource:'system-settings'}]);
  assert.match(e.element('#system-settings-status').textContent,/已保存/);
  e.element('#system-announcement').value='再保存';await e.submit();
  assert.equal(JSON.parse(e.calls.filter(call=>call.options.method==='PUT').at(-1).options.body).version,9);
}

async function adminLanguageSelectionIsDirtyPersistedAndRestoredOnlyOnSave() {
  const e=adminEditor();await e.editor.load();
  assert.equal(e.element('#system-language').value,'zh-CN');
  e.element('#system-language').value='en-US';
  await e.fire('#system-language','change');
  assert.equal(e.editor.isDirty(),true);
  const count=e.calls.length;await e.editor.load();
  assert.equal(e.calls.length,count,'A dirty language choice must not be overwritten by a background refresh');
  assert.equal(e.element('#system-language').value,'en-US');
  await e.submit();
  assert.equal(e.settings.language,'en-US');
  assert.equal(e.editor.isDirty(),false);
  await e.fire('#system-settings-defaults','click');
  assert.equal(e.element('#system-language').value,'zh-CN');
  assert.equal(e.editor.isDirty(),true,'Restoring defaults must stage the default locale');
  await e.submit();
  assert.equal(e.settings.language,'zh-CN');
  assert.equal(e.editor.isDirty(),false);
}

async function conflictAndOtherSaveFailuresKeepUnsavedInput() {
  const e=adminEditor();await e.editor.load();
  const original=e.respond;
  e.element('#system-site-name').value='仍要保留的输入';
  e.respond=async(path,options)=>options.method==='PUT'?response({detail:'stale'},409):original(path,options);
  await e.submit();
  assert.equal(e.element('#system-site-name').value,'仍要保留的输入');
  assert.equal(e.editor.isDirty(),true);
  assert.match(e.element('#system-settings-error').textContent,/保留.*重新加载/);
  assert.equal(e.calls.filter(call=>!call.options.method).length,1,'Conflict must not silently reload over edits');
  assert.equal(e.published.length,0);
  assert.equal(e.element('#system-settings-save').disabled,false);
  const unsafe='<img src=x onerror=alert(1)>';
  e.element('#system-settings-error').innerHTML='untouched';
  e.respond=async()=>response({detail:unsafe},503);await e.submit();
  assert.equal(e.element('#system-settings-error').textContent,unsafe+'；操作结果待确认，请先刷新或查询状态，勿重复提交。');
  assert.equal(e.element('#system-settings-error').innerHTML,'untouched');
  assert.equal(e.element('#system-site-name').value,'仍要保留的输入');
}

async function savingDisablesDuplicateSubmissionsAndReload() {
  const e=adminEditor();await e.editor.load();
  const wait=deferred(), base=e.respond;
  e.respond=(path,options)=>options.method==='PUT'?wait.promise:base(path,options);
  e.element('#system-page-size').value='12';
  const pending=e.submit();await turn();
  assert.equal(e.element('#system-settings-save').disabled,true);
  assert.equal(e.element('#system-settings-reload').disabled,true);
  assert.equal(e.element('#system-settings-defaults').disabled,true);
  assert.equal(e.element('#system-settings-form').attributes['aria-busy'],'true');
  const before=e.calls.length;
  await e.submit();await e.editor.load({force:true});
  assert.equal(e.calls.length,before);
  wait.resolve(response({...defaults,catalog_page_size:12,version:4,updated_at:'2026-12-01T02:00:00Z'}));
  await pending;
  assert.equal(e.calls.filter(call=>call.options.method==='PUT').length,1);
  assert.equal(e.element('#system-settings-save').disabled,false);
  assert.equal(e.element('#system-settings-form').attributes['aria-busy'],undefined);
  assert.equal(e.editor.isDirty(),false);
  assert.equal(e.published.length,1);
}

async function resetAndIdentitySwitchInvalidatePendingReadsAndWrites() {
  const e=adminEditor(), first=deferred(), base=e.respond;
  e.respond=()=>first.promise;
  const pending=e.editor.load();await turn();
  e.run('showAuth()');
  assert.equal(e.state.user,null);
  e.state.user={...superAdmin(),id:2};e.settings={...defaults,site_name:'新账号读取',version:10};e.respond=base;
  await e.editor.load();
  first.resolve(response({...defaults,site_name:'旧账号读取',version:4}));await pending;
  assert.equal(e.element('#system-site-name').value,'新账号读取');
  assert.equal(e.editor.isDirty(),false);
  const write=deferred();e.respond=(path,options)=>options.method==='PUT'?write.promise:base(path,options);
  e.element('#system-site-name').value='旧账号待保存';
  const saving=e.submit();await turn();e.run('showAuth()');
  assert.equal(e.element('#system-settings-save').disabled,true);
  e.state.user={...superAdmin(),id:3};e.settings={...defaults,site_name:'第三账号读取',version:20};e.respond=base;
  await e.editor.load();
  const status=e.element('#system-settings-status').textContent;
  write.resolve(response({...defaults,site_name:'迟到的保存结果',version:11}));await saving;
  assert.equal(e.element('#system-site-name').value,'第三账号读取');
  assert.equal(e.element('#system-settings-status').textContent,status);
  assert.equal(e.published.length,0);
  e.element('#system-site-name').value='第三账号编辑';await e.submit();
  assert.equal(JSON.parse(e.calls.filter(call=>call.options.method==='PUT').at(-1).options.body).version,20);
}

async function sameAccountBroadcastDuringReadKeepsSuccessfulResult() {
  const e=adminEditor(),wait=deferred(),base=e.respond;
  e.respond=(path,options)=>path==='/api/admin/system/settings'?wait.promise:base(path,options);
  const pending=e.editor.load();await turn();
  e.currentUser={...superAdmin(),name:'同账号资料刷新'};
  await e.run('channel.onmessage({data:{resource:"users"}})');await turn();
  wait.resolve(response({...defaults,site_name:'读取成功',version:7}));await pending;
  assert.equal(e.state.user.name,'同账号资料刷新');
  assert.equal(e.element('#system-site-name').value,'读取成功');
  assert.equal(e.element('#system-settings-save').disabled,false);
  assert.equal(e.editor.isDirty(),false);
}

async function sameAccountBroadcastDuringSaveKeepsSuccessfulResultAndVersion() {
  const e=adminEditor();await e.editor.load();
  const wait=deferred(),base=e.respond;
  e.respond=(path,options)=>options.method==='PUT'?wait.promise:base(path,options);
  e.element('#system-site-name').value='保存成功';
  const pending=e.submit();await turn();
  e.currentUser={...superAdmin(),name:'同账号资料刷新'};
  await e.run('channel.onmessage({data:{resource:"users"}})');await turn();
  wait.resolve(response({...defaults,site_name:'保存成功',version:4,updated_at:'2026-12-01T02:00:00Z'}));
  await pending;
  assert.equal(e.state.user.name,'同账号资料刷新');
  assert.equal(e.element('#system-site-name').value,'保存成功');
  assert.match(e.element('#system-settings-status').textContent,/已保存/);
  assert.equal(e.editor.isDirty(),false);
  assert.deepEqual(plain(e.published),[{resource:'system-settings'}]);
  e.respond=base;e.element('#system-announcement').value='下一次保存';await e.submit();
  assert.equal(JSON.parse(e.calls.filter(call=>call.options.method==='PUT').at(-1).options.body).version,4);
}

async function crossTabAccountChangeResetsDirtyFormAndLoadsNewAccount() {
  const e=adminEditor();await e.editor.load();
  e.element('#system-site-name').value='旧账号未保存';assert.equal(e.editor.isDirty(),true);
  e.currentUser={...superAdmin(),id:20,name:'另一个管理员'};
  e.settings={...defaults,site_name:'新账号当前设置',version:20};
  e.run('location.hash="#settings"');
  await e.run('channel.onmessage({data:{resource:"session"}})');await turn();
  assert.equal(e.state.user.id,20);
  assert.equal(e.element('#system-site-name').value,'新账号当前设置');
  assert.equal(e.editor.isDirty(),false);
  assert.equal(e.element('#system-settings-save').disabled,false);
  e.element('#system-site-name').value='新账号编辑';await e.submit();
  assert.equal(JSON.parse(e.calls.filter(call=>call.options.method==='PUT').at(-1).options.body).version,20);
}

async function returningToDirtySettingsReleasesRefreshFromStaleDashboardLoad() {
  const e=adminEditor();await e.editor.load();
  e.element('#system-site-name').value='仍然保留的草稿';
  const wait=deferred(),base=e.respond;
  e.respond=(path,options)=>path==='/api/admin/dashboard'?wait.promise:base(path,options);
  const pending=e.run('navigate("dashboard")');await turn();
  assert.equal(e.element('#admin-refresh').disabled,true);
  await e.run('navigate("settings")');
  wait.resolve(response({}));await pending;
  assert.equal(e.element('#admin-refresh').disabled,false);
  assert.equal(e.element('#system-site-name').value,'仍然保留的草稿');
  assert.equal(e.editor.isDirty(),true);
}

async function lateAuthFailuresFromPreviousAccountCannotLogOutNewAccount() {
  for(const status of [401,403])for(const method of ['GET','PUT']) {
    const e=adminEditor(),base=e.respond,wait=deferred();
    if(method==='PUT')await e.editor.load();
    e.respond=()=>wait.promise;
    const pending=method==='PUT'?e.submit():e.editor.load();await turn();
    e.run('showAuth()');
    e.state.user={...superAdmin(),id:2};e.settings={...defaults,site_name:'新账号',version:5};
    e.respond=base;await e.editor.load();
    const before=e.element('#system-settings-status').textContent;
    wait.resolve(response({detail:'请先登录'},status));await pending;
    assert.equal(e.state.user.id,2,method+' late '+status+' must not log out the current account');
    assert.equal(e.element('#system-site-name').value,'新账号');
    assert.equal(e.element('#system-settings-status').textContent,before);
    assert.equal(e.element('#system-settings-save').disabled,false);
    assert.equal(e.published.length,0);
  }
}

async function explicitRefreshExplainsDirtyDraftAndStatusTracksEdits() {
  const e=adminEditor();await e.editor.load();
  const savedStatus=e.element('#system-settings-status').textContent;
  e.element('#system-site-name').value='未保存名称';
  await e.fire('#system-site-name','input');
  assert.match(e.element('#system-settings-status').textContent,/尚未保存/);
  const reads=e.calls.filter(call=>call.path==='/api/admin/system/settings').length;
  await e.fire('#admin-refresh','click');
  assert.equal(e.calls.filter(call=>call.path==='/api/admin/system/settings').length,reads);
  assert.equal(e.element('#system-site-name').value,'未保存名称');
  assert.match(e.element('#admin-toast').textContent,/先保存.*重新加载/);
  await e.run('navigate("settings")');
  assert.match(e.element('#system-settings-status').textContent,/尚未保存/);
  e.element('#system-site-name').value=defaults.site_name;await e.fire('#system-site-name','input');
  assert.equal(e.element('#system-settings-status').textContent,savedStatus);
}

async function restoreDefaultsIsStagedAndKeepsCurrentVersion() {
  const e=adminEditor();e.settings={...e.settings,site_name:'另一个站点',catalog_page_size:48};
  await e.editor.load();const before=e.calls.length;
  await e.fire('#system-settings-defaults','click');
  assert.equal(e.calls.length,before,'Restoring defaults must not silently write the database');
  assert.equal(e.element('#system-site-name').value,defaults.site_name);
  assert.equal(e.element('#system-page-size').value,'24');
  assert.equal(e.editor.isDirty(),true);
  assert.match(e.element('#system-settings-status').textContent,/默认值.*保存/);
  await e.submit();
  const {updated_at, ...editable}=defaults;
  assert.deepEqual(JSON.parse(e.calls.at(-1).options.body),{...editable,version:3});
}

async function unicodeValidationUsesCodePointsAndRejectsInvisibleCharacters() {
  const e=adminEditor();await e.editor.load();
  const fields=[['#system-site-name',60],['#system-announcement',120],['#system-footer-text',200]];
  for(const [selector,maximum] of fields) {
    e.element(selector).value='😀'.repeat(maximum);await e.fire(selector,'input');
    assert.equal(e.element(selector).validationMessage,'');
    const before=e.calls.length;await e.submit();assert.equal(e.calls.length,before+1);
    e.element(selector).value='😀'.repeat(maximum+1);await e.fire(selector,'input');
    assert.match(e.element(selector).validationMessage,/Unicode 码点/);
    const saved=e.calls.length;await e.submit();assert.equal(e.calls.length,saved);
    for(const character of ['\n','\t','\x00','\x7f','\u0085','\u200b','\u200d','\u202e','\u2060','\ufeff']) {
      e.element(selector).value='字'+character+'字';await e.fire(selector,'input');
      assert.match(e.element(selector).validationMessage,/控制字符.*格式字符/);
      const reads=e.calls.length;await e.submit();assert.equal(e.calls.length,reads);
    }
    e.element(selector).value=selector==='#system-site-name'?defaults.site_name:'';
  }
  const template=fs.readFileSync('app/templates/admin.html','utf8');
  for(const id of ['system-site-name','system-announcement','system-footer-text']) {
    const tag=template.match(new RegExp('<(?:input|textarea)[^>]*id="'+id+'"[^>]*>'))[0];
    assert(!tag.includes('maxlength'),'UTF-16 native maxlength must not reject legal code-point lengths');
  }
}

async function missingSettingsScriptShowsAnActionableFailure() {
  const e=adminEditor({settingsScript:false});
  await e.run('loadOptions()');assert.equal(e.nav.hidden,false);
  await e.run('navigate("settings")');
  assert.equal(e.state.section,'settings');
  assert.equal(e.element('#breadcrumb-current').textContent,'系统设置');
  assert.match(e.element('#system-settings-error').textContent,/组件加载失败.*刷新浏览器/);
  assert.equal(e.element('#admin-refresh').disabled,false);
  assert(!e.calls.some(call=>call.path==='/api/admin/settings'));
}

(async()=>{
  const checks=[initialSettingsPrecedeCatalogAndUseConfiguredPagination,publicFailuresRetainDefaultsOrLastGoodSettings,
    languageSettingsSwitchDocumentLocaleAndRejectInvalidPublicPayloads,
    languageRefreshPreservesAuthenticationModeAndDrafts,languageFollowsCatalogNavigationAndCategoryRebuilds,
    presentationIsTextOnlyAndTitlesFollowConfiguredName,latePublicRequestsAndOldCatalogPagesCannotOverwriteNewSettings,
    adminRequiresLoadedSettingsAndSuperAdminPermission,dirtyFormNeedsExplicitReloadAndSuccessfulSaveUsesLoadedVersion,
    adminLanguageSelectionIsDirtyPersistedAndRestoredOnlyOnSave,
    conflictAndOtherSaveFailuresKeepUnsavedInput,savingDisablesDuplicateSubmissionsAndReload,
    resetAndIdentitySwitchInvalidatePendingReadsAndWrites,
    brandChangesPreserveProductNamesAndLiteralReplacementCharacters,
    pageSettingsTemplateExposesPublicSettingsAndProtectedGlobalFields,
    publicPageSettingsAreReadableForEveryRoleAndOnlySuperAdminsCanManage,
    publicPageSettingsRenderUntrustedValuesAsText,publicPageSettingsAcceptLegacyResponsesWithoutLanguage,
    publicPageSettingsExplainFailuresAndRetryWithoutWriting,
    closedOrReopenedPageSettingsIgnoreLateSuccessAndFailure,
    publicPageSettingsPermissionsFollowTheCurrentIdentityDuringRequests,
    publicPageSettingsFollowTheNewestOverlappingPublicRequest,
    pageSettingsPaginationRestartsTheCatalogWithoutLosingFiltersOrLeavingItBusy,
    pageSettingsDoNotRefreshTheHiddenCatalogOnProductDetails,
    everyoneCanChangeOnlyPersonalLanguageAndPagination,
    personalPreferencesPersistAcrossReloadsAndDoNotAffectOtherBrowsers,
    guestAndAccountPreferencesRemainIsolatedOnIdentityChanges,
    globalRefreshPreservesOverridesAndResetAdoptsTheLatestDefaults,
    invalidStoredOrSubmittedPreferencesCannotEscapeSupportedValues,
    storageFailuresKeepPreferencesInMemoryAndExplainTheLimitation,
    personalLanguageChangesPreserveAuthenticationStateAndInputs,
    personalPageSizeRestartsPendingCatalogAndPreservesAllFilters,
    personalPreferencesDoNotNavigateAwayFromProductDetails,
    sameAccountSyncPreservesPreferenceDraftsAndIdentityChangesDiscardThem,
    sameAccountBroadcastDuringReadKeepsSuccessfulResult,
    sameAccountBroadcastDuringSaveKeepsSuccessfulResultAndVersion,
    crossTabAccountChangeResetsDirtyFormAndLoadsNewAccount,
    returningToDirtySettingsReleasesRefreshFromStaleDashboardLoad,
    lateAuthFailuresFromPreviousAccountCannotLogOutNewAccount,
    explicitRefreshExplainsDirtyDraftAndStatusTracksEdits,restoreDefaultsIsStagedAndKeepsCurrentVersion,
    unicodeValidationUsesCodePointsAndRejectsInvisibleCharacters,missingSettingsScriptShowsAnActionableFailure];
  for(const check of checks)await check();
  console.log('System settings actual-script checks: '+checks.length+' scenarios passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
