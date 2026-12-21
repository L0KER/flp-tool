/* Мост для WebView2-версии (pywebview): даёт app.js тот же window.api, что и Electron. */
(function () {
  'use strict';

  if (window.api) return; // Electron preload уже предоставил API

  const pendingEvents = [];
  let eventCb = null;
  let closeCb = null;
  let dropCb = null;

  function whenReady() {
    return new Promise((resolve) => {
      if (window.pywebview && window.pywebview.api) {
        resolve();
        return;
      }
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        resolve();
      };
      window.addEventListener('pywebviewready', finish, { once: true });
      setTimeout(finish, 2500);
    });
  }

  async function pyCall(name, args) {
    await whenReady();
    if (!window.pywebview || !window.pywebview.api || typeof window.pywebview.api[name] !== 'function') {
      return { ok: false, code: 'bridge_down', error: 'pywebview API unavailable' };
    }
    try {
      return await window.pywebview.api[name].apply(null, args || []);
    } catch (e) {
      return { ok: false, code: 'bridge_down', error: String(e) };
    }
  }

  window.api = {
    rpc: (cmd, payload) => pyCall('rpc', [cmd, payload || {}]),
    openFiles: (opts) => pyCall('open_files', [opts || {}]),
    openFolder: (opts) => pyCall('open_folder', [opts || {}]),
    openExe: (opts) => pyCall('open_exe', [opts || {}]),
    confirmClose: () => pyCall('confirm_close', []),
    onEvent: (cb) => {
      eventCb = cb;
      pendingEvents.splice(0).forEach((m) => { try { cb(m); } catch (e) {} });
      return () => { eventCb = null; };
    },
    onCloseRequest: (cb) => { closeCb = cb; return () => { closeCb = null; }; },
    onDropped: (cb) => { dropCb = cb; return () => { dropCb = null; }; },
    // В WebView2 пути к перетащенным файлам приходят из Python (событие DOM drop).
    pathForFile: () => '',

    // Вызывается из Python через evaluate_js
    _emit: (msg) => {
      if (eventCb) {
        try { eventCb(msg); } catch (e) {}
      } else {
        pendingEvents.push(msg);
      }
    },
    _closeRequest: () => { if (closeCb) closeCb(); },
    _dropped: (paths) => { if (dropCb) dropCb(paths || []); },
  };
})();
