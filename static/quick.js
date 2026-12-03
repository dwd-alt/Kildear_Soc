/* Kildear Quick Palette — Ctrl+K / ⌘K.
 * Ищет по статическим действиям и через /api/quick-search:
 * люди, группы, каналы, посты.
 */
(function () {
  'use strict';

  var overlay = document.getElementById('qpOverlay');
  if (!overlay) return;

  var dialog = overlay.querySelector('.qp-dialog');
  var input = document.getElementById('qpInput');
  var results = document.getElementById('qpResults');
  var commands = Array.isArray(window.QP_COMMANDS) ? window.QP_COMMANDS : [];
  var remote = [];
  var remoteQuery = '';
  var controller = null;
  var timer = null;
  var flat = [];
  var active = -1;
  var lastFocus = null;

  var LABELS = {
    action: 'Действия',
    user: 'Люди',
    group: 'Группы',
    channel: 'Каналы',
    post: 'Посты'
  };
  var ORDER = ['action', 'user', 'group', 'channel', 'post'];

  function normal(value) {
    return String(value || '').toLowerCase().replace(/ё/g, 'е').trim();
  }

  function matches(item, query) {
    if (!query) return true;
    return normal([item.title, item.subtitle, item.keywords].join(' ')).indexOf(query) !== -1;
  }

  function makeButton(item, index) {
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'qp-item';
    button.setAttribute('role', 'option');
    button.dataset.index = String(index);

    var icon = document.createElement('span');
    icon.className = 'qp-item-icon';
    var glyph = document.createElement('i');
    glyph.className = 'fa-solid ' + (item.icon || 'fa-arrow-right');
    icon.appendChild(glyph);

    var text = document.createElement('span');
    text.className = 'qp-item-text';
    var title = document.createElement('span');
    title.className = 'qp-item-title';
    title.textContent = item.title || '';
    text.appendChild(title);
    if (item.subtitle) {
      var subtitle = document.createElement('span');
      subtitle.className = 'qp-item-sub';
      subtitle.textContent = item.subtitle;
      text.appendChild(subtitle);
    }

    button.appendChild(icon);
    button.appendChild(text);

    if (item.badge) {
      var badge = document.createElement('span');
      badge.className = 'qp-item-badge';
      badge.textContent = item.badge;
      button.appendChild(badge);
    }

    button.addEventListener('mousemove', function () { setActive(index); });
    button.addEventListener('click', function () { go(item.url); });
    return button;
  }

  function render(query) {
    var q = normal(query);
    var list = commands.filter(function (item) { return matches(item, q); });
    if (remoteQuery && q === remoteQuery) {
      list = list.concat(remote.filter(function (item) { return matches(item, q); }));
    }

    results.innerHTML = '';
    flat = [];
    active = -1;

    if (!list.length) {
      var empty = document.createElement('div');
      empty.className = 'qp-empty';
      empty.textContent = q
        ? 'Ничего не найдено. Попробуйте другое имя или действие.'
        : 'Начните вводить: имя, группу, канал, пост или действие.';
      results.appendChild(empty);
      return;
    }

    var grouped = {};
    list.forEach(function (item) {
      var type = item.type || 'action';
      (grouped[type] = grouped[type] || []).push(item);
    });

    ORDER.forEach(function (type) {
      if (!grouped[type] || !grouped[type].length) return;
      var heading = document.createElement('div');
      heading.className = 'qp-section';
      heading.textContent = LABELS[type] || type;
      results.appendChild(heading);
      grouped[type].forEach(function (item) {
        var index = flat.length;
        flat.push(item);
        results.appendChild(makeButton(item, index));
      });
    });

    setActive(0);
  }

  function setActive(index) {
    if (!flat.length) return;
    if (index < 0) index = 0;
    if (index >= flat.length) index = flat.length - 1;
    active = index;
    var nodes = results.querySelectorAll('.qp-item');
    for (var i = 0; i < nodes.length; i++) {
      var selected = i === index;
      nodes[i].classList.toggle('active', selected);
      nodes[i].setAttribute('aria-selected', selected ? 'true' : 'false');
    }
    if (nodes[index] && nodes[index].scrollIntoView) {
      nodes[index].scrollIntoView({ block: 'nearest' });
    }
  }

  function fetchRemote(query) {
    if (query.length < 2) {
      remote = [];
      remoteQuery = '';
      render(input.value);
      return;
    }
    if (controller) controller.abort();
    controller = new AbortController();
    var requested = query;
    fetch('/api/quick-search?q=' + encodeURIComponent(query), {
      method: 'GET',
      headers: { 'Accept': 'application/json' },
      credentials: 'same-origin',
      signal: controller.signal
    }).then(function (response) {
      return response.ok ? response.json() : null;
    }).then(function (data) {
      if (!data || !data.ok) return;
      if (normal(input.value) !== requested) return;
      remote = data.results || [];
      remoteQuery = requested;
      render(input.value);
    }).catch(function () { /* отмена или офлайн */ });
  }

  function onInput() {
    var q = normal(input.value);
    if (remoteQuery && q !== remoteQuery) {
      remote = [];
      remoteQuery = '';
    }
    render(input.value);
    clearTimeout(timer);
    if (q.length < 2) return;
    timer = setTimeout(function () { fetchRemote(q); }, 160);
  }

  function open() {
    if (overlay.classList.contains('open')) return;
    lastFocus = document.activeElement;
    overlay.classList.add('open');
    overlay.setAttribute('aria-hidden', 'false');
    document.body.classList.add('qp-open');
    input.value = '';
    remote = [];
    remoteQuery = '';
    render('');
    setTimeout(function () { input.focus(); }, 30);
  }

  function close() {
    if (!overlay.classList.contains('open')) return;
    overlay.classList.remove('open');
    overlay.setAttribute('aria-hidden', 'true');
    document.body.classList.remove('qp-open');
    if (lastFocus && lastFocus.focus) {
      try { lastFocus.focus(); } catch (error) { /* ignore */ }
    }
  }

  function go(url) {
    if (!url) return;
    close();
    window.location.assign(url);
  }

  input.addEventListener('input', onInput);

  overlay.addEventListener('click', function (event) {
    if (event.target === overlay) close();
  });

  Array.prototype.forEach.call(document.querySelectorAll('[data-qp-open]'), function (button) {
    button.addEventListener('click', function (event) {
      event.preventDefault();
      open();
    });
  });

  document.addEventListener('keydown', function (event) {
    var isOpen = overlay.classList.contains('open');
    if ((event.ctrlKey || event.metaKey) &&
        (event.code === 'KeyK' || event.key === 'k' || event.key === 'K')) {
      event.preventDefault();
      if (isOpen) close(); else open();
      return;
    }
    if (!isOpen) return;

    if (event.key === 'Escape') {
      event.preventDefault();
      close();
    } else if (event.key === 'ArrowDown') {
      event.preventDefault();
      setActive(active + 1);
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActive(active - 1);
    } else if (event.key === 'Enter') {
      if (active >= 0 && flat[active]) {
        event.preventDefault();
        go(flat[active].url);
      }
    }
  });

  if (dialog) {
    dialog.addEventListener('keydown', function (event) {
      if (event.key !== 'Tab') return;
      var focusable = dialog.querySelectorAll('input, button');
      if (!focusable.length) return;
      var first = focusable[0];
      var last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });
  }
})();
