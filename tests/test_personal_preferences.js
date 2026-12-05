// Run the actual shared module and generated form; no external services or ports.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const {memoryStorage,deferred}=require('./test_pages');
const {environment:pageEnvironment,response,product}=require('./test_pages');
const source=fs.readFileSync('app/static/personal_preferences.js','utf8');
const json=value=>JSON.parse(JSON.stringify(value)),tick=()=>new Promise(setImmediate);
const notice=(id,extra={})=>({id,kind:'order',title:'订单更新',body:'真实订单状态',created_at:'2026-12-02T06:05:00Z',is_read:false,critical:false,...extra});
const payload=items=>({items,channels:{in_app:true,browser:true},unread:items.filter(x=>x&&!x.is_read).length,limit:100});
function environment({storage=memoryStorage(),mounted=false,user=null,preferences={},globals={},permission='default'}={}){
  const elements=new Map(),documentEvents=new Map(),windowEvents=new Map(),attributes={};
  const requests=[],toasts=[],deliveries=[],changes=[],actions=[],timers=[];let permissionRequests=0;
  const listen=(map,type,fn)=>{if(!map.has(type))map.set(type,[]);map.get(type).push(fn);};
  function element(id,tag='DIV',value=''){
    if(!elements.has(id))elements.set(id,{id,tagName:tag.toUpperCase(),value,checked:false,disabled:false,hidden:false,open:false,textContent:'',innerHTML:'',dataset:{},listeners:new Map(),
      addEventListener(type,fn){listen(this.listeners,type,fn);},insertAdjacentHTML(where,html){parse(html);},showModal(){this.open=true;},
      close(){if(!this.open)return;this.open=false;for(const fn of this.listeners.get('close')||[])fn({target:this});},closest(){return null;}});
    return elements.get(id);
  }
  function parse(html){for(const m of html.matchAll(/<([a-z][a-z0-9]*)\b([^>]*\bid="([^"]+)"[^>]*)>/gi)){const item=element(m[3],m[1],m[2].match(/\bvalue="([^"]*)"/)?.[1]||'');item.hidden=/\bhidden\b/.test(m[2]);}}
  const body={style:{}};if(mounted)body.insertAdjacentHTML=(where,html)=>parse(html);
  const document={body,hidden:false,documentElement:{setAttribute(k,v){attributes[k]=String(v);}},
    querySelector(selector){if(selector==='dialog[open]')return [...elements.values()].find(x=>x.tagName==='DIALOG'&&x.open)||null;if(selector==='.header-actions')return element('header-actions');return elements.get(selector.replace(/^#/,''))||null;},
    querySelectorAll(selector){return selector==='dialog[open]'?[...elements.values()].filter(x=>x.tagName==='DIALOG'&&x.open):[];},addEventListener(type,fn){listen(documentEvents,type,fn);}};
  class Notification{static permission=permission;static async requestPermission(){++permissionRequests;Notification.permission='granted';return 'granted';}constructor(title,options){deliveries.push({title,...options});}}
  class Clock extends Date{constructor(...args){super(...(args.length?args:['2026-12-02T06:05:00Z']));}static now(){return Date.parse('2026-12-02T06:05:00Z');}}
  const window={Notification,addEventListener(type,fn){listen(windowEvents,type,fn);}};
  const context={window,document,localStorage:storage,Date:Clock,Intl,setInterval(fn,ms){timers.push({fn,ms});return timers.length;}};
  vm.createContext(context);vm.runInContext(source,context);const P=window.MallPreferences;
  const env={P,context,e:id=>elements.get(id.replace(/^#/,'')),element,elements,storage,attributes,requests,toasts,deliveries,changes,actions,timers,document,Notification,
    get permissionRequests(){return permissionRequests;},async respond(path,options){return options?.method==='POST'?{read_ids:JSON.parse(options.body).ids}:payload([]);},
    async fire(id,type='click',extra={}){const target=this.e(id);assert.ok(target,'actual generated control '+id);for(const fn of target.listeners.get(type)||[])await fn({target,preventDefault(){},...extra});await tick();},
    async key(extra={}){let prevented=false;for(const fn of documentEvents.get('keydown')||[])await fn({key:'h',target:{tagName:'DIV'},preventDefault(){prevented=true;},...extra});await tick();return prevented;},
    async storageEvent(key){for(const fn of windowEvents.get('storage')||[])await fn({key});await tick();}};
  P.setContext(user,globals,preferences);P.configure({api:async(path,options)=>{requests.push({path,options});return env.respond(path,options);},toast:value=>toasts.push(value),changed:value=>changes.push(json(value)),action:value=>actions.push(value)});
  return env;
}
const cases=[],test=(name,run)=>cases.push({name,run});
function storefront({preferences={},user=null,path='/',storage=memoryStorage(),omitPageSettingsButton=false}={}){
  const owner='heima-mall:page-preferences:v1:'+(user?'user:'+user.id:'guest');storage.setItem(owner,JSON.stringify(preferences));
  const e=pageEnvironment(path,storage,{personal:true,personalMount:true,omitPageSettingsButton}),original=e.respond;e.calls=[];e.P=e.window.MallPreferences;e.window.mallFeatures.sync=async()=>{};
  e.respond=async(url,options={})=>{const parsed=new URL(url,'http://testserver');
    if(parsed.pathname==='/api/system/settings')return response({site_name:'黑马商城',announcement:'公告',catalog_page_size:24,footer_text:'页脚',language:'zh-CN',version:0,updated_at:null});
    if(parsed.pathname==='/api/categories')return response([]);if(parsed.pathname==='/api/auth/me')return response(user||{detail:'请先登录'},user?200:401);
    if(parsed.pathname==='/api/auth/captcha')return response({captcha_id:'test',image:'data:image/png;base64,test'});
    if(parsed.pathname==='/api/cart')return response({items:[],count:0,groups:[],subtotal:0,shipping_fee:0,total:0});
    if(parsed.pathname==='/api/notifications')return response(payload([]));
    if(parsed.pathname==='/api/orders')return response({items:[],total:0,page:1,page_size:24});
    return original(url,options);};
  e.ctx.fetch=async(url,options={})=>{e.calls.push({url,options});return e.respond(url,options);};return e;
}
function admin({preferences={},hash='',user={id:7,name:'管理员',role:'admin',is_active:1,is_super_admin:1}}={}){
  const storage=memoryStorage();storage.setItem('heima-mall:page-preferences:v1:user:'+user.id,JSON.stringify(preferences));const e=environment({mounted:true,storage});
  const baseQuery=e.document.querySelector;
  function element(selector){const item=e.element(selector.replace(/^#/,''));if(!item.classList){item.classList={add(){},remove(){},toggle(){}};item.attributes={};item.setAttribute=(k,v)=>item.attributes[k]=v;item.removeAttribute=k=>delete item.attributes[k];item.matches=()=>false;item.showPopover=()=>{};item.hidePopover=()=>{};item.focus=()=>{item.focused=true;};item.reset=()=>{};item.elements={namedItem:()=>null};item.querySelector=element;item.querySelectorAll=()=>[];}return item;}
  e.document.querySelector=selector=>selector==='dialog[open]'?baseQuery(selector):element(selector);e.document.getElementById=id=>element('#'+id);
  e.calls=[];e.adminUser=user;e.context.location={hash,pathname:'/admin',assign:value=>{e.assigned=value;}};e.context.history={replaceState(){}};e.context.URLSearchParams=URLSearchParams;e.context.setTimeout=()=>0;e.context.clearTimeout=()=>{};
  e.adminRespond=async(url,options={})=>{const path=new URL(url,'http://testserver').pathname;
    if(path==='/api/system/settings')return response({language:'zh-CN',catalog_page_size:24});if(path==='/api/admin/setup')return response({setup_required:false});if(path==='/api/admin/auth/me')return response(e.adminUser);if(path==='/api/auth/captcha')return response({captcha_id:'test',image:'data:image/png;base64,test'});
    if(path==='/api/admin/options')return response({categories:[],images:[],stores:[]});if(path==='/api/notifications')return response(payload([]));
    if(path==='/api/admin/dashboard')return response({summary:{orders:0,revenue:0,pending_orders:0,awaiting_shipment:0,today_orders:0,products:0,active_products:0,low_stock:0,customers:0},trend:[],recent_orders:[],low_stock_products:[]});
    if(['/api/admin/products','/api/admin/orders','/api/admin/users'].includes(path))return response({items:[],total:0,page:1,page_size:e.P.get().catalog_page_size});throw Error('Unexpected admin request '+url);};
  e.context.fetch=async(url,options)=>{e.calls.push({url,options});return e.adminRespond(url,options);};e.run=code=>vm.runInContext(code,e.context);
  vm.runInContext(fs.readFileSync('app/static/request.js','utf8'),e.context);vm.runInContext(fs.readFileSync('app/static/admin.js','utf8'),e.context);e.state=e.run('state');return e;
}
test('normalization keeps only explicit valid overrides',()=>{
  const {P}=environment();assert.deepEqual(json(P.normalizeOverrides({language:'en-US',theme:'dark',density:'compact',unknown:1})),{language:'en-US',theme:'dark',density:'compact'});
  for(const raw of [null,[],42,'bad'])assert.deepEqual(json(P.normalizeOverrides(raw)),{});
  assert.deepEqual(json(P.normalizeOverrides({theme:'black',font_size:'99px',density:'dense',catalog_page_size:'24',notifications_in_app:'false',default_quantity:0,dnd_start:'24:00',dnd_end:'9:00',timezone:'Not/AZone'})),{});
});
test('integer bounds and boolean types reject unsafe fractional and coerced values',()=>{
  const {P}=environment();for(const [key,min,max] of [['stock_threshold',0,1000000],['order_min_total',0,100000000],['default_quantity',1,99]]){
    for(const value of [min,max])assert.equal(P.normalizeOverrides({[key]:value})[key],value);
    for(const value of [min-1,max+1,1.5,NaN,Infinity,'1',true,null])assert.equal(key in P.normalizeOverrides({[key]:value}),false,key+' '+value);}
  for(const field of ['home_hero','home_benefits','home_collection','notifications_in_app','notifications_browser','dnd_enabled','shortcuts_enabled','confirm_bulk_delete'])assert.equal(P.normalizeOverrides({[field]:false})[field],false);
});
test('all supported enums and page sizes survive normalization',()=>{
  const {P}=environment();for(const [key,values] of Object.entries({language:['zh-CN','en-US'],catalog_page_size:[12,24,36,48],font_size:['small','standard','large'],theme:['system','light','dark'],density:['comfortable','compact'],currency:['CNY','USD'],weight_unit:['kg','lb'],date_format:['ymd','dmy','mdy'],number_format:['zh-CN','en-US','de-DE'],default_entry:['home','products','orders','cart']}))for(const value of values)assert.equal(P.normalizeOverrides({[key]:value})[key],value);
});
test('timezone normalization rejects fixed offsets that the server cannot aggregate',async()=>{
  const {P}=environment();for(const timezone of ['+08:00','-04:00','+00:00']){assert.deepEqual(json(P.normalizeOverrides({timezone})),{});const e=environment({mounted:true});e.P.openSettings();e.e('pref-timezone').value=timezone;e.e('pref-theme').value='dark';await e.fire('personal-preferences-form','submit');assert.equal(e.storage.getItem(e.P.ownerKey(null)),null);assert.equal(e.P.get().timezone,'Asia/Shanghai');assert.equal(e.P.get().theme,'system');assert.match(e.e('personal-preferences-status').textContent,/请检查/);}
  assert.equal(P.normalizeOverrides({timezone:'Asia/Shanghai'}).timezone,'Asia/Shanghai');assert.equal(P.normalizeOverrides({timezone:'UTC'}).timezone,'UTC');
});
test('event arrays are validated deduplicated and defensively copied',()=>{
  const {P}=environment(),raw={notification_events:['security','order','security']},result=P.normalizeOverrides(raw);assert.deepEqual(json(result.notification_events),['security','order']);result.notification_events.push('inventory');assert.equal(raw.notification_events.length,3);
  assert.deepEqual(json(P.normalizeOverrides({notification_events:[]})),{notification_events:[]});assert.deepEqual(json(P.normalizeOverrides({notification_events:['order','bad']})),{});const first=P.get();first.notification_events.length=0;assert.equal(P.get().notification_events.length,3);
});
test('defaults inherit only global language and page size',()=>{
  const {P}=environment(),p=P.effective({theme:'dark'},{language:'en-US',catalog_page_size:48,theme:'light',default_quantity:9});assert.equal(p.language,'en-US');assert.equal(p.catalog_page_size,48);assert.equal(p.theme,'dark');assert.equal(p.default_quantity,1);assert.equal(P.effective({language:'zh-CN'},{language:'en-US'}).language,'zh-CN');assert.equal(P.effective({},{language:'bad',catalog_page_size:19}).catalog_page_size,24);
});
test('owner keys reject coercion and isolate accounts and guests',()=>{
  const {P}=environment();for(const value of [null,{}, {id:'7'},{id:0},{id:-1},{id:1.5},{id:Number.MAX_SAFE_INTEGER+1}])assert.match(P.ownerKey(value),/:guest$/);assert.match(P.ownerKey({id:7}),/:user:7$/);assert.notEqual(P.ownerKey({id:7}),P.ownerKey({id:8}));
});
test('appearance applies immediately and USD notice explains missing conversion',()=>{
  const e=environment({mounted:true,preferences:{theme:'dark',font_size:'large',density:'compact',home_hero:false,home_benefits:true,home_collection:false,currency:'USD'}});
  for(const [key,value] of Object.entries({'data-personal-theme':'dark','data-personal-font':'large','data-personal-density':'compact','data-hide-home-hero':'true','data-hide-home-benefits':'false','data-hide-home-collection':'true'}))assert.equal(e.attributes[key],value);
  assert.equal(e.e('personal-currency-notice').hidden,false);assert.match(e.e('personal-currency-notice').textContent,/未接入.*CNY/);e.P.setContext(null,{},{});assert.equal(e.e('personal-currency-notice').hidden,true);
});
test('numbers and money use locale without inventing an exchange rate',()=>{
  const {P}=environment();assert.equal(P.formatNumber(12345.67,{number_format:'de-DE'}),'12.345,67');assert.equal(P.formatNumber(12345.67,{number_format:'en-US'}),'12,345.67');assert.equal(P.formatMoney(12345,{currency:'USD',number_format:'de-DE'}),'CNY 123,45');assert.equal(P.formatMoney(12345,{currency:'CNY',number_format:'en-US'}),'CNY 123.45');assert.equal(P.formatAmount(100),'1.00');assert.equal(P.formatAmount(0),'0.00');assert.equal(P.formatMoney(-123),'CNY -1.23');
});
test('dates respect UTC inputs timezone and all three date layouts',()=>{
  const {P}=environment();assert.equal(P.formatDate('2026-12-02T06:05:00'),'2026-12-02 14:05');assert.equal(P.formatDate('2026-12-02T06:05:00Z',{timezone:'UTC',date_format:'dmy'}),'02/12/2026 06:05');assert.equal(P.formatDate('2026-12-02T06:05:00Z',{timezone:'America/New_York',date_format:'mdy'}),'12/02/2026 01:05');for(const value of [null,'','not a date'])assert.equal(P.formatDate(value),'—');
});
test('spring DST skips 02 and fall repeated hour remains correct',()=>{
  const {P}=environment(),p={timezone:'America/New_York'};assert.equal(P.formatDate('2026-03-08T06:59:00Z',p),'2026-03-08 01:59');assert.equal(P.formatDate('2026-03-08T07:00:00Z',p),'2026-03-08 03:00');for(const value of ['2026-11-01T05:30:00Z','2026-11-01T06:30:00Z'])assert.equal(P.formatDate(value,p),'2026-11-01 01:30');
});
test('weight conversion preserves mass and ignores unrelated parameters',()=>{
  const {P}=environment({preferences:{weight_unit:'lb',number_format:'en-US'}});assert.ok(Math.abs(P.convertWeight(1,'lb')-2.2046226218487757)<1e-12);assert.equal(P.formatWeight(1),'2.205 lb');assert.equal(P.formatWeight(1,{weight_unit:'kg'}),'1 kg');assert.equal(P.weightParameter('净重','1000 g'),'2.205 lb');assert.equal(P.weightParameter('weight','2.2046226218487757 lbs'),'2.205 lb');assert.equal(P.weightParameter('型号','1000 g'),'1000 g');assert.equal(P.weightParameter('重量','未知'),'未知');
});
test('cross-midnight quiet time includes start excludes end and uses chosen timezone',()=>{
  const {P}=environment(),p={dnd_enabled:true,dnd_start:'22:00',dnd_end:'08:00',timezone:'Asia/Shanghai'};for(const [utc,expected] of [['2026-12-02T13:59Z',false],['2026-12-02T14:00Z',true],['2026-12-02T23:59Z',true],['2026-12-03T00:00Z',false]])assert.equal(P.isQuietTime(p,utc),expected,utc);assert.equal(P.isQuietTime({...p,dnd_enabled:false},'2026-12-02T14:00Z'),false);assert.equal(P.isQuietTime({...p,dnd_start:'08:00'},'2026-12-02T14:00Z'),false);
});
test('same-day quiet time includes both repeated fall DST hours',()=>{
  const {P}=environment(),p={dnd_enabled:true,dnd_start:'01:00',dnd_end:'02:00',timezone:'America/New_York'};for(const t of ['2026-11-01T05:30Z','2026-11-01T06:30Z'])assert.equal(P.isQuietTime(p,t),true);assert.equal(P.isQuietTime(p,'2026-11-01T07:00Z'),false);
});
test('critical security bypasses quiet time while honoring event and read switches',()=>{
  const {P}=environment(),p={dnd_enabled:true,dnd_start:'00:00',dnd_end:'23:59',timezone:'UTC'},time='2026-12-02T06:05Z';assert.equal(P.shouldNotify(notice('a'),p,time),false);assert.equal(P.shouldNotify(notice('b',{kind:'inventory',critical:true}),p,time),false);assert.equal(P.shouldNotify(notice('c',{kind:'security',critical:true}),p,time),true);assert.equal(P.shouldNotify(notice('c',{kind:'security',critical:true,is_read:true}),p,time),false);assert.equal(P.shouldNotify(notice('c',{kind:'security',critical:true}),{...p,notification_events:[]},time),false);
});
test('shortcuts are opt-in and ignore all editing and modified key events',()=>{
  const {P}=environment(),p={shortcuts_enabled:true};for(const [key,action] of Object.entries({'/':'search',H:'home',p:'products',o:'orders',c:'cart',',':'settings',n:'notifications'}))assert.equal(P.shortcutAction({key,target:{tagName:'DIV'}},p),action);assert.equal(P.shortcutAction({key:'h'},{}),null);
  for(const tagName of ['INPUT','TEXTAREA','SELECT','BUTTON'])assert.equal(P.shortcutAction({key:'h',target:{tagName}},p),null);for(const flag of ['defaultPrevented','isComposing','repeat','ctrlKey','metaKey','altKey','shiftKey'])assert.equal(P.shortcutAction({key:'h',[flag]:true},p),null);assert.equal(P.shortcutAction({key:'h',target:{isContentEditable:true}},p),null);assert.equal(P.shortcutAction({key:'h',target:{closest:()=>({})}},p),null);
});
test('real generated form saves every category and reloads only its owner',async()=>{
  const storage=memoryStorage(),e=environment({mounted:true,storage,user:{id:7}});e.P.openSettings();for(const [key,value] of Object.entries({font_size:'large',theme:'dark',density:'compact',timezone:'UTC',currency:'USD',weight_unit:'lb',date_format:'dmy',number_format:'de-DE',default_entry:'cart',catalog_page_size:'36',default_quantity:'5',stock_threshold:'4',order_min_total:'10000'}))e.e('pref-'+key).value=value;
  for(const key of ['home_hero','notifications_in_app','confirm_bulk_delete'])e.e('pref-'+key).checked=false;e.e('pref-shortcuts_enabled').checked=true;e.e('pref-notifications_browser').checked=true;await e.fire('personal-preferences-form','submit');
  const saved=JSON.parse(storage.getItem(e.P.ownerKey({id:7})));assert.equal(saved.theme,'dark');assert.equal(saved.default_quantity,5);assert.equal(saved.order_min_total,10000);assert.equal(saved.confirm_bulk_delete,false);assert.equal(saved.catalog_page_size,36);assert.equal(e.changes.length,1);assert.match(e.e('personal-preferences-status').textContent,/已保存/);
  const reload=environment({storage});reload.P.setContext({id:7});assert.equal(reload.P.get().theme,'dark');reload.P.setContext({id:8});assert.equal(reload.P.get().theme,'system');reload.P.setContext(null);assert.equal(reload.P.get().default_quantity,1);
});
test('invalid form cannot partially persist valid fields',async()=>{
  for(const [key,value] of [['timezone','Bad/Zone'],['default_quantity','100'],['stock_threshold','1.5'],['order_min_total','-1'],['dnd_start','25:00']]){const e=environment({mounted:true});e.P.openSettings();e.e('pref-theme').value='dark';e.e('pref-'+key).value=value;await e.fire('personal-preferences-form','submit');assert.equal(e.storage.getItem(e.P.ownerKey(null)),null,key);assert.equal(e.P.get().theme,'system');assert.match(e.e('personal-preferences-status').textContent,/请检查/);}
});
test('same-owner refresh preserves dirty form and identity switch discards it',async()=>{
  const e=environment({mounted:true,user:{id:7}});e.P.openSettings();e.e('pref-theme').value='dark';e.P.setContext({id:7},{catalog_page_size:48},{});assert.equal(e.e('pref-theme').value,'dark');e.P.setContext({id:8},{},{});assert.equal(e.e('pref-theme').value,'system');await e.fire('personal-preferences-form','submit');assert.equal(e.storage.getItem(e.P.ownerKey({id:7})),null);
});
test('reset removes personal values and resumes global language and page size',async()=>{
  const e=environment({mounted:true,globals:{language:'en-US',catalog_page_size:48},preferences:{theme:'dark',catalog_page_size:12}});e.P.openSettings();await e.fire('personal-preferences-reset');assert.equal(e.P.get().theme,'system');assert.equal(e.P.get().catalog_page_size,48);assert.equal(e.P.get().language,'en-US');assert.equal(e.storage.getItem(e.P.ownerKey(null)),null);assert.deepEqual(e.changes,[{}]);assert.match(e.e('personal-preferences-status').textContent,/恢复默认/);
});
test('storage read write and remove failures retain usable in-memory overrides',async()=>{
  const e=environment({mounted:true,storage:{getItem(){throw Error('read');},setItem(){throw Error('write');},removeItem(){throw Error('remove');}}});e.P.openSettings();e.e('pref-theme').value='dark';await e.fire('personal-preferences-form','submit');assert.equal(e.P.get().theme,'dark');assert.equal(e.P.readOverrides().theme,'dark');assert.match(e.e('personal-preferences-status').textContent,/存储不可用/);e.P.setContext(null);assert.equal(e.P.get().theme,'dark');await e.fire('personal-preferences-reset');e.P.setContext(null);assert.equal(e.P.get().theme,'system');
});
test('cross-tab updates apply preferences and preserve unsaved form drafts',async()=>{
  const e=environment({mounted:true});e.P.openSettings();e.e('pref-theme').value='dark';e.storage.setItem(e.P.ownerKey(null),JSON.stringify({theme:'light',font_size:'small'}));await e.storageEvent(e.P.ownerKey(null));assert.equal(e.P.get().theme,'light');assert.equal(e.attributes['data-personal-font'],'small');assert.equal(e.e('pref-theme').value,'dark');assert.match(e.e('personal-preferences-status').textContent,/另一页面/);await e.storageEvent('unrelated');assert.equal(e.changes.length,1);
});
test('browser permission requires explicit button click',async()=>{
  const e=environment({mounted:true});e.P.openSettings();e.e('pref-notifications_browser').checked=true;await e.fire('personal-preferences-form','submit');await e.P.pollNotifications();assert.equal(e.permissionRequests,0);await e.fire('personal-browser-permission');assert.equal(e.permissionRequests,1);assert.equal(e.Notification.permission,'granted');assert.equal(e.e('personal-browser-permission').disabled,true);
});
test('open dialogs block keyboard navigation until closed',async()=>{
  const e=environment({mounted:true,preferences:{shortcuts_enabled:true}});assert.equal(await e.key({key:'p'}),true);assert.deepEqual(e.actions,['products']);e.P.openSettings();assert.equal(await e.key({key:'c'}),false);assert.deepEqual(e.actions,['products']);e.e('personal-settings-dialog').close();assert.equal(await e.key({key:'c'}),true);assert.deepEqual(e.actions,['products','cart']);await e.key({key:'h',target:{tagName:'INPUT'}});assert.equal(e.actions.length,2);
});
test('guests never poll and thresholds retain CNY cents under USD preference',async()=>{
  const e=environment();assert.equal(await e.P.pollNotifications(),false);assert.equal(e.requests.length,0);e.P.setContext({id:7},{},{stock_threshold:4,order_min_total:10000,currency:'USD'});await e.P.pollNotifications();assert.equal(e.requests[0].path,'/notifications?stock_threshold=4&order_min_total=10000&limit=100');
});
test('initial ordinary history is silent but important security warns once immediately',async()=>{
  const e=environment({user:{id:7}});e.respond=async()=>payload([notice('old'),notice('critical',{kind:'security',critical:true})]);await e.P.pollNotifications();assert.equal(e.toasts.length,1);assert.equal(e.P.notificationSnapshot().items.length,2);assert.equal(e.P.notificationSnapshot().loaded,true);await e.P.pollNotifications();assert.equal(e.toasts.length,1);
});
test('fresh notifications deliver once across repeated polls and reloads',async()=>{
  const storage=memoryStorage(),e=environment({storage,user:{id:7},preferences:{notifications_browser:true},permission:'granted'});let items=[notice('old')];e.respond=async()=>payload(items);await e.P.pollNotifications();items.push(notice('new'));await e.P.pollNotifications();await e.P.pollNotifications();assert.equal(e.toasts.length,1);assert.equal(e.deliveries.length,1);assert.match(e.deliveries[0].tag,/:user:7:new$/);
  const reload=environment({storage,user:{id:7},preferences:{notifications_browser:true},permission:'granted'});reload.respond=async()=>payload(items);await reload.P.pollNotifications();assert.equal(reload.toasts.length,0);assert.equal(reload.deliveries.length,0);
});
test('read events and excluded kinds remain visible without popups',async()=>{
  const e=environment({user:{id:7},preferences:{notification_events:['security']}});let items=[];e.respond=async()=>payload(items);await e.P.pollNotifications();items=[notice('a'),notice('b',{kind:'security',is_read:true})];await e.P.pollNotifications();assert.equal(e.toasts.length,0);assert.equal(e.P.notificationSnapshot().items.length,2);
});
test('channel switches and server capabilities independently gate popup channels',async()=>{
  const e=environment({user:{id:7},permission:'granted',preferences:{notifications_in_app:false,notifications_browser:true}});let items=[];e.respond=async()=>({...payload(items),channels:{in_app:true,browser:false}});await e.P.pollNotifications();items=[notice('a')];await e.P.pollNotifications();assert.equal(e.toasts.length,0);assert.equal(e.deliveries.length,0);e.respond=async()=>payload([notice('b')]);await e.P.pollNotifications();assert.equal(e.toasts.length,0);assert.equal(e.deliveries.length,1);
});
test('desktop denied or default permissions never prompt or deliver',async()=>{
  for(const permission of ['denied','default']){const e=environment({user:{id:7},permission,preferences:{notifications_browser:true}});let items=[];e.respond=async()=>payload(items);await e.P.pollNotifications();items=[notice('a')];await e.P.pollNotifications();assert.equal(e.deliveries.length,0);assert.equal(e.permissionRequests,0);assert.equal(e.toasts.length,1);}
});
test('quiet mode suppresses fresh ordinary events but allows critical security',async()=>{
  const e=environment({user:{id:7},preferences:{dnd_enabled:true,dnd_start:'00:00',dnd_end:'23:59',timezone:'UTC'}});let items=[];e.respond=async()=>payload(items);await e.P.pollNotifications();items=[notice('a'),notice('b',{kind:'security',critical:true})];await e.P.pollNotifications();assert.equal(e.toasts.length,1);assert.equal(e.P.notificationSnapshot().items.length,2);
});
test('poll failure preserves prior records and recovery clears errors',async()=>{
  const e=environment({user:{id:7}});e.respond=async()=>payload([notice('a')]);await e.P.pollNotifications();e.respond=async()=>{throw Error('offline');};assert.equal(await e.P.pollNotifications(),false);assert.equal(e.P.notificationSnapshot().items.length,1);assert.match(e.P.notificationSnapshot().error,/offline/);e.respond=async()=>payload([notice('a'),notice('b')]);await e.P.pollNotifications();assert.equal(e.P.notificationSnapshot().error,'');assert.equal(e.toasts.length,1);
});
test('malformed server records are rejected or filtered and list is bounded',async()=>{
  const e=environment({user:{id:7}});e.respond=async()=>({items:{bad:true}});assert.equal(await e.P.pollNotifications(),false);assert.equal(e.P.notificationSnapshot().loaded,false);e.respond=async()=>payload([null,{id:3,kind:'order'},notice('unknown',{kind:'bogus'}),...Array.from({length:110},(_,i)=>notice('n'+i))]);await e.P.pollNotifications();assert.equal(e.P.notificationSnapshot().items.length,100);assert.equal(e.P.notificationSnapshot().items[0].id,'n0');
});
test('latest poll wins and stale failures cannot overwrite success',async()=>{
  const e=environment({user:{id:7}}),a=deferred(),b=deferred();let n=0;e.respond=()=>++n===1?a.promise:b.promise;const first=e.P.pollNotifications(),second=e.P.pollNotifications();b.resolve(payload([notice('new')]));await second;a.resolve(payload([notice('old')]));assert.equal(await first,false);assert.equal(e.P.notificationSnapshot().items[0].id,'new');const c=deferred();e.respond=()=>c.promise;const stale=e.P.pollNotifications();e.respond=async()=>payload([notice('newest')]);await e.P.pollNotifications();c.resolve({items:null});await stale;assert.equal(e.P.notificationSnapshot().error,'');assert.equal(e.P.notificationSnapshot().items[0].id,'newest');
});
test('identity generation blocks stale account data even after switching back',async()=>{
  const e=environment({user:{id:7}}),wait=deferred();e.respond=()=>wait.promise;const old=e.P.pollNotifications();e.P.setContext({id:8});e.P.setContext({id:7});e.respond=async()=>payload([notice('current')]);await e.P.pollNotifications();wait.resolve(payload([notice('stale')]));await old;assert.equal(e.P.notificationSnapshot().items[0].id,'current');assert.equal(e.toasts.length,0);
});
test('logout clears private notification state and late requests cannot restore it',async()=>{
  const e=environment({user:{id:7}}),wait=deferred();e.respond=()=>wait.promise;const pending=e.P.pollNotifications();e.P.setContext(null);wait.resolve(payload([notice('private')]));await pending;assert.deepEqual(json(e.P.notificationSnapshot().items),[]);assert.match(e.P.notificationSnapshot().owner,/:guest$/);assert.equal(e.P.notificationSnapshot().loaded,false);
});
test('markRead submits only unique displayed IDs and remembers confirmed reads',async()=>{
  const e=environment({user:{id:7}});e.respond=async(path,options)=>options?{read_ids:['a','not-requested']}:payload([notice('a'),notice('b')]);await e.P.pollNotifications();assert.equal(await e.P.markRead(['a','a','absent',1]),true);assert.deepEqual(JSON.parse(e.requests.at(-1).options.body),{ids:['a']});assert.equal(e.P.notificationSnapshot().items[0].is_read,true);assert.equal(e.P.notificationSnapshot().items[1].is_read,false);await e.P.pollNotifications();assert.equal(e.P.notificationSnapshot().items[0].is_read,true);const count=e.requests.length;assert.equal(await e.P.markRead(['absent']),false);assert.equal(e.requests.length,count);
});
test('failed read stays unread and supports successful retry',async()=>{
  const e=environment({user:{id:7}});e.respond=async()=>payload([notice('a')]);await e.P.pollNotifications();e.respond=async()=>{throw Error('offline');};assert.equal(await e.P.markRead(['a']),false);assert.equal(e.P.notificationSnapshot().items[0].is_read,false);assert.match(e.P.notificationSnapshot().error,/标记已读失败/);e.respond=async()=>({read_ids:['a']});assert.equal(await e.P.markRead(['a']),true);assert.equal(e.P.notificationSnapshot().items[0].is_read,true);
});
test('late read results cannot mark another viewer records read',async()=>{
  const e=environment({user:{id:7}});e.respond=async()=>payload([notice('same')]);await e.P.pollNotifications();const wait=deferred();e.respond=()=>wait.promise;const pending=e.P.markRead(['same']);e.P.setContext({id:8});e.respond=async()=>payload([notice('same')]);await e.P.pollNotifications();wait.resolve({read_ids:['same']});assert.equal(await pending,false);assert.equal(e.P.notificationSnapshot().items[0].is_read,false);
});
test('read and seen storage is isolated by viewer and corrupt JSON is recoverable',async()=>{
  const storage=memoryStorage(),e=environment({user:{id:7},storage});e.respond=async(path,options)=>options?{read_ids:['a']}:payload([notice('a')]);await e.P.pollNotifications();await e.P.markRead(['a']);e.P.setContext({id:8});await e.P.pollNotifications();assert.equal(e.P.notificationSnapshot().items[0].is_read,false);storage.setItem(e.P.ownerKey({id:9})+':notifications','broken');e.P.setContext({id:9});await e.P.pollNotifications();assert.equal(e.P.notificationSnapshot().items[0].is_read,false);e.P.setContext({id:7});await e.P.pollNotifications();assert.equal(e.P.notificationSnapshot().items[0].is_read,true);
});
test('notification markup escapes titles bodies and IDs even with all popups disabled',async()=>{
  const e=environment({mounted:true,user:{id:7},preferences:{notifications_in_app:false,notification_events:[]}});e.respond=async()=>payload([notice('x"<script>',{title:'<img src=x onerror=alert(1)>',body:'<script>alert(1)</script>'})]);await e.P.pollNotifications();const html=e.e('notification-list').innerHTML;assert.ok(!html.includes('<script>'));assert.ok(!html.includes('<img'));assert.ok(html.includes('&lt;script&gt;'));assert.ok(html.includes('&quot;'));assert.equal(e.e('notification-unread').textContent,'1');assert.equal(e.toasts.length,0);
});
test('real read-all listener POSTs unread displayed IDs and updates badge',async()=>{
  const e=environment({mounted:true,user:{id:7}});e.respond=async(path,options)=>options?{read_ids:JSON.parse(options.body).ids}:payload([notice('a'),notice('b',{is_read:true}),notice('c')]);await e.P.pollNotifications();await e.fire('notification-read-all');assert.deepEqual(JSON.parse(e.requests.at(-1).options.body),{ids:['a','c']});assert.equal(e.e('notification-unread').textContent,'0');assert.equal(e.e('notification-unread').hidden,true);
});
test('thirty-second timer skips hidden pages',async()=>{
  const e=environment({mounted:true,user:{id:7}});assert.equal(e.timers.length,1);assert.equal(e.timers[0].ms,30000);e.document.hidden=true;e.timers[0].fn();await tick();assert.equal(e.requests.length,0);e.document.hidden=false;e.timers[0].fn();await tick();assert.equal(e.requests.length,1);
});
test('app quick save preserves advanced values and advanced save refreshes quick values',async()=>{
  const e=storefront({preferences:{theme:'dark',timezone:'UTC',weight_unit:'lb',notification_events:['security'],default_quantity:7}});await e.run('initialize()');await e.run('openPageSettings()');
  e.element('#page-settings-language-select').value='en-US';e.element('#page-settings-page-size-select').value='36';await e.fire('#page-settings-preferences-form','submit');
  assert.equal(e.P.get().theme,'dark');assert.equal(e.P.get().timezone,'UTC');assert.equal(e.P.get().weight_unit,'lb');assert.equal(e.P.get().default_quantity,7);assert.deepEqual(json(e.P.get().notification_events),['security']);
  e.P.openSettings();assert.equal(e.element('#pref-language').value,'en-US');assert.equal(e.element('#pref-catalog_page_size').value,'36');e.element('#pref-language').value='zh-CN';e.element('#pref-catalog_page_size').value='48';e.element('#pref-default_quantity').value='9';await e.fire('#personal-preferences-form','submit');await tick();
  assert.equal(e.state.systemSettings.catalog_page_size,48);assert.equal(e.element('#page-settings-language-select').value,'zh-CN');assert.equal(e.element('#page-settings-page-size-select').value,'48');assert.equal(e.P.get().default_quantity,9);assert.equal(e.P.get().theme,'dark');
});
test('app quick reset clears only quick overrides and retains advanced categories',async()=>{
  const e=storefront({preferences:{theme:'dark',timezone:'UTC',language:'en-US',catalog_page_size:36,default_quantity:7}});await e.run('initialize()');await e.run('openPageSettings()');await e.fire('#page-settings-reset-preferences','click');assert.equal(e.P.get().theme,'dark');assert.equal(e.P.get().timezone,'UTC');assert.equal(e.P.get().default_quantity,7);assert.equal(e.P.get().language,'zh-CN');assert.equal(e.P.get().catalog_page_size,24);assert.equal('language' in e.P.readOverrides(),false);assert.equal('catalog_page_size' in e.P.readOverrides(),false);
});
test('app default entry opens signed-in orders with personalized page size',async()=>{
  const e=storefront({user:{id:7,name:'顾客',role:'customer'},preferences:{default_entry:'orders',catalog_page_size:36}});await e.run('initialize()');assert.equal(e.element('#orders-dialog').open,true);assert.ok(e.calls.some(x=>x.url==='/api/orders?page=1&page_size=36'));assert.equal(e.state.systemSettings.catalog_page_size,36);
});
test('app guest cart entry requests login without making cart or order reads',async()=>{
  const e=storefront({preferences:{default_entry:'cart'}});await e.run('initialize()');await tick();assert.equal(e.element('#auth-dialog').open,true);assert.equal(e.element('#cart-dialog').open,false);assert.ok(!e.calls.some(x=>/^\/api\/(cart|orders)/.test(x.url)));
});
test('app direct product page does not apply cart default entry',async()=>{
  const e=storefront({path:'/products/1',preferences:{default_entry:'cart'}});await e.run('initialize()');assert.equal(e.pages.isProduct(),true);assert.equal(e.element('#auth-dialog').open,false);assert.equal(e.location.pathname,'/products/1');
});
test('app hash and query navigation preserve explicit entry intent',async()=>{
  for(const extra of [{hash:'#catalog'},{search:'?q=headphones'}]){const e=storefront({preferences:{default_entry:'cart'}});Object.assign(e.location,extra);await e.run('initialize()');assert.equal(e.element('#auth-dialog').open,false);}
  const explicit=storefront({preferences:{default_entry:'home'}});explicit.location.search='?open=orders';await explicit.run('initialize()');assert.equal(explicit.element('#auth-dialog').open,true);
});
test('app add-to-cart uses default quantity bounded by real known stock',async()=>{
  const e=storefront({user:{id:7,name:'顾客'},preferences:{default_quantity:8}});await e.run('initialize()');const original=e.respond;e.respond=(url,options)=>url==='/api/cart'&&options.method==='POST'?Promise.resolve(response({items:[],count:0,groups:[]})):original(url,options);
  e.state.products=[product(1)];await e.run('addToCart(1)');const first=e.calls.filter(x=>x.options.method==='POST').at(-1);assert.deepEqual(JSON.parse(first.options.body),{product_id:1,quantity:5});e.state.products[0].stock=20;await e.run('addToCart(1)');assert.equal(JSON.parse(e.calls.filter(x=>x.options.method==='POST').at(-1).options.body).quantity,8);
});
test('app home action leaves store context and restores unfiltered catalog',async()=>{
  const e=storefront({preferences:{shortcuts_enabled:true}});await e.run('initialize()');await e.pages.store(3);e.state.q='typed';e.state.category='数码';e.state.sort='price_desc';await e.run("personalPreferenceAction('home')");assert.equal(e.location.pathname,'/');assert.equal(e.state.storeId,null);assert.equal(e.state.q,'');assert.equal(e.state.category,'');assert.equal(e.state.sort,'recommended');assert.ok(e.calls.at(-1).url.includes('/api/products?'));assert.ok(!e.calls.at(-1).url.includes('store_id='));
});
function cartFixture(preferences={}){
  const e=storefront({user:{id:7,name:'顾客'},preferences});e.state.user={id:7,name:'顾客'};e.run('updateAccount()');const a={...product(1),quantity:1,is_active:1,store_active:true},b={...product(2),quantity:1,is_active:1,store_active:true};e.state.cart={items:[a,b],count:2,groups:[]};e.selected=[{dataset:{cartSelect:'1'},checked:true},{dataset:{cartSelect:'2'},checked:true}];const query=e.ctx.document.querySelectorAll;e.ctx.document.querySelectorAll=selector=>selector==='[data-cart-select]:checked'?e.selected.filter(x=>x.checked):selector==='[data-cart-select]'?e.selected:query(selector);e.confirms=[];e.window.confirm=message=>{e.confirms.push(message);return false;};return e;
}
test('app bulk cancel performs zero DELETE requests',async()=>{
  const e=cartFixture();await e.fire('#cart-remove-selected','click');assert.equal(e.confirms.length,1);assert.equal(e.calls.filter(x=>x.options.method==='DELETE').length,0);assert.equal(e.state.cart.items.length,2);
});
test('app bulk confirmation bypass and partial failure use real DELETE results',async()=>{
  const e=cartFixture({confirm_bulk_delete:false});e.respond=async(url,options)=>url==='/api/cart/1'?response({items:[e.state.cart.items[1]],count:1,groups:[]}):response({detail:'临时失败'},503);await e.fire('#cart-remove-selected','click');assert.equal(e.confirms.length,0);assert.deepEqual(e.calls.filter(x=>x.options.method==='DELETE').map(x=>x.url),['/api/cart/1','/api/cart/2']);assert.equal(e.state.cart.items.length,1);assert.equal(e.state.cart.items[0].id,2);assert.match(e.element('#cart-bulk-status').textContent,/已移除 1.*失败 1/);assert.equal(e.element('#cart-remove-selected').disabled,false);
});
test('app bulk deduplicates concurrent actions and stops on identity change',async()=>{
  const e=cartFixture({confirm_bulk_delete:false}),wait=deferred();e.respond=()=>wait.promise;const pending=e.run('removeSelectedCartItems()');await e.run('removeSelectedCartItems()');assert.equal(e.calls.filter(x=>x.options.method==='DELETE').length,1);e.state.user={id:8,name:'另一个顾客'};e.state.cart={items:[],count:0,groups:[]};wait.resolve(response({items:[product(9)],count:1,groups:[]}));await pending;assert.equal(e.calls.filter(x=>x.options.method==='DELETE').length,1);assert.equal(e.state.cart.items.length,0);assert.equal(e.element('#cart-remove-selected').disabled,false);
});
test('app bulk select-all actual listener changes checkboxes and empty selection is harmless',async()=>{
  const e=cartFixture();e.element('#cart-select-all').checked=false;await e.fire('#cart-select-all','change');assert.equal(e.selected.every(x=>!x.checked),true);await e.fire('#cart-remove-selected','click');assert.equal(e.calls.filter(x=>x.options.method==='DELETE').length,0);assert.equal(e.confirms.length,0);assert.match(e.element('#cart-bulk-status').textContent,/请先选择/);e.element('#cart-select-all').checked=true;await e.fire('#cart-select-all','change');assert.equal(e.selected.every(x=>x.checked),true);
});
test('admin actual initialization honors default entry and personalized record page size',async()=>{
  const e=admin({preferences:{default_entry:'orders',catalog_page_size:48,theme:'dark'}});await e.run('initialize()');assert.equal(e.state.section,'orders');assert.equal(e.state.filters.orders.page_size,48);assert.equal(e.attributes['data-personal-theme'],'dark');assert.ok(e.calls.some(x=>x.url.includes('/api/admin/orders?')&&x.url.includes('page_size=48')));assert.ok(!e.calls.some(x=>x.url.includes('/api/admin/dashboard')));
});
test('admin explicit hash overrides default entry and dashboard requests selected timezone',async()=>{
  const e=admin({hash:'#dashboard',preferences:{default_entry:'orders',timezone:'America/New_York'}});await e.run('initialize()');assert.equal(e.state.section,'dashboard');assert.ok(e.calls.some(x=>x.url==='/api/admin/dashboard?timezone_name=America%2FNew_York'));assert.match(e.e('last-refreshed').textContent,/统计时区 America\/New_York/);
});
test('admin advanced form resets record pages and sends chosen timezone to dashboard',async()=>{
  const e=admin();await e.run('initialize()');for(const filter of Object.values(e.state.filters))filter.page=3;e.P.openSettings();e.e('pref-timezone').value='UTC';e.e('pref-catalog_page_size').value='36';e.e('pref-number_format').value='de-DE';e.e('pref-date_format').value='dmy';e.e('pref-language').value='en-US';await e.fire('personal-preferences-form','submit');
  for(const filter of Object.values(e.state.filters)){assert.equal(filter.page,1);assert.equal(filter.page_size,36);}assert.ok(e.calls.some(x=>x.url==='/api/admin/dashboard?timezone_name=UTC'));assert.equal(e.document.documentElement.lang,'en-US');assert.equal(e.run('money(1234567)'),'12.345,67');assert.equal(e.run("date('2026-12-02T06:05:00Z')"),'02/12/2026 06:05');
});
test('admin receives global language and page size without overriding personal fields',async()=>{
  const e=admin({preferences:{theme:'dark',catalog_page_size:36}});await e.run('initialize()');e.context.window.mallUpdatePreferenceGlobals({language:'en-US',catalog_page_size:48});assert.equal(e.P.get().language,'en-US');assert.equal(e.state.filters.products.page_size,36);assert.equal(e.P.get().theme,'dark');e.P.openSettings();await e.fire('personal-preferences-reset');assert.equal(e.P.get().theme,'system');assert.equal(e.P.get().language,'en-US');assert.equal(e.state.filters.orders.page_size,48);
});
test('admin real shortcuts navigate and protect open dialogs and store permission',async()=>{
  const e=admin({preferences:{shortcuts_enabled:true},user:{id:8,name:'店铺管理员',role:'admin',is_active:1,is_super_admin:0,store_id:2},hash:'#settings'});await e.run('initialize()');assert.equal(e.state.section,'dashboard');await e.key({key:'p'});assert.equal(e.state.section,'products');e.P.openSettings();await e.key({key:'o'});assert.equal(e.state.section,'products');e.e('personal-settings-dialog').close();await e.key({key:'o',target:{tagName:'INPUT'}});assert.equal(e.state.section,'products');await e.key({key:'o'});assert.equal(e.state.section,'orders');await e.key({key:'c'});assert.equal(e.assigned,'/?open=cart');
});
test('real storefront template has one personal settings entry and no legacy header button',()=>{
  const html=fs.readFileSync('app/templates/index.html','utf8');assert.ok(!/id=["']page-settings-button["']/.test(html));assert.ok(html.includes('personal_preferences.js'));assert.ok(html.indexOf('personal_preferences.js')<html.indexOf('/static/app.js'));assert.ok(source.includes('id="personal-settings-button"'));assert.ok(source.includes('id="notification-button"'));
});
test('app starts and changes personal language when the legacy header button is absent',async()=>{
  const e=storefront({omitPageSettingsButton:true});await e.run('initialize()');assert.equal(e.ctx.document.querySelector('#page-settings-button'),null);assert.equal(e.element('#personal-settings-button').listeners.get('click').length,1);assert.equal(e.element('#notification-button').listeners.get('click').length,1);
  await e.fire('#personal-settings-button','click');assert.equal(e.element('#personal-settings-dialog').open,true);e.element('#pref-language').value='en-US';await e.fire('#personal-preferences-form','submit');assert.equal(e.P.get().language,'en-US');assert.equal(e.documentElement.lang,'en-US');await e.fire('#notification-button','click');await tick();assert.equal(e.element('#notification-center').open,true);assert.equal(e.element('#personal-settings-dialog').open,false);
});
test('advanced global settings link is visible only to an active super administrator',async()=>{
  const e=environment({mounted:true});
  for(const [user,visible] of [[null,false],[{id:7,role:'customer',is_active:1},false],[{id:8,role:'admin',store_id:2,is_active:1},false],[{id:9,role:'admin',is_super_admin:1,is_active:0},false],[{id:10,role:'customer',is_super_admin:1,is_active:1},false],[{id:11,role:'admin',is_super_admin:1,is_active:1},true]]){e.P.setContext(user,{},{});assert.ok(e.e('personal-admin-settings-link'));assert.equal(e.e('personal-admin-settings-link').hidden,!visible);}
  e.P.setContext(null,{},{});assert.equal(e.e('personal-admin-settings-link').hidden,true);await tick();
});
test('form save and reset reject a viewer switch discovered synchronously at submission',async()=>{
  for(const action of ['save','reset']){const e=environment({mounted:true,user:{id:7}});e.P.openSettings();e.e('pref-theme').value='dark';e.P.configure({sync:()=>e.P.setContext({id:8},{},{}),changed:()=>{throw Error('must not save stale form');}});await e.fire(action==='save'?'personal-preferences-form':'personal-preferences-reset',action==='save'?'submit':'click');assert.equal(e.P.get().theme,'system');assert.equal(e.storage.getItem(e.P.ownerKey({id:8})),null);assert.match(e.e('personal-preferences-status').textContent,/账号已切换/);}
});
test('late form save and reset refreshes cannot overwrite another viewer draft or status',async()=>{
  for(const action of ['save','reset']){const e=environment({mounted:true,user:{id:7}});e.P.openSettings();e.e('pref-theme').value='dark';const wait=deferred();e.P.configure({changed:()=>wait.promise});const pending=e.fire(action==='save'?'personal-preferences-form':'personal-preferences-reset',action==='save'?'submit':'click');await tick();e.P.setContext({id:8},{},{});e.e('pref-theme').value='light';e.e('personal-preferences-status').textContent='新账号尚未保存';wait.resolve();await pending;assert.equal(e.e('pref-theme').value,'light');assert.equal(e.e('personal-preferences-status').textContent,'新账号尚未保存');assert.equal(e.P.get().theme,'system');assert.equal(e.storage.getItem(e.P.ownerKey({id:8})),null);}
});
test('content refresh failures preserve a successful preference save and tell the viewer',async()=>{
  const e=environment({mounted:true});e.P.openSettings();e.e('pref-theme').value='dark';e.P.configure({changed:async()=>{throw Error('offline');}});await e.fire('personal-preferences-form','submit');assert.equal(e.P.get().theme,'dark');assert.equal(JSON.parse(e.storage.getItem(e.P.ownerKey(null))).theme,'dark');assert.match(e.e('personal-preferences-status').textContent,/已保存.*刷新失败/);
});
(async()=>{for(const {name,run} of cases){try{await run();}catch(error){error.message=name+': '+error.message;throw error;}}console.log('Personal preferences checks passed: '+cases.length+' actual-module scenarios');})().catch(error=>{console.error(error);process.exitCode=1;});
