"use strict";
(() => {
  const dialog = $('#photo-search-dialog'), status = $('#photo-search-status');
  const submit = $('#photo-search-submit'), preview = $('#photo-search-preview');
  const upload = $('#photo-search-upload'), uploadFile = $('#photo-search-upload-file');
  const cropEditor = $('#photo-search-crop'), cropStage = $('#photo-search-crop-stage');
  const cropSelection = $('#photo-search-crop-selection'), cropImage = $('#photo-search-crop-image');
  let generation = 0, available = false, mode = 'disabled', selected = null, previewURL = null, controller = null;
  let original = null, loadingPhoto = null, crop = null, appliedCrop = null, editing = false, cropBusy = false, drag = null;

  const wholePhoto = () => ({x: 0, y: 0, width: 1, height: 1});
  const clamp = (value, minimum, maximum) => Math.min(maximum, Math.max(minimum, value));

  function setCropBusy(busy) {
    cropBusy = busy;
    cropEditor.setAttribute('aria-busy', String(busy));
    for (const id of ['apply', 'whole', 'reset']) $('#photo-search-crop-' + id).disabled = busy;
    upload.disabled = busy || !available;
  }

  function clearResults() {
    $('#photo-search-results').hidden = true;
    $('#photo-search-products').innerHTML = '';
    $('#photo-search-keywords').innerHTML = '';
  }

  function clearPhoto() {
    ++generation;
    controller?.abort(); controller = null;
    loadingPhoto?.cancel(); loadingPhoto = null;
    selected = null; submit.disabled = true; submit.textContent = '开始搜索';
    stopDrag(); editing = false; crop = null; appliedCrop = null;
    if (original) URL.revokeObjectURL(original.url);
    original = null; cropImage.removeAttribute('src'); cropEditor.hidden = true;
    setCropBusy(false);
    if (previewURL) URL.revokeObjectURL(previewURL);
    previewURL = null; preview.removeAttribute('src');
    $('#photo-search-preview-wrap').hidden = true;
    clearResults(); upload.textContent = '选择商品照片';
    uploadFile.value = ''; status.textContent = '';
  }

  async function open() {
    clearPhoto(); available = false; mode = 'disabled'; upload.disabled = true;
    window.mallSearch?.hide(); showDialog('photo-search-dialog');
    const current = generation;
    status.textContent = '正在检查识别服务…';
    try {
      const result = await api('/search/photo/status');
      if (current !== generation || !dialog.open) return;
      available = result.enabled === true;
      mode = ['visual', 'keywords'].includes(result.mode) ? result.mode : 'keywords';
      upload.disabled = !available;
      $('#photo-search-privacy').textContent = !available
        ? '图片搜索服务尚未启用。商城不会上传或保存你选择的照片。'
        : mode === 'visual'
          ? '图片会在商城服务器本地生成视觉特征并匹配商品，不保存原图，也不会发送到第三方。'
          : '点击“开始搜索”后，图片将发送至图像识别服务。商城不会保存这张照片，请避免上传含个人隐私的图片。';
      status.textContent = available
        ? (mode === 'visual' ? '选择一张商品照片，按视觉相似度查找在售商品。' : '选择一张商品照片，识别后为你查找商城内的相关好物。')
        : '照片搜索尚未开通，你仍可使用搜索框输入商品名称。';
    } catch {
      if (current === generation && dialog.open) status.textContent = '暂时无法连接识别服务，请稍后重新打开。';
    }
  }

  function readData(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(',')[1]);
      reader.onerror = () => reject(new Error('图片读取失败，请重新选择。'));
      reader.readAsDataURL(blob);
    });
  }

  async function loadPhoto(file) {
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) throw new Error('请选择 JPG、PNG 或 WebP 图片。');
    if (file.size > 15 * 1024 * 1024 || !file.size) throw new Error('原图最大支持 15 MB，请选择较小的图片。');
    const source = URL.createObjectURL(file), image = new Image();
    let loaded = false, pending;
    try {
      await new Promise((resolve, reject) => {
        pending = {cancelled: false, cancel() {
          pending.cancelled = true; image.removeAttribute?.('src');
          reject(new Error('已取消选图。'));
        }};
        loadingPhoto = pending;
        image.onload = resolve; image.onerror = () => reject(new Error('图片无法读取，请换一张清晰照片。')); image.src = source;
      });
      if (pending.cancelled) throw new Error('已取消选图。');
      if (!image.naturalWidth || !image.naturalHeight || image.naturalWidth * image.naturalHeight > 32000000) throw new Error('图片尺寸过大，请选择较小的图片。');
      loaded = true;
      return {image, url: source};
    } finally {
      image.onload = null; image.onerror = null;
      if (loadingPhoto === pending) loadingPhoto = null;
      if (!loaded) URL.revokeObjectURL(source);
    }
  }

  function pixelCrop(image, rectangle) {
    const x = clamp(Math.floor(rectangle.x * image.naturalWidth), 0, image.naturalWidth - 1);
    const y = clamp(Math.floor(rectangle.y * image.naturalHeight), 0, image.naturalHeight - 1);
    return {x, y,
      width: Math.max(1, Math.min(image.naturalWidth, Math.round((rectangle.x + rectangle.width) * image.naturalWidth)) - x),
      height: Math.max(1, Math.min(image.naturalHeight, Math.round((rectangle.y + rectangle.height) * image.naturalHeight)) - y)};
  }

  function updateCrop() {
    if (!original || !crop) return;
    cropSelection.style.left = crop.x * 100 + '%';
    cropSelection.style.top = crop.y * 100 + '%';
    cropSelection.style.width = crop.width * 100 + '%';
    cropSelection.style.height = crop.height * 100 + '%';
    const pixels = pixelCrop(original.image, crop);
    $('#photo-search-crop-size').textContent = '已选 ' + pixels.width + ' × ' + pixels.height + ' 像素';
  }

  function beginCrop() {
    if (!original || cropBusy) return;
    ++generation; controller?.abort(); controller = null; stopDrag();
    editing = true; crop = {...(appliedCrop || wholePhoto())};
    cropImage.src = original.url; cropEditor.hidden = false;
    $('#photo-search-preview-wrap').hidden = true;
    clearResults(); submit.disabled = true; submit.textContent = '开始搜索';
    upload.textContent = '更换商品照片';
    updateCrop(); cropSelection.focus({preventScroll: true});
    status.textContent = '请框选商品，再点击“使用裁剪区域”；也可以使用整张图片。';
  }

  async function prepareCrop(image, rectangle) {
    const pixels = pixelCrop(image, rectangle);
    const scale = Math.min(1, 1280 / Math.max(pixels.width, pixels.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(pixels.width * scale));
    canvas.height = Math.max(1, Math.round(pixels.height * scale));
    const context = canvas.getContext('2d');
    if (!context) throw new Error('浏览器暂不支持图片处理，请使用文字搜索。');
    context.fillStyle = '#fff'; context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, pixels.x, pixels.y, pixels.width, pixels.height, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.85));
    if (!blob || blob.size > 2 * 1024 * 1024) throw new Error('图片处理失败，请选择较小的图片。');
    return {blob, data: await readData(blob)};
  }

  async function applyCrop(useWhole = false) {
    if (!original || !editing || cropBusy) return;
    const current = generation, source = original, rectangle = {...(useWhole ? wholePhoto() : crop)};
    setCropBusy(true); stopDrag(); status.textContent = '正在处理商品照片…';
    try {
      const result = await prepareCrop(source.image, rectangle);
      if (current !== generation || !dialog.open || !editing) return;
      if (previewURL) URL.revokeObjectURL(previewURL);
      selected = result.data; appliedCrop = rectangle;
      previewURL = URL.createObjectURL(result.blob); preview.src = previewURL;
      editing = false; cropEditor.hidden = true;
      $('#photo-search-preview-wrap').hidden = false; submit.disabled = false;
      status.textContent = useWhole ? '已使用整张图片，点击“开始搜索”。' : '裁剪完成，点击“开始搜索”。';
    } catch (error) {
      if (current === generation && dialog.open) status.textContent = error.message;
    } finally { if (current === generation) setCropBusy(false); }
  }

  function cancelCrop() {
    if (!editing) return;
    if (!selected) { clearPhoto(); status.textContent = '已取消选图，可以重新选择商品照片。'; return; }
    ++generation; stopDrag(); editing = false; cropEditor.hidden = true;
    setCropBusy(false); $('#photo-search-preview-wrap').hidden = false; submit.disabled = false;
    status.textContent = '已保留上次确认的照片，点击“开始搜索”。';
  }

  function cropBounds() {
    const bounds = cropStage.getBoundingClientRect();
    return {bounds, minWidth: Math.min(1, Math.max(1 / original.image.naturalWidth, 24 / Math.max(1, bounds.width))),
      minHeight: Math.min(1, Math.max(1 / original.image.naturalHeight, 24 / Math.max(1, bounds.height)))};
  }

  function startDrag(event) {
    if (!editing || cropBusy || drag || (event.button !== undefined && event.button !== 0)) return;
    const {bounds} = cropBounds();
    if (!bounds.width || !bounds.height) return;
    event.preventDefault(); cropSelection.focus({preventScroll: true});
    const handle = event.target.closest('[data-crop-handle]');
    const type = handle?.dataset.cropHandle || (event.target.closest('#photo-search-crop-selection') ? 'move' : 'draw');
    drag = {id: event.pointerId, x: event.clientX, y: event.clientY, rectangle: {...crop}, bounds, type};
    cropStage.setPointerCapture?.(event.pointerId);
  }

  function moveDrag(event) {
    if (!drag || event.pointerId !== drag.id || cropBusy) return;
    event.preventDefault();
    const {rectangle: old, bounds, type} = drag;
    const dx = (event.clientX - drag.x) / bounds.width, dy = (event.clientY - drag.y) / bounds.height;
    const {minWidth, minHeight} = cropBounds();
    if (type === 'move') crop = {...old, x: clamp(old.x + dx, 0, 1 - old.width), y: clamp(old.y + dy, 0, 1 - old.height)};
    else if (type === 'draw') {
      if (Math.abs(dx * bounds.width) < 3 && Math.abs(dy * bounds.height) < 3) return;
      const startX = clamp((drag.x - bounds.left) / bounds.width, 0, 1), startY = clamp((drag.y - bounds.top) / bounds.height, 0, 1);
      const endX = clamp(startX + dx, 0, 1), endY = clamp(startY + dy, 0, 1);
      const width = Math.max(minWidth, Math.abs(endX - startX)), height = Math.max(minHeight, Math.abs(endY - startY));
      crop = {x: Math.min(Math.min(startX, endX), 1 - width), y: Math.min(Math.min(startY, endY), 1 - height), width, height};
    } else {
      let left = old.x, top = old.y, right = old.x + old.width, bottom = old.y + old.height;
      if (type.includes('w')) left = clamp(old.x + dx, 0, right - Math.min(minWidth, right));
      if (type.includes('e')) right = clamp(right + dx, left + Math.min(minWidth, 1 - left), 1);
      if (type.includes('n')) top = clamp(old.y + dy, 0, bottom - Math.min(minHeight, bottom));
      if (type.includes('s')) bottom = clamp(bottom + dy, top + Math.min(minHeight, 1 - top), 1);
      crop = {x: left, y: top, width: right - left, height: bottom - top};
    }
    updateCrop();
  }

  function stopDrag() {
    const id = drag?.id;
    drag = null;
    if (id !== undefined && cropStage.hasPointerCapture?.(id)) cropStage.releasePointerCapture(id);
  }

  function finishDrag(event) {
    if (event.pointerId === drag?.id) stopDrag();
  }

  function cropKey(event) {
    if (!editing || cropBusy || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
    event.preventDefault();
    const {bounds, minWidth, minHeight} = cropBounds();
    const horizontal = ['ArrowLeft', 'ArrowRight'].includes(event.key);
    const step = (event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 1) / Math.max(1, horizontal ? bounds.width : bounds.height);
    if (event.shiftKey) {
      if (horizontal) crop.width = clamp(crop.width + step, Math.min(minWidth, 1 - crop.x), 1 - crop.x);
      else crop.height = clamp(crop.height + step, Math.min(minHeight, 1 - crop.y), 1 - crop.y);
    } else if (horizontal) crop.x = clamp(crop.x + step, 0, 1 - crop.width);
    else crop.y = clamp(crop.y + step, 0, 1 - crop.height);
    updateCrop();
  }

  async function select(event) {
    const file = event.target.files?.[0];
    if (!file || !available) return;
    clearPhoto(); const current = generation;
    status.textContent = '正在准备照片…';
    try {
      const result = await loadPhoto(file);
      if (current !== generation || !dialog.open) { URL.revokeObjectURL(result.url); return; }
      original = result; beginCrop();
    } catch (error) {
      if (current === generation && dialog.open) status.textContent = error.message;
    }
  }

  async function recognize() {
    if (!selected || submit.disabled || !available || editing || cropBusy) return;
    const current = generation;
    controller = new AbortController(); submit.disabled = true; submit.textContent = '正在识别…';
    $('#photo-search-results').hidden = true;
    status.textContent = mode === 'visual' ? '正在计算图片特征并搜索相似商品，请稍候…' : '正在识别商品并查找商城好物，请稍候…';
    try {
      const result = await api('/search/photo', {method: 'POST', signal: controller.signal,
        body: JSON.stringify({filename: 'photo.jpg', data_base64: selected,
          category: state.category || '', store_id: state.storeId ? Number(state.storeId) : null})});
      if (current !== generation || !dialog.open) return;
      const keywords = result.keywords || [], products = result.items || [];
      $('#photo-search-results').hidden = false;
      $('#photo-search-keywords').innerHTML = keywords.map(word => '<button type="button" data-photo-keyword="' + escapeHTML(word) + '">' + escapeHTML(word) + ' ↗</button>').join('');
      $('#photo-search-products').innerHTML = products.map(product => '<button type="button" class="photo-search-product" data-photo-product="' + product.id + '"><img src="' + escapeHTML(image(product)) + '" alt=""><span><strong>' + escapeHTML(product.name) + '</strong><small>' + escapeHTML(product.store_name) + '</small><b>¥' + money(product.price) + '</b></span></button>').join('');
      $('#photo-search-result-hint').textContent = products.length
        ? (result.mode === 'visual'
          ? (result.has_more ? '按图片相似度排序，当前展示前 12 件符合类目和库存条件的在售商品。' : '找到 ' + products.length + ' 件符合类目和库存条件的视觉相似商品。')
          : (result.has_more ? '相关商品较多，当前展示前 12 件；点击查看详情，也可点击关键词继续搜索。' : '找到 ' + products.length + ' 件相关商品，点击查看详情，也可点击关键词继续搜索。'))
        : result.mode === 'visual' ? '没有找到符合当前类目和库存条件的相似在售商品，可以调整分类后重试。'
          : keywords.length ? '已识别出商品类型，商城暂未找到相关在售商品。可以点击关键词继续搜索。' : '没有识别到清晰的商品，请靠近主体重拍。';
      status.textContent = '图片搜索完成。结果仅供选购参考，请核对商品详情。';
    } catch (error) {
      if (current === generation && dialog.open && error.name !== 'AbortError') status.textContent = friendlyError(error);
    } finally {
      if (current === generation && dialog.open) { controller = null; submit.disabled = !selected; submit.textContent = '重新搜索'; }
    }
  }

  $('#photo-search-open').addEventListener('click', open);
  upload.addEventListener('click', () => uploadFile.click());
  uploadFile.addEventListener('change', select);
  $('#photo-search-remove').addEventListener('click', clearPhoto);
  $('#photo-search-crop-edit').addEventListener('click', beginCrop);
  $('#photo-search-crop-apply').addEventListener('click', () => applyCrop());
  $('#photo-search-crop-whole').addEventListener('click', () => applyCrop(true));
  $('#photo-search-crop-cancel').addEventListener('click', cancelCrop);
  $('#photo-search-crop-reset').addEventListener('click', () => { if (!editing || cropBusy) return; stopDrag(); crop = wholePhoto(); updateCrop(); });
  cropStage.addEventListener('pointerdown', startDrag);
  cropStage.addEventListener('pointermove', moveDrag);
  for (const name of ['pointerup', 'pointercancel', 'lostpointercapture']) cropStage.addEventListener(name, finishDrag);
  cropSelection.addEventListener('keydown', cropKey);
  submit.addEventListener('click', recognize);
  dialog.addEventListener('close', clearPhoto);
  $('#photo-search-results').addEventListener('click', async event => {
    const button = event.target.closest('[data-photo-keyword],[data-photo-product]');
    if (!button) return;
    try {
      closeDialog('photo-search-dialog');
      if (button.dataset.photoProduct) await showProduct(Number(button.dataset.photoProduct));
      else {
        window.mallPages?.catalog({home:true});
        state.q = button.dataset.photoKeyword; state.category = ''; state.sort = 'recommended'; state.page = 1; state.onSale = false; state.storeId = null;
        $('#search-input').value = state.q; $('#store-filter').value = ''; $('#sort-select').value = state.sort;
        document.querySelectorAll('[data-category]').forEach(tab => tab.classList.toggle('active', tab.dataset.category === ''));
        $('#search-form').requestSubmit();
      }
    } catch (error) { toast(friendlyError(error)); }
  });
})();
