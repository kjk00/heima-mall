'use strict';
// Run production scripts against controlled requests, storage and Web Locks.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {environment,product,store,response,deferred,memoryStorage} = require('./test_pages');
const tick = () => new Promise(setImmediate);
const keyName = 'heima-mall:checkout-intent:v1:7';
const tests = [];
const test = (name,run) => tests.push({name,run});
function requests(fetch) {
  const timers = new Map(); let next = 0; const listeners = new Map();
  const context = {window:{},AbortController,fetch,document:{addEventListener(type,fn){listeners.set(type,fn);}},
    setTimeout(fn){timers.set(++next,fn);return next;},clearTimeout(id){timers.delete(id);}};
  vm.createContext(context);vm.runInContext(fs.readFileSync('app/static/request.js','utf8'),context);
  return {request:context.window.MallRequest,context,timers,listeners,expire(){for(const fn of [...timers.values()])fn();}};
}
function locks() {
  const held = new Set();
  return {held,async request(name,options,action) {
    assert.equal(options.ifAvailable,true);if(held.has(name))return action(null);
    held.add(name);try{return await action({name});}finally{held.delete(name);}
  }};
}
function checkout(storage=memoryStorage(),webLocks=locks()) {
  const e = environment('/',storage);e.ctx.navigator={locks:webLocks};e.storage=storage;e.posts=[];
  e.payload={recipient:'小明',phone:'13800138000',address:'上海市测试路123号'};
  e.ctx.FormData=class { constructor(){return Object.entries(e.payload);} };
  e.element('#checkout-form').querySelector = selector => e.element('#checkout-form ' + selector);
  e.state.user={id:7,name:'小明',phone:'13800138000'};e.run('updateAccount()');e.state.checkoutStoreId=2;
  const item={...product(),quantity:1,is_active:true,store_active:true};
  e.state.cart={items:[item],groups:[{items:[item],store_id:2,store_name:'测试店',store_active:true,count:1,subtotal:9900,shipping_fee:1000,total:10900}],count:1,subtotal:9900,shipping_fee:1000,total:10900};
  e.state.cart.groups[0].cart_revision = 'a'.repeat(64);
  e.state.checkoutRevision = e.state.cart.groups[0].cart_revision;
  e.window.mallFeatures.checkoutPayload=() => ({store_id:2,address_id:null,coupon_id:null,save_address:false});
  e.window.mallFeatures.orderExtras=()=>'';
  const base=e.respond;
  e.respond=async(url,options={}) => {
    if(url==='/api/orders'&&options.method==='POST'){e.posts.push(JSON.parse(options.body));throw new TypeError('offline');}
    if(url.startsWith('/api/orders/by-idempotency/'))return response({detail:'未找到'},404);
    if(url.startsWith('/api/orders?'))return response({items:[],total:0,page_size:12});
    if(url==='/api/cart')return response(e.state.cart);return base(url,options);
  };
  e.submit=() => e.fire('#checkout-form','submit');e.saved=() => JSON.parse(storage.getItem(keyName));return e;
}
const order = () => ({id:'ORDER-1',store_id:2,status:'pending',items:[{...product(),quantity:1}],recipient:'小明',phone:'13800138000',address:'上海市测试路123号',subtotal:9900,shipping_fee:1000,total:10900,created_at:'2026-12-03T10:00:00Z'});

test('read timeout covers fetch which ignores abort and clears timer',async()=>{
  const e=requests(() => new Promise(()=>{}));const pending=assert.rejects(e.request.json('/read'),error=>error.code==='timeout'&&!error.resultUnknown);
  e.expire();await pending;assert.equal(e.timers.size,0);
});
test('write timeout is unknown and is never retried',async()=>{
  let calls=0;const e=requests(() => {calls++;return new Promise(()=>{});});
  const pending=assert.rejects(e.request.json('/write',{method:'POST'}),error=>error.resultUnknown&&/结果待确认/.test(error.message));
  e.expire();await pending;assert.equal(calls,1);
});
test('timeout includes stalled JSON body reads',async()=>{
  const e=requests(async()=>({status:200,ok:true,json:()=>new Promise(()=>{})}));
  const pending=assert.rejects(e.request.json('/write',{method:'PUT'}),error=>error.resultUnknown&&error.status===200);
  await tick();e.expire();await pending;
});
test('network write errors are friendly and unknown without exposing internal values',async()=>{
  const e=requests(async()=>{throw new Error('raw-private-server-value');});
  await assert.rejects(e.request.json('/write',{method:'DELETE'}),error=>error.resultUnknown&&/连接失败/.test(error.message)&&!error.message.includes('private'));assert.equal(e.timers.size,0);
});
test('malformed success JSON is unknown only for writes',async()=>{
  const e=requests(async()=>({status:200,ok:true,json:async()=>{throw new SyntaxError('html');}}));
  await assert.rejects(e.request.json('/write',{method:'POST'}),error=>error.code==='invalid_json'&&error.resultUnknown);
  await assert.rejects(e.request.json('/read'),error=>error.code==='invalid_json'&&!error.resultUnknown);
});
test('nonJSON unauthorized response preserves status and explicit auth rejection',async()=>{
  const e=requests(async()=>({status:401,ok:false,json:async()=>{throw new Error();}}));
  const result=await e.request.json('/write',{method:'POST'});const error=e.request.markHttpError(new Error(result.data.detail),result.response,{method:'POST'});
  assert.equal(error.status,401);assert.ok(!error.resultUnknown);
});
test('HTTP5xx writes are unknown while definitive business rejection is not',async()=>{
  const e=requests(async()=>response({detail:'busy'},503));const result=await e.request.json('/write',{method:'POST'});
  assert.equal(e.request.markHttpError(new Error('busy'),result.response,{method:'POST'}).resultUnknown,true);
  assert.ok(!e.request.markHttpError(new Error('invalid'),{status:409},{method:'POST'}).resultUnknown);
});
test('cancel before dispatch does not send a mutation',async()=>{
  let sent=0;const e=requests(async()=>{sent++;return response({});});const controller=new AbortController();controller.abort();
  await assert.rejects(e.request.json('/write',{method:'POST',signal:controller.signal}),error=>error.code==='cancelled'&&!error.resultUnknown);assert.equal(sent,0);
});
test('caller cancellation after dispatch preserves unknown write status',async()=>{
  const e=requests(()=>new Promise(()=>{})),controller=new AbortController();
  const pending=assert.rejects(e.request.json('/write',{method:'POST',signal:controller.signal}),error=>error.code==='cancelled'&&error.resultUnknown);
  controller.abort();await pending;assert.equal(e.timers.size,0);
});
test('snapshot response headers attach metadata while preserving array shape',async()=>{
  const e=requests(async()=>({...response([]),headers:{get:name=>name==='X-Catalog-Mode'?'snapshot':'2026-12-03T10:00:00Z'}}));
  const {data}=await e.request.json('/categories');assert.ok(Array.isArray(data));assert.equal(data.length,0);assert.equal(data._fallback.read_only,true);
});
test('product images fall back once and captcha images remain separate',async()=>{
  const e=requests(async()=>response({}));const handler=e.listeners.get('error');
  const image={tagName:'IMG',dataset:{},src:'/media/fail.png',getAttribute(){return this.src;}};
  handler({target:image});assert.equal(image.src,'/static/images/image-unavailable.svg');image.src='/media/again.png';handler({target:image});assert.equal(image.src,'/media/again.png');
  const captcha={tagName:'IMG',dataset:{},src:'data:image/png;base64,x',getAttribute(){return this.src;}};handler({target:captcha});assert.equal(captcha.src,'data:image/png;base64,x');
});
test('unknown checkout persists only scope UUID and digest and does not retry',async()=>{
  const e=checkout();await e.submit();const saved=e.saved();assert.equal(e.posts.length,1);assert.equal(saved.userId,7);assert.equal(saved.storeId,2);
  assert.match(saved.key,/^[a-f0-9-]{36}$/);assert.match(saved.fingerprint,/^[a-f0-9]{64}$/);assert.deepEqual(Object.keys(saved).sort(),['fingerprint','key','storeId','userId','version']);
  for(const secret of Object.values(e.payload))assert.ok(!JSON.stringify(saved).includes(secret));assert.match(e.element('#checkout-error').textContent,/结果待确认/);assert.equal(e.element('#pending-checkout-notice').hidden,false);
});
test('404 recovery keeps original key and never creates a new order',async()=>{
  const e=checkout();await e.submit();const key=e.saved().key;await e.run('recoverPendingCheckout()');
  assert.equal(e.saved().key,key);assert.equal(e.state.checkoutKey,key);assert.equal(e.posts.length,1);assert.match(e.element('#pending-checkout-message').textContent,/尚未查到.*仍可能正在处理/);
});
test('cart and address changes retain unknown key and block changed payload',async()=>{
  const e=checkout();await e.submit();const key=e.saved().key;e.payload.address='北京市另一条路555号';e.run('checkoutPayloadChanged()');await e.submit();
  assert.equal(e.posts.length,1);assert.equal(e.saved().key,key);assert.equal(e.state.checkoutKey,key);assert.match(e.element('#checkout-error').textContent,/信息已变化/);
  e.payload.address='上海市测试路123号';e.state.cart.groups[0].items[0].quantity=2;await e.submit();assert.equal(e.posts.length,1);
});
test('explicit retry with unchanged payload keeps the same key',async()=>{
  const e=checkout();await e.submit();await e.submit();assert.equal(e.posts.length,2);assert.equal(e.posts[1].idempotency_key,e.posts[0].idempotency_key);
});
test('fresh page automatically queries same owner persisted intent without posting',async()=>{
  const storage=memoryStorage(),first=checkout(storage);await first.submit();const key=first.saved().key;const e=checkout(storage);await tick();await tick();
  assert.ok(e.requests.includes('/api/orders/by-idempotency/'+key));assert.equal(e.posts.length,0);assert.equal(e.saved().key,key);
});
test('other user cannot see or query original owner intent',async()=>{
  const e=checkout();await e.submit();const key=e.saved().key;e.state.user={id:8,name:'其他人'};e.run('updateAccount()');await tick();
  assert.equal(e.state.checkoutIntent,null);assert.equal(e.element('#pending-checkout-notice').hidden,true);assert.equal(e.saved().key,key);assert.equal(e.requests.filter(path=>path.includes('by-idempotency')).length,0);
});
test('late recovery cannot show an order after account switch',async()=>{
  const e=checkout();await e.submit();const waiting=deferred(),base=e.respond;e.respond=(url,options)=>url.includes('by-idempotency')?waiting.promise:base(url,options);
  const recovery=e.run('recoverPendingCheckout()');e.state.user={id:8,name:'另一个人'};e.run('updateAccount()');waiting.resolve(response(order()));await recovery;
  assert.equal(e.element('#orders-dialog').open,false);assert.ok(e.saved());
});
test('confirmed recovery clears exact intent and shows original order',async()=>{
  const e=checkout();await e.submit();const base=e.respond;e.respond=(url,options)=>url.includes('by-idempotency')?response(order()):url.startsWith('/api/orders?')?response({items:[order()],total:1,page_size:12}):base(url,options);
  await e.run('recoverPendingCheckout()');await tick();assert.equal(e.saved(),null);assert.equal(e.element('#pending-checkout-notice').hidden,true);assert.equal(e.element('#orders-dialog').open,true);assert.match(e.element('#orders-list').innerHTML,/ORDER-1/);assert.equal(e.posts.length,1);
});
test('recovered orders show their current status and preserve later additions if cart refresh fails',async()=>{
  for (const [status, expired, message] of [['cancelled',true,'已过期'], ['cancelled',false,'已取消'], ['paid',false,'已支付'], ['pending',false,'待支付']]) {
    const e = checkout();
    await e.submit();
    const savedOrder = {...order(), status, is_expired:expired};
    const added = {...product(9), quantity:1};
    e.state.cart.groups[0].items = [added];
    e.state.cart.items = [added];
    const base = e.respond;
    e.respond = async (url, options) => {
      if (url.includes('by-idempotency')) return response(savedOrder);
      if (url === '/api/cart') throw new Error('offline');
      if (url.startsWith('/api/orders?')) return response({items:[savedOrder],total:1,page_size:12});
      return base(url, options);
    };
    await e.run('recoverPendingCheckout()');
    await tick();
    assert.equal(e.saved(), null);
    assert.equal(e.state.cart.groups[0]?.items[0].id, added.id);
    assert.ok(e.element('#toast').textContent.includes(message));
    assert.match(e.element('#toast').textContent, /购物车刷新失败/);
    assert.equal(e.element('#orders-list').innerHTML.includes('data-action="pay-order"'), status === 'pending');
  }
});
test('late recovery cart response cannot undo a newer addition', async () => {
  const e = checkout();
  await e.submit();
  const waiting = deferred();
  const base = e.respond;
  const added = {...product(9), quantity: 1};
  const current = {...e.state.cart, items: [added], groups: [{...e.state.cart.groups[0], items: [added]}]};
  e.respond = async (url, options = {}) => {
    if (url.includes('by-idempotency')) return response(order());
    if (url === '/api/cart') return options.method === 'POST' ? response(current) : waiting.promise;
    return base(url, options);
  };
  await e.run('recoverPendingCheckout()');
  await e.run('addToCart(9)');
  waiting.resolve(response({items: [], groups: [], count: 0}));
  await tick();
  assert.equal(e.state.cart.items[0].id, 9);
  assert.equal(e.state.cart.groups[0].items[0].id, 9);
});
test('fresh checkout removes only the submitted store when cart refresh fails', async () => {
  const e = checkout();
  const item = {...product(3, 3), quantity: 2};
  const group = {...e.state.cart.groups[0], store_id: 3, items: [item], count: 2,
    subtotal: 19800, shipping_fee: 1000, total: 20800};
  e.state.cart.groups.push(group);
  e.state.cart.items.push(item);
  const base = e.respond;
  e.respond = async (url, options = {}) => {
    if (url === '/api/orders' && options.method === 'POST') return response(order());
    if (url === '/api/cart') throw new Error('offline');
    return base(url, options);
  };
  await e.submit();
  await tick();
  assert.equal(e.state.cart.groups.length, 1);
  assert.equal(e.state.cart.groups[0].store_id, 3);
  assert.equal(e.state.cart.items[0].id, 3);
  assert.equal(e.state.cart.count, 2);
  assert.equal(e.state.cart.total, 20800);
  assert.match(e.element('#toast').textContent, /订单已创建.*待支付.*购物车刷新失败/);
});
test('expired checkout POST retry clears the intent without inviting payment or clearing the cart',async()=>{
  const e = checkout();
  await e.submit();
  const expired = {...order(), status:'cancelled', is_expired:true};
  const base = e.respond;
  e.respond = async (url, options={}) => options.method === 'POST' ? response(expired) : base(url, options);
  await e.submit();
  await tick();
  assert.equal(e.saved(), null);
  assert.equal(e.state.cart.count, 1);
  assert.match(e.element('#toast').textContent, /已过期/);
  assert.doesNotMatch(e.element('#toast').textContent, /演示支付/);
});
test('secondary refresh failure preserves confirmed success and removed intent',async()=>{
  const e=checkout();e.respond=async(url,options={})=>options.method==='POST'?response(order()):Promise.reject(new Error('refresh failed'));
  e.run('loadProducts = async () => { throw new Error(); }');await e.submit();await tick();
  assert.equal(e.saved(),null);assert.equal(e.element('#orders-dialog').open,true);assert.match(e.element('#orders-list').innerHTML,/ORDER-1/);assert.equal(e.element('#checkout-error').textContent,'');assert.match(e.element('#toast').textContent,/订单已创建.*刷新失败/);
});
test('definitive first-attempt validation failure allows editing without unknown intent',async()=>{
  const e=checkout();e.respond=async()=>response({detail:'库存不足'},409);await e.submit();assert.equal(e.saved(),null);assert.equal(e.state.checkoutKey,null);assert.match(e.element('#checkout-error').textContent,/库存不足/);
});
test('previous uncertain intent survives a later explicit retry rejection',async()=>{
  const e=checkout();await e.submit();const key=e.saved().key;e.respond=async()=>response({detail:'库存不足'},409);await e.submit();assert.equal(e.saved().key,key);
});
test('denied local storage prevents dispatch and explains recovery requirement',async()=>{
  const storage={getItem(){throw Error('denied');},setItem(){throw Error('denied');}};const e=checkout(storage);await e.submit();assert.equal(e.posts.length,0);assert.match(e.element('#checkout-error').textContent,/本地存储/);
});
test('write-only storage failure prevents checkout POST',async()=>{
  const storage=memoryStorage();storage.setItem=()=>{throw Error('full');};const e=checkout(storage);await e.submit();assert.equal(e.posts.length,0);assert.match(e.element('#checkout-error').textContent,/无法保存/);
});
test('corrupted intent is retained and blocks fresh order creation',async()=>{
  const storage=memoryStorage();storage.setItem(keyName,'broken-json');const e=checkout(storage);await e.submit();assert.equal(e.posts.length,0);assert.equal(storage.getItem(keyName),'broken-json');assert.match(e.element('#checkout-error').textContent,/记录损坏/);
});
test('unsupported Web Locks blocks unsafe new submission but keeps recovery available',async()=>{
  const e=checkout();delete e.ctx.navigator.locks;await e.submit();assert.equal(e.posts.length,0);assert.match(e.element('#checkout-error').textContent,/Web Locks/);
});
test('concurrent tabs use one owner lock and only one checkout POST',async()=>{
  const storage=memoryStorage(),shared=locks(),a=checkout(storage,shared),b=checkout(storage,shared),waiting=deferred();
  a.respond=async(url,options={})=>{if(options.method==='POST'){a.posts.push(JSON.parse(options.body));return waiting.promise;}return response({});};
  const first=a.submit();for(let count=0;count<10&&!a.posts.length;count++)await tick();assert.equal(a.posts.length,1);await b.submit();assert.equal(b.posts.length,0);assert.match(b.element('#checkout-error').textContent,/其他页面正在提交/);
  waiting.resolve(response({detail:'busy'},503));await first;assert.ok(a.saved());
});
test('stale tab rereads persisted key inside lock and blocks changed payload',async()=>{
  const storage=memoryStorage(),shared=locks(),a=checkout(storage,shared),b=checkout(storage,shared);await a.submit();b.payload.address='北京市另一地址555号';await b.submit();
  assert.equal(b.posts.length,0);assert.equal(b.state.checkoutKey,a.saved().key);assert.equal(b.element('#pending-checkout-notice').hidden,false);
});
test('snapshot mode preserves cart auth and blocks adding and checkout',async()=>{
  const e=checkout(),cart=e.state.cart,user=e.state.user;e.run('applyCatalogAvailability('+JSON.stringify({_fallback:{read_only:true,snapshot_at:'2026-12-03T10:00:00Z'}})+')');
  await e.run('addToCart(1)');e.run('openCheckout(2)');await e.submit();assert.equal(e.state.cart,cart);assert.equal(e.state.user,user);assert.equal(e.posts.length,0);assert.equal(e.requests.length,0);
  assert.match(e.element('#catalog-snapshot-notice').textContent,/只读快照.*价格库存/);assert.match(e.element('#cart-items').innerHTML,/只读快照，暂不可结算/);e.run('applyCatalogAvailability({items:[]})');assert.equal(e.state.catalogReadOnly,false);assert.equal(e.element('#catalog-snapshot-notice').hidden,true);
});
test('snapshot list renders read-only availability and fresh response clears it',async()=>{
  const e=environment();e.respond=async()=>response({items:[{...product(),stock:0,read_only:true}],total:1,page_size:12,_fallback:{read_only:true}});await e.run('loadProducts()');assert.equal(e.state.catalogReadOnly,true);assert.match(e.element('#product-grid').innerHTML,/只读快照/);
  e.respond=async()=>response({items:[product()],total:1,page_size:12});await e.run('loadProducts()');assert.equal(e.state.catalogReadOnly,false);
});
test('old snapshot list response cannot overwrite newer fresh result',async()=>{
  const e=environment(),waiting=deferred();let count=0;e.respond=async()=>++count===1?waiting.promise:response({items:[product(2)],total:1,page_size:12});const old=e.run('loadProducts()');await e.run('loadProducts()');waiting.resolve(response({items:[product()],total:1,page_size:12,_fallback:{read_only:true}}));await old;assert.equal(e.state.catalogReadOnly,false);assert.equal(e.state.products[0].id,2);
});
test('old detail snapshot cannot overwrite newer fresh catalog state',async()=>{
  const e=environment(),waiting=deferred(),base=e.respond;e.respond=async(url,options)=>url==='/api/products/1'?waiting.promise:base(url,options);const old=e.pages.product(1);await e.run('loadProducts()');waiting.resolve(response({...product(),stock:0,read_only:true,_fallback:{read_only:true}}));await old;assert.equal(e.state.catalogReadOnly,false);assert.match(e.element('#product-detail').innerHTML,/只读快照，暂不可购买/);
});
test('store search failure does not erase loaded products',async()=>{
  const e=environment(),base=e.respond;e.state.q='耳机';e.respond=(url,options)=>url.startsWith('/api/stores?')?Promise.reject(new TypeError('offline')):base(url,options);await e.run('loadProducts()');await tick();assert.match(e.element('#product-grid').innerHTML,/product-card/);assert.match(e.element('#store-search-results').innerHTML,/店铺搜索暂时不可用/);
});
test('product search failure does not erase successful store search',async()=>{
  const e=environment();e.state.q='测试';e.respond=async url=>url.startsWith('/api/products?')?response({detail:'busy'},503):response([store(2)]);await e.run('loadProducts()');await tick();assert.match(e.element('#product-grid').innerHTML,/没有加载成功/);assert.match(e.element('#store-search-results').innerHTML,/找到 1 家店铺/);
});
test('stalled store search does not delay rendering products',async()=>{
  const e=environment(),waiting=deferred(),base=e.respond;e.state.q='测试';e.respond=(url,options)=>url.startsWith('/api/stores?')?waiting.promise:base(url,options);await e.run('loadProducts()');assert.match(e.element('#product-grid').innerHTML,/product-card/);waiting.resolve(response([]));await tick();
});
test('opening the cart cannot overwrite a completed addition with an older read', async () => {
  const e = checkout(), waiting = deferred();
  const added = {...product(9), quantity: 1};
  const updated = {...e.state.cart, items: [added], groups: [{...e.state.cart.groups[0], items: [added]}]};
  e.respond = async (url, options) => options.method === 'POST' ? response(updated) : waiting.promise;
  const opening = e.run('openCart()');
  await e.run('addToCart(9)');
  waiting.resolve(response({items: [], count: 0, groups: []}));
  await opening;
  assert.equal(e.state.cart.items[0]?.id, 9);
  assert.equal(e.element('#cart-dialog').open, true);
});
test('old cart reads and writes cannot change the next account or reopen dialogs', async () => {
  for (const [action, status] of [['openCart()', 200], ['addToCart(1)', 200], ['addToCart(1)', 401],
      ["handleAction({dataset:{action:'quantity', id:1, quantity:2}})", 200],
      ["handleAction({dataset:{action:'remove', id:1}})", 200]]) {
    const e = checkout(), waiting = deferred();
    const original = e.state.cart;
    e.respond = () => waiting.promise;
    const pending = e.run(action);
    e.state.user = {id: 8, name: '另一位顾客'};
    e.state.cart = {items: [], count: 0, groups: []};
    e.run('updateAccount()');
    waiting.resolve(response(status === 200 ? original : {detail: '登录失效'}, status));
    await pending;
    assert.equal(e.state.user?.id, 8, action);
    assert.equal(e.state.cart.count, 0, action);
    assert.equal(e.element('#cart-dialog').open, false);
    assert.equal(e.element('#auth-dialog').open, false);
    assert.doesNotMatch(e.element('#toast').textContent, /已加入购物车/);
  }
});
test('cart writes wait for the prior mutation even when it fails', async () => {
  const e = checkout(), waiting = deferred();
  const calls = [];
  e.respond = async (url, options) => {
    calls.push(options.method);
    if (options.method === 'PATCH') return waiting.promise;
    return response({items: [], count: 0, groups: []});
  };
  const changing = e.run("handleAction({dataset:{action:'quantity', id:1, quantity:2}})");
  const removing = e.run("handleAction({dataset:{action:'remove', id:1}})");
  await tick();
  assert.deepEqual(calls, ['PATCH']);
  waiting.resolve(response({detail: '库存不足'}, 409));
  await assert.rejects(changing, /库存不足/);
  await removing;
  assert.deepEqual(calls, ['PATCH', 'DELETE']);
  assert.equal(e.state.cart.count, 0);
});
test('queued changes are discarded after logout even when the same buyer signs back in', async () => {
  const e = checkout(), waiting = deferred();
  const buyer = e.state.user;
  e.respond = () => waiting.promise;
  const first = e.run('addToCart(9)');
  const second = e.run("handleAction({dataset:{action:'remove', id:1}})");
  e.state.user = null;
  e.run('updateAccount()');
  e.state.user = buyer;
  e.run('updateAccount()');
  waiting.resolve(response({items: [], count: 0, groups: []}));
  await Promise.all([first, second]);
  assert.deepEqual(e.requests, ['/api/cart']);
  assert.equal(e.state.cart.count, 1);
});
test('cross-tab account change clears the old cart even when the new cart is offline', async () => {
  const e = checkout(), base = e.respond;
  e.window.mallFeatures.sync = async () => {};
  e.element('#orders-list').innerHTML = 'OLD-ORDER';
  e.respond = async (url, options) => {
    if (url === '/api/auth/me') return response({id: 8, name: '新用户'});
    if (url === '/api/cart') throw new Error('offline');
    return base(url, options);
  };
  await e.run('syncStorefront()');
  assert.equal(e.state.user.id, 8);
  assert.equal(e.state.cart.count, 0);
  assert.equal(e.element('#cart-count').textContent, 0);
  assert.equal(e.element('#orders-list').innerHTML, '');
});
test('a late order list cannot reopen after logout or a new login by the same buyer', async () => {
  for (const signBackIn of [false, true]) {
    const e = checkout(), waiting = deferred(), buyer = e.state.user;
    e.respond = url => url === '/api/auth/logout' ? response({}) : waiting.promise;
    const opening = e.fire('#my-orders', 'click');
    await e.fire('#logout-button', 'click');
    if (signBackIn) {
      e.state.user = {...buyer};
      e.run('updateAccount()');
    }
    waiting.resolve(response({items: [order()], total: 1, page_size: 12}));
    await opening;
    assert.equal(e.element('#orders-dialog').open, false);
    assert.equal(e.element('#orders-list').innerHTML, '');
  }
});
test('logout and expiry clear the order page and checkout fields', async () => {
  for (const status of [200, 401]) {
    const e = checkout();
    e.element('#orders-list').innerHTML = 'OLD-ORDER';
    e.element('#orders-pagination').innerHTML = '2 / 3';
    e.state.ordersPage = 2;
    e.element('#checkout-form').reset = () => { e.payload.address = ''; };
    e.respond = () => response({}, status);
    if (status === 200) await e.fire('#logout-button', 'click');
    else await assert.rejects(e.run('loadOrders()'));
    assert.equal(e.element('#orders-list').innerHTML, '');
    assert.equal(e.element('#orders-pagination').innerHTML, '');
    assert.equal(e.state.ordersPage, 1);
    assert.equal(e.payload.address, '');
    assert.equal(e.state.checkoutStoreId, null);
  }
});
test('late order actions cannot show success or refresh the next buyer’s orders', async () => {
  for (const action of ['pay-order', 'cancel-order', 'receive-order']) {
    const e = checkout(), waiting = deferred(), base = e.respond;
    e.respond = (url, options) => options.method === 'POST' ? waiting.promise : base(url, options);
    const pending = e.ctx.handleAction({dataset: {action, order: 'ORDER-1'}});
    e.state.user = {id: 8};
    e.run('updateAccount()');
    waiting.resolve(response(order()));
    await pending;
    assert.equal(e.requests.length, 1);
    assert.equal(e.element('#toast').textContent, '');
  }
});
function checkoutWithFeatures() {
  const e = checkout();
  const listen = e.ctx.document.addEventListener;
  e.ctx.document.addEventListener = (type, listener) => {
    if (type === 'submit') {
      e.submitFeature = id => listener({target: e.element('#' + id), preventDefault() {}});
      e.submitRefund = () => e.submitFeature('refund-form');
    }
    listen(type, listener);
  };
  for (const id of ['refund-form', 'settings-form', 'password-form', 'address-form']) {
    e.element('#' + id).querySelector = selector => e.element('#' + id + ' ' + selector);
    e.element('#' + id).elements = {is_default: {checked: false}, notify_support: {checked: true}};
  }
  e.element('#checkout-form').elements = Object.fromEntries(
    ['recipient', 'phone', 'address'].map(key => [key, e.element('#checkout-form [name="' + key + '"]')]));
  e.run(fs.readFileSync('app/static/account_features.js', 'utf8'));
  e.run('updateAccount()');
  return e;
}
const savedAddress = {id: 9, recipient: '小林', phone: '13900009999', address: '上海市测试地址001号', is_default: 1};
test('account views discard an earlier response after leaving and reopening the same view', async () => {
  for (const view of ['addresses', 'coupons', 'history', 'settings']) {
    const e = checkoutWithFeatures(), waiting = deferred();
    const result = marker => view === 'addresses' ? [{...savedAddress, recipient: marker}]
      : view === 'coupons' ? [{id: 1, name: marker, kind: 'amount', value: 1000}]
      : view === 'history' ? {items: [{...product(), viewed_at: '2026-12-01T00:00:00Z', name: marker}], total: 1, page_size: 10, page: 1}
      : {name: marker, phone: '13800138000'};
    e.respond = () => waiting.promise;
    const opening = e.click({feature: view});
    await tick();
    e.run("closeDialog('feature-dialog')");
    e.respond = () => response(result('最新内容'));
    await e.click({feature: view});
    waiting.resolve(response(result('过期内容')));
    await opening;
    assert.match(e.element('#feature-content').innerHTML, /最新内容/);
    assert.doesNotMatch(e.element('#feature-content').innerHTML, /过期内容/);
  }
});
test('account views discard private data from a previous login even for the same buyer', async () => {
  for (const nextId of [7, 8]) {
    const e = checkoutWithFeatures(), waiting = deferred();
    e.respond = () => waiting.promise;
    const opening = e.click({feature: 'addresses'});
    await tick();
    e.run('resetBuyer(null); updateAccount(); resetBuyer({id: ' + nextId + ', name: "新会话"}); updateAccount()');
    e.respond = () => response([{...savedAddress, recipient: '新会话地址'}]);
    await e.click({feature: 'addresses'});
    waiting.resolve(response([{...savedAddress, recipient: '旧会话私有地址'}]));
    await opening;
    assert.match(e.element('#feature-content').innerHTML, /新会话地址/);
    assert.doesNotMatch(e.element('#feature-content').innerHTML, /旧会话/);
  }
});
test('settings submissions cannot restore an old identity or affect a new login', async () => {
  for (const nextId of [null, 7, 8]) {
    for (const status of [200, 409]) {
      const e = checkoutWithFeatures(), waiting = deferred();
      e.respond = () => waiting.promise;
      const saving = e.submitFeature('settings-form');
      await tick();
      e.run('resetBuyer(null); updateAccount()');
      if (nextId) {
        e.run('resetBuyer({id: ' + nextId + ', name: "新会话"}); updateAccount()');
        // A newer save owns the button and error area.
        e.element('#settings-form [type="submit"]').disabled = true;
      }
      waiting.resolve(response({name: '旧昵称', phone: '13800138000', detail: '旧请求失败'}, status));
      await saving;
      assert.equal(e.state.user?.id ?? null, nextId);
      if (nextId) assert.equal(e.state.user.name, '新会话');
      assert.equal(e.element('#settings-form .form-error').textContent, '');
      assert.doesNotMatch(e.element('#toast').textContent, /设置已保存/);
      if (nextId) assert.equal(e.element('#settings-form [type="submit"]').disabled, true);
    }
  }
});
test('an old address deletion cannot refresh or notify the new buyer', async () => {
  const e = checkoutWithFeatures(), waiting = deferred();
  e.respond = url => url === '/api/addresses/9' ? waiting.promise : response([]);
  const deleting = e.click({featureAction: 'delete-address', id: '9'});
  await tick();
  e.run('resetBuyer(null); updateAccount(); resetBuyer({id: 8, name: "新会话"}); updateAccount()');
  await e.click({feature: 'addresses'});
  const count = e.requests.length;
  waiting.resolve(response([]));
  await deleting;
  assert.equal(e.requests.length, count);
});
test('an expired account-view error does not replace the new view with an error toast', async () => {
  const e = checkoutWithFeatures(), waiting = deferred();
  e.respond = () => waiting.promise;
  const opening = e.click({feature: 'addresses'});
  await tick();
  e.respond = () => response({name: '当前昵称'});
  await e.click({feature: 'settings'});
  waiting.resolve(response({detail: '旧页面加载失败'}, 503));
  await opening;
  assert.match(e.element('#feature-content').innerHTML, /当前昵称/);
  assert.doesNotMatch(e.element('#toast').textContent, /旧页面加载失败/);
});
test('history pagination discards a slower response from the previous page', async () => {
  const e = checkoutWithFeatures(), waiting = deferred();
  const result = page => ({items: [{...product(), name: '历史第' + page + '页'}], total: 30, page_size: 10, page});
  e.respond = () => response(result(1));
  await e.click({feature: 'history'});
  e.respond = () => waiting.promise;
  const second = e.click({featureAction: 'history-page', page: '2'});
  await tick();
  e.respond = () => response(result(3));
  await e.click({featureAction: 'history-page', page: '3'});
  waiting.resolve(response(result(2)));
  await second;
  assert.match(e.element('#feature-content').innerHTML, /历史第3页/);
  assert.doesNotMatch(e.element('#feature-content').innerHTML, /历史第2页/);
});
test('an earlier address save cannot close or unlock a reopened address editor', async () => {
  for (const status of [200, 409]) {
    const e = checkoutWithFeatures(), waiting = deferred();
    await e.click({featureAction: 'new-address'});
    e.respond = () => waiting.promise;
    const saving = e.submitFeature('address-form');
    await tick();
    e.run("closeDialog('address-editor')");
    await e.click({featureAction: 'new-address'});
    assert.equal(e.element('#address-form [type="submit"]').disabled, false);
    e.element('#address-form [type="submit"]').disabled = true;
    waiting.resolve(response({detail: '旧地址保存失败'}, status));
    await saving;
    assert.equal(e.element('#address-editor').open, true);
    assert.equal(e.element('#address-form [type="submit"]').disabled, true);
    assert.equal(e.element('#address-form .form-error').textContent, '');
    assert.doesNotMatch(e.element('#toast').textContent, /地址已保存/);
    assert.deepEqual(e.requests, ['/api/addresses']);
  }
});
test('a password response after logout cannot reset or notify the new login', async () => {
  for (const status of [200, 409]) {
    const e = checkoutWithFeatures(), waiting = deferred();
    let resets = 0;
    e.element('#password-form').reset = () => ++resets;
    e.respond = () => waiting.promise;
    const saving = e.submitFeature('password-form');
    await tick();
    e.run('resetBuyer(null); updateAccount(); resetBuyer({id: 8, name: "新会话"}); updateAccount()');
    waiting.resolve(response({message: '旧密码修改完成', detail: '旧密码修改失败'}, status));
    await saving;
    assert.equal(resets, 0);
    assert.equal(e.element('#password-form .form-error').textContent, '');
    assert.doesNotMatch(e.element('#toast').textContent, /旧密码/);
  }
});
test('current settings and password submissions still update and report success', async () => {
  const e = checkoutWithFeatures();
  e.respond = url => response(url === '/api/settings' ? {name: '已保存昵称'} : {message: '密码修改成功'});
  await e.submitFeature('settings-form');
  assert.equal(e.state.user.id, 7);
  assert.equal(e.state.user.name, '已保存昵称');
  assert.equal(e.element('#account-label').textContent, '已保存昵称');
  assert.match(e.element('#toast').textContent, /设置已保存/);
  assert.equal(e.element('#settings-form [type="submit"]').disabled, false);
  let resets = 0;
  e.element('#password-form').reset = () => ++resets;
  await e.submitFeature('password-form');
  assert.equal(resets, 1);
  assert.match(e.element('#toast').textContent, /密码修改成功/);
  assert.equal(e.element('#password-form [type="submit"]').disabled, false);
});
test('typing while checkout loads takes priority over the default address', async () => {
  const e = checkoutWithFeatures(), waiting = deferred();
  e.respond = url => url === '/api/addresses' ? waiting.promise : response([]);
  e.run('openCheckout(2)');
  const input = '#checkout-form [name="address"]';
  e.element(input).value = '买家刚填写的地址';
  await e.fire(input, 'input');
  e.run('window.mallFeatures.checkoutCartChanged()');
  assert.equal(e.element('#checkout-form [type="submit"]').disabled, true);
  await e.submit();
  assert.deepEqual(e.requests, ['/api/addresses', '/api/coupons']);
  waiting.resolve(response([savedAddress]));
  await tick();
  assert.equal(e.element(input).value, '买家刚填写的地址');
  assert.equal(e.element('#checkout-address').value, '');
  assert.equal(e.element('#checkout-form [type="submit"]').disabled, false);
  e.run("closeDialog('checkout-dialog'); openCheckout(2)");
  await tick();
  assert.equal(e.element(input).value, '买家刚填写的地址');
});
test('reopening checkout reloads the selected address and ignores an earlier response for the same store', async () => {
  for (const status of [200, 503]) {
    const e = checkoutWithFeatures(), waiting = deferred();
    let addresses = response([savedAddress]);
    e.respond = url => url === '/api/addresses' ? addresses : response([]);
    e.run('openCheckout(2)');
    await tick();
    const form = e.element('#checkout-form');
    assert.equal(form.elements.address.value, savedAddress.address);
    addresses = waiting.promise;
    e.run("closeDialog('checkout-dialog'); openCheckout(2)");
    addresses = response([{...savedAddress, address: '重新核对的地址', is_default: 0}]);
    e.run("closeDialog('checkout-dialog'); openCheckout(2)");
    await tick();
    waiting.resolve(response(status === 200 ? [savedAddress] : {detail: '旧请求失败'}, status));
    await tick();
    assert.equal(form.elements.address.value, '重新核对的地址');
    assert.equal(Number(e.element('#checkout-address').value), savedAddress.id);
    assert.doesNotMatch(e.element('#checkout-error').textContent, /旧请求失败/);
    addresses = response([{...savedAddress, id: 10, address: '另一处默认地址'}]);
    e.run("closeDialog('checkout-dialog'); openCheckout(2)");
    await tick();
    assert.equal(e.element('#checkout-address').value, '');
    assert.equal(form.elements.address.value, '');
    assert.match(e.element('#checkout-error').textContent, /重新选择/);
  }
});
test('failed loading of saved checkout choices allows manual entry without stale selections', async () => {
  const e = checkoutWithFeatures();
  e.respond = url => response(url === '/api/addresses' ? [savedAddress] : []);
  e.run('openCheckout(2)');
  await tick();
  e.respond = () => response({detail: '暂不可用'}, 503);
  e.run("closeDialog('checkout-dialog'); openCheckout(2)");
  await tick();
  assert.equal(e.element('#checkout-address').value, '');
  assert.equal(e.element('#checkout-form').elements.address.value, '');
  assert.equal(e.element('#checkout-form [type="submit"]').disabled, false);
  assert.match(e.element('#checkout-error').textContent, /手动填写/);
});
test('refund details arriving after logout cannot open the refund dialog', async () => {
  const e = checkoutWithFeatures(), waiting = deferred(), entered = deferred();
  e.respond = url => {
    if (url === '/api/auth/logout') return response({});
    entered.resolve();
    return waiting.promise;
  };
  const opening = e.click({featureAction: 'refund', order: 'ORDER-1'});
  await entered.promise;
  await e.fire('#logout-button', 'click');
  waiting.resolve(response(order()));
  await opening;
  assert.equal(e.element('#refund-dialog').open, false);
  assert.equal(e.element('#refund-summary').textContent, '');
});
test('an earlier refund response leaves the new buyer’s refund form usable', async () => {
  for (const status of [200, 409]) {
    const e = checkoutWithFeatures(), waiting = deferred();
    e.respond = url => url.endsWith('/refund') ? waiting.promise : response({...order(), id: url.split('/').pop()});
    await e.click({featureAction: 'refund', order: 'ORDER-1'});
    const submitting = e.submitRefund();
    e.run('resetBuyer({id: 8})');
    await e.click({featureAction: 'refund', order: 'ORDER-2'});
    waiting.resolve(response({detail: '旧订单退款失败'}, status));
    await submitting;
    assert.deepEqual(e.requests, ['/api/orders/ORDER-1', '/api/orders/ORDER-1/refund', '/api/orders/ORDER-2']);
    assert.equal(e.element('#refund-dialog').open, true);
    assert.match(e.element('#refund-summary').textContent, /ORDER-2/);
    assert.equal(e.element('#refund-form .form-error').textContent, '');
    assert.equal(e.element('#refund-form [type="submit"]').disabled, false);
  }
});
test('a new login can query its pending order while an older query is outstanding', async () => {
  const e = checkout(), waiting = deferred(), buyer = e.state.user;
  await e.submit();
  const key = e.saved().key, base = e.respond;
  let queries = 0;
  e.respond = (url, options) => {
    if (url.includes('by-idempotency')) return ++queries === 1 ? waiting.promise : response({}, 404);
    return base(url, options);
  };
  const old = e.run('recoverPendingCheckout()');
  e.state.user = null;
  e.run('updateAccount()');
  e.state.user = {...buyer};
  e.run('updateAccount()');
  await tick();
  waiting.resolve(response(order()));
  await old;
  assert.equal(queries, 2);
  assert.equal(e.saved().key, key);
  assert.equal(e.element('#orders-dialog').open, false);
  assert.match(e.element('#pending-checkout-message').textContent, /尚未查到/);
});
test('signing back in during checkout preparation cancels the old submission', async () => {
  const e = checkout(), entered = deferred(), waiting = deferred(), buyer = e.state.user;
  const fingerprint = e.window.MallCheckoutIntent.fingerprint;
  e.window.MallCheckoutIntent.fingerprint = async (payload, items) => {
    entered.resolve();
    await waiting.promise;
    return fingerprint(payload, items);
  };
  const pending = e.submit();
  await entered.promise;
  e.state.user = null;
  e.run('updateAccount()');
  e.state.user = {...buyer};
  e.run('updateAccount()');
  assert.equal(e.state.checkoutSubmitting, false);
  waiting.resolve();
  await pending;
  assert.equal(e.posts.length, 0);
  assert.equal(e.saved(), null);
});
test('late unauthorized storefront response cannot sign out a new account',async()=>{
  const e=checkout(),waiting=deferred();e.respond=()=>waiting.promise;const request=e.run(`api('/cart')`);
  e.state.user={id:8,name:'其他人'};e.run('updateAccount()');waiting.resolve(response({detail:'expired'},401));
  await assert.rejects(request);assert.equal(e.state.user.id,8);assert.equal(e.requests.length,1);
});
test('checkout waits for cart writes and never switches a removed store to the only one left', async () => {
  const e = checkout(), waiting = deferred(), base = e.respond;
  e.window.mallFeatures.checkoutOpened = async () => {};
  e.respond = (url, options) => url === '/api/cart/1' ? waiting.promise : base(url, options);
  const changing = e.run("handleAction({dataset:{action:'quantity', id:1, quantity:2}})");
  e.run('openCheckout(2)');
  assert.equal(e.element('#checkout-dialog').open, false);
  assert.match(e.element('#toast').textContent, /购物车正在更新/);
  await e.submit();
  assert.equal(e.posts.length, 0);
  waiting.resolve(response({...e.state.cart, groups: [{...e.state.cart.groups[0], store_id: 3}]}));
  await changing;
  e.run('openCheckout(2)');
  assert.equal(e.element('#checkout-dialog').open, false);
  e.run('openCheckout(3)');
  assert.equal(e.element('#checkout-dialog').open, true);
});
test('a cart conflict refreshes the displayed store and requires a new confirmation', async () => {
  const e = checkoutWithFeatures();
  const original = e.state.cart.groups[0], nextRevision = 'b'.repeat(64);
  const updated = {...e.state.cart, groups: [{...original, cart_revision: nextRevision, total: 11000, shipping_fee: 1100}]};
  e.respond = (url, options) => {
    if (url === '/api/orders') {
      e.posts.push(JSON.parse(options.body));
      return response({detail: '购物车费用已变化'}, 409);
    }
    if (url === '/api/cart') return response(updated);
    return response([]);
  };
  e.run('openCheckout(2)');
  await tick();
  await e.submit();
  assert.equal(e.posts[0].cart_revision, original.cart_revision);
  assert.equal(e.saved(), null);
  assert.equal(e.state.cart.groups[0].cart_revision, nextRevision);
  assert.match(e.element('#checkout-error').textContent, /重新.*核对/);
  await e.submit();
  assert.equal(e.posts.length, 1);
  e.run("closeDialog('checkout-dialog'); openCheckout(2)");
  await tick();
  await e.submit();
  assert.equal(e.posts[1].cart_revision, nextRevision);
  assert.notEqual(e.posts[1].idempotency_key, e.posts[0].idempotency_key);
});
test('a revision change before submit requires review and preserves any unknown order key', async () => {
  const e = checkout();
  await e.submit();
  const key = e.saved().key;
  e.state.cart.groups[0].cart_revision = 'c'.repeat(64);
  await e.submit();
  assert.equal(e.posts.length, 1);
  assert.equal(e.saved().key, key);
  assert.match(e.element('#checkout-error').textContent, /重新.*核对/);
});
test('duplicate click in one tab cannot enter a second checkout mutation',async()=>{
  const e=checkout(),waiting=deferred();e.respond=async(url,options={})=>{if(options.method==='POST'){e.posts.push(JSON.parse(options.body));return waiting.promise;}return response({});};
  const first=e.submit();for(let count=0;count<10&&!e.posts.length;count++)await tick();
  e.element('#checkout-form [type="submit"]').disabled=false;await e.submit();assert.equal(e.posts.length,1);
  waiting.resolve(response({detail:'busy'},503));await first;assert.equal(e.state.checkoutSubmitting,false);
});
test('invalid order success shape retains pending intent for confirmation',async()=>{
  const e=checkout();e.respond=async()=>response({accepted:true});await e.submit();assert.ok(e.saved());
  assert.match(e.element('#checkout-error').textContent,/订单响应异常.*结果待确认/);assert.equal(e.element('#orders-dialog').open,false);
});
test('digest wait fixes checkout store and cart snapshot and pending order remains recoverable',async()=>{
  const e=checkout(),entered=deferred(),waiting=deferred();
  const fingerprint=e.window.MallCheckoutIntent.fingerprint;
  const payload={...e.payload,...e.window.mallFeatures.checkoutPayload(),store_id:2};
  const expected=await fingerprint(payload,e.state.cart.groups[0].items);
  const item={...product(3,3),quantity:1,is_active:true,store_active:true};
  e.state.cart.groups.push({items:[item],store_id:3,store_name:'另一家店',store_active:true,count:1,subtotal:9900,shipping_fee:1000,total:10900});
  e.state.cart.items.push(item);e.window.mallFeatures.checkoutOpened=async()=>{};
  e.window.MallCheckoutIntent.fingerprint=(values,items)=>{entered.resolve();return waiting.promise.then(()=>fingerprint(values,items));};
  const submitting=e.submit();await entered.promise;
  e.run(`closeDialog('checkout-dialog'); openCheckout(3)`);
  assert.equal(e.state.checkoutStoreId,2);assert.match(e.element('#toast').textContent,/正在提交.*切换/);
  // A separate state update must not alter the already captured request or intent.
  e.state.checkoutStoreId=3;e.state.cart.groups[0].items[0].quantity=2;
  waiting.resolve();await submitting;
  assert.equal(e.posts.length,1);assert.equal(e.posts[0].store_id,2);
  assert.equal(e.saved().storeId,2);assert.equal(e.saved().fingerprint,expected);
  const base=e.respond;e.respond=(url,options)=>url.includes('by-idempotency')?response(order()):base(url,options);
  await e.run('recoverPendingCheckout()');
  assert.equal(e.saved(),null);assert.equal(e.element('#orders-dialog').open,true);
});
test('retry checks prior intent against captured store while digest is pending',async()=>{
  const e=checkout();await e.submit();const key=e.saved().key,entered=deferred(),waiting=deferred();
  const fingerprint=e.window.MallCheckoutIntent.fingerprint;
  e.window.MallCheckoutIntent.fingerprint=(values,items)=>{entered.resolve();return waiting.promise.then(()=>fingerprint(values,items));};
  const submitting=e.submit();await entered.promise;e.state.checkoutStoreId=3;waiting.resolve();await submitting;
  assert.equal(e.posts.length,2);assert.equal(e.posts[1].store_id,2);assert.equal(e.posts[1].idempotency_key,key);
  assert.equal(e.saved().storeId,2);assert.equal(e.saved().key,key);
});

(async()=>{for(const {name,run} of tests){try{await run();}catch(error){process.stderr.write('Failed fallback scenario: '+name+'\n');throw error;}}
  process.stdout.write(`Frontend fallback checks passed: ${tests.length} actual-script scenarios\n`);
})().catch(error=>{console.error(error);process.exitCode=1;});
