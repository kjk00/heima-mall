// Run the real photo controller with deterministic image, canvas and pointer I/O.
const assert = require('node:assert/strict');
const {environment} = require('./test_photo_search.js');
const selection = e => {
  const s = e.el('#photo-search-crop-selection').style;
  return ['left','top','width','height'].map(k => parseFloat(s[k]) / 100);
};
function validSelection(e) {
  const [x,y,w,h] = selection(e);
  assert(x >= 0 && y >= 0 && w > 0 && h > 0);
  assert(x+w <= 1+1e-12 && y+h <= 1+1e-12);
}
const click = (e,name) => e.dispatch('#photo-search-crop-'+name,'click');
async function drag(e,from,to,type='se',id=1) {
  await e.pointer('pointerdown',...from,type,id);
  await e.pointer('pointermove',...to,type,id);
  await e.pointer('pointerup',...to,type,id);
}
const tick = () => new Promise(resolve => setImmediate(resolve));
async function run() {
  let count = 0;
  async function test(name,fn) {
    try { await fn(); count++; } catch(error) { error.message=name+': '+error.message; throw error; }
  }
  await test('choose edits locally until confirmed and searched',async()=>{
    const e=environment();await e.open();await e.choose();
    assert.equal(e.el('#photo-search-crop').hidden,false);
    assert.equal(e.el('#photo-search-submit').disabled,true);
    assert.deepEqual(selection(e),[0,0,1,1]);assert.equal(e.exports.length,0);
    await e.dispatch('#photo-search-submit','click');assert.equal(e.requests.length,1);
    await click(e,'apply');assert.equal(e.el('#photo-search-crop').hidden,true);
    assert.equal(e.el('#photo-search-preview-wrap').hidden,false);
    assert.equal(e.requests.length,1);
    await e.dispatch('#photo-search-submit','click');assert.equal(e.requests.length,2);
  });
  await test('corner resize crops actual source pixels and uses white JPEG',async()=>{
    const e=environment();await e.open();await e.choose();await drag(e,[640,480],[320,240]);
    assert.deepEqual(selection(e),[0,0,.5,.5]);await click(e,'apply');
    const {canvas,args}=e.draws[0];assert.equal(args.length,9);
    assert.deepEqual(args.slice(1),[0,0,320,240,0,0,320,240]);
    assert.equal(canvas.white,true);assert.equal(e.exports[0].type,'image/jpeg');
    assert.equal(e.exports[0].quality,.85);
  });
  await test('draw maps offset display coordinates to natural pixels',async()=>{
    const e=environment();e.context.imageWidth=2400;e.context.imageHeight=1600;
    e.context.stageBounds={left:50,top:100,width:600,height:400};
    await e.open();await e.choose();await drag(e,[200,200],[500,400],'draw');await click(e,'apply');
    assert.deepEqual(e.draws[0].args.slice(1),[600,400,1200,800,0,0,1200,800]);
  });
  await test('move clamps at both edges',async()=>{
    const e=environment();await e.open();await e.choose();await drag(e,[640,480],[320,240]);
    await drag(e,[100,100],[5000,5000],'move');assert.deepEqual(selection(e),[.5,.5,.5,.5]);
    await drag(e,[500,400],[-5000,-5000],'move');assert.deepEqual(selection(e),[0,0,.5,.5]);
  });
  await test('all corners resist inversion and out of range pointers',async()=>{
    for(const type of ['nw','ne','sw','se']) {
      const e=environment();await e.open();await e.choose();
      await drag(e,[320,240],[5000,5000],type);validSelection(e);
      await drag(e,[320,240],[-5000,-5000],type);validSelection(e);
    }
  });
  await test('small selection stays valid after viewport shrinks',async()=>{
    const e=environment();await e.open();await e.choose();await drag(e,[640,480],[24,24]);
    e.context.stageBounds={left:0,top:0,width:100,height:80};
    await drag(e,[0,0],[40,40],'nw');validSelection(e);
    await drag(e,[1,1],[100,80],'move');validSelection(e);
    await e.dispatch('#photo-search-crop-selection','keydown',{key:'ArrowRight',shiftKey:true,preventDefault(){}});
    validSelection(e);
  });
  await test('touch pointer capture ignores second finger and cancels cleanly',async()=>{
    const e=environment();await e.open();await e.choose();
    await e.pointer('pointerdown',640,480,'se',7);assert.equal(e.el('#photo-search-crop-stage').captured,7);
    await e.pointer('pointerdown',0,0,'nw',8);await e.pointer('pointermove',100,100,'nw',8);
    assert.deepEqual(selection(e),[0,0,1,1]);
    await e.pointer('pointermove',320,240,'se',7);await e.pointer('pointercancel',320,240,'se',7);
    assert.equal(e.el('#photo-search-crop-stage').captured,null);
    await e.pointer('pointermove',50,50,'se',7);assert.deepEqual(selection(e),[0,0,.5,.5]);
  });
  await test('keyboard move resize and reset',async()=>{
    const e=environment();await e.open();await e.choose();await drag(e,[640,480],[320,240]);
    const key=(key,shiftKey=false)=>e.dispatch('#photo-search-crop-selection','keydown',{key,shiftKey,preventDefault(){}});
    await key('ArrowRight');await key('ArrowDown');
    let [x,y,w,h]=selection(e);assert.equal(x,1/640);assert.equal(y,1/480);
    await key('ArrowLeft',true);await key('ArrowUp',true);
    [x,y,w,h]=selection(e);assert(Math.abs(w-(.5-1/640))<1e-12);assert(Math.abs(h-(.5-1/480))<1e-12);
    await click(e,'reset');assert.deepEqual(selection(e),[0,0,1,1]);
  });
  await test('whole image bypasses selection and limits output to 1280',async()=>{
    const e=environment();e.context.imageWidth=4000;e.context.imageHeight=2000;
    await e.open();await e.choose();await drag(e,[640,480],[320,240]);await click(e,'whole');
    assert.deepEqual(e.draws[0].args.slice(1),[0,0,4000,2000,0,0,1280,640]);
  });
  await test('tiny source remains at least one pixel without upscaling',async()=>{
    const e=environment();e.context.imageWidth=1;e.context.imageHeight=1;
    await e.open();await e.choose();await drag(e,[640,480],[1,1]);await click(e,'apply');
    assert.deepEqual(e.draws[0].args.slice(1),[0,0,1,1,0,0,1,1]);
  });
  await test('recrop uses original and replaces only previous preview URL',async()=>{
    const e=environment();e.context.imageWidth=2000;e.context.imageHeight=1000;
    await e.open();await e.choose();const original=e.urls[0].url;
    await drag(e,[640,480],[320,240]);await click(e,'apply');const preview=e.el('#photo-search-preview').src;
    await click(e,'edit');assert.deepEqual(selection(e),[0,0,.5,.5]);
    assert.equal(e.el('#photo-search-crop-image').src,original);
    await click(e,'whole');assert.equal(e.draws[1].args[0],e.draws[0].args[0]);
    assert.equal(e.draws[1].args[3],2000);assert(e.revoked.includes(preview));assert(!e.revoked.includes(original));
    e.close();assert.equal(new Set(e.revoked).size,e.urls.length);
  });
  await test('cancel recrop restores last preview and initial cancel clears file',async()=>{
    const e=environment();await e.open();await e.prepare();const preview=e.el('#photo-search-preview').src;
    await click(e,'edit');await drag(e,[640,480],[320,240]);await click(e,'cancel');
    assert.equal(e.el('#photo-search-preview').src,preview);assert.equal(e.el('#photo-search-submit').disabled,false);
    await click(e,'edit');assert.deepEqual(selection(e),[0,0,1,1]);
    await e.choose();await click(e,'cancel');assert.equal(e.el('#photo-search-submit').disabled,true);
    assert.equal(e.el('#photo-search-crop').hidden,true);assert.equal(e.el('#photo-search-upload-file').value,'');
    assert.equal(new Set(e.revoked).size,e.urls.length);
  });
  await test('late decoding after replacement cannot restore old source',async()=>{
    const e=environment();await e.open();e.context.deferImage=true;const old=e.choose();
    e.context.deferImage=false;await e.choose('image/png');await old;
    const source=e.el('#photo-search-crop-image').src;
    e.context.pendingImages[0]();await tick();assert.equal(e.el('#photo-search-crop-image').src,source);
    assert(e.revoked.includes(e.urls[0].url));assert.equal(source,e.urls[1].url);
  });
  await test('close cancels pending decoding and frees URL without waiting for load',async()=>{
    const e=environment();await e.open();e.context.deferImage=true;const pending=e.choose();e.close();await pending;
    assert(e.revoked.includes(e.urls[0].url));assert.equal(e.el('#photo-search-crop').hidden,true);
    assert.equal(e.el('#photo-search-status').textContent,'');
    e.context.pendingImages[0]();await tick();assert.equal(e.el('#photo-search-crop').hidden,true);
  });
  await test('late encoding after cancel replacement and close is ignored',async()=>{
    for(const action of ['cancel','replace','close']) {
      const e=environment();await e.open();await e.choose();e.context.deferBlob=true;
      const pending=click(e,'apply');assert.equal(e.el('#photo-search-upload').disabled,true);
      await click(e,'apply');assert.equal(e.exports.length,1);
      if(action==='cancel')await click(e,'cancel');else if(action==='replace')await e.choose();else e.close();
      e.exports[0].fn({size:1000});await pending;
      assert.equal(e.el('#photo-search-submit').disabled,true);
      assert.equal(e.urls.length,action==='replace'?2:1);
      if(action==='replace')assert.equal(e.el('#photo-search-crop').hidden,false);
    }
  });
  await test('late file read cannot restore closed preview',async()=>{
    const e=environment();await e.open();await e.choose();e.context.deferRead=true;
    const pending=click(e,'apply');await tick();assert.equal(e.context.pendingReads.length,1);
    e.close();e.context.pendingReads[0]();await pending;
    assert.equal(e.el('#photo-search-preview-wrap').hidden,true);assert.equal(e.urls.length,1);
  });
  await test('cancel encoding while recropping keeps previous data usable',async()=>{
    const e=environment();await e.open();await e.prepare();const preview=e.el('#photo-search-preview').src;
    await click(e,'edit');e.context.deferBlob=true;const pending=click(e,'apply');await click(e,'cancel');
    assert.equal(e.el('#photo-search-submit').disabled,false);
    e.exports[1].fn({size:1000});await pending;assert.equal(e.el('#photo-search-preview').src,preview);
    await e.dispatch('#photo-search-submit','click');assert.equal(e.requests.length,2);
  });
  await test('recrop aborts search and discards late results',async()=>{
    const e=environment();await e.open();await e.prepare();const resolve=e.defer();
    const pending=e.dispatch('#photo-search-submit','click');const req=e.requests.at(-1);
    await click(e,'edit');assert.equal(req.options.signal.aborted,true);
    resolve({items:[],keywords:['old']});await pending;
    assert.equal(e.el('#photo-search-results').hidden,true);assert.equal(e.el('#photo-search-submit').disabled,true);
    assert.match(e.el('#photo-search-status').textContent,/框选/);
  });
  await test('encoding failures allow retry without uploading',async()=>{
    for(const [flag,value,message] of [['noCanvas',true,/不支持/],['badBlob',true,/处理失败/],['blobSize',2097153,/处理失败/],['badRead',true,/读取失败/]]) {
      const e=environment();await e.open();await e.choose();e.context[flag]=value;await click(e,'apply');
      assert.match(e.el('#photo-search-status').textContent,message);assert.equal(e.el('#photo-search-submit').disabled,true);
      assert.equal(e.el('#photo-search-crop-apply').disabled,false);assert.equal(e.requests.length,1);
      delete e.context[flag];await click(e,'apply');assert.equal(e.el('#photo-search-submit').disabled,false);
    }
  });
  await test('decode errors and pixel cap release source and can retry',async()=>{
    for(const dimensions of [null,[8000,5000],[0,100]]) {
      const e=environment();await e.open();
      if(dimensions)[e.context.imageWidth,e.context.imageHeight]=dimensions;else e.context.badImage=true;
      await e.choose();assert.equal(e.el('#photo-search-submit').disabled,true);
      assert.match(e.el('#photo-search-status').textContent,/无法读取|尺寸过大/);assert(e.revoked.includes(e.urls[0].url));
      e.context.badImage=false;e.context.imageWidth=640;e.context.imageHeight=480;await e.prepare();
      assert.equal(e.el('#photo-search-submit').disabled,false);
    }
  });
  console.log('Photo crop controller: '+count+' scenarios passed');
}
module.exports={run};
if(require.main===module)run().catch(error=>{console.error(error);process.exitCode=1;});
