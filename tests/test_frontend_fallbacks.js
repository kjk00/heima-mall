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
  e.element('#checkout-form').querySelector=() => e.element('#checkout-form [type=submit]');
  e.state.user={id:7,name:'小明',phone:'13800138000'};e.run('updateAccount()');e.state.checkoutStoreId=2;
  const item={...product(),quantity:1,is_active:true,store_active:true};
  e.state.cart={items:[item],groups:[{items:[item],store_id:2,store_name:'测试店',store_active:true,count:1,subtotal:9900,shipping_fee:1000,total:10900}],count:1,subtotal:9900,shipping_fee:1000,total:10900};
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
test('late unauthorized storefront response cannot sign out a new account',async()=>{
  const e=checkout(),waiting=deferred();e.respond=()=>waiting.promise;const request=e.run(`api('/cart')`);
  e.state.user={id:8,name:'其他人'};e.run('updateAccount()');waiting.resolve(response({detail:'expired'},401));
  await assert.rejects(request);assert.equal(e.state.user.id,8);assert.equal(e.requests.length,1);
});
test('duplicate click in one tab cannot enter a second checkout mutation',async()=>{
  const e=checkout(),waiting=deferred();e.respond=async(url,options={})=>{if(options.method==='POST'){e.posts.push(JSON.parse(options.body));return waiting.promise;}return response({});};
  const first=e.submit();for(let count=0;count<10&&!e.posts.length;count++)await tick();
  e.element('#checkout-form [type=submit]').disabled=false;await e.submit();assert.equal(e.posts.length,1);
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
