/* ==========================================================================
   Kildear Messenger 2.0 — палитра команд бота, поиск по чату,
   группировка сообщений, кнопка «вниз», горячие клавиши.
   ========================================================================== */
(function () {
  'use strict';

  function ready(fn) {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', fn);
    } else {
      fn();
    }
  }

  function safeToast(message, type) {
    if (typeof window.toast === 'function') {
      try { window.toast(message, type || 'info'); return; } catch (e) { /* ignore */ }
    }
  }

  ready(function () {
    var area = document.getElementById('messagesArea');
    var input = document.getElementById('messageInput');
    var chatMain = document.querySelector('.chat-main');
    if (!area || !input || !chatMain) return;

    /* ── 1. Бот: палитра команд ─────────────────────────────────────── */
    var botMeta = window.KD_BOT || { isBot: false, commands: '[]' };
    var botCommands = [];
    try {
      botCommands = JSON.parse(botMeta.commands || '[]');
      if (!Array.isArray(botCommands)) botCommands = [];
    } catch (e) { botCommands = []; }

    if (!botCommands.length) {
      botCommands = [{ command: 'start', description: 'Запуск бота' },
                     { command: 'help', description: 'Список команд' }];
    }

    function buildPalette() {
      if (document.getElementById('botPalette')) return;
      var palette = document.createElement('div');
      palette.id = 'botPalette';
      palette.className = 'bot-palette';
      palette.innerHTML =
        '<div class="bot-palette-head">' +
        '  <i class="fa-solid fa-terminal"></i>' +
        '  <input id="botPaletteInput" type="text" placeholder="Команда или поиск…" autocomplete="off">' +
        '  <kbd style="font-size:10px;color:var(--text-muted);border:1px solid var(--border);border-radius:5px;padding:1px 5px">Esc</kbd>' +
        '</div>' +
        '<div class="bot-palette-list" id="botPaletteList"></div>';
      var composer = document.getElementById('chatInputArea') || chatMain;
      composer.appendChild(palette);

      palette.addEventListener('click', function (event) {
        if (event.target === palette) closePalette();
      });
      document.getElementById('botPaletteInput').addEventListener('input', function (e) {
        renderCommands(e.target.value);
      });
      document.getElementById('botPaletteInput').addEventListener('keydown', handlePaletteKeys);
    }

    var paletteIndex = 0;
    var filtered = botCommands.slice();

    function renderCommands(query) {
      var q = (query || '').toLowerCase().replace(/^\//, '').trim();
      filtered = botCommands.filter(function (item) {
        if (!q) return true;
        var cmd = String(item.command || '').toLowerCase();
        var desc = String(item.description || '').toLowerCase();
        return cmd.indexOf(q) !== -1 || desc.indexOf(q) !== -1;
      });
      paletteIndex = 0;
      var list = document.getElementById('botPaletteList');
      if (!list) return;
      if (!filtered.length) {
        list.innerHTML = '<div class="bot-palette-empty">Ничего не найдено. ' +
          'Попробуйте /start или /help.</div>';
        return;
      }
      list.innerHTML = filtered.map(function (item, index) {
        return '<button type="button" class="bot-command-item' + (index === 0 ? ' selected' : '') +
          '" data-index="' + index + '">' +
          '<span class="cmd">/' + escape(item.command) + '</span>' +
          '<span class="desc">' + escape(item.description || 'без описания') + '</span>' +
          '<span class="enter">Enter</span>' +
          '</button>';
      }).join('');
      list.querySelectorAll('.bot-command-item').forEach(function (button) {
        button.addEventListener('click', function () {
          chooseCommand(parseInt(button.getAttribute('data-index'), 10), false);
        });
        button.addEventListener('dblclick', function (event) {
          event.preventDefault();
          chooseCommand(parseInt(button.getAttribute('data-index'), 10), true);
        });
      });
    }

    function escape(text) {
      return String(text == null ? '' : text).replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
      });
    }

    function chooseCommand(index, sendNow) {
      var item = filtered[index];
      if (!item) return;
      var command = '/' + item.command;
      input.value = command + ' ';
      input.focus();
      input.dispatchEvent(new Event('input', { bubbles: true }));
      closePalette();
      if (window.KD_PRO) {
        KD_PRO.post('/api/bot/command', {
          username: botMeta.username,
          command: item.command
        }).catch(function () { /* статистика не критична */ });
      }
      if (sendNow) {
        input.value = command;
        if (typeof window.sendMessage === 'function') window.sendMessage();
      }
    }

    function handlePaletteKeys(event) {
      if (event.key === 'Escape') { closePalette(); input.focus(); return; }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        if (!filtered.length) return;
        paletteIndex += (event.key === 'ArrowDown' ? 1 : -1);
        if (paletteIndex < 0) paletteIndex = filtered.length - 1;
        if (paletteIndex >= filtered.length) paletteIndex = 0;
        var list = document.getElementById('botPaletteList');
        list.querySelectorAll('.bot-command-item').forEach(function (el, i) {
          el.classList.toggle('selected', i === paletteIndex);
        });
        var selected = list.querySelector('.bot-command-item.selected');
        if (selected) selected.scrollIntoView({ block: 'nearest' });
        return;
      }
      if (event.key === 'Enter') {
        event.preventDefault();
        chooseCommand(paletteIndex, false);
      }
    }

    function openPalette() {
      if (!botMeta.isBot) return;
      buildPalette();
      var palette = document.getElementById('botPalette');
      var field = document.getElementById('botPaletteInput');
      palette.classList.add('open');
      var btn = document.getElementById('botCmdBtn');
      if (btn) btn.classList.add('active');
      field.value = '';
      renderCommands('');
      setTimeout(function () { field.focus(); }, 30);
    }

    function closePalette() {
      var palette = document.getElementById('botPalette');
      if (palette) palette.classList.remove('open');
      var btn = document.getElementById('botCmdBtn');
      if (btn) btn.classList.remove('active');
    }

    if (botMeta.isBot) {
      var cmdBtn = document.getElementById('botCmdBtn');
      if (cmdBtn) {
        cmdBtn.addEventListener('click', function () {
          var palette = document.getElementById('botPalette');
          if (palette && palette.classList.contains('open')) closePalette();
          else openPalette();
        });
      }
      input.addEventListener('input', function () {
        if (input.value === '/') openPalette();
      });
    }

    /* ── 2. Поиск по чату ────────────────────────────────────────────── */
    var searchBtn = document.getElementById('chatSearchBtn');
    var searchBar = document.getElementById('chatSearchBar');
    var searchInput = document.getElementById('chatSearchInput');
    var searchCount = document.getElementById('chatSearchCount');

    function applySearch() {
      var query = (searchInput.value || '').trim().toLowerCase();
      var hits = 0;
      area.querySelectorAll('.message').forEach(function (message) {
        var text = (message.textContent || '').toLowerCase();
        var match = query.length > 0 && text.indexOf(query) !== -1;
        message.classList.toggle('search-hit', match);
        if (match) hits++;
      });
      if (searchCount) {
        searchCount.textContent = query ? (hits + ' найдено') : '';
      }
      var first = area.querySelector('.message.search-hit');
      if (first && query) first.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }

    function toggleSearch(force) {
      if (!searchBar) return;
      var open = typeof force === 'boolean' ? force : !searchBar.classList.contains('open');
      searchBar.classList.toggle('open', open);
      if (searchBtn) searchBtn.classList.toggle('active', open);
      if (open) {
        setTimeout(function () { searchInput.focus(); }, 30);
      } else {
        searchInput.value = '';
        applySearch();
      }
    }

    if (searchBtn && searchBar) {
      searchBtn.addEventListener('click', function () { toggleSearch(); });
      searchInput.addEventListener('input', applySearch);
      searchInput.addEventListener('keydown', function (event) {
        if (event.key === 'Escape') toggleSearch(false);
      });
    }
    window.toggleSearchBar = toggleSearch;

    /* ── 3. Кнопка «вниз» + счётчик ──────────────────────────────────── */
    var scrollBtn = document.getElementById('scrollBottomBtn');
    var pending = 0;

    function nearBottom() {
      return area.scrollTop + area.clientHeight >= area.scrollHeight - 160;
    }

    function updateScrollButton() {
      if (!scrollBtn) return;
      var show = !nearBottom();
      scrollBtn.classList.toggle('show', show);
      var badge = scrollBtn.querySelector('.badge');
      if (badge) {
        badge.textContent = pending > 0 ? pending : '';
        badge.style.display = pending > 0 ? 'flex' : 'none';
      }
    }

    if (scrollBtn) {
      scrollBtn.addEventListener('click', function () {
        area.scrollTo({ top: area.scrollHeight, behavior: 'smooth' });
        pending = 0;
        updateScrollButton();
      });
    }

    area.addEventListener('scroll', updateScrollButton, { passive: true });

    /* ── 4. Группировка, копирование, счётчик ───────────────────────── */
    function decorate(message) {
      if (message.closest('.date-separator')) return;
      var previous = message.previousElementSibling;
      while (previous && !previous.classList.contains('message')) {
        if (previous.classList.contains('date-separator')) break;
        previous = previous.previousElementSibling;
      }
      if (previous && previous.classList.contains('message') &&
          previous.getAttribute('data-owner') === message.getAttribute('data-owner')) {
        message.classList.add('same-author');
      }
      if (!message.querySelector('.copy-action')) {
        var actions = message.querySelector('.message-actions');
        if (actions) {
          var copy = document.createElement('button');
          copy.className = 'message-action-btn copy-action';
          copy.title = 'Копировать';
          copy.innerHTML = '<i class="fa-regular fa-copy"></i>';
          copy.addEventListener('click', function (event) {
            event.stopPropagation();
            var bubble = message.querySelector('.message-bubble');
            var clone = bubble.cloneNode(true);
            clone.querySelectorAll('.message-time, .message-reactions, .message-actions')
              .forEach(function (node) { node.remove(); });
            var text = (clone.textContent || '').trim();
            if (navigator.clipboard && navigator.clipboard.writeText) {
              navigator.clipboard.writeText(text).then(function () {
                safeToast('Скопировано', 'success');
              });
            } else {
              var helper = document.createElement('textarea');
              helper.value = text;
              document.body.appendChild(helper);
              helper.select();
              document.execCommand('copy');
              helper.remove();
              safeToast('Скопировано', 'success');
            }
          });
          actions.insertBefore(copy, actions.firstChild);
        }
      }
    }

    var observer = new MutationObserver(function (mutations) {
      mutations.forEach(function (mutation) {
        mutation.addedNodes.forEach(function (node) {
          if (!(node instanceof HTMLElement)) return;
          if (node.classList && node.classList.contains('message')) {
            decorate(node);
            if (!nearBottom()) {
              pending++;
              updateScrollButton();
            }
          } else if (node.classList && node.classList.contains('date-separator')) {
            // разделитель — не сообщение
          }
        });
      });
    });
    observer.observe(area, { childList: true });

    area.querySelectorAll('.message').forEach(decorate);
    updateScrollButton();
    area.addEventListener('scroll', function () {
      if (nearBottom()) { pending = 0; updateScrollButton(); }
    }, { passive: true });

    /* ── 5. Индикатор шифрования в шапке ────────────────────────────── */
    function updateEncryptionChip() {
      var info = document.querySelector('.chat-info');
      if (!info) return;
      var chip = document.getElementById('encChip');
      if (!chip) {
        chip = document.createElement('span');
        chip.id = 'encChip';
        chip.className = 'enc-chip off';
        info.appendChild(chip);
      }
      var ready = window.KDCrypto && KDCrypto.isReady && KDCrypto.isReady();
      chip.className = 'enc-chip' + (ready ? '' : ' off');
      chip.innerHTML = ready
        ? '<i class="fa-solid fa-lock"></i> E2E'
        : '<i class="fa-solid fa-lock-open"></i> нет ключа';
      chip.title = ready
        ? 'Сквозное шифрование включено на этом устройстве'
        : 'Ключ не разблокирован — сообщения отправляются без E2E';
    }
    updateEncryptionChip();
    setInterval(updateEncryptionChip, 2500);

    /* ── 6. Горячие клавиши ─────────────────────────────────────────── */
    document.addEventListener('keydown', function (event) {
      var tag = (document.activeElement && document.activeElement.tagName) || '';
      var typing = tag === 'INPUT' || tag === 'TEXTAREA';
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'f' && !typing) {
        event.preventDefault();
        toggleSearch(true);
      }
      if ((event.ctrlKey || event.metaKey) && event.key === '/') {
        event.preventDefault();
        if (botMeta.isBot) openPalette();
      }
      if (event.key === 'Escape') {
        closePalette();
        if (searchBar && searchBar.classList.contains('open')) toggleSearch(false);
        var emoji = document.getElementById('emojiPicker');
        var stickers = document.getElementById('stickerPicker');
        if (emoji) emoji.classList.remove('open');
        if (stickers) stickers.classList.remove('open');
      }
    });

    /* ── 7. Подсказка при первом открытии бота ──────────────────────── */
    if (botMeta.isBot) {
      try {
        var key = 'kd_bot_hint_' + (botMeta.username || '');
        if (!localStorage.getItem(key)) {
          localStorage.setItem(key, '1');
          setTimeout(function () {
            safeToast('Нажмите «/» слева от поля ввода — откроется палитра команд', 'info');
          }, 1400);
        }
      } catch (e) { /* ignore */ }
    }
  });
})();
