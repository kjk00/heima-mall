const vm = require('node:vm');
const fs = require('node:fs');
const assert = require('node:assert/strict');

const elements = new Map();
function element(selector) {
  if (!elements.has(selector)) elements.set(selector, {
    hidden:false,innerHTML:'',value:'',textContent:'',disabled:false,open:false,style:{},dataset:{},
    listeners:{},addEventListener(type,handler){this.listeners[type]=handler;},setAttribute(){},removeAttribute(){},querySelector:element,querySelectorAll(){return[];},
    classList:{add(){},remove(){},toggle(){}},matches(){return false;},showPopover(){},hidePopover(){},
    close(){this.open=false;},elements:new Proxy({}, {get:()=>element('field')}),
  });
  return elements.get(selector);
}
let responseStatus = 200;
let responseData;
let responseOverrides;
const requests=[],redirects=[];
const context = vm.createContext({
  document:{querySelector:element,getElementById:id=>element('#'+id),querySelectorAll:selector=>selector==='[data-store-action="new"]'?[element('new-store')]:[],addEventListener(){},body:{style:{}}},
  window:{addEventListener(){}},location:{hash:'',pathname:'/admin',replace(value){redirects.push(value);}},history:{replaceState(){}},
  URLSearchParams,setInterval(){},setTimeout(){},clearTimeout(){},
  FormData:class {constructor(form){this.form=form;} *[Symbol.iterator](){yield* Object.entries(this.form.fields||{});}},
  fetch:async(path,options={})=>{
    requests.push({path,options});
    const response=responseOverrides?.[path]||{status:responseStatus,data:responseData};
    return {ok:response.status<400,status:response.status,json:async()=>response.data};
  },
});
vm.runInContext(fs.readFileSync('app/static/request.js','utf8'),context);vm.runInContext(fs.readFileSync('app/static/admin.js','utf8'),context);
async function run(code){return vm.runInContext(code,context);}
(async()=>{
  await run('configureAuth(true)');
  assert.equal(element('#admin-auth-form').hidden,true);
  assert.equal(element('#admin-auth-retry').hidden,false);
  assert.match(element('#admin-auth-note').textContent,/manage_admin\.py.*--super-admin/);
  assert.match(element('#admin-auth-description').textContent,/服务器终端/);
  const beforeBlockedSubmit=requests.length;
  let legacyCleared=false;
  await element('#admin-auth-form').listeners.submit({preventDefault(){},target:{reset(){legacyCleared=true;}}});
  assert.equal(requests.length,beforeBlockedSubmit,'The hidden setup form must not send any HTTP request');
  assert.equal(legacyCleared,true,'Legacy inline credentials must be cleared before navigation');
  assert.equal(redirects.at(-1),'/admin/login');

  responseOverrides={
    '/api/admin/setup':{status:200,data:{setup_required:false,can_setup:false}},
    '/api/admin/auth/me':{status:401,data:{detail:'请先登录'}},
    '/api/auth/captcha':{status:200,data:{captcha_id:'retry-captcha',image:'test-image'}},
  };
  const beforeRetry=requests.length;
  await element('#admin-auth-retry').listeners.click();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(element('#admin-auth').hidden,true);
  assert.equal(element('#admin-app').hidden,true);
  assert.equal(element('#admin-auth-retry').disabled,false);
  assert(requests.slice(beforeRetry).some(request=>request.path==='/api/admin/auth/me'));
  assert.equal(redirects.at(-1),'/admin/login?reason=expired');
  assert(!requests.slice(beforeRetry).some(request=>request.options.method==='POST'));
  responseOverrides=undefined;

  responseStatus=401;responseData={detail:'账号或密码不正确'};
  const beforeLogin=requests.length;
  await element('#admin-auth-form').listeners.submit({preventDefault(){},target:{
    fields:{phone:'13900000001',password:'test-only',captcha_id:'test-captcha',captcha_code:'ABCD'},
    reset(){},
  }});
  const posted=requests.slice(beforeLogin).filter(request=>request.options.method==='POST');
  assert.deepEqual(posted,[],'The legacy inline form must delegate authentication to the dedicated page');
  assert.equal(redirects.at(-1),'/admin/login');
  assert(!requests.some(request=>request.path==='/api/admin/setup'&&request.options.method==='POST'));
  await new Promise(resolve=>setImmediate(resolve));
  responseStatus=200;
  await run("state.user={id:1,name:'最高管理员',role:'admin',is_active:1,is_super_admin:1}");
  responseData={categories:['数码','家居'],images:[],stores:[{id:2,name:'数码店',is_active:1},{id:3,name:'家居店',is_active:1}]};
  await run('loadOptions()');
  assert.match(element('#products-store').innerHTML,/全部店铺/);
  assert.equal(element('#products-store').disabled,false);
  assert.equal(element('new-store').hidden,false);
  assert.match(element('#admin-profile-name').textContent,/终端管理员/);
  const customer={id:9,name:'顾客',phone:'13600136000',role:'customer',is_active:1,order_count:1,spent:100,created_at:'2026-01-01T00:00:00Z'};
  context.customer=customer;
  assert.match(await run('userRows([customer])'),/data-action="user-status"/);

  await run("state.user={id:2,name:'店长',role:'admin',is_active:1,is_super_admin:0,store_id:2}");
  responseData={categories:['数码'],images:[],stores:[{id:2,name:'数码店',is_active:1}]};
  await run('loadOptions()');
  for(const selector of ['#products-store','#orders-store','#admin-support-store']){
    assert.doesNotMatch(element(selector).innerHTML,/全部店铺|家居店/);
    assert.equal(element(selector).value,'2');
    assert.equal(element(selector).disabled,true);
  }
  assert.equal(element('new-store').hidden,true);
  assert.match(element('#admin-profile-name').textContent,/数码店/);
  assert.doesNotMatch(await run('userRows([customer])'),/data-action="user-status"/);

  responseStatus=403;responseData={detail:'需要终端管理员权限'};
  await assert.rejects(run("api('/admin/stores',{method:'POST'})"));
  assert.equal(await run('state.user.id'),2);
  responseStatus=401;responseData={detail:'请先登录'};
  await assert.rejects(run("api('/admin/auth/me')"));
  assert.equal(await run('state.user'),null);
  await run("state.productImages=[{image:'mug',alt:'主图',kind:'gallery'},{image:'coffee',alt:'细节 <script>',kind:'gallery'},{image:'headphones',alt:'参数',kind:'detail'}];state.uploadBusy=false;selectProductImage('mug')");
  assert.match(element('#product-gallery-list').innerHTML,/细节 &lt;script&gt;/);
  assert.doesNotMatch(element('#product-gallery-list').innerHTML,/细节 <script>/);
  assert.equal(element('#product-gallery-count').textContent,'2 / 9');
  await run("selectProductImage('coffee')");
  assert.equal(element('#product-image-value').value,'coffee');
  assert.equal(element('#product-preview-image').src,'/static/images/coffee.svg');
  const imageCommand=async(command,index)=>element('#product-editor').listeners.click({target:{closest:()=>({disabled:false,dataset:{imageCommand:command,index:String(index)}})}});
  await imageCommand('remove',1);
  assert.equal(await run('state.productImages.length'),3,'current cover cannot be removed');
  await imageCommand('up',1);
  assert.equal(await run('state.productImages[0].image'),'coffee');
  await imageCommand('remove',1);
  assert.equal(await run('state.productImages.length'),2);
  assert.equal(element('#product-gallery-count').textContent,'1 / 9');
  await run("state.uploadBusy=true");
  await imageCommand('remove',1);
  assert.equal(await run('state.productImages.length'),2,'upload prevents image mutations');
  await run("state.uploadBusy=false;state.productImages=Array.from({length:9},(_,i)=>({image:'asset'+i,alt:'',kind:'gallery'}));document.querySelector('#product-image-value').value='asset0'");
  assert.equal(await run("selectProductImage('overflow')"),false);
  assert.equal(element('#product-image-value').value,'asset0');
  assert.match(element('#admin-toast').textContent,/最多9张/);
  console.log('Admin UI permission checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
