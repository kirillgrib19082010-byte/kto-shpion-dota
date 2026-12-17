/* Кто шпион? Dota 2 edition — клиент без зависимостей.
   Всё приходит с локального сервера по JSON API, имена игроков и темы
   экранируются перед вставкой в HTML. */

(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var appEl = $('app');

  var SESSION_KEY = 'spyDotaSession_v1';
  var NAME_KEY = 'spyDotaName_v1';
  var POLL_MS = 850;

  var state = {
    info: null,
    session: null,
    room: null,
    deadline: 0,
    lastKey: '',
    phaseKey: '',
    scrollNext: false,
    pollTimer: null,
    polling: false,
    acting: false,
    busy: false,
    offline: false,
    toastTimer: null
  };

  // ------------------------------------------------------------------ //
  //  Утилиты                                                            //
  // ------------------------------------------------------------------ //

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  }

  function playerById(s, id) {
    if (!s || !Array.isArray(s.players)) return null;
    for (var i = 0; i < s.players.length; i++) {
      if (s.players[i].id === id) return s.players[i];
    }
    return null;
  }

  function playerName(s, id) {
    var p = playerById(s, id);
    return p ? p.name : '—';
  }

  function initial(name) {
    var t = String(name || '?').trim();
    return t ? t.charAt(0).toUpperCase() : '?';
  }

  function avatarClass(id) {
    var str = String(id || '');
    var h = 0;
    for (var i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) >>> 0;
    return 'av-' + (h % 6);
  }

  function storeGet(key) {
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }
  function storeSet(key, val) {
    try { localStorage.setItem(key, val); } catch (e) { /* приватный режим */ }
  }
  function storeDel(key) {
    try { localStorage.removeItem(key); } catch (e) { /* приватный режим */ }
  }

  function loadSession() {
    var raw = storeGet(SESSION_KEY);
    if (!raw) return null;
    try {
      var s = JSON.parse(raw);
      if (s && typeof s.code === 'string' && typeof s.player_id === 'string' && typeof s.token === 'string') {
        return { code: s.code, player_id: s.player_id, token: s.token };
      }
    } catch (e) { /* битые данные */ }
    return null;
  }
  function saveSession(s) { storeSet(SESSION_KEY, JSON.stringify(s)); }
  function clearSession() { storeDel(SESSION_KEY); }

  function toast(msg, type) {
    var el = $('toast');
    if (!el) return;
    el.textContent = msg || '';
    el.className = 'toast show' + (type ? ' ' + type : '');
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(function () {
      el.className = 'toast' + (type ? ' ' + type : '');
    }, 3200);
  }

  function setOffline(flag) {
    state.offline = !!flag;
    var bar = $('offline-bar');
    if (!bar) return;
    if (flag) bar.classList.remove('hidden');
    else bar.classList.add('hidden');
  }

  // ------------------------------------------------------------------ //
  //  Сеть                                                               //
  // ------------------------------------------------------------------ //

  function api(method, path, body) {
    var opts = { method: method, headers: { 'Accept': 'application/json' } };
    if (body !== undefined && body !== null) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    var ctrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function () { ctrl.abort(); }, 8000) : null;
    if (ctrl) opts.signal = ctrl.signal;
    return fetch(path, opts).then(function (res) {
      if (timer) clearTimeout(timer);
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok || data.ok === false) {
          var e = new Error(data.error || ('Ошибка сервера (' + res.status + ')'));
          e.code = data.code || 'http_error';
          e.status = res.status;
          throw e;
        }
        return data;
      });
    }, function () {
      if (timer) clearTimeout(timer);
      var e = new Error('Нет связи с сервером');
      e.code = 'network';
      e.network = true;
      throw e;
    });
  }

  function schedulePoll(ms) {
    clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(poll, ms);
  }

  function startPolling() {
    schedulePoll(500);
  }

  function poll() {
    var s = state.session;
    if (!s) return;
    if (state.polling) { schedulePoll(400); return; }
    state.polling = true;
    var q = '/api/state?code=' + encodeURIComponent(s.code) +
      '&player=' + encodeURIComponent(s.player_id) +
      '&token=' + encodeURIComponent(s.token);
    api('GET', q).then(function (res) {
      state.polling = false;
      if (state.session !== s) return;
      setOffline(false);
      applyState(res.state);
      schedulePoll(POLL_MS);
    }, function (err) {
      state.polling = false;
      if (state.session !== s) return;
      if (err.code === 'session_lost' || err.code === 'room_not_found' || err.code === 'bad_request') {
        handleSessionLost(err.message, s.code);
        return;
      }
      setOffline(true);
      schedulePoll(1800);
    });
  }

  function stateKey(st) {
    return JSON.stringify(st, function (k, v) {
      if (k === 'phase_remaining_ms' || k === 'server_now') return undefined;
      return v;
    });
  }

  function applyState(st) {
    if (!st) return;
    if (!state.session || st.code !== state.session.code) return;
    state.room = st;
    state.deadline = st.phase_remaining_ms == null ? 0 : Date.now() + st.phase_remaining_ms;
    var phaseKey = st.code + ':' + st.phase + ':' + st.round_number;
    if (phaseKey !== state.phaseKey) {
      state.phaseKey = phaseKey;
      state.scrollNext = true;
    }
    var key = stateKey(st);
    if (key !== state.lastKey) {
      state.lastKey = key;
      render();
      if (state.scrollNext) {
        state.scrollNext = false;
        try { window.scrollTo(0, 0); } catch (e) { /* старый браузер */ }
      }
    }
    tickTimer();
  }

  function handleSessionLost(message, code) {
    clearTimeout(state.pollTimer);
    clearSession();
    state.session = null;
    state.room = null;
    state.lastKey = '';
    state.phaseKey = '';
    setOffline(false);
    renderHome(code || '', storeGet(NAME_KEY) || '');
    try { history.replaceState(null, '', '/'); } catch (e) { /* ignore */ }
    toast(message || 'Сессия потеряна — зайди в комнату заново.', 'err');
  }

  function goHome(message) {
    clearTimeout(state.pollTimer);
    clearSession();
    state.session = null;
    state.room = null;
    state.lastKey = '';
    state.phaseKey = '';
    state.acting = false;
    setOffline(false);
    renderHome('', storeGet(NAME_KEY) || '');
    try { history.replaceState(null, '', '/'); } catch (e) { /* ignore */ }
    if (message) toast(message, 'ok');
  }

  // ------------------------------------------------------------------ //
  //  Действия                                                           //
  // ------------------------------------------------------------------ //

  function setFormError(prefix, msg) {
    var el = $(prefix + '-err');
    if (el) el.textContent = msg || '';
  }

  function submitAuth(path, body, prefix, formEl) {
    if (state.busy) return;
    state.busy = true;
    var btn = formEl ? formEl.querySelector('button[type="submit"]') : null;
    if (btn) btn.disabled = true;
    setFormError(prefix, '');
    api('POST', path, body).then(function (res) {
      state.busy = false;
      if (btn) btn.disabled = false;
      state.session = { code: res.code, player_id: res.player_id, token: res.token };
      saveSession(state.session);
      if (typeof body.name === 'string' && body.name.trim()) storeSet(NAME_KEY, body.name.trim());
      applyState(res.state);
      try { history.replaceState(null, '', '/?room=' + encodeURIComponent(res.code)); } catch (e) { /* ignore */ }
      startPolling();
    }, function (err) {
      state.busy = false;
      if (btn) btn.disabled = false;
      setFormError(prefix, err.message);
      if (err.network) setOffline(true);
    });
  }

  function postAction(path, body) {
    var s = state.session;
    if (!s || state.acting) return;
    state.acting = true;
    var payload = { code: s.code, player_id: s.player_id, token: s.token };
    if (body) {
      for (var k in body) {
        if (Object.prototype.hasOwnProperty.call(body, k)) payload[k] = body[k];
      }
    }
    api('POST', path, payload).then(function (res) {
      state.acting = false;
      if (state.session !== s) return;
      setOffline(false);
      if (res.state) applyState(res.state);
      schedulePoll(400);
    }, function (err) {
      state.acting = false;
      if (state.session !== s) return;
      if (err.code === 'session_lost' || err.code === 'room_not_found') {
        handleSessionLost(err.message, s.code);
        return;
      }
      if (err.network) setOffline(true);
      toast(err.message, 'err');
      schedulePoll(500);
    });
  }

  function submitLeave() {
    var s = state.session;
    if (!s) { goHome(); return; }
    api('POST', '/api/leave', { code: s.code, player_id: s.player_id, token: s.token }).then(function () {
      goHome('Ты вышел из комнаты.');
    }, function (err) {
      if (err.code === 'session_lost' || err.code === 'room_not_found') {
        handleSessionLost(err.message, '');
      } else if (err.network) {
        setOffline(true);
        toast(err.message, 'err');
      } else {
        goHome(err.message);
      }
    });
  }

  function shareBase() {
    var host = location.hostname;
    if (host !== '127.0.0.1' && host !== 'localhost') return location.origin;
    if (state.info && Array.isArray(state.info.lan_urls) && state.info.lan_urls.length) {
      return state.info.lan_urls[0];
    }
    return location.origin;
  }

  function shareUrl() {
    if (!state.room) return '';
    return shareBase() + '/?room=' + encodeURIComponent(state.room.code);
  }

  function copyText(text, okMsg) {
    function fallback() {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      if (ok) toast(okMsg, 'ok');
      else toast('Не получилось скопировать — выдели ссылку вручную.', 'err');
    }
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(function () { toast(okMsg, 'ok'); }, fallback);
    } else {
      fallback();
    }
  }

  function setOfflineBar() {
    var bar = $('offline-bar');
    if (bar) bar.classList.toggle('hidden', !state.offline);
  }

  // ------------------------------------------------------------------ //
  //  Модальные окна                                                     //
  // ------------------------------------------------------------------ //

  function openModal(title, html) {
    $('modal-title').textContent = title;
    $('modal-body').innerHTML = html;
    $('modal').classList.remove('hidden');
  }

  function closeModal() {
    $('modal').classList.add('hidden');
  }

  function rulesHtml() {
    var total = state.info && state.info.themes_total != null ? state.info.themes_total : 208;
    return '' +
      '<p><b>Один шпион против всех.</b> Все мирные получают одну тему из колоды Dota 2 — название и описание. Шпион знает только, что он шпион, и должен вычислить тему по вашим ответам. Полного списка тем не видит никто: тема раскрывается только в конце раунда.</p>' +
      '<ol>' +
      '<li><b>Обсуждение.</b> Игроки по очереди задают вопросы любому участнику. Первый спрашивающий выбирается случайно — шпион тоже может им оказаться, но чуть реже мирных. Отвечать нужно коротко и так, чтобы свои поняли, а шпион — нет.</li>' +
      '<li><b>Голосование.</b> Когда время вышло или хост нажал кнопку, все голосуют, кто шпион. Можно голосовать только за других.</li>' +
      '<li><b>Шпиона поймали.</b> Если больше всех голосов получил шпион, у него есть 60 секунд, чтобы вслепую назвать тему — попытка одна. Мирные сразу видят настоящую тему и догадку шпиона, а затем каждый мирный голосует: «Угадал» или «Не угадал».</li>' +
      '<li><b>Мирные решают.</b> Шпион побеждает, только если строго больше половины мирных сказали «Угадал» — тогда ему +2 очка. Если большинство сказало «Не угадал», голоса разделились, кто-то не успел за 60 секунд или шпион не назвал тему — побеждают мирные.</li>' +
      '<li><b>Шпион ушёл от ответа.</b> Если обвинили мирного, голоса разделились или никто не голосовал — побеждает шпион.</li>' +
      '</ol>' +
      '<p><b>Очки.</b> Шпион получает <b>+2</b> за победу, каждый мирный — <b>+1</b> за победу мирных. Очки копятся в комнате от раунда к раунду.</p>' +
      '<p><b>Темы не повторяются.</b> Выпавшая тема помечается использованной и больше не появляется — ни в этой комнате, ни в новой. В колоде тем: <b>' + esc(total) + '</b> — только герои и предметы Dota 2.</p>' +
      '<p><b>Совет.</b> Не называй тему прямо — иначе шпион сразу всё поймёт. Лучше спроси что-то, что поймёт только тот, кто знает тему.</p>';
  }

  function handleAction(action, data, formEl) {
    data = data || {};
    switch (action) {
      case 'reload-info':
        boot();
        break;
      case 'open-rules':
        openModal('Правила игры', rulesHtml());
        break;
      case 'create': {
        var nameInput = $('home-name');
        var name = nameInput ? nameInput.value : '';
        if (!name.trim()) {
          setFormError('create', 'Введи имя игрока.');
          if (nameInput) nameInput.focus();
          return;
        }
        submitAuth('/api/create', { name: name }, 'create', formEl);
        break;
      }
      case 'join': {
        var codeInput = $('join-code');
        var joinNameInput = $('join-name');
        var code = codeInput ? String(codeInput.value || '').trim().toUpperCase() : '';
        var joinName = joinNameInput ? joinNameInput.value : '';
        if (code.length !== 4) {
          setFormError('join', 'Код комнаты — 4 символа, например ABCD.');
          if (codeInput) codeInput.focus();
          return;
        }
        if (!joinName.trim()) {
          setFormError('join', 'Введи имя игрока.');
          if (joinNameInput) joinNameInput.focus();
          return;
        }
        submitAuth('/api/join', { room: code, name: joinName }, 'join', formEl);
        break;
      }
      case 'copy-link':
        copyText(shareUrl(), 'Ссылка скопирована — отправляй друзьям!');
        break;
      case 'leave':
        if (window.confirm('Точно выйти из комнаты?')) submitLeave();
        break;
      case 'settings':
        postAction('/api/settings', { round_seconds: Number(data.seconds) });
        break;
      case 'start':
        postAction('/api/start', null);
        break;
      case 'turn':
        postAction('/api/turn', null);
        break;
      case 'vote-start':
        postAction('/api/vote-start', null);
        break;
      case 'vote':
        if (data.id) postAction('/api/vote', { target_id: data.id });
        break;
      case 'vote-finish':
        postAction('/api/vote-finish', null);
        break;
      case 'guess-submit': {
        var guessInput = $('guess-input');
        var guessText = guessInput ? String(guessInput.value || '').trim() : '';
        if (!guessText) {
          setFormError('guess', 'Введи название темы.');
          if (guessInput) guessInput.focus();
          return;
        }
        setFormError('guess', '');
        postAction('/api/guess', { guess: guessText }, formEl);
        break;
      }
      case 'judge':
        postAction('/api/judge', { correct: data.correct === 'yes' });
        break;
      case 'to-lobby':
        postAction('/api/to-lobby', null);
        break;
      default:
        break;
    }
  }

  // ------------------------------------------------------------------ //
  //  Общие куски разметки                                               //
  // ------------------------------------------------------------------ //

  function playersListHtml(room, opts) {
    opts = opts || {};
    var youId = room.you.id;
    var askerId = room.turn ? room.turn.asker_id : null;
    var votedMap = {};
    (opts.votedIds || room.voted_ids || []).forEach(function (id) { votedMap[id] = true; });
    var html = '<ul class="player-list">';
    room.players.forEach(function (p) {
      var cls = 'player-item';
      if (p.id === youId) cls += ' is-you';
      if (opts.highlightAsker && p.id === askerId) cls += ' is-asker';
      html += '<li class="' + cls + '">';
      html += '<span class="avatar ' + avatarClass(p.id) + '">' + esc(initial(p.name)) + '</span>';
      html += '<div class="player-info"><div class="player-name">' + esc(p.name);
      if (p.is_host) html += '<span class="host-tag">Хост</span>';
      if (p.id === youId) html += '<span class="you-tag">Ты</span>';
      if (opts.highlightAsker && p.id === askerId) html += '<span class="asker-mark">спрашивает</span>';
      html += '</div>';
      if (opts.subHtml) html += '<div class="player-sub">' + opts.subHtml(p) + '</div>';
      html += '</div>';
      if (opts.showVoted && votedMap[p.id]) html += '<span class="voted-mark" title="Уже проголосовал">✓</span>';
      html += '<span class="score-badge"><span class="star">★</span>' + esc(p.score) + '</span>';
      html += '</li>';
    });
    html += '</ul>';
    return html;
  }

  function gameHead(room, label, pillClass) {
    var html = '<div class="game-head">';
    html += '<span class="round-badge">Раунд <b>' + esc(room.round_number) + '</b></span>';
    html += '<span class="phase-pill ' + (pillClass || '') + '">' + esc(label) + '</span>';
    html += '<div class="game-head-right"><button type="button" class="btn ghost small" data-action="leave">Выйти</button></div>';
    html += '</div>';
    return html;
  }

  function miniRoleHtml(room) {
    var you = room.you;
    if (you.role === 'spy') {
      return '<div class="mini-role spy"><span>Ты <b>шпион</b>.</span><span>Темы ты не знаешь — вычисляй её по ответам.</span></div>';
    }
    var theme = you.theme || { name: '—' };
    return '<div class="mini-role civilian"><span>Ты <b>мирный</b>.</span><span>Твоя тема: <b>' + esc(theme.name) + '</b>.</span></div>';
  }

  // ------------------------------------------------------------------ //
  //  Главный экран                                                      //
  // ------------------------------------------------------------------ //

  function renderHome(prefillCode, prefillName) {
    prefillCode = String(prefillCode || '').toUpperCase().replace(/[^A-Z]/g, '').slice(0, 4);
    prefillName = prefillName || '';
    var info = state.info || {};
    var themeTotal = info.themes_total != null ? info.themes_total : 208;
    var themesLeft = info.themes_left != null ? info.themes_left : themeTotal;
    var html = '';
    html += '<section class="hero">';
    html += '<span class="hero-eyebrow eyebrow">Вечеринка для компании · телефон или ПК</span>';
    html += '<h1 class="hero-title">Кто шпион? <span class="text-radiant">Dota 2</span> <span class="text-dire">edition</span></h1>';
    html += '<p class="hero-lead">Все мирные получают одну тему из Dota 2, а один из вас — шпион, который не знает тему и пытается её вычислить. Обсуждайте, задавайте вопросы и поймайте шпиона, пока он не угадал, о чём речь.</p>';
    html += '</section>';

    if (themesLeft <= 0) {
      html += '<div class="notice home-notice">Все ' + esc(themeTotal) + ' тем из колоды уже сыграны. Добавьте новые темы в колоду, чтобы продолжить игру.</div>';
    }

    html += '<div class="home-grid">';
    html += '<form class="card home-card" data-action="create" novalidate autocomplete="off">';
    html += '<div><div class="eyebrow">Новая игра</div><h2>Создать комнату</h2></div>';
    html += '<div class="field"><label for="home-name">Твоё имя</label><input class="input" id="home-name" name="name" maxlength="18" placeholder="Например, Invoker" value="' + esc(prefillName) + '" autocomplete="off" autocapitalize="words"></div>';
    html += '<button type="submit" class="btn primary big wide">Создать комнату</button>';
    html += '<p class="hint error" id="create-err"></p>';
    html += '<p class="hint">Ты станешь хостом: сможешь менять длительность раунда, начинать голосование и запускать следующий раунд. В колоде ' + esc(themeTotal) + ' тем Dota 2, осталось ' + esc(themesLeft) + '.</p>';
    html += '</form>';

    html += '<form class="card home-card" data-action="join" novalidate autocomplete="off">';
    html += '<div><div class="eyebrow">Присоединиться</div><h2>Войти по коду</h2></div>';
    html += '<div class="field"><label for="join-code">Код комнаты</label><input class="input code-input" id="join-code" name="code" maxlength="4" placeholder="ABCD" value="' + esc(prefillCode) + '" autocapitalize="characters" autocomplete="off" spellcheck="false"></div>';
    html += '<div class="field"><label for="join-name">Твоё имя</label><input class="input" id="join-name" name="name" maxlength="18" placeholder="Например, Pudge" value="' + esc(prefillName) + '" autocomplete="off" autocapitalize="words"></div>';
    html += '<button type="submit" class="btn secondary big wide">Войти в комнату</button>';
    html += '<p class="hint error" id="join-err"></p>';
    html += '<p class="hint">Код и ссылку показывает хост. Открывай игру на телефоне или компьютере — по общей ссылке или в одной Wi-Fi сети.</p>';
    html += '</form>';
    html += '</div>';

    html += '<div class="home-steps">';
    html += '<div class="step-card"><span class="step-num">1</span><div><b>Создай комнату</b><p>Хост открывает игру на компьютере и получает код из 4 букв.</p></div></div>';
    html += '<div class="step-card"><span class="step-num">2</span><div><b>Позови друзей</b><p>Друзья открывают ссылку или вводят код на телефонах — в той же Wi-Fi сети или по общей ссылке.</p></div></div>';
    html += '<div class="step-card"><span class="step-num">3</span><div><b>Играйте</b><p>От 3 до 12 игроков. Раунды по 3–8 минут, очки: шпион +2, мирные +1. Темы не повторяются.</p></div></div>';
    html += '</div>';

    appEl.innerHTML = html;
  }

  function renderLoadError() {
    appEl.innerHTML = '<section class="card center-card">' +
      '<h2>Сервер не отвечает</h2>' +
      '<p class="hint">Не получилось загрузить данные игры. Проверь, что окно сервера открыто, и попробуй ещё раз.</p>' +
      '<p><button type="button" class="btn primary" data-action="reload-info">Повторить</button></p>' +
      '</section>';
  }

  // ------------------------------------------------------------------ //
  //  Лобби                                                              //
  // ------------------------------------------------------------------ //

  function renderLobby(room) {
    var isHost = room.you.is_host;
    var joinUrl = shareUrl();
    var hasLan = !!(state.info && state.info.lan_urls && state.info.lan_urls.length);
    var onLocalhost = location.hostname === '127.0.0.1' || location.hostname === 'localhost';
    var themesLeft = room.themes_left != null ? room.themes_left : 0;
    var themesTotal = room.themes_total || 0;
    var noThemes = themesLeft <= 0;
    var lanHint;
    if (!hasLan && onLocalhost) {
      lanHint = 'Не вижу Wi-Fi сети на этом компьютере. Подключи его к Wi-Fi, чтобы друзья могли зайти с телефонов, или открой игру с телефонов по адресу компьютера.';
    } else {
      lanHint = 'Открой эту ссылку на телефоне или компьютере — или продиктуй код комнаты.';
    }

    var html = '';
    html += '<section class="card room-head">';
    html += '<div><div class="eyebrow">Комната</div><div class="room-code">' + esc(room.code) + '</div><div class="hint">Продиктуй код друзьям</div></div>';
    html += '<div class="share-box"><span class="field-label">Ссылка для друзей</span>';
    html += '<div class="share-link"><span class="share-url" id="share-url">' + esc(joinUrl) + '</span><button type="button" class="btn secondary small" data-action="copy-link">Скопировать</button></div>';
    html += '<p class="hint">' + esc(lanHint) + '</p></div>';
    html += '</section>';

    if (room.notice) html += '<div class="notice">' + esc(room.notice) + '</div>';
    if (noThemes) {
      html += '<div class="notice">Темы закончились: все ' + esc(themesTotal) + ' тем из колоды уже сыграны. Добавьте новые темы в колоду, чтобы продолжить.</div>';
    }

    html += '<div class="room-grid">';

    html += '<section class="card">';
    html += '<div class="card-head"><h2>Игроки <span class="count">' + room.players.length + ' / ' + room.max_players + '</span></h2></div>';
    html += playersListHtml(room, {});
    if (room.players.length < room.min_players) {
      html += '<p class="hint">Нужно минимум ' + esc(room.min_players) + ' игрока. Позови ещё ' + esc(room.min_players - room.players.length) + '!</p>';
    } else {
      html += '<p class="hint">Народу хватает — можно начинать!</p>';
    }
    html += '</section>';

    html += '<section class="card lobby-card">';
    html += '<div><div class="field-label">Длительность обсуждения</div><div class="seg">';
    (room.settings.round_choices || []).forEach(function (sec) {
      var label = sec === 180 ? '3 минуты' : sec === 300 ? '5 минут' : '8 минут';
      var active = sec === room.settings.round_seconds ? ' active' : '';
      html += '<button type="button" class="seg-btn' + active + '" data-action="settings" data-seconds="' + esc(sec) + '"' + (isHost ? '' : ' disabled') + '>' + label + '</button>';
    });
    html += '</div>';
    if (!isHost) html += '<p class="hint">Длительность раунда меняет хост комнаты.</p>';
    html += '</div>';

    if (isHost) {
      var enoughPlayers = room.players.length >= room.min_players;
      var canStart = enoughPlayers && !noThemes;
      html += '<button type="button" class="btn primary big wide" data-action="start"' + (canStart ? '' : ' disabled') + '>Начать раунд</button>';
      if (!enoughPlayers) {
        html += '<p class="hint">Кнопка станет активной, когда наберётся ' + esc(room.min_players) + ' игрока.</p>';
      } else if (noThemes) {
        html += '<p class="hint">Старт недоступен, пока в колоде не появятся новые темы.</p>';
      }
    } else {
      html += '<div class="waiting-box"><span class="pulse-dot"></span><span>Ждём, пока хост начнёт раунд. Пока можно повторить правила.</span></div>';
    }

    html += '<p class="hint">Тем в колоде: <b>' + esc(themesTotal) + '</b> · осталось: <b>' + esc(themesLeft) + '</b>. Использованные темы не возвращаются.</p>';

    html += '<div class="mini-rules">';
    html += '<div><b>1.</b> Все мирные видят одну тему, а шпион — нет. Он знает только, что он шпион.</div>';
    html += '<div><b>2.</b> Задавайте вопросы по кругу. Первый спрашивающий выбирается случайно — шпион тоже может им стать, но чуть реже.</div>';
    html += '<div><b>3.</b> Поймали шпиона — у него 60 секунд, чтобы вслепую назвать тему. Мирные видят тему и догадку и большинством решают, угадал ли он. Не поймали — побеждает он.</div>';
    html += '</div>';
    html += '<div><button type="button" class="btn ghost small danger-text" data-action="leave">Выйти из комнаты</button></div>';
    html += '</section>';

    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  Обсуждение                                                         //
  // ------------------------------------------------------------------ //

  function roleCardHtml(room) {
    var you = room.you;
    if (you.role === 'spy') {
      return '<section class="role-card spy">' +
        '<span class="role-ribbon">Шпион</span>' +
        '<div class="role-label">Твоя роль</div>' +
        '<div class="role-spy-title">Ты шпион! Тебя окружают мирные.</div>' +
        '<p class="role-desc">Ты не знаешь тему. Слушай чужие ответы, задавай каверзные вопросы и вычисли, о чём речь. Если тебя раскусят — у тебя будет 60 секунд, чтобы назвать тему.</p>' +
        '<div class="role-warn">Не свети экран: остальные не должны увидеть, что ты шпион.</div>' +
        '</section>';
    }
    var theme = you.theme || { name: '—', desc: '' };
    return '<section class="role-card civilian">' +
      '<span class="role-ribbon">Мирный житель</span>' +
      '<div class="role-label">Твоя тема</div>' +
      '<div class="role-location">' + esc(theme.name) + '</div>' +
      '<p class="role-desc">' + esc(theme.desc) + '</p>' +
      '<div class="role-warn">Никому не показывай экран — шпион рядом.</div>' +
      '</section>';
  }

  function renderPlaying(room) {
    var you = room.you;
    var isHost = you.is_host;
    var askerId = room.turn ? room.turn.asker_id : null;
    var askerName = room.turn ? room.turn.asker_name : '—';
    var isAsker = askerId === you.id;

    var html = gameHead(room, 'Обсуждение', '');
    html += '<div class="game-grid"><div class="game-main">';
    html += roleCardHtml(room);
    html += '<section class="card timer-card">';
    html += '<div class="timer" data-timer>--:--</div>';
    html += '<div class="timer-label">До голосования</div>';
    if (isAsker) {
      html += '<div class="asker-line">Сейчас <b>ты</b> задаёшь вопрос любому игроку. Когда закончишь — передай ход.</div>';
    } else {
      html += '<div class="asker-line">Вопрос задаёт <b>' + esc(askerName) + '</b></div>';
    }
    html += '<div class="game-controls">';
    if (isAsker) {
      html += '<button type="button" class="btn primary" data-action="turn">Я задал вопрос — передать ход</button>';
    } else if (isHost) {
      html += '<button type="button" class="btn ghost" data-action="turn">Передать ход</button>';
    }
    if (isHost) {
      html += '<button type="button" class="btn secondary" data-action="vote-start">Начать голосование</button>';
    }
    html += '</div>';
    if (!isHost && !isAsker) {
      html += '<p class="hint game-note">Ход передаёт тот, кто спрашивает, или хост.</p>';
    }
    html += '</section>';
    html += '<section class="card tip-card"><b>Как задавать вопросы</b><p>Спрашивай про тему так, чтобы мирные поняли, а шпион — нет. Например: «С чем это едят?», «Сколько это стоит?» или «Что будет, если нажать не туда?». Слишком очевидный вопрос выдаст тему шпиону.</p></section>';
    html += '</div>';
    html += '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + room.players.length + '</span></h2></div>' +
      playersListHtml(room, { highlightAsker: true }) +
      '<div class="legend"><span class="legend-dot radiant"></span> спрашивает сейчас</div></aside>';
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  Голосование                                                        //
  // ------------------------------------------------------------------ //

  function renderVoting(room) {
    var you = room.you;
    var isHost = you.is_host;
    var total = room.players.length;
    var pct = total ? Math.round((room.voted_count / total) * 100) : 0;

    var html = gameHead(room, 'Голосование', 'dire');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card">';
    html += '<div class="vote-head"><div><h2>Кто шпион?</h2><p class="hint">Выбери одного игрока. Можно передумать, пока не проголосуют все.</p></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">до конца</div></div></div>';
    html += miniRoleHtml(room);
    html += '<div class="vote-progress"><span>Проголосовали: <b>' + esc(room.voted_count) + ' из ' + esc(total) + '</b></span>';
    html += '<span class="bar"><span class="bar-fill" style="width:' + pct + '%"></span></span></div>';
    html += '<div class="vote-grid">';
    room.players.forEach(function (p) {
      if (p.id === you.id) return;
      var selected = you.voted_for === p.id;
      html += '<button type="button" class="vote-btn' + (selected ? ' selected' : '') + '" data-action="vote" data-id="' + esc(p.id) + '">';
      html += '<span class="avatar ' + avatarClass(p.id) + '">' + esc(initial(p.name)) + '</span>';
      html += '<span class="vote-name">' + esc(p.name) + (p.is_host ? '<span class="host-tag">Хост</span>' : '') + '</span>';
      if (selected) html += '<span class="vote-mark">твой голос</span>';
      html += '</button>';
    });
    html += '</div>';

    html += '<div class="vote-foot"><span>';
    if (you.voted_for) {
      html += 'Ты голосуешь за <b>' + esc(playerName(room, you.voted_for)) + '</b>.';
    } else {
      html += 'Ты ещё <b>не голосовал</b>.';
    }
    html += '</span>';
    if (isHost) {
      html += '<button type="button" class="btn secondary small" data-action="vote-finish">Завершить голосование</button>';
    }
    html += '</div>';
    if (isHost) {
      html += '<p class="hint game-note">Если нажать «Завершить», итог подведут по уже отданным голосам.</p>';
    }
    html += '</section>';
    html += '<section class="card tip-card"><b>Помни</b><p>При равенстве голосов или если обвинят не того — побеждает шпион. Голосуй за самого подозрительного! Если все проголосуют, итог подведётся сразу. Поймаете шпиона — у него будет шанс угадать тему.</p></section>';
    html += '</div>';
    html += '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + esc(total) + '</span></h2></div>' +
      playersListHtml(room, { showVoted: true }) +
      '<div class="legend"><span class="voted-mark">✓</span> уже проголосовал</div></aside>';
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  Шпион вслепую угадывает тему                                       //
  // ------------------------------------------------------------------ //

  function renderGuess(room) {
    var you = room.you;
    var isSpy = you.role === 'spy';
    var html = gameHead(room, 'Шпион угадывает', 'dire');
    html += '<div class="game-grid"><div class="game-main">';
    if (isSpy) {
      html += '<section class="card guess-card">';
      html += '<div class="eyebrow danger">Тебя раскусили!</div>';
      html += '<h2>Назови тему</h2>';
      html += '<p class="hint">У тебя есть 60 секунд. Вспомни ответы за столом и назови тему — попытка одна. Мирные увидят твою догадку и настоящую тему и решат, угадал ли ты. Если больше половины скажут «Угадал» — победа шпиона и 2 очка, иначе победят мирные.</p>';
      html += '<div class="timer small" data-timer>--:--</div>';
      html += '<form class="guess-form" data-action="guess-submit" novalidate autocomplete="off">';
      html += '<label class="field-label" for="guess-input">Твоя догадка</label>';
      html += '<input class="input" id="guess-input" name="guess" maxlength="60" placeholder="Название героя или предмета" autocomplete="off" autocapitalize="off" spellcheck="false">';
      html += '<button type="submit" class="btn primary big wide">Назвать тему</button>';
      html += '<p class="hint error" id="guess-err"></p>';
      html += '</form>';
      html += '</section>';
    } else {
      html += '<section class="card guess-card">';
      html += '<div class="eyebrow">Голосование завершено</div>';
      html += '<h2>Шпион — ' + esc(playerName(room, room.accused_id)) + '</h2>';
      html += '<p class="hint">Шпион пытается вслепую угадать тему. Как только он назовёт вариант, вы увидите его и настоящую тему — и решите, угадал ли он. Если не успеет за 60 секунд — победим мы.</p>';
      html += '<div class="timer small" data-timer>--:--</div>';
      html += '<div class="guessing-dots" aria-hidden="true"><span></span><span></span><span></span></div>';
      html += '</section>';
    }
    html += '<section class="card tip-card"><b>Шпион думает…</b><p>Вспомните, какие ответы он давал и куда смотрел. Как только он назовёт тему, вы увидите её и сможете вынести вердикт.</p></section>';
    html += '</div>';
    html += '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + room.players.length + '</span></h2></div>' +
      playersListHtml(room, {}) + '</aside>';
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  Мирные решают, угадал ли шпион                                     //
  // ------------------------------------------------------------------ //

  function renderJudging(room) {
    var you = room.you;
    var isSpy = you.role === 'spy';
    var total = room.judge_total || 0;
    var decided = (room.judge_voted_ids || []).length;
    var pct = total ? Math.round((decided / total) * 100) : 0;
    var theme = room.theme || { name: '—', desc: '' };
    var spyName = playerName(room, room.accused_id);

    var html = gameHead(room, 'Мирные решают', 'radiant');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card guess-card judge-card">';
    html += '<div class="eyebrow">Голосование завершено · шпион — ' + esc(spyName) + '</div>';
    html += '<h2>Угадал ли шпион?</h2>';
    html += '<div class="judge-compare">';
    html += '<div class="judge-side answer"><div class="judge-label">Тема раунда</div><div class="judge-theme">' + esc(theme.name) + '</div><div class="judge-desc">' + esc(theme.desc) + '</div></div>';
    html += '<div class="judge-vs" aria-hidden="true">?</div>';
    html += '<div class="judge-side guess"><div class="judge-label">Догадка шпиона</div><div class="judge-guess">«' + esc(room.spy_guess || '—') + '»</div><div class="judge-desc">' + esc(spyName) + ' назвал это вслепую</div></div>';
    html += '</div>';
    html += '<div class="judge-timer-row"><div class="timer small" data-timer>--:--</div><div class="timer-label">до вердикта</div></div>';

    if (isSpy) {
      html += '<div class="waiting-box judge-wait"><span class="pulse-dot"></span><span>Твоя догадка на суде у мирных. Они решают, угадал ли ты, — ждём вердикт.</span></div>';
    } else {
      html += '<div class="judge-choose">';
      html += '<div class="judge-choose-label">Твой вердикт</div>';
      html += '<div class="judge-buttons">';
      html += '<button type="button" class="judge-btn yes' + (you.judge_vote === true ? ' selected' : '') + '" data-action="judge" data-correct="yes">Угадал</button>';
      html += '<button type="button" class="judge-btn no' + (you.judge_vote === false ? ' selected' : '') + '" data-action="judge" data-correct="no">Не угадал</button>';
      html += '</div>';
      if (you.judge_vote === true) {
        html += '<p class="hint judge-hint">Ты сказал: <b>угадал</b>. Можно передумать, пока раунд не завершён.</p>';
      } else if (you.judge_vote === false) {
        html += '<p class="hint judge-hint">Ты сказал: <b>не угадал</b>. Можно передумать, пока раунд не завершён.</p>';
      } else {
        html += '<p class="hint judge-hint">Сравни догадку с темой и выбери вариант. Решает большинство мирных.</p>';
      }
      html += '</div>';
    }

    html += '<div class="vote-progress judge-progress"><span>Решили: <b>' + esc(decided) + ' из ' + esc(total) + '</b></span>';
    html += '<span class="bar"><span class="bar-fill" style="width:' + pct + '%"></span></span></div>';
    html += '<div class="judge-tally"><span class="judge-count yes">Угадал: <b>' + esc(room.judge_yes_count || 0) + '</b></span><span class="judge-count no">Не угадал: <b>' + esc(room.judge_no_count || 0) + '</b></span></div>';
    html += '</section>';
    html += '<section class="card tip-card"><b>Как решаем</b><p>Шпион победит, только если строго больше половины мирных скажут «Угадал». Если большинство против, голоса разделились или кто-то не успел — побеждают мирные. Раунд закончится сразу, как только исход станет ясен.</p></section>';
    html += '</div>';
    html += '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + room.players.length + '</span></h2></div>' +
      playersListHtml(room, { showVoted: true, votedIds: room.judge_voted_ids }) +
      '<div class="legend"><span class="voted-mark">✓</span> уже решил</div></aside>';
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  Итоги раунда                                                       //
  // ------------------------------------------------------------------ //

  function renderResult(room) {
    var you = room.you;
    var isHost = you.is_host;
    var spyWon = room.winner === 'spy';

    var html = gameHead(room, 'Итоги раунда', spyWon ? 'dire' : 'radiant');
    html += '<section class="result-hero ' + (spyWon ? 'spy' : 'civilians') + '">';
    html += '<div class="result-kicker">Раунд ' + esc(room.round_number) + ' · Итог</div>';
    html += '<h1>' + (spyWon ? 'Победил шпион!' : 'Победили мирные!') + '</h1>';
    html += '<p>' + esc(room.result_reason) + '</p>';
    html += '</section>';

    html += '<div class="result-grid">';

    html += '<section class="card reveal-card">';
    html += '<div class="reveal-row"><div class="reveal-label">Шпион</div><div class="reveal-value dire">' + esc(room.spy_name || '—') + '</div></div>';
    var theme = room.theme || { name: '—', desc: '' };
    html += '<div class="reveal-row"><div class="reveal-label">Тема</div><div class="reveal-value radiant">' + esc(theme.name) + '</div><div class="reveal-desc">' + esc(theme.desc) + '</div></div>';

    var triedGuess = room.spy_guess !== null || room.spy_guess_correct !== null ||
      (room.accused_id && room.accused_id === room.spy_id);
    if (triedGuess) {
      html += '<div class="reveal-row"><div class="reveal-label">Догадка шпиона</div>';
      if (room.spy_guess) {
        var verdictTag;
        if (room.spy_guess_correct === true) verdictTag = '<span class="tag ok">угадал</span>';
        else if (room.spy_guess_correct === false) verdictTag = '<span class="tag bad">не угадал</span>';
        else verdictTag = '<span class="tag neutral">без вердикта</span>';
        html += '<div class="reveal-value">«' + esc(room.spy_guess) + '»' + verdictTag + '</div>';
        if (room.spy_guess_correct === true) html += '<div class="reveal-desc">Мирные подтвердили, что догадка верная.</div>';
        else if (room.spy_guess_correct === false) html += '<div class="reveal-desc">Мирные решили, что догадка неверная.</div>';
      } else {
        html += '<div class="reveal-value">Не успел назвать тему</div>';
      }
      html += '</div>';
    }

    if (room.judge_votes && room.judge_votes.length) {
      html += '<div class="reveal-row"><div class="reveal-label">Как решали мирные</div><div class="votes-wrap">';
      room.judge_votes.forEach(function (j) {
        html += '<span class="vote-chip ' + (j.correct ? 'judge-yes' : 'judge-no') + '">' + esc(j.voter_name) + ' <span class="arrow">→</span> <span class="target">' + (j.correct ? 'угадал' : 'не угадал') + '</span></span>';
      });
      html += '</div></div>';
    }

    html += '<div class="reveal-row"><div class="reveal-label">Как голосовали</div>';
    if (room.votes && room.votes.length) {
      html += '<div class="votes-wrap">';
      room.votes.forEach(function (v) {
        var hit = v.target_id === room.spy_id;
        html += '<span class="vote-chip' + (hit ? ' hit-spy' : '') + '">' + esc(v.voter_name) + ' <span class="arrow">→</span> <span class="target">' + esc(v.target_name) + '</span></span>';
      });
      html += '</div>';
    } else {
      html += '<div class="reveal-desc">Никто не голосовал.</div>';
    }
    html += '</div>';
    html += '</section>';

    var plus = {};
    (room.round_points || []).forEach(function (r) { plus[r.id] = r.points; });
    var sorted = room.players.slice().sort(function (a, b) { return b.score - a.score; });
    html += '<section class="card score-card">';
    html += '<div class="card-head"><h2>Счёт</h2><span class="count">за все раунды</span></div>';
    html += '<ul class="score-list">';
    sorted.forEach(function (p) {
      html += '<li class="score-item">';
      html += '<span class="avatar ' + avatarClass(p.id) + '">' + esc(initial(p.name)) + '</span>';
      html += '<span class="player-name">' + esc(p.name);
      if (p.id === you.id) html += '<span class="you-tag">Ты</span>';
      if (p.is_host) html += '<span class="host-tag">Хост</span>';
      html += '</span>';
      if (plus[p.id]) html += '<span class="score-plus">+' + esc(plus[p.id]) + ' за раунд</span>';
      html += '<span class="score-total">' + esc(p.score) + ' ★</span>';
      html += '</li>';
    });
    html += '</ul>';
    var noThemes = room.themes_left != null && room.themes_left <= 0;
    var enoughPlayers = room.players.length >= room.min_players;
    html += '<div class="result-actions">';
    if (isHost) {
      html += '<button type="button" class="btn primary big" data-action="start"' + ((noThemes || !enoughPlayers) ? ' disabled' : '') + '>Следующий раунд</button>';
      html += '<button type="button" class="btn secondary" data-action="to-lobby">В лобби</button>';
    } else {
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>Ждём, пока хост запустит следующий раунд.</span></div>';
    }
    html += '</div>';
    if (noThemes) {
      html += '<p class="hint game-note">Темы закончились: все темы из колоды уже сыграны. Добавьте новые темы в колоду, чтобы продолжить.</p>';
    } else if (!enoughPlayers) {
      html += '<p class="hint game-note">Для нового раунда нужно минимум ' + esc(room.min_players) + ' игрока.</p>';
    }
    html += '<p class="hint game-note">Осталось тем в колоде: <b>' + esc(room.themes_left != null ? room.themes_left : 0) + '</b> из ' + esc(room.themes_total || 0) + '.</p>';
    html += '</section>';

    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  Отрисовка и таймер                                                 //
  // ------------------------------------------------------------------ //

  function render() {
    var room = state.room;
    if (!room) return;
    var html;
    switch (room.phase) {
      case 'lobby': html = renderLobby(room); break;
      case 'playing': html = renderPlaying(room); break;
      case 'voting': html = renderVoting(room); break;
      case 'spy_guess': html = renderGuess(room); break;
      case 'judging': html = renderJudging(room); break;
      case 'result': html = renderResult(room); break;
      default:
        html = '<section class="card center-card"><h2>Неизвестная фаза</h2><p class="hint">Обнови страницу — возможно, сервер обновился.</p></section>';
    }
    appEl.innerHTML = html;
    tickTimer();
  }

  function formatTime(secs) {
    secs = Math.max(0, secs);
    var m = Math.floor(secs / 60);
    var s = secs % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function tickTimer() {
    var els = appEl.querySelectorAll('[data-timer]');
    if (!els.length) return;
    var remaining = 0;
    if (state.room && state.room.phase_remaining_ms != null) {
      remaining = Math.max(0, state.deadline - Date.now());
    }
    var secs = Math.max(0, Math.ceil(remaining / 1000));
    var text = formatTime(secs);
    for (var i = 0; i < els.length; i++) {
      els[i].textContent = text;
      if (secs > 0 && secs <= 15) els[i].classList.add('urgent');
      else els[i].classList.remove('urgent');
    }
  }

  // ------------------------------------------------------------------ //
  //  События и запуск                                                   //
  // ------------------------------------------------------------------ //

  function bindEvents() {
    appEl.addEventListener('click', function (ev) {
      var el = ev.target && ev.target.closest ? ev.target.closest('[data-action]') : null;
      if (!el || !appEl.contains(el)) return;
      if (el.disabled) return;
      if (el.tagName === 'FORM') return;
      ev.preventDefault();
      handleAction(el.getAttribute('data-action'), el.dataset);
    });

    appEl.addEventListener('submit', function (ev) {
      var form = ev.target;
      if (!form || !form.getAttribute) return;
      var action = form.getAttribute('data-action');
      if (!action) return;
      ev.preventDefault();
      handleAction(action, form.dataset, form);
    });

    appEl.addEventListener('input', function (ev) {
      var t = ev.target;
      if (t && t.id === 'join-code') {
        var v = String(t.value || '').toUpperCase().replace(/[^A-Z]/g, '').slice(0, 4);
        if (v !== t.value) t.value = v;
      }
    });

    document.addEventListener('click', function (ev) {
      var el = ev.target && ev.target.closest ? ev.target.closest('[data-modal-close]') : null;
      if (el) closeModal();
    });

    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && !$('modal').classList.contains('hidden')) closeModal();
    });

    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && state.session) schedulePoll(50);
    });

    $('btn-rules').addEventListener('click', function () { openModal('Правила игры', rulesHtml()); });
    $('brand-link').addEventListener('click', function (ev) {
      // Если игрок уже в комнате, не выкидываем его случайным кликом по логотипу.
      if (state.session) ev.preventDefault();
    });
  }

  function boot() {
    appEl.innerHTML = '<div class="loading-box"><span class="spinner" aria-hidden="true"></span><span>Загружаем игру…</span></div>';
    api('GET', '/api/info').then(function (info) {
      state.info = info;
      var params = new URLSearchParams(location.search);
      var urlRoom = String(params.get('room') || '').trim().toUpperCase().replace(/[^A-Z]/g, '').slice(0, 4);
      var session = loadSession();
      var savedName = storeGet(NAME_KEY) || '';
      if (!session || (urlRoom && urlRoom !== session.code)) {
        renderHome(urlRoom, savedName);
        return;
      }
      var q = '/api/state?code=' + encodeURIComponent(session.code) +
        '&player=' + encodeURIComponent(session.player_id) +
        '&token=' + encodeURIComponent(session.token);
      return api('GET', q).then(function (res) {
        state.session = session;
        state.lastKey = '';
        state.phaseKey = '';
        applyState(res.state);
        try { history.replaceState(null, '', '/?room=' + encodeURIComponent(session.code)); } catch (e) { /* ignore */ }
        startPolling();
      }, function (err) {
        clearSession();
        if (err.network) {
          setOffline(true);
          renderHome(urlRoom, savedName);
        } else {
          renderHome(urlRoom || session.code, savedName);
          if (err.code === 'session_lost' || err.code === 'room_not_found') {
            toast(err.message, 'err');
          }
        }
      });
    }, function () {
      renderLoadError();
    });
  }

  bindEvents();
  setInterval(tickTimer, 250);
  boot();
})();
