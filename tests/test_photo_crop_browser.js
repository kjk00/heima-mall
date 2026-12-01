// Real browser acceptance: actual HTML, all storefront scripts and production CSP.
// Invoked by test_photo_crop_browser.py; no browser automation package is needed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const [origin, source, directory, chromePath] = process.argv.slice(2);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let chrome, socket, send;
const violations = [], errors = [], requests = [];

async function main() {
  assert.equal(typeof WebSocket, 'function', 'Use Node.js with built-in WebSocket support');
  const profile = path.join(directory, 'chrome-profile');
  const sandboxArgs=process.env.CHROME_NO_SANDBOX==='1'?['--no-sandbox']:[];
  chrome = spawn(chromePath, [...sandboxArgs,'--headless=new', '--disable-gpu', '--no-first-run',
    '--no-default-browser-check', '--remote-debugging-port=0', '--user-data-dir=' + profile,
    'about:blank'], {stdio:'ignore'});
  let port;
  for (let i=0; i<150; i++) {
    try { port = Number(fs.readFileSync(path.join(profile,'DevToolsActivePort'),'utf8').split('\n')[0]); break; }
    catch { await sleep(100); }
  }
  assert(port, 'Chrome debugging port unavailable');
  const pages = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
  socket = new WebSocket(pages.find(page => page.type === 'page').webSocketDebuggerUrl);
  await new Promise((resolve,reject) => {
    socket.addEventListener('open',resolve,{once:true});
    socket.addEventListener('error',reject,{once:true});
  });
  let serial=0;
  const pending=new Map();
  socket.addEventListener('message', event => {
    const message=JSON.parse(event.data);
    if(message.id) {
      const promise=pending.get(message.id); pending.delete(message.id);
      if(message.error) promise.reject(Error(JSON.stringify(message.error)));
      else promise.resolve(message.result);
    } else if(message.method === 'Runtime.exceptionThrown') errors.push(message.params.exceptionDetails);
    else if(message.method === 'Log.entryAdded' && message.params.entry.source === 'security') violations.push(message.params.entry.text);
    else if(message.method === 'Network.requestWillBeSent' && message.params.request.url === origin+'/api/search/photo') requests.push(message.params.request);
  });
  send=(method,params={}) => new Promise((resolve,reject) => {
    const id=++serial; pending.set(id,{resolve,reject}); socket.send(JSON.stringify({id,method,params}));
  });
  const evaluate=async expression => {
    const result=await send('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});
    if(result.exceptionDetails) throw Error(JSON.stringify(result.exceptionDetails));
    return result.result.value;
  };
  const until=async expression => {
    for(let i=0;i<120;i++) { if(await evaluate(expression))return; await sleep(50); }
    const status=await evaluate('document.querySelector("#photo-search-status")?.textContent');
    throw Error('Timed out: '+expression+'; status='+status+'; CSP='+JSON.stringify(violations));
  };
  const click=selector => evaluate('document.querySelector('+JSON.stringify(selector)+').click()');
  const choose=async() => {
    const doc=await send('DOM.getDocument');
    const {nodeId}=await send('DOM.querySelector',{nodeId:doc.root.nodeId,selector:'#photo-search-upload-file'});
    await send('DOM.setFileInputFiles',{nodeId,files:[source]});
    await until('!document.querySelector("#photo-search-crop").hidden && document.querySelector("#photo-search-crop-image").naturalWidth===1600');
  };
  const geometry=()=>evaluate('(()=>{const rect=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height,right:r.right,bottom:r.bottom};};return {stage:rect("#photo-search-crop-stage"),image:rect("#photo-search-crop-image"),selection:rect("#photo-search-crop-selection")};})()');
  const drag=async(from,to,mobile)=>{
    if(mobile) {
      await send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{...from,id:1}]});
      await send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{...to,id:1}]});
      await send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
    } else {
      await send('Input.dispatchMouseEvent',{type:'mousePressed',...from,button:'left',clickCount:1});
      await send('Input.dispatchMouseEvent',{type:'mouseMoved',...to,button:'left',buttons:1});
      await send('Input.dispatchMouseEvent',{type:'mouseReleased',...to,button:'left',clickCount:1});
    }
  };
  await send('Runtime.enable'); await send('Log.enable'); await send('Network.enable'); await send('Page.enable');
  let passed=0;
  for(const viewport of [{width:1280,height:1000,mobile:false},{width:390,height:844,mobile:true},{width:320,height:700,mobile:true}]) {
    await send('Emulation.setDeviceMetricsOverride',{...viewport,deviceScaleFactor:1});
    await send('Emulation.setTouchEmulationEnabled',{enabled:viewport.mobile});
    await send('Page.navigate',{url:origin});
    await until('typeof window.mallPages === "object" && !!document.querySelector("#photo-search-open")');
    await click('#photo-search-open'); await until('!document.querySelector("#photo-search-upload").disabled');
    await choose();
    await evaluate('document.querySelector("#photo-search-crop-stage").scrollIntoView({block:"center"})');
    let bounds=await geometry();
    assert(Math.abs(bounds.stage.width-bounds.image.width)<1 && Math.abs(bounds.stage.height-bounds.image.height)<1, 'Stage must fit the rendered image');
    const previous=requests.length;
    await drag({x:bounds.stage.right-10,y:bounds.stage.bottom-10},
      {x:bounds.stage.x+bounds.stage.width/2,y:bounds.stage.y+bounds.stage.height/2},viewport.mobile);
    assert(!((await evaluate('document.querySelector("#photo-search-crop-size").textContent')).includes('1600 × 1000')), 'Dragging must change crop');
    await click('#photo-search-crop-apply');
    await until('!document.querySelector("#photo-search-preview-wrap").hidden');
    const dimensions=await evaluate('(async()=>{const i=document.querySelector("#photo-search-preview");await i.decode();const c=document.createElement("canvas");c.width=i.naturalWidth;c.height=i.naturalHeight;const x=c.getContext("2d");x.drawImage(i,0,0);return {width:c.width,height:c.height,rgba:Array.from(x.getImageData(0,0,1,1).data)};})()');
    assert(dimensions.width<1280 && dimensions.height<1000, 'Preview must contain the cropped image');
    assert.deepEqual(dimensions.rgba,[255,255,255,255]);
    assert.equal(requests.length,previous,'Cropping must not upload');
    await click('#photo-search-crop-edit');await click('#photo-search-crop-cancel');
    assert.equal(await evaluate('document.querySelector("#photo-search-submit").disabled'),false);
    await click('#photo-search-submit');
    await until('document.querySelector("#photo-search-status").textContent.includes("图片搜索完成")');
    assert.equal(requests.length,previous+1); assert(JSON.parse(requests.at(-1).postData).data_base64.length>100);
    await choose();await click('#photo-search-crop-whole');
    await until('!document.querySelector("#photo-search-preview-wrap").hidden');
    assert.deepEqual(await evaluate('(async()=>{const i=document.querySelector("#photo-search-preview");await i.decode();return [i.naturalWidth,i.naturalHeight];})()'),[1280,800]);
    await click('#photo-search-remove');assert.equal(await evaluate('document.querySelector("#photo-search-submit").disabled'),true);
    await choose();await click('#photo-search-crop-cancel');
    await click('[data-close="photo-search-dialog"]');await until('!document.querySelector("#photo-search-dialog").open');
    passed++;
  }
  assert.deepEqual(violations,[]); assert.deepEqual(errors,[]);
  console.log(JSON.stringify({viewports_passed:passed,csp_violations:violations,script_errors:errors}));
}
main().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{
  socket?.close();
  if(chrome && chrome.exitCode===null) {
    const exited=new Promise(resolve=>chrome.once('exit',resolve));chrome.kill();await exited;
  }
});
