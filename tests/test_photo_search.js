// Exercise the real controller, including cancellation, retry, and escaped results.
const vm = require('node:vm'), fs = require('node:fs'), assert = require('node:assert/strict');
function environment() {
  const elements = new Map(), requests = [], revoked = [], submitted = [], opened = [], urls = [], draws = [], exports = [], reads = [];
  let nextURL = 0, deferred;
  function el(selector) {
    if (!elements.has(selector)) elements.set(selector, {
      selector, hidden:false, disabled:false, open:false, value:'', innerHTML:'', textContent:'', files:[], dataset:{}, listeners:new Map(), style:{}, attributes:{},
      addEventListener(type, fn){this.listeners.set(type, fn);}, removeAttribute(name){delete this[name];},
      setAttribute(name,value){this.attributes[name]=value;}, focus(){this.focused=true;},
      getBoundingClientRect(){return context.stageBounds || {left:0,top:0,width:640,height:480};},
      setPointerCapture(id){this.captured=id;},hasPointerCapture(id){return this.captured===id;},releasePointerCapture(){this.captured=null;},
      closest(query){return query==='[data-crop-handle]' ? (this.dataset.cropHandle ? this : null) : query==='#photo-search-crop-selection' && (selector==='#photo-search-crop-selection' || this.dataset.cropHandle) ? el('#photo-search-crop-selection') : null;},
      click(){return this.listeners.get('click')?.({target:this});},
    });
    return elements.get(selector);
  }
  const dialog = el('#photo-search-dialog'), state = {category:'家居',storeId:2,onSale:true};
  el('#search-form').requestSubmit = () => submitted.push(el('#search-input').value);
  const context = vm.createContext({console, AbortController, state, $:el,
    document:{querySelectorAll:()=>[],createElement:()=>{
      const canvas={getContext:()=>context.noCanvas ? null : {fillRect(){canvas.white=true;},drawImage(...args){draws.push({canvas,args});}},
        toBlob(fn,type,quality){exports.push({canvas,fn,type,quality});if(!context.deferBlob)fn(context.badBlob ? null : {size:context.blobSize ?? 1000,canvas});}};
      return canvas;
    }},
    window:{mallSearch:{hide(){}},mallPages:{catalog(){}}},
    URL:{createObjectURL(object){const url='blob:fixture-'+(++nextURL);urls.push({url,object});return url;},revokeObjectURL(url){revoked.push(url);}},
    Image:class {constructor(){this.naturalWidth=context.imageWidth ?? 640;this.naturalHeight=context.imageHeight ?? 480;}set src(value){this.source=value;const finish=()=>context.badImage ? this.onerror?.() : this.onload?.();if(context.deferImage)context.pendingImages.push(finish);else queueMicrotask(finish);}},
    FileReader:class {readAsDataURL(blob){reads.push(blob);this.result='data:image/jpeg;base64,prepared-image';const finish=()=>context.badRead ? this.onerror() : this.onload();if(context.deferRead)context.pendingReads.push(finish);else queueMicrotask(finish);}},
    showDialog(){dialog.open=true;},closeDialog(){dialog.open=false;dialog.listeners.get('close')?.();},
    escapeHTML:value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll(String.fromCharCode(34),'&quot;'),
    image:p=>'/static/images/'+p.image+'.svg',money:value=>(value/100).toFixed(2),friendlyError:error=>error.message,toast(){},
    async showProduct(id){opened.push(id);}, enabled:true,providerError:false,statusMode:undefined,statusError:false,pendingImages:[],pendingReads:[],
    async api(path, options){
      requests.push({path,options});
      if(path.endsWith('/status')){
        if(context.statusError)throw new Error('status unavailable');
        if(context.statusDeferred)return context.statusDeferred;
        return {enabled:context.enabled,mode:context.statusMode};
      }
      if(deferred)return deferred;
      if(context.providerError)throw new Error('识别服务暂时不可用');
      if(context.photoResult)return context.photoResult;
      return {keywords:['耳机'],total:1,items:[{id:4,name:'耳机<script>',store_name:'商城',image:'headphones',price:9900}]};
    },
  });
  vm.runInContext(fs.readFileSync('app/static/photo-search.js','utf8'),context);
  const dispatch = async(selector,type,event={})=>el(selector).listeners.get(type)?.(event);
  return {el,context,requests,revoked,submitted,opened,state,dispatch,urls,draws,exports,reads,
    open:()=>dispatch('#photo-search-open','click'),close:()=>context.closeDialog(),
    async choose(type='image/jpeg',size=1000){const input=el('#photo-search-upload-file');input.files=[{type,size}];await dispatch('#photo-search-upload-file','change',{target:input});},
    async prepare(){await this.choose();await dispatch('#photo-search-crop-apply','click');},
    async pointer(type,x,y,target='move',id=1){const node=target==='draw'?el('#photo-search-crop-stage'):target==='move'?el('#photo-search-crop-selection'):el('[data-crop-handle="'+target+'"]');if(!['draw','move'].includes(target))node.dataset.cropHandle=target;await dispatch('#photo-search-crop-stage',type,{clientX:x,clientY:y,pointerId:id,button:0,pointerType:'touch',target:node,preventDefault(){}});},
    defer(){let resolve;deferred=new Promise(r=>resolve=r);return resolve;},
  };
}
module.exports={environment};
if(require.main===module)(async()=>{
  {
    const e=environment();e.context.enabled=false;await e.open();
    assert.equal(e.el('#photo-search-upload').disabled,true);
    assert.match(e.el('#photo-search-status').textContent,/尚未开通/);assert.equal(e.requests.length,1);
  }
  {
    const e=environment();await e.open();await e.prepare();
    assert.equal(e.el('#photo-search-submit').disabled,false);assert.equal(e.requests.length,1);
    await e.dispatch('#photo-search-submit','click');
    assert.equal(e.el('#photo-search-results').hidden,false);
    assert.match(e.el('#photo-search-products').innerHTML,/耳机&lt;script&gt;/);
    assert.doesNotMatch(e.el('#photo-search-products').innerHTML,/<script>/);
    const request=e.requests.find(r=>r.path==='/search/photo');assert.equal(JSON.parse(request.options.body).data_base64,'prepared-image');
    const url=e.el('#photo-search-preview').src;e.close();assert(e.revoked.includes(url));assert.equal(e.el('#photo-search-submit').disabled,true);
  }
  {
    const e=environment();await e.open();await e.choose('image/svg+xml');
    assert.equal(e.el('#photo-search-submit').disabled,true);assert.match(e.el('#photo-search-status').textContent,/JPG/);assert.equal(e.requests.length,1);
    await e.choose('image/jpeg',16*1024*1024);assert.match(e.el('#photo-search-status').textContent,/15 MB/);
    await e.choose('image/png',0);assert.equal(e.el('#photo-search-submit').disabled,true);
  }
  {
    const e=environment();await e.open();await e.prepare();const resolve=e.defer();const running=e.dispatch('#photo-search-submit','click');
    await e.dispatch('#photo-search-submit','click');assert.equal(e.requests.filter(r=>r.path==='/search/photo').length,1);
    const request=e.requests.find(r=>r.path==='/search/photo');e.close();assert.equal(request.options.signal.aborted,true);
    resolve({keywords:['旧结果'],items:[],total:0});await running;
    assert.equal(e.el('#photo-search-results').hidden,true);assert.equal(e.el('#photo-search-status').textContent,'');
  }
  {
    const e=environment();await e.open();await e.prepare();e.context.providerError=true;await e.dispatch('#photo-search-submit','click');
    assert.match(e.el('#photo-search-status').textContent,/暂时不可用/);assert.equal(e.el('#photo-search-submit').disabled,false);
  }
  {
    const e=environment();await e.open();await e.prepare();await e.dispatch('#photo-search-submit','click');
    await e.dispatch('#photo-search-results','click',{target:{closest:()=>({dataset:{photoKeyword:'耳机'}})}});
    assert.deepEqual(e.submitted,['耳机']);assert.equal(e.state.category,'');assert.equal(e.state.storeId,null);assert.equal(e.state.onSale,false);
  }
  {
    const e=environment();await e.open();await e.dispatch('#photo-search-results','click',{target:{closest:()=>({dataset:{photoProduct:'4'}})}});
    assert.deepEqual(e.opened,[4]);
  }
  {
    const e=environment();e.context.statusMode='visual';
    e.context.photoResult={mode:'visual',keywords:[],total:1,has_more:false,items:[{id:4,name:'红色马克杯',store_name:'商城',image:'cup',price:9900}]};
    await e.open();assert.match(e.el('#photo-search-privacy').textContent,/本地/);
    assert.match(e.el('#photo-search-privacy').textContent,/不会发送到第三方/);
    await e.prepare();assert.equal(e.requests.filter(r=>r.path==='/search/photo').length,0);
    await e.dispatch('#photo-search-submit','click');
    const request=e.requests.find(r=>r.path==='/search/photo');const payload=JSON.parse(request.options.body);
    assert.equal(payload.category,'家居');assert.equal(payload.store_id,2);
    assert.equal(e.el('#photo-search-keywords').innerHTML,'');
    assert.match(e.el('#photo-search-result-hint').textContent,/视觉相似商品/);
  }
  {
    const e=environment();e.context.statusMode='visual';
    e.context.photoResult={mode:'visual',keywords:[],total:0,has_more:false,items:[]};
    await e.open();await e.prepare();await e.dispatch('#photo-search-submit','click');
    assert.match(e.el('#photo-search-result-hint').textContent,/没有找到.*类目和库存/);
    assert.equal(e.el('#photo-search-products').innerHTML,'');
    assert.equal(e.el('#photo-search-submit').disabled,false);
  }
  {
    const e=environment();e.context.statusError=true;await e.open();
    assert.match(e.el('#photo-search-status').textContent,/暂时无法连接/);
    assert.equal(e.el('#photo-search-upload').disabled,true);
    assert.equal(e.el('#photo-search-submit').disabled,true);
    await e.choose();assert.equal(e.requests.length,1);
  }
  {
    const e=environment();let resolve;
    e.context.statusDeferred=new Promise(r=>resolve=r);const opening=e.open();e.close();
    resolve({enabled:true,mode:'visual'});await opening;
    assert.equal(e.el('#photo-search-dialog').open,false);
    assert.equal(e.el('#photo-search-upload').disabled,true);
    assert.equal(e.el('#photo-search-submit').disabled,true);
    assert.equal(e.el('#photo-search-status').textContent,'');
  }
  console.log('Photo search controller: 11 scenarios passed');
  await require('./test_photo_crop.js').run();
})().catch(error=>{console.error(error);process.exitCode=1;});
