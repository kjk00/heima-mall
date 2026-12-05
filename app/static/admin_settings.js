"use strict";
(() => {
  const base = window.adminFeatures;
  const form = $('#system-settings-form');
  const fields = $('#system-settings-fields');
  const saveButton = $('#system-settings-save');
  const reloadButton = $('#system-settings-reload');
  const defaultsButton = $('#system-settings-defaults');
  const error = $('#system-settings-error');
  const status = $('#system-settings-status');
  const inputs = {
    site_name: $('#system-site-name'),
    announcement: $('#system-announcement'),
    catalog_page_size: $('#system-page-size'),
    footer_text: $('#system-footer-text'),
    language: $('#system-language'),
  };
  const defaults = Object.freeze({site_name: '黑马商城', announcement: '给日常多一点灵感',
    catalog_page_size: 24, footer_text: '学习演示项目 · 商品与支付仅用于演示', language: 'zh-CN'});
  const textFields = {site_name: ['商城名称', 1, 60], announcement: ['首页公告', 0, 120], footer_text: ['页脚说明', 0, 200]};
  const editor = {sequence: 0, loaded: false, loading: false, saving: false, version: null, snapshot: '', savedStatus: ''};
  const canEdit = () => Boolean(state.user?.role === 'admin' && state.user?.is_active && state.user?.is_super_admin);

  function values() {
    return {
      site_name: inputs.site_name.value,
      announcement: inputs.announcement.value,
      catalog_page_size: Number(inputs.catalog_page_size.value),
      footer_text: inputs.footer_text.value,
      language: inputs.language.value,
    };
  }

  function isDirty() {
    return editor.loaded && JSON.stringify(values()) !== editor.snapshot;
  }

  function validate() {
    let message = '';
    for (const [name, [label, minimum, maximum]] of Object.entries(textFields)) {
      const value = inputs[name].value;
      const length = Array.from(value.trim()).length;
      const invalid = /[\p{Cc}\p{Cf}]/u.test(value)
        ? label + '不能包含控制字符或不可见格式字符'
        : length < minimum || length > maximum ? label + '长度应为 ' + minimum + '–' + maximum + ' 个 Unicode 码点' : '';
      inputs[name].setCustomValidity(invalid);
      if (!message && invalid) message = invalid;
    }
    const languageError = ['zh-CN', 'en-US'].includes(inputs.language.value) ? '' : '界面语言不正确';
    inputs.language.setCustomValidity(languageError);
    if (!message && languageError) message = languageError;
    return message;
  }

  function updateDraftStatus() {
    if (!editor.loaded || editor.loading || editor.saving) return;
    validate();
    inputs.language.setCustomValidity(['zh-CN', 'en-US'].includes(inputs.language.value) ? '' : '界面语言不正确');
    status.textContent = isDirty() ? '有尚未保存的修改，点击“保存设置”后生效。' : editor.savedStatus;
  }

  function applyPermissions() {
    const allowed = canEdit();
    document.querySelectorAll('[data-section="settings"]').forEach(button => { button.hidden = !allowed; });
    fields.disabled = !allowed || !editor.loaded || editor.loading || editor.saving;
    saveButton.disabled = fields.disabled;
    reloadButton.disabled = !allowed || editor.loading || editor.saving;
    defaultsButton.disabled = fields.disabled;
    if (editor.loading || editor.saving) form.setAttribute('aria-busy', 'true');
    else form.removeAttribute('aria-busy');
  }

  function reset() {
    ++editor.sequence;
    Object.assign(editor, {loaded: false, loading: false, saving: false, version: null, snapshot: '', savedStatus: ''});
    form.reset();
    for (const name of Object.keys(textFields)) inputs[name].setCustomValidity('');
    inputs.language.setCustomValidity('');
    error.textContent = '';
    status.textContent = '';
    applyPermissions();
  }

  function fill(result) {
    window.mallUpdatePreferenceGlobals?.(result);
    for (const [name, input] of Object.entries(inputs)) input.value = String(result[name]);
    editor.version = result.version;
    editor.loaded = true;
    editor.snapshot = JSON.stringify(values());
    validate();
  }

  async function load({force = false, notifyDirty = false} = {}) {
    applyPermissions();
    if (!canEdit() || editor.loading || editor.saving) return;
    if (!force && isDirty()) {
      updateDraftStatus();
      if (notifyDirty) toast('有尚未保存的修改。请先保存，或点击“重新加载设置”放弃草稿。');
      return;
    }
    const sequence = ++editor.sequence;
    const identity = state.user;
    const current = () => sequence === editor.sequence && identity === state.user && canEdit();
    editor.loading = true;
    applyPermissions();
    error.textContent = '';
    status.textContent = '正在加载系统设置…';
    try {
      const result = await api('/admin/system/settings');
      if (!current()) return;
      fill(result);
      editor.savedStatus = result.updated_at ? '上次保存于 ' + date(result.updated_at) : '当前为系统默认设置';
      status.textContent = editor.savedStatus;
      $('#last-refreshed').textContent = '更新于 ' + (window.MallPreferences ? date(new Date()) : new Date().toLocaleTimeString('zh-CN', {hour12: false}));
    } catch (failure) {
      if (!current()) return;
      error.textContent = friendlyError(failure);
      status.textContent = '设置加载失败，请重新加载后重试。';
    } finally {
      if (sequence === editor.sequence) {
        editor.loading = false;
        applyPermissions();
      }
    }
  }

  async function save(event) {
    event.preventDefault();
    if (!canEdit() || !editor.loaded || editor.loading || editor.saving) return;
    const invalid = validate();
    if (invalid) {
      error.textContent = invalid;
      status.textContent = '输入尚未保存，请修正后重试。';
      return;
    }
    const sequence = ++editor.sequence;
    const identity = state.user;
    const current = () => sequence === editor.sequence && identity === state.user && canEdit();
    const payload = {...values(), version: editor.version};
    editor.saving = true;
    applyPermissions();
    error.textContent = '';
    status.textContent = '正在保存系统设置…';
    try {
      const result = await api('/admin/system/settings', {method: 'PUT', body: JSON.stringify(payload)});
      if (!current()) return;
      fill(result);
      editor.savedStatus = '已保存，商城页面将在同步后使用新设置。';
      status.textContent = editor.savedStatus;
      publish('system-settings');
      toast('系统设置已保存');
    } catch (failure) {
      if (!current()) return;
      error.textContent = failure.status === 409
        ? '设置已被其他管理员更新。你的输入已保留，请重新加载最新设置后再修改。'
        : friendlyError(failure);
      status.textContent = '保存失败，尚未保存的输入已保留。';
    } finally {
      if (sequence === editor.sequence) {
        editor.saving = false;
        applyPermissions();
      }
    }
  }

  function restoreDefaults() {
    if (!canEdit() || !editor.loaded || editor.loading || editor.saving) return;
    for (const [name, input] of Object.entries(inputs)) input.value = String(defaults[name]);
    validate();
    error.textContent = '';
    status.textContent = isDirty() ? '已填入默认值，点击“保存设置”后生效。' : '当前已是默认设置。';
  }

  form.addEventListener('submit', save);
  reloadButton.addEventListener('click', () => load({force: true}));
  defaultsButton.addEventListener('click', restoreDefaults);
  for (const input of Object.values(inputs)) {
    input.addEventListener('input', updateDraftStatus);
    input.addEventListener('change', updateDraftStatus);
  }
  window.adminSystemSettings = {load, reset, applyPermissions, isDirty};
  window.adminFeatures = {
    ...base,
    handles: section => section === 'settings' || Boolean(base?.handles(section)),
    load: () => state.section === 'settings' ? load() : base?.load(),
  };
  applyPermissions();
})();
