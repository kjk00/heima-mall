// Exercise the real independent login script and administrator redirect listeners.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const {response,deferred}=require('./test_pages');
const tick=()=>new Promise(setImmediate),plain=value=>JSON.parse(JSON.stringify(value));
const manager=scope=>({id:scope==='super'?1:2,name:'已授权管理员',role:'admin',is_active:1,is_super_admin:scope==='super'?1:0,store_id:scope==='super'?null:2});
const cases=[],test=(name,run)=>cases.push({name,run});
function loginPage({scope='store',search='',pathname=scope==='super'?'/admin/super-login':'/admin/login'}={}){
  const html=fs.readFileSync('app/templates/admin_login.html','utf8'),elements=new Map(),documentEvents=new Map(),windowEvents=new Map();
  const requests=[],redirects=[],storageWrites=[];let captchaSequence=0;
  const listen=(events,type,fn)=>{if(!events.has(type))events.set(type,[]);events.get(type).push(fn);};
  function element(id,tag='div'){
    if(!elements.has(id))elements.set(id,{id,tagName:tag.toUpperCase(),value:'',textContent:'',innerHTML:'',hidden:false,disabled:false,src:'',dataset:{},style:{},attributes:{},listeners:new Map(),
      addEventListener(type,fn){listen(this.listeners,type,fn);},setAttribute(k,v){this.attributes[k]=String(v);},removeAttribute(k){delete this.attributes[k];if(k==='src')this.src='';},getAttribute(k){return this.attributes[k]??null;},
      focus(){this.focused=true;},checkValidity(){return env.valid;},reportValidity(){return env.valid;},classList:{add(){},remove(){},toggle(){}},
      querySelector(selector){return selector==='[type="submit"]'?elements.get('admin-login-submit'):document.querySelector(selector);},
      querySelectorAll(){return [];},reset(){for(const item of elements.values())if(item.tagName==='INPUT')item.value='';},});
    return elements.get(id);
  }
  for(const match of html.matchAll(/<([a-z][a-z0-9]*)\b([^>]*\bid="([^"]+)"[^>]*)>/gi)){const item=element(match[3],match[1]);item.hidden=/\bhidden\b/.test(match[2]);item.disabled=/\bdisabled\b/.test(match[2]);item.value=match[2].match(/\bvalue="([^"]*)"/)?.[1]||'';}
  const document={readyState:'loading',body:{dataset:{loginScope:scope},getAttribute:key=>key==='data-login-scope'?scope:null,setAttribute(key,value){if(key==='data-login-scope')this.dataset.loginScope=value;}},
    querySelector:selector=>elements.get(selector.replace(/^#/,''))||null,getElementById:id=>elements.get(id)||null,querySelectorAll:()=>[],addEventListener(type,fn){listen(documentEvents,type,fn);}};
  const location={pathname,search,hash:'',href:'http://testserver'+pathname+search,replace(value){redirects.push({method:'replace',value});},assign(value){redirects.push({method:'assign',value});}};
  const storage={getItem(){return null;},setItem(key,value){storageWrites.push({key,value});},removeItem(){}};
  const window={location,addEventListener(type,fn){listen(windowEvents,type,fn);}};
  const env={scope,html,valid:true,e:id=>elements.get(id.replace(/^#/,'')),elements,document,window,location,requests,redirects,storageWrites,
    async respond(url,options={}){if(url==='/api/admin/auth/me')return response({detail:'请先登录'},401);if(url==='/api/admin/setup')return response({setup_required:false,can_setup:false});if(url==='/api/auth/captcha')return response({captcha_id:'captcha-'+(++captchaSequence),image:'data:image/png;base64,captcha'+captchaSequence});if(url==='/api/admin/auth/'+scope+'-login'&&options.method==='POST')return response(manager(scope));throw Error('Unexpected login request '+url);},
    async start(){const listeners=documentEvents.get('DOMContentLoaded')||[];if(listeners.length)for(const fn of listeners)await fn();else if(window.AdminLogin?.initialize)await window.AdminLogin.initialize();else throw Error('Login script must initialize through a native document event');await tick();},
    async fire(id,type='click'){const target=this.e(id);assert.ok(target,'actual login template control '+id);for(const fn of target.listeners.get(type)||[])await fn({target,preventDefault(){}});await tick();},
    fill(){this.e('admin-login-phone').value='13900000001';this.e('admin-login-password').value='secret-test-password';this.e('admin-login-captcha-code').value='ABCD';},};
  for(const item of elements.values())if(item.tagName==='FORM')item.elements={namedItem:name=>elements.get({'phone':'admin-login-phone','password':'admin-login-password','captcha_id':'admin-login-captcha-id','captcha_code':'admin-login-captcha-code'}[name])||null};
  const context={window,document,location,URL,URLSearchParams,localStorage:storage,sessionStorage:storage,setTimeout:()=>0,clearTimeout(){},
    FormData:class{constructor(form){this.form=form;}*[Symbol.iterator](){for(const [name,id] of Object.entries({phone:'admin-login-phone',password:'admin-login-password',captcha_id:'admin-login-captcha-id',captcha_code:'admin-login-captcha-code'}))yield[name,elements.get(id)?.value||''];}},
    fetch:async(url,options={})=>{requests.push({url,options});return env.respond(url,options);}};
  vm.createContext(context);vm.runInContext(fs.readFileSync('app/static/request.js','utf8'),context);vm.runInContext(fs.readFileSync('app/static/admin_login.js','utf8'),context);env.context=context;return env;
}
function adminPanel({search='',hash='#orders',personal=false}={}){
  const elements=new Map(),documentEvents=new Map(),windowEvents=new Map(),requests=[],redirects=[],published=[],channels=[],historyUpdates=[];
  const listen=(events,type,fn)=>{if(!events.has(type))events.set(type,[]);events.get(type).push(fn);};
  function element(selector){if(!elements.has(selector))elements.set(selector,{hidden:false,innerHTML:'',value:'',textContent:'',disabled:false,open:false,style:{},dataset:{},attributes:{},listeners:new Map(),
    addEventListener(type,fn){listen(this.listeners,type,fn);},setAttribute(k,v){this.attributes[k]=v;},removeAttribute(k){delete this.attributes[k];},querySelector:element,querySelectorAll(){return [];},
    classList:{add(){},remove(){},toggle(){}},matches(){return false;},showPopover(){},hidePopover(){},showModal(){this.open=true;},close(){this.open=false;},reset(){},elements:{namedItem(){return null;}}});return elements.get(selector);}
  const location={hash,pathname:'/admin',search,replace(value){redirects.push(value);},assign(value){redirects.push(value);}};
  const document={body:{style:{}},documentElement:{lang:'zh-CN'},querySelector:selector=>selector==='dialog[open]'?[...elements.values()].find(x=>x.open)||null:element(selector),getElementById:id=>element('#'+id),querySelectorAll:selector=>selector==='dialog[open]'?[...elements.values()].filter(x=>x.open):[],addEventListener(type,fn){listen(documentEvents,type,fn);}};
  const window={location,addEventListener(type,fn){listen(windowEvents,type,fn);}};
  element('#admin-sidebar .admin-brand').href='/admin';
  if(personal)window.MallPreferences={
    get:()=>({language:'zh-CN',catalog_page_size:24}),
    setContext:()=>({language:'zh-CN',catalog_page_size:24}),
    configure(){element('#personal-admin-settings-link').href='/admin#settings';},
  };
  const env={element,requests,redirects,published,channels,historyUpdates,document,window,location,
    async respond(path){if(path==='/api/admin/auth/me')return response({detail:'请先登录'},401);if(path==='/api/admin/setup')return response({setup_required:false,can_setup:false});if(path==='/api/auth/captcha')return response({captcha_id:'legacy-captcha',image:'data:image/png;base64,fixture'});if(path==='/api/auth/logout')return response({message:'已退出登录'});return response({detail:'请先登录'},401);},
    async fire(selector,type='click'){const target=element(selector);for(const fn of target.listeners.get(type)||[])await fn({target,preventDefault(){}});await tick();}};
  const context={document,window,location,history:{replaceState(state,title,value){historyUpdates.push(value);}},BroadcastChannel:class{constructor(){channels.push(this);}postMessage(message){published.push(plain(message));}},URLSearchParams,setInterval(){},setTimeout(){},clearTimeout(){},fetch:async(path,options={})=>{requests.push({path,options});return env.respond(path,options);}};
  vm.createContext(context);vm.runInContext(fs.readFileSync('app/static/request.js','utf8'),context);vm.runInContext(fs.readFileSync('app/static/admin.js','utf8'),context);env.context=context;env.run=code=>vm.runInContext(code,context);env.state=env.run('state');return env;
}

test('native login template has constrained fields and no embedded credentials',()=>{
  const e=loginPage();for(const id of ['admin-login-form','admin-login-phone','admin-login-password','admin-login-captcha-id','admin-login-captcha-code','admin-login-fields','admin-login-submit','admin-login-error','admin-login-status','admin-login-alternate'])assert.ok(e.e(id),id);
  assert.match(e.html,/id="admin-login-password"[^>]*type="password"[^>]*minlength="8"[^>]*maxlength="128"[^>]*autocomplete="current-password"/);assert.match(e.html,/id="admin-login-error"[^>]*role="alert"/);assert.ok(!e.html.includes('/static/admin.js'));assert.ok(!e.html.includes('secret-test-password'));assert.ok(!e.html.includes('manage_admin.py --phone'));
});
test('both anonymous pages load a captcha and show only their corresponding login scope',async()=>{
  for(const scope of ['store','super']){const e=loginPage({scope});await e.start();assert.equal(e.window.AdminLogin.scope,scope);assert.equal(e.e('admin-login-submit').disabled,false);assert.equal(e.e('admin-login-fields').disabled,false);assert.equal(e.e('admin-login-captcha-id').value,'captcha-1');assert.equal(e.e('admin-login-alternate').href,scope==='store'?'/admin/super-login':'/admin/login');assert.equal(e.redirects.length,0);assert.ok(e.requests.every(x=>x.options.method!=='POST'));}
});
test('scope authority accepts only active existing administrators with exact role binding types',()=>{
  const e=loginPage(),P=e.window.AdminLogin;for(const scope of ['store','super']){
    assert.equal(P.isAuthorized(manager(scope),scope),true);assert.equal(P.isAuthorized(manager(scope==='store'?'super':'store'),scope),false);
    for(const changes of [{id:0},{id:'7'},{id:1.5},{role:'customer'},{is_active:0},{is_active:'1'}])assert.equal(P.isAuthorized({...manager(scope),...changes},scope),false,JSON.stringify(changes));}
  for(const store_id of [null,0,-1,1.5,'2'])assert.equal(P.isAuthorized({...manager('store'),store_id},'store'),false);for(const value of [null,undefined,'1','false'])assert.equal(P.isAuthorized({...manager('store'),is_super_admin:value},'store'),false);
});
test('already signed-in matching administrators redirect to fixed targets and ignore next',async()=>{
  for(const [scope,target] of [['store','/admin?scope=store#stores'],['super','/admin?scope=super#dashboard']])for(const search of ['', '?next=https%3A%2F%2Fevil.example', '?next=%2F%2Fevil.example', '?next=%2Fadmin%23users']){const e=loginPage({scope,search});e.respond=async()=>response(manager(scope));await e.start();assert.deepEqual(e.redirects,[{method:'replace',value:target}]);assert.equal(e.requests.length,1);assert.equal(e.e('admin-login-submit').disabled,true);}
});
test('trailing-slash routes retain the intended scope',async()=>{
  for(const scope of ['store','super']){const e=loginPage({scope,pathname:scope==='store'?'/admin/login/':'/admin/super-login/'});e.respond=async()=>response(manager(scope));await e.start();assert.equal(e.redirects[0].value,scope==='store'?'/admin?scope=store#stores':'/admin?scope=super#dashboard');}
});
test('wrong-scope current sessions show a switch option without logout or auto redirect',async()=>{
  for(const scope of ['store','super']){const e=loginPage({scope}),original=e.respond;e.respond=(url,options)=>url==='/api/admin/auth/me'?Promise.resolve(response(manager(scope==='store'?'super':'store'))):original(url,options);await e.start();assert.equal(e.redirects.length,0);assert.match(e.e('admin-login-status').textContent,/当前账号不是/);assert.ok(!e.requests.some(x=>x.url==='/api/auth/logout'));assert.equal(e.e('admin-login-submit').disabled,false);}
});
test('form stays locked until the initial authentication check finishes',async()=>{
  const e=loginPage(),wait=deferred(),original=e.respond;e.respond=(url,options)=>url==='/api/admin/auth/me'?wait.promise:original(url,options);const pending=e.start();await tick();assert.equal(e.e('admin-login-fields').disabled,true);e.fill();await e.fire('admin-login-form','submit');assert.equal(e.requests.filter(x=>x.options.method==='POST').length,0);wait.resolve(response({detail:'请先登录'},401));await pending;assert.equal(e.e('admin-login-submit').disabled,false);
});
test('local invalid fields cannot send a login request',async()=>{
  const e=loginPage();await e.start();for(const [id,value] of [['admin-login-phone','123'],['admin-login-password','short'],['admin-login-captcha-code','A']]){e.fill();e.e(id).value=value;await e.fire('admin-login-form','submit');assert.match(e.e('admin-login-error').textContent,/请填写正确/);}assert.equal(e.requests.filter(x=>x.options.method==='POST').length,0);
});
test('both submit listeners use scoped endpoints with captcha and same-origin protection',async()=>{
  for(const scope of ['store','super']){const e=loginPage({scope});await e.start();e.fill();e.e('admin-login-phone').value=' 13900000001 ';await e.fire('admin-login-form','submit');const posted=e.requests.filter(x=>x.options.method==='POST');assert.equal(posted.length,1);assert.equal(posted[0].url,'/api/admin/auth/'+scope+'-login');assert.equal(posted[0].options.credentials,'same-origin');assert.equal(posted[0].options.headers['X-Requested-With'],'HeimaMall');assert.deepEqual(JSON.parse(posted[0].options.body),{phone:'13900000001',password:'secret-test-password',captcha_id:'captcha-1',captcha_code:'ABCD'});assert.equal(e.redirects[0].value,scope==='store'?'/admin?scope=store#stores':'/admin?scope=super#dashboard');assert.equal(e.e('admin-login-password').value,'');assert.equal(e.e('admin-login-captcha-code').value,'');assert.deepEqual(e.storageWrites,[]);}
});
test('duplicate submit and captcha refresh cannot race a pending login',async()=>{
  const e=loginPage(),original=e.respond,wait=deferred();await e.start();e.respond=(url,options)=>options.method==='POST'?wait.promise:original(url,options);e.fill();const pending=e.fire('admin-login-form','submit');await tick();assert.equal(e.e('admin-login-submit').disabled,true);await e.fire('admin-login-form','submit');await e.fire('admin-login-refresh-captcha');assert.equal(e.requests.filter(x=>x.options.method==='POST').length,1);assert.equal(e.requests.filter(x=>x.url==='/api/auth/captcha').length,1);wait.resolve(response(manager('store')));await pending;assert.equal(e.redirects.length,1);
});
test('login errors display literal text refresh consumed captchas and permit retry',async()=>{
  for(const status of [400,401,403,429]){const e=loginPage(),original=e.respond;await e.start();e.respond=(url,options)=>options.method==='POST'?Promise.resolve(response({detail:'错误 <img src=x onerror=alert(1)>'},status)):original(url,options);e.fill();await e.fire('admin-login-form','submit');assert.equal(e.redirects.length,0);assert.equal(e.e('admin-login-error').textContent,'错误 <img src=x onerror=alert(1)>');assert.equal(e.e('admin-login-error').innerHTML,'');assert.equal(e.e('admin-login-submit').disabled,false);assert.equal(e.e('admin-login-captcha-id').value,'captcha-2');assert.equal(e.e('admin-login-captcha-code').value,'');assert.equal(e.e('admin-login-password').value,'');assert.deepEqual(e.storageWrites,[]);}
});
test('validation errors never expose server structures or retain the attempted password',async()=>{
  const e=loginPage(),original=e.respond;await e.start();e.respond=(url,options)=>options.method==='POST'?Promise.resolve(response({detail:[{loc:['body','phone'],msg:'invalid'}]},422)):original(url,options);e.fill();await e.fire('admin-login-form','submit');assert.match(e.e('admin-login-error').textContent,/请检查手机号/);assert.ok(!e.e('admin-login-error').textContent.includes('[object Object]'));assert.equal(e.e('admin-login-password').value,'');
});
test('network failures re-enable login and request a fresh challenge',async()=>{
  const e=loginPage(),original=e.respond;await e.start();e.respond=(url,options)=>options.method==='POST'?Promise.reject(new TypeError('offline')):original(url,options);e.fill();await e.fire('admin-login-form','submit');assert.equal(e.redirects.length,0);assert.ok(e.e('admin-login-error').textContent);assert.equal(e.e('admin-login-submit').disabled,false);assert.equal(e.e('admin-login-captcha-id').value,'captcha-2');assert.equal(e.e('admin-login-password').value,'');
});
test('invalid JSON responses cannot falsely complete a login',async()=>{
  const e=loginPage(),original=e.respond;await e.start();e.respond=(url,options)=>options.method==='POST'?Promise.resolve({ok:true,status:200,json:async()=>{throw Error('bad json');}}):original(url,options);e.fill();await e.fire('admin-login-form','submit');assert.equal(e.redirects.length,0);assert.match(e.e('admin-login-error').textContent,/响应异常/);assert.equal(e.e('admin-login-submit').disabled,false);
});
test('a wrong-scope successful payload is rejected defensively by each login page',async()=>{
  for(const scope of ['store','super']){const e=loginPage({scope}),original=e.respond;await e.start();e.respond=(url,options)=>options.method==='POST'?Promise.resolve(response(manager(scope==='store'?'super':'store'))):original(url,options);e.fill();await e.fire('admin-login-form','submit');assert.equal(e.redirects.length,0);assert.match(e.e('admin-login-error').textContent,/不具备此入口/);assert.equal(e.e('admin-login-submit').disabled,false);}
});
test('failed captcha loading blocks submission until a successful explicit refresh',async()=>{
  const e=loginPage(),original=e.respond;let fail=true;e.respond=(url,options)=>url==='/api/auth/captcha'&&fail?Promise.resolve(response({detail:'captcha offline'},503)):original(url,options);await e.start();assert.equal(e.e('admin-login-submit').disabled,true);assert.equal(e.e('admin-login-captcha-id').value,'');assert.match(e.e('admin-login-error').textContent,/验证码加载失败/);e.fill();await e.fire('admin-login-form','submit');assert.equal(e.requests.filter(x=>x.options.method==='POST').length,0);fail=false;await e.fire('admin-login-refresh-captcha');assert.equal(e.e('admin-login-submit').disabled,false);assert.equal(e.e('admin-login-captcha-id').value,'captcha-1');
});
test('untrusted captcha images are rejected before becoming usable challenges',async()=>{
  for(const image of ['javascript:alert(1)','https://evil.example/image','data:text/html;base64,evil']){const e=loginPage(),original=e.respond;e.respond=(url,options)=>url==='/api/auth/captcha'?Promise.resolve(response({captcha_id:'untrusted',image})):original(url,options);await e.start();assert.equal(e.e('admin-login-submit').disabled,true);assert.equal(e.e('admin-login-captcha-id').value,'');assert.equal(e.e('admin-login-captcha-image').src,'');}
});
test('only the latest captcha response can replace the current challenge',async()=>{
  const e=loginPage();await e.start();const first=deferred(),second=deferred();let calls=0;e.respond=()=>++calls===1?first.promise:second.promise;const a=e.fire('admin-login-refresh-captcha'),b=e.fire('admin-login-refresh-captcha');second.resolve(response({captcha_id:'new',image:'data:image/png;base64,new'}));await b;first.resolve(response({captcha_id:'old',image:'data:image/png;base64,old'}));await a;assert.equal(e.e('admin-login-captcha-id').value,'new');assert.equal(e.e('admin-login-captcha-image').src,'data:image/png;base64,new');assert.equal(e.e('admin-login-submit').disabled,false);
});
test('a retried initialization supersedes an older matching-session response',async()=>{
  const e=loginPage(),original=e.respond,wait=deferred();let me=0;e.respond=(url,options)=>url==='/api/admin/auth/me'&&++me===1?wait.promise:original(url,options);const pending=e.start();await tick();await e.fire('admin-login-retry');wait.resolve(response(manager('store')));await pending;assert.equal(e.redirects.length,0);assert.equal(e.e('admin-login-submit').disabled,false);
});
test('initial network status checks can recover through the visible retry listener',async()=>{
  const e=loginPage(),original=e.respond;let fail=true;e.respond=(url,options)=>url==='/api/admin/auth/me'&&fail?Promise.reject(new Error('check offline')):original(url,options);await e.start();assert.equal(e.e('admin-login-retry').hidden,false);assert.match(e.e('admin-login-error').textContent,/状态检查失败/);fail=false;await e.fire('admin-login-retry');assert.equal(e.e('admin-login-error').textContent,'');assert.equal(e.e('admin-login-submit').disabled,false);
});
test('no-admin setup remains an informational state and cannot create or promote an account',async()=>{
  const e=loginPage(),original=e.respond;e.respond=(url,options)=>url==='/api/admin/setup'?Promise.resolve(response({setup_required:true,can_setup:false})):options.method==='POST'?Promise.resolve(response({detail:'该账号没有后台管理权限'},403)):original(url,options);await e.start();assert.equal(e.e('admin-login-form').hidden,false);assert.equal(e.e('admin-login-setup-note').hidden,false);assert.equal(e.e('admin-login-submit').disabled,false);e.fill();await e.fire('admin-login-form','submit');assert.deepEqual(e.requests.filter(x=>x.options.method==='POST').map(x=>x.url),['/api/admin/auth/store-login']);assert.equal(e.redirects.length,0);assert.ok(!e.requests.some(x=>x.url==='/api/admin/setup'&&x.options.method==='POST'));
});
test('optional setup hint failure cannot block an existing administrator from signing in',async()=>{
  const e=loginPage(),original=e.respond;e.respond=(url,options)=>url==='/api/admin/setup'?Promise.resolve(response({detail:'unavailable'},503)):original(url,options);await e.start();e.fill();await e.fire('admin-login-form','submit');assert.equal(e.redirects[0].value,'/admin?scope=store#stores');
});
test('only recognized status reason values become login messages',async()=>{
  for(const [reason,expected] of [['expired',/已失效/],['signedout',/已退出/],['forbidden',/无法访问/],['<img src=x>',/请输入管理员账号/]]){const e=loginPage({search:'?reason='+encodeURIComponent(reason)});await e.start();assert.match(e.e('admin-login-status').textContent,expected);assert.ok(!e.e('admin-login-status').textContent.includes('<img'));}
});
test('optional cross-tab signaling failures never block an otherwise successful login',async()=>{
  for(const failure of ['constructor','post']){const e=loginPage();e.context.BroadcastChannel=class{constructor(){if(failure==='constructor')throw Error('blocked');}postMessage(){throw Error('blocked');}close(){}};await e.start();e.fill();await e.fire('admin-login-form','submit');assert.equal(e.redirects[0]?.value,'/admin?scope=store#stores');assert.equal(e.e('admin-login-password').value,'');}
});
test('old admin page redirects anonymous visitors instead of showing its legacy login form',async()=>{
  const e=adminPanel();await e.run('initialize()');assert.deepEqual(e.redirects,['/admin/login?reason=expired']);assert.equal(e.element('#admin-auth').hidden,true);assert.equal(e.element('#admin-app').hidden,true);assert.deepEqual(e.requests.map(x=>x.path),Array(3).fill('/api/admin/auth/me'));assert.deepEqual(e.requests.map(x=>x.options.headers['X-Admin-Scope']||'legacy'),['legacy','store','super']);
});
test('old admin page rejects unauthenticated forbidden identities through the new login route',async()=>{
  const e=adminPanel();e.respond=async()=>response({detail:'需要管理员权限'},403);await e.run('initialize()');assert.deepEqual(e.redirects,['/admin/login?reason=forbidden']);assert.equal(e.state.user,null);assert.equal(e.element('#admin-app').hidden,true);
});
test('reopening the generic admin entry restores an existing scoped session without logging in again',async()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({hash:'#orders'});
    e.respond=async(path,options)=>options.headers['X-Admin-Scope']===scope?response(manager(scope)):response({detail:'请先登录'},401);
    await e.run('initialize()');
    assert.deepEqual(e.redirects,['/admin?scope='+scope+'#orders']);
    assert.equal(e.state.user,null);assert.equal(e.element('#admin-app').hidden,true);
    assert.deepEqual(e.requests.map(x=>x.options.headers['X-Admin-Scope']||'legacy'),['legacy','store','super']);
    assert.ok(e.requests.every(x=>!x.options.method));
  }
});
test('the generic entry offers a choice when both independent admin sessions remain valid',async()=>{
  const e=adminPanel({hash:''});
  e.respond=async(path,options)=>options.headers['X-Admin-Scope']?response(manager(options.headers['X-Admin-Scope'])):response({detail:'请先登录'},401);
  await e.run('initialize()');
  assert.deepEqual(e.redirects,[]);assert.equal(e.state.user,null);assert.equal(e.element('#admin-app').hidden,true);
  assert.match(e.element('#admin-access-status').textContent,/选择/);
  assert.equal(e.element('#admin-entry-store').href,'/admin?scope=store#stores');
  assert.equal(e.element('#admin-entry-super').href,'/admin?scope=super#dashboard');
});
test('a public customer session does not hide an independent saved administrator session',async()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({hash:''});
    e.respond=async(path,options)=>options.headers['X-Admin-Scope']===scope?response(manager(scope)):response({detail:'需要管理员权限'},403);
    await e.run('initialize()');
    assert.deepEqual(e.redirects,['/admin?scope='+scope+(scope==='store'?'#stores':'#dashboard')]);
    assert.equal(e.state.user,null);assert.equal(e.element('#admin-app').hidden,true);
  }
});
test('a temporary scoped identity lookup failure offers retry instead of declaring a saved login expired',async()=>{
  const e=adminPanel();
  e.respond=async(path,options)=>{const scope=options.headers['X-Admin-Scope'];return scope==='store'?response({detail:'数据库暂时繁忙'},503):scope==='super'?response(manager('super')):response({detail:'请先登录'},401);};
  await e.run('initialize()');
  assert.deepEqual(e.redirects,[]);assert.equal(e.element('#admin-access-retry').hidden,false);
  assert.match(e.element('#admin-access-status').textContent,/数据库暂时繁忙/);assert.equal(e.element('#admin-app').hidden,true);
});
test('a scoped lookup returning the wrong administrator kind cannot restore another identity',async()=>{
  const e=adminPanel();
  e.respond=async(path,options)=>options.headers['X-Admin-Scope']==='store'?response(manager('super')):response({detail:'请先登录'},401);
  await e.run('initialize()');
  assert.deepEqual(e.redirects,['/admin/login?reason=expired']);assert.equal(e.state.user,null);
});
test('old admin page network failures offer retry while keeping business content hidden',async()=>{
  const e=adminPanel();let offline=true;const original=e.respond;e.respond=(path,options)=>offline?Promise.reject(new Error('offline admin check')):original(path,options);await e.run('initialize()');assert.equal(e.redirects.length,0);assert.equal(e.element('#admin-app').hidden,true);assert.equal(e.element('#admin-auth').hidden,true);assert.equal(e.element('#admin-access-retry').hidden,false);assert.match(e.element('#admin-access-status').textContent,/连接失败.*网络/);offline=false;await e.fire('#admin-access-retry');assert.deepEqual(e.redirects,['/admin/login?reason=expired']);
});
test('known store and super sessions expire back to their matching login pages',async()=>{
  for(const [scope,target] of [['store','/admin/login?reason=expired'],['super','/admin/super-login?reason=expired']]){const e=adminPanel();e.state.user=manager(scope);e.element('#order-detail-dialog').open=true;e.respond=async()=>response({detail:'请先登录'},401);await assert.rejects(e.run("api('/admin/orders')"));assert.deepEqual(e.redirects,[target]);assert.equal(e.state.user,null);assert.equal(e.element('#admin-app').hidden,true);assert.equal(e.element('#order-detail-dialog').open,false);}
});
test('known revoked store and super permissions use their matching login pages',async()=>{
  for(const [scope,target] of [['store','/admin/login?reason=forbidden'],['super','/admin/super-login?reason=forbidden']]){const e=adminPanel();e.state.user=manager(scope);e.respond=async()=>response({detail:'账号已停用，请联系管理员'},403);await assert.rejects(e.run("api('/admin/orders')"));assert.deepEqual(e.redirects,[target]);assert.equal(e.state.user,null);}
});
test('a store administrator denied a super-only action retains its valid session',async()=>{
  const e=adminPanel();e.state.user=manager('store');e.respond=async()=>response({detail:'需要终端管理员权限'},403);await assert.rejects(e.run("api('/admin/stores',{method:'POST'})"));assert.equal(e.redirects.length,0);assert.equal(e.state.user.id,2);assert.equal(e.state.user.store_id,2);
});
test('both logout listeners call the real API and return to the corresponding login scope',async()=>{
  for(const [scope,target] of [['store','/admin/login?reason=signedout'],['super','/admin/super-login?reason=signedout']]){const e=adminPanel();e.state.user=manager(scope);e.element('#product-dialog').open=true;await e.fire('#admin-logout');assert.deepEqual(e.requests.map(x=>({path:x.path,method:x.options.method})),[{path:'/api/auth/logout',method:'POST'}]);assert.deepEqual(e.redirects,[target]);assert.equal(e.state.user,null);assert.equal(e.element('#product-dialog').open,false);assert.equal(e.element('#admin-logout').disabled,false);}
});
test('duplicate logout clicks share one pending request',async()=>{
  const e=adminPanel(),wait=deferred();e.state.user=manager('super');e.respond=()=>wait.promise;const pending=e.fire('#admin-logout');await tick();await e.fire('#admin-logout');assert.equal(e.requests.length,1);assert.equal(e.redirects.length,0);wait.resolve(response({message:'已退出登录'}));await pending;assert.deepEqual(e.redirects,['/admin/super-login?reason=signedout']);
});
test('failed logout cannot claim success or discard the active identity',async()=>{
  const e=adminPanel();e.state.user=manager('store');e.respond=async()=>response({detail:'logout unavailable'},503);await e.fire('#admin-logout');assert.equal(e.redirects.length,0);assert.equal(e.state.user.id,2);assert.equal(e.element('#admin-logout').disabled,false);assert.match(e.element('#admin-toast').textContent,/logout unavailable/);
});
test('a stale unauthorized API response cannot sign out a different account',async()=>{
  const e=adminPanel(),wait=deferred();e.state.user=manager('store');e.respond=()=>wait.promise;const pending=e.run("api('/admin/orders')");e.state.user=manager('super');wait.resolve(response({detail:'请先登录'},401));await assert.rejects(pending);assert.equal(e.redirects.length,0);assert.equal(e.state.user.id,1);
});
test('a newer failed access check supersedes a stale authorized identity',async()=>{
  const e=adminPanel(),wait=deferred();let calls=0;e.respond=()=>++calls===1?wait.promise:Promise.resolve(response({detail:'请先登录'},401));const old=e.run('initialize()');await tick();await e.run('initialize()');wait.resolve(response(manager('store')));await old;assert.deepEqual(e.redirects,['/admin/login?reason=expired']);assert.equal(e.state.user,null);assert.equal(e.element('#admin-app').hidden,true);
});
test('malformed or nonadministrator identities cannot expose the admin workspace',async()=>{
  for(const changes of [{role:'customer'},{is_active:0},{store_id:null},{is_super_admin:'1'},{id:'2'}]){const e=adminPanel();e.respond=async()=>response({...manager('store'),...changes});await e.run('initialize()');assert.deepEqual(e.redirects,['/admin/login?reason=forbidden']);assert.equal(e.state.user,null);assert.equal(e.element('#admin-app').hidden,true);}
});
test('admin login redirects permit only fixed routes and recognized reasons',async()=>{
  const e=adminPanel();e.run("redirectAdminLogin('https://evil.example','<script>')");e.run("redirectAdminLogin('super','signedout')");assert.deepEqual(e.redirects,['/admin/login','/admin/super-login?reason=signedout']);
});
test('all independent login requests select only the login page session scope',async()=>{
  for(const scope of ['store','super']){
    const e=loginPage({scope});await e.start();e.fill();await e.fire('admin-login-form','submit');
    assert.ok(e.requests.some(request=>request.url==='/api/admin/auth/me'));
    assert.ok(e.requests.some(request=>request.url==='/api/auth/captcha'));
    assert.ok(e.requests.some(request=>request.options.method==='POST'));
    assert.ok(e.requests.every(request=>request.options.headers['X-Admin-Scope']===scope));
    assert.deepEqual(e.storageWrites,[]);
  }
});
test('successful scoped login broadcasts only its own session scope',async()=>{
  for(const scope of ['store','super']){
    const e=loginPage({scope}),published=[];
    e.context.BroadcastChannel=class{postMessage(message){published.push(plain(message));}close(){}};
    await e.start();e.fill();await e.fire('admin-login-form','submit');
    assert.deepEqual(published,[{resource:'session',scope}]);
    assert.equal(e.redirects[0].value,scope==='store'?'/admin?scope=store#stores':'/admin?scope=super#dashboard');
  }
});
test('anonymous scoped admin pages return to their own login even without a known identity',async()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({search:'?scope='+scope});await e.run('initialize()');
    assert.deepEqual(e.redirects,[scope==='super'?'/admin/super-login?reason=expired':'/admin/login?reason=expired']);
    assert.equal(e.requests[0].options.headers['X-Admin-Scope'],scope);
  }
});
test('explicit scope rejects the opposite administrator role before showing business data',async()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({search:'?scope='+scope});e.respond=async()=>response(manager(scope==='super'?'store':'super'));
    await e.run('initialize()');
    assert.deepEqual(e.redirects,[scope==='super'?'/admin/super-login?reason=forbidden':'/admin/login?reason=forbidden']);
    assert.equal(e.state.user,null);assert.equal(e.element('#admin-app').hidden,true);assert.equal(e.requests.length,1);
  }
});
test('invalid or duplicate scope parameters cannot silently fall back to the public session',async()=>{
  for(const search of ['?scope=','?scope=customer','?scope=SUPER','?scope=store&scope=super','?scope=store&scope=store']){
    const e=adminPanel({search});await e.run('initialize()');
    assert.equal(e.requests.length,0);assert.deepEqual(e.redirects,['/admin/login?reason=forbidden']);assert.equal(e.element('#admin-app').hidden,true);
  }
});
test('scope headers cannot be overridden by a caller and no-scope URLs preserve legacy requests',async()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({search:'?scope='+scope});e.respond=async()=>response({ok:true});
    await e.run("api('/admin/orders',{headers:{'X-Admin-Scope':'opposite','X-Fixture':'yes'}})");
    assert.equal(e.requests[0].options.headers['X-Admin-Scope'],scope);assert.equal(e.requests[0].options.headers['X-Fixture'],'yes');
  }
  const legacy=adminPanel();legacy.respond=async()=>response({ok:true});await legacy.run("api('/admin/orders')");
  assert.equal(Object.hasOwn(legacy.requests[0].options.headers,'X-Admin-Scope'),false);
});
test('admin navigation preserves scope in the URL and on the resulting business request',async()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({search:'?scope='+scope});e.state.user=manager(scope);
    e.respond=async()=>response({items:[],total:0,page:1,page_size:10});
    await e.run("navigate('orders')");
    assert.deepEqual(e.historyUpdates,['/admin?scope='+scope+'#orders']);
    assert.equal(e.requests[0].options.headers['X-Admin-Scope'],scope);assert.equal(e.state.user.is_super_admin,scope==='super'?1:0);
  }
});

test('logs and audit pagination recover when a filter shrinks the current page',async()=>{
  for (const section of ['logs','audit']) {
    const e=adminPanel({search:'?scope=super',hash:'#'+section});
    e.state.user=manager('super');
    e.state.section=section;
    e.state.filters[section].page=4;
    let calls=0;
    e.respond=async(path)=>{
      calls++;
      if (calls===1) return response({items:[],total:1,page:4,page_size:10});
      return response({items:[],total:1,page:1,page_size:10});
    };
    await e.run('loadCurrent()');
    assert.equal(e.state.filters[section].page,1,section);
    assert.equal(calls,2,section);
  }
});
test('brand and synchronously mounted personal settings links retain the current administrator scope',()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({search:'?scope='+scope,personal:true});
    assert.equal(e.element('#admin-sidebar .admin-brand').href,'/admin?scope='+scope);
    assert.equal(e.element('#personal-admin-settings-link').href,'/admin?scope='+scope+'#settings');
    for(const selector of ['#admin-sidebar .admin-brand','#personal-admin-settings-link']){
      const next=adminPanel({search:new URL(e.element(selector).href,'http://testserver').search});
      assert.equal(next.run('adminScope'),scope);assert.equal(next.run('isAuthorizedAdmin('+JSON.stringify(manager(scope))+')'),true);
      assert.equal(next.run('isAuthorizedAdmin('+JSON.stringify(manager(scope==='store'?'super':'store'))+')'),false);
    }
  }
  const legacy=adminPanel({personal:true});
  assert.equal(legacy.element('#admin-sidebar .admin-brand').href,'/admin');
  assert.equal(legacy.element('#personal-admin-settings-link').href,'/admin#settings');
});
test('scoped logout headers and session broadcasts never select another role',async()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({search:'?scope='+scope});e.state.user=manager(scope);await e.fire('#admin-logout');
    assert.equal(e.requests[0].path,'/api/auth/logout');assert.equal(e.requests[0].options.headers['X-Admin-Scope'],scope);
    assert.deepEqual(e.published,[{resource:'session',scope}]);
    assert.deepEqual(e.redirects,[scope==='super'?'/admin/super-login?reason=signedout':'/admin/login?reason=signedout']);
  }
});
test('scoped admin tabs ignore public and opposite-scope session broadcasts entirely',async()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({search:'?scope='+scope});e.state.user=manager(scope);const identity=e.state.user;
    for(const data of [{resource:'session'},{resource:'session',scope:scope==='store'?'super':'store'},{resource:'session',scope:'public'}])await e.channels[0].onmessage({data});
    assert.equal(e.requests.length,0);assert.equal(e.state.user,identity);assert.equal(e.redirects.length,0);
  }
  const legacy=adminPanel();legacy.state.user=manager('super');
  for(const scope of ['store','super'])await legacy.channels[0].onmessage({data:{resource:'session',scope}});
  assert.equal(legacy.requests.length,0);
});
test('same-scope logout notifications expire only another tab in that same scope',async()=>{
  for(const scope of ['store','super']){
    const e=adminPanel({search:'?scope='+scope});e.state.user=manager(scope);
    await e.channels[0].onmessage({data:{resource:'session',scope}});
    assert.equal(e.requests[0].options.headers['X-Admin-Scope'],scope);assert.equal(e.state.user,null);
    assert.deepEqual(e.redirects,[scope==='super'?'/admin/super-login?reason=expired':'/admin/login?reason=expired']);
  }
});
test('store and super tabs keep their own identity across other-scope login refresh and logout',async()=>{
  const sessions={store:manager('store'),super:manager('super')};
  const store=adminPanel({search:'?scope=store'}),superAdmin=adminPanel({search:'?scope=super'});
  const respond=async(path,options)=>{
    const scope=options.headers['X-Admin-Scope'];assert.ok(['store','super'].includes(scope));
    if(path==='/api/admin/auth/me')return sessions[scope]?response(sessions[scope]):response({detail:'expired'},401);
    if(path==='/api/auth/logout'){delete sessions[scope];return response({message:'signed out'});}
    if(path==='/api/admin/options')return response({categories:[],images:[],stores:[{id:2,name:'fixture-store',is_active:1}]});
    if(path.startsWith('/api/admin/orders?'))return response({items:[],total:0,page:1,page_size:10});
    throw Error('Unexpected scoped fixture path '+path);
  };
  store.respond=respond;superAdmin.respond=respond;await store.run('initialize()');await superAdmin.run('initialize()');
  assert.equal(store.state.user.id,2);assert.equal(superAdmin.state.user.id,1);
  await store.channels[0].onmessage({data:{resource:'session',scope:'super'}});
  await store.run('loadCurrent()');assert.equal(store.state.user.id,2);
  await store.fire('#admin-logout');
  await superAdmin.channels[0].onmessage({data:store.published[0]});
  await superAdmin.run('loadCurrent()');assert.equal(superAdmin.state.user.id,1);assert.equal(sessions.super.id,1);
  assert.equal(sessions.store,undefined);assert.equal(superAdmin.redirects.length,0);
});

module.exports={loginPage,adminPanel};
if(require.main===module)(async()=>{for(const {name,run} of cases){try{await run();}catch(error){console.error('Failed scenario: '+name);throw error;}}console.log('Independent administrator login checks passed: '+cases.length+' actual-script scenarios');})().catch(error=>{console.error(error);process.exitCode=1;});
