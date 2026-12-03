/* ==========================================================================
   Kildear PRO — клиентские помощники: действия Центра управления,
   cookie-согласие, переключение языка, модальные окна.
   ========================================================================== */
(function () {
  'use strict';

  function csrf() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : '';
  }

  function toast(message, type) {
    if (typeof window.toast === 'function') {
      try { window.toast(message, type || 'info'); return; } catch (e) { /* fallthrough */ }
    }
    if (typeof window.showToast === 'function') {
      try { window.showToast(message, type || 'info'); return; } catch (e) { /* fallthrough */ }
    }
    var box = document.getElementById('kdProToasts');
    if (!box) {
      box = document.createElement('div');
      box.id = 'kdProToasts';
      box.style.cssText = 'position:fixed;right:18px;bottom:18px;z-index:10090;display:grid;gap:8px;max-width:340px';
      document.body.appendChild(box);
    }
    var el = document.createElement('div');
    var color = type === 'error' ? '#ef4444' : type === 'success' ? '#22d3a0' : '#7c6fff';
    el.style.cssText = 'padding:12px 16px;border-radius:12px;background:#12121f;border:1px solid ' +
      color + '55;color:#e8e8f2;font-size:13px;line-height:1.45;box-shadow:0 10px 30px rgba(0,0,0,.45)';
    el.textContent = message;
    box.appendChild(el);
    setTimeout(function () { el.style.opacity = '0'; el.style.transition = 'opacity .4s'; }, 4200);
    setTimeout(function () { el.remove(); }, 4800);
  }

  async function post(url, data) {
    var res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
      body: JSON.stringify(data || {})
    });
    var payload = null;
    try { payload = await res.json(); } catch (e) { payload = { ok: res.ok }; }
    if (!res.ok) {
      var msg = (payload && (payload.message || payload.error)) || ('Ошибка ' + res.status);
      throw new Error(msg);
    }
    return payload;
  }

  /* ── Модальное окно действия ─────────────────────────────────────────── */
  var FIELD_META = {
    reason:    { label: 'Причина', type: 'textarea', placeholder: 'Кратко и по существу — попадёт в уведомление и журнал', required: true },
    hours:     { label: 'Срок, часов', type: 'number', placeholder: '0 = бессрочно' },
    text:      { label: 'Текст / значение', type: 'textarea', placeholder: 'Введите текст' },
    value:     { label: 'Значение', type: 'text', placeholder: 'Например: maximum, 1, 75' },
    password:  { label: 'Ваш пароль', type: 'password', placeholder: 'Подтвердите личность' },
    code:      { label: 'Код 2FA', type: 'text', placeholder: '123456' },
    post_id:   { label: 'ID поста', type: 'number' },
    comment_id:{ label: 'ID комментария', type: 'number' },
    report_id: { label: 'ID жалобы', type: 'number' },
    event_id:  { label: 'ID события', type: 'number' },
    level:     { label: 'Уровень защиты', type: 'text', placeholder: 'elevated или maximum' }
  };

  function ensureModal() {
    var modal = document.getElementById('proActionModal');
    if (modal) return modal;
    modal = document.createElement('div');
    modal.id = 'proActionModal';
    modal.className = 'pro-modal';
    modal.innerHTML =
      '<div class="pro-modal-card" role="dialog" aria-modal="true">' +
      '  <h3 id="proActionTitle">Действие</h3>' +
      '  <p class="pro-sub" id="proActionSub"></p>' +
      '  <div id="proActionFields"></div>' +
      '  <div class="pro-modal-actions">' +
      '    <button type="button" class="pro-btn" data-pro-close>Отмена</button>' +
      '    <button type="button" class="pro-btn pro-btn-primary" id="proActionSubmit">Выполнить</button>' +
      '  </div>' +
      '</div>';
    document.body.appendChild(modal);
    modal.addEventListener('click', function (event) {
      if (event.target === modal || event.target.hasAttribute('data-pro-close')) close();
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') close();
    });
    return modal;
  }

  function close() {
    var modal = document.getElementById('proActionModal');
    if (modal) modal.classList.remove('open');
  }

  function run(actionId, userId, options) {
    options = options || {};
    var meta = (window.KD_ACTIONS && window.KD_ACTIONS[actionId]) || {};
    var fields = options.fields || meta.fields || [];
    var modal = ensureModal();
    var title = document.getElementById('proActionTitle');
    var sub = document.getElementById('proActionSub');
    var holder = document.getElementById('proActionFields');
    title.textContent = options.label || meta.label || actionId;
    sub.textContent = options.hint || meta.hint || 'Действие будет записано в журнал аудита.';
    holder.innerHTML = '';
    var values = {};

    fields.forEach(function (name) {
      var info = FIELD_META[name] || { label: name, type: 'text' };
      var wrap = document.createElement('div');
      wrap.className = 'pro-field';
      var label = document.createElement('label');
      label.textContent = info.label;
      label.setAttribute('for', 'proField_' + name);
      var input;
      if (info.type === 'textarea') {
        input = document.createElement('textarea');
        input.className = 'pro-textarea';
      } else {
        input = document.createElement('input');
        input.className = 'pro-input';
        input.type = info.type;
      }
      input.id = 'proField_' + name;
      if (info.placeholder) input.placeholder = info.placeholder;
      input.addEventListener('input', function () { values[name] = input.value; });
      wrap.appendChild(label);
      wrap.appendChild(input);
      holder.appendChild(wrap);
    });

    if (!fields.length) {
      var note = document.createElement('p');
      note.className = 'pro-sub';
      note.textContent = 'Подтвердите выполнение действия.';
      holder.appendChild(note);
    }

    var submit = document.getElementById('proActionSubmit');
    submit.className = 'pro-btn ' + (meta.danger ? 'pro-btn-danger' : 'pro-btn-primary');
    submit.textContent = meta.danger ? 'Подтвердить' : 'Выполнить';
    submit.onclick = async function () {
      submit.disabled = true;
      submit.textContent = 'Выполняется…';
      try {
        var payload = Object.assign({}, values, { user_id: userId || options.userId });
        if (options.extra) Object.assign(payload, options.extra);
        var result = await post('/control/action/' + encodeURIComponent(actionId), payload);
        toast(result.message || 'Готово', 'success');
        close();
        setTimeout(function () { location.reload(); }, 900);
      } catch (error) {
        toast(error.message, 'error');
        submit.disabled = false;
        submit.textContent = meta.danger ? 'Подтвердить' : 'Выполнить';
      }
    };
    modal.classList.add('open');
  }

  /* ── Cookie-согласие ─────────────────────────────────────────────────── */
  function initCookies() {
    var banner = document.getElementById('cookieBanner');
    if (!banner) return;
    var hasConsent = document.cookie.split(';').some(function (part) {
      return part.trim().indexOf('kd_consent=') === 0;
    });
    if (!hasConsent) banner.classList.add('show');

    function send(granted) {
      post('/consent', granted).then(function () {
        banner.classList.remove('show');
        toast('Настройки конфиденциальности сохранены', 'success');
      }).catch(function (error) { toast(error.message, 'error'); });
    }

    var all = document.getElementById('cookieAcceptAll');
    var necessary = document.getElementById('cookieAcceptNecessary');
    var save = document.getElementById('cookieSaveChoice');
    if (all) all.onclick = function () { send({ cookies: true, analytics: true, marketing: false }); };
    if (necessary) necessary.onclick = function () { send({ cookies: true, analytics: false, marketing: false }); };
    if (save) save.onclick = function () {
      send({
        cookies: true,
        analytics: !!(document.getElementById('cookieAnalytics') || {}).checked,
        marketing: !!(document.getElementById('cookieMarketing') || {}).checked
      });
    };
  }

  /* ── Переключение языка ──────────────────────────────────────────────── */
  function setLanguage(code) {
    window.location.href = '/i18n/set/' + encodeURIComponent(code) + '?next=' +
      encodeURIComponent(window.location.pathname + window.location.search);
  }

  /* ── Хранилище ключей: показать escrow ───────────────────────────────── */
  function revealKey(entryId) {
    var modal = ensureModal();
    var title = document.getElementById('proActionTitle');
    var sub = document.getElementById('proActionSub');
    var holder = document.getElementById('proActionFields');
    title.textContent = 'Восстановить ключ #' + entryId;
    sub.textContent = 'Действие необратимо фиксируется в журнале. Требуется подтверждение.';
    holder.innerHTML =
      '<div class="pro-field"><label>Причина восстановления</label>' +
      '<textarea class="pro-textarea" id="vaultReason" placeholder="Например: запрос владельца аккаунта, тикет #123"></textarea></div>' +
      '<div class="pro-field"><label>Ваш пароль</label>' +
      '<input class="pro-input" type="password" id="vaultPassword" autocomplete="current-password"></div>' +
      '<div class="pro-field"><label>Код 2FA (если включён)</label>' +
      '<input class="pro-input" type="text" id="vaultCode" inputmode="numeric" placeholder="123456"></div>' +
      '<pre id="vaultResult" class="pro-mono" style="display:none;white-space:pre-wrap;max-height:200px;overflow:auto;padding:12px"></pre>';
    var submit = document.getElementById('proActionSubmit');
    submit.className = 'pro-btn pro-btn-danger';
    submit.textContent = 'Восстановить';
    submit.onclick = async function () {
      submit.disabled = true;
      try {
        var result = await post('/control/vault/' + entryId + '/reveal', {
          reason: (document.getElementById('vaultReason') || {}).value,
          password: (document.getElementById('vaultPassword') || {}).value,
          code: (document.getElementById('vaultCode') || {}).value
        });
        var pre = document.getElementById('vaultResult');
        pre.style.display = 'block';
        pre.textContent = result.private_key;
        toast('Ключ восстановлен — доступ записан в журнал', 'success');
      } catch (error) {
        toast(error.message, 'error');
      }
      submit.disabled = false;
    };
    modal.classList.add('open');
  }

  /* ── PWA: установка и офлайн-кэш ─────────────────────────────────────── */
  var deferredPrompt = null;

  function isIOS() {
    return /iphone|ipad|ipod/i.test(navigator.userAgent)
      || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  }

  function isStandalone() {
    return (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches)
      || window.navigator.standalone === true;
  }

  async function installPWA() {
    if (isStandalone()) return true;
    if (isIOS()) {
      window.location.href = '/settings/app';
      return false;
    }
    if (!deferredPrompt) return false;
    deferredPrompt.prompt();
    var choice = await deferredPrompt.userChoice;
    deferredPrompt = null;
    return choice && choice.outcome === 'accepted';
  }

  async function clearPWACache() {
    try {
      if ('serviceWorker' in navigator) {
        var registration = await navigator.serviceWorker.getRegistration();
        if (registration && registration.active) {
          registration.active.postMessage({ type: 'CLEAR_CACHE' });
        }
      }
      if (window.caches && caches.keys) {
        var keys = await caches.keys();
        await Promise.all(keys.map(function (key) { return caches.delete(key); }));
      }
      return true;
    } catch (error) {
      return false;
    }
  }

  function initPWA() {
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' })
        .then(function (registration) { registration.update(); })
        .catch(function (error) {
        console.warn('SW register failed', error);
      });
    }

    var banner = document.getElementById('pwaBanner');
    var text = document.getElementById('pwaBannerText');
    if (!banner) return;

    function hide() { banner.classList.remove('show'); }
    function show() {
      if (isStandalone()) return;
      try {
        if (localStorage.getItem('kd_pwa_dismissed') === '1') return;
      } catch (e) { /* ignore */ }
      banner.classList.add('show');
    }

    window.addEventListener('beforeinstallprompt', function (event) {
      event.preventDefault();
      deferredPrompt = event;
      show();
    });
    window.addEventListener('appinstalled', function () {
      deferredPrompt = null;
      hide();
      try { localStorage.removeItem('kd_pwa_dismissed'); } catch (e) { /* ignore */ }
    });

    document.getElementById('pwaBannerClose').addEventListener('click', function () {
      hide();
      try { localStorage.setItem('kd_pwa_dismissed', '1'); } catch (e) { /* ignore */ }
    });
    document.getElementById('pwaBannerInstall').addEventListener('click', async function () {
      var ok = await installPWA();
      if (ok) hide();
    });

    if (isIOS() && !isStandalone()) {
      if (text) {
        text.textContent = 'Safari: «Поделиться» → «На экран „Домой“»';
      }
      setTimeout(show, 2500);
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    initCookies();
    initPWA();
    document.querySelectorAll('[data-pro-action]').forEach(function (button) {
      button.addEventListener('click', function () {
        run(button.getAttribute('data-pro-action'),
            button.getAttribute('data-user-id'),
            { label: button.getAttribute('data-label') });
      });
    });
    document.querySelectorAll('[data-pro-reveal]').forEach(function (button) {
      button.addEventListener('click', function () {
        revealKey(button.getAttribute('data-pro-reveal'));
      });
    });
  });

  window.KD_PRO = {
    csrf: csrf,
    toast: toast,
    post: post,
    run: run,
    close: close,
    setLanguage: setLanguage,
    revealKey: revealKey
  };

  window.KDPWA = {
    install: installPWA,
    clearCache: clearPWACache,
    isStandalone: isStandalone,
    isIOS: isIOS
  };
})();
