/* Кто шпион? Dota 2 edition — клиент без зависимостей.
   Всё приходит с локального сервера по JSON API, имена игроков и темы
   экранируются перед вставкой в HTML. */

(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var appEl = $('app');

  var SESSION_KEY = 'spyDotaSession_v1';
  var NAME_KEY = 'spyDotaName_v1';
  var CONSENT_KEY = 'spyDotaAnalyticsConsent_v1';
  var POLL_MS = 850;
  var CROC_POLL_MS = 450;
  // Палитра кисти «Dota-крокодила»; индекс 7 — ластик (белый цвет доски).
  var CROC_COLORS = ['#1c2433', '#d93843', '#e0871a', '#2f9e5b', '#2f6fed', '#8b4fd6', '#6b7280', '#ffffff'];
  var CROC_WIDTHS = [4, 8, 14, 22];

  var state = {
    info: null,
    pixelId: '',
    analyticsReady: false,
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
    toastTimer: null,
    factsDraft: null,
    whoamiDraft: null,
    whoamiPick: null,
    crocClueDraft: null,
    crocGuessDraft: null,
    crocTextOpen: false,
    crocPending: [],
    crocPendingKey: '',
    crocActive: null,
    crocPointerId: null,
    crocSending: false,
    crocEpoch: 0,
    crocClearing: false,
    crocFlushTimer: null,
    crocSidSeq: 0,
    crocTool: 0,
    crocWidth: 8,
    crocDrawError: '',
    codenamesClueDraft: null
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

  function pollDelay() {
    var ph = state.room && state.room.phase;
    return (ph === 'croc_clue' || ph === 'quiz_question' || ph === 'codenames_clue' || ph === 'codenames_guess')
      ? CROC_POLL_MS : POLL_MS;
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
      schedulePoll(pollDelay());
    }, function (err) {
      state.polling = false;
      if (state.session !== s) return;
      if (err.code === 'session_lost' || err.code === 'room_not_found' || err.code === 'bad_request') {
        handleSessionLost(err.message, s.code);
        return;
      }
      if (err.code === 'rate_limited') {
        // Сервер просит сбавить темп опроса — не показываем «нет связи», просто ждём.
        setOffline(false);
        schedulePoll(2500);
        return;
      }
      setOffline(true);
      schedulePoll(1800);
    });
  }

  function stateKey(st) {
    return JSON.stringify(st, function (k, v) {
      // Рисунок синхронизируется отдельно (syncCrocBoard), без перерисовки всего экрана.
      if (k === 'phase_remaining_ms' || k === 'server_now' ||
          k === 'croc_draw' || k === 'croc_draw_version' || k === 'croc_draw_gen') return undefined;
      return v;
    });
  }

  // Ключ хода без учёта поколения/версии доски: по нему видно, что ответ устарел.
  function crocTurnKey(room) {
    if (!room) return '';
    return room.code + ':' + room.round_number + ':' + (room.croc_turn || 0) + ':' + room.phase;
  }

  // Ответ опроса, отправленный до рисования/очистки, мог прийти позже ответа на
  // рисование. Не откатываем доску назад в рамках одного хода: поколение и версия
  // доски только растут.
  function crocMergeStaleDraw(prev, st) {
    if (!prev || !st || crocTurnKey(prev) !== crocTurnKey(st)) return st;
    var pg = Number(prev.croc_draw_gen) || 0;
    var ng = Number(st.croc_draw_gen) || 0;
    var pv = Number(prev.croc_draw_version) || 0;
    var nv = Number(st.croc_draw_version) || 0;
    if (ng < pg || (ng === pg && nv < pv)) {
      st.croc_draw = prev.croc_draw || [];
      st.croc_draw_gen = pg;
      st.croc_draw_version = pv;
    }
    return st;
  }

  function applyState(st) {
    if (!st) return;
    if (!state.session || st.code !== state.session.code) return;
    st = crocMergeStaleDraw(state.room, st);
    state.room = st;
    state.deadline = st.phase_remaining_ms == null ? 0 : Date.now() + st.phase_remaining_ms;
    var boardKey = crocBoardKey(st);
    if (state.crocPendingKey !== boardKey) {
      state.crocPendingKey = boardKey;
      crocDropLocalDrawing();
    }
    if (st.phase !== 'facts_writing') state.factsDraft = null;
    if (st.phase !== 'whoami_submit') state.whoamiDraft = null;
    if (st.phase !== 'codenames_clue' ||
        (state.codenamesClueDraft && state.codenamesClueDraft.key !== cnClueKey(st))) {
      state.codenamesClueDraft = null;
    }
    if (st.phase !== 'croc_clue') {
      state.crocClueDraft = null;
      state.crocGuessDraft = null;
      state.crocTextOpen = false;
    } else {
      var ck = crocDraftKey(st);
      if (state.crocClueDraft && state.crocClueDraft.key !== ck) state.crocClueDraft = null;
      if (state.crocGuessDraft && state.crocGuessDraft.key !== ck) state.crocGuessDraft = null;
    }
    var phaseKey = st.code + ':' + st.phase + ':' + st.round_number;
    if (phaseKey !== state.phaseKey) {
      state.phaseKey = phaseKey;
      state.scrollNext = true;
      state.whoamiPick = null;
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
    syncCrocBoard(st, false);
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
      trackEvent(path === '/api/create' ? 'CreateRoom' : 'JoinRoom');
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

  function postAction(path, body, okMsg, onResult) {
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
      if (path === '/api/start') trackEvent('StartRound');
      if (okMsg) toast(okMsg, 'ok');
      if (onResult) { try { onResult(true, res); } catch (e) { /* ignore */ } }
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
      if (onResult) { try { onResult(false, err); } catch (e) { /* ignore */ } }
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
      '<p><b>В комнате шесть игр — хост выбирает их в лобби.</b> «Кто шпион?» — один шпион против всех мирных с темой из Dota 2. «Два факта и ложь» — каждый пишет о себе три утверждения про Dota 2, одно из них ложное, а остальные угадывают, где ложь. «Кто я?» — остальные придумывают и голосуют, кем является отгадывающий, а он угадывает это вопросами «да/нет». «Dota-крокодил» — ведущий рисует слово из Dota 2 на общей доске (и может подсказать текстом), а остальные угадывают его в ленте. «Дота-квиз» — все одновременно угадывают героя или предмет по описанию, выбирая один из четырёх вариантов. «Кодовые имена» — две команды, капитаны и поле 5×5 из слов Dota 2: капитан даёт подсказку «слово — число», а оперативники открывают карточки.</p>' +
      '<p><b>Кто шпион?</b> Все мирные получают одну тему из колоды Dota 2 — название и описание. Шпион знает только, что он шпион, и должен вычислить тему по вашим ответам. Полного списка тем не видит никто: тема раскрывается только в конце раунда.</p>' +
      '<ol>' +
      '<li><b>Обсуждение.</b> Игроки по очереди задают вопросы любому участнику. Первый спрашивающий выбирается случайно — шпион тоже может им оказаться, но чуть реже мирных. Отвечать нужно коротко и так, чтобы свои поняли, а шпион — нет.</li>' +
      '<li><b>Голосование.</b> Когда время вышло или хост нажал кнопку, все голосуют, кто шпион. Можно голосовать только за других.</li>' +
      '<li><b>Шпиона поймали.</b> Если больше всех голосов получил шпион, у него есть 60 секунд, чтобы вслепую назвать тему — попытка одна. Мирные сразу видят настоящую тему и догадку шпиона, а затем каждый мирный голосует: «Угадал» или «Не угадал».</li>' +
      '<li><b>Мирные решают.</b> Шпион побеждает, только если строго больше половины мирных сказали «Угадал» — тогда ему +2 очка. Если большинство сказало «Не угадал», голоса разделились, кто-то не успел за 60 секунд или шпион не назвал тему — побеждают мирные.</li>' +
      '<li><b>Шпион ушёл от ответа.</b> Если обвинили мирного, голоса разделились или никто не голосовал — побеждает шпион.</li>' +
      '</ol>' +
      '<p><b>Очки в «Кто шпион?».</b> Шпион получает <b>+2</b> за победу, каждый мирный — <b>+1</b> за победу мирных. Очки копятся в комнате от раунда к раунду.</p>' +
      '<p><b>Темы не повторяются внутри комнаты.</b> Выпавшая тема помечается использованной и больше не появляется в этой комнате до конца её жизни. В новой комнате колода снова полная, поэтому в разных комнатах темы могут повторяться. В колоде тем: <b>' + esc(total) + '</b> — только герои и предметы Dota 2. В играх «Два факта и ложь», «Кто я?», «Dota-крокодил», «Дота-квиз» и «Кодовые имена» темы не расходуются.</p>' +
      '<p><b>Два факта и ложь.</b></p>' +
      '<ol>' +
      '<li><b>Пишем факты.</b> У каждого есть 3 минуты, чтобы написать о себе три утверждения про Dota 2: два правдивых и одно ложное. Ложное утверждение нужно отметить. Пока не пришлют факты все, свои можно менять.</li>' +
      '<li><b>Угадываем ложь.</b> Авторы по очереди показывают свои тройки. Остальные за 45 секунд выбирают, какое утверждение ложное. Автор в это время не угадывает и видит, где его ложь.</li>' +
      '<li><b>Разоблачение.</b> Все видят, где была ложь, кто что выбрал и кто сколько очков получил. Хост открывает следующую карточку, или она переключается сама через 45 секунд.</li>' +
      '</ol>' +
      '<p><b>Очки в «Два фактах и лжи».</b> Кто угадал ложь — <b>+1</b>. Автор получает <b>+1</b> за каждого, кто поверил в его ложь и выбрал правдивое утверждение. Кто не успел выбрать — не приносит очков ни себе, ни автору. После всех карточек побеждает тот, у кого больше всех очков за игру; при равенстве — ничья.</p>' +
      '<p><b>Кто я?</b></p>' +
      '<ol>' +
      '<li><b>Варианты.</b> Случайный игрок становится отгадывающим — он не знает, кем является. Остальные за 90 секунд присылают по одному варианту, кем он может быть: герой, предмет, кто угодно из Dota 2. Пока варианты не прислали все, свой можно менять.</li>' +
      '<li><b>Голосование.</b> Остальные за 45 секунд голосуют, какой вариант станет загаданным; можно передумать, пока не проголосуют все. При равенстве голосов или если никто не голосовал вариант выбирается случайно. Отгадывающий не видит ни голосов, ни счётчиков, ни выбранного варианта — только список вариантов.</li>' +
      '<li><b>Отгадывание.</b> Отгадывающий задаёт остальным вопросы, на которые можно ответить только «да» или «нет». Остальные видят загаданный вариант и честно отвечают. В конце у отгадывающего есть один финальный ответ — выбрать вариант из списка.</li>' +
      '</ol>' +
      '<p><b>Очки в «Кто я?».</b> Угадал — <b>+3</b> отгадывающему. Не угадал или не успел за 3 минуты — по <b>+1</b> каждому из остальных. Если никто не успел предложить варианты, игра заканчивается без очков. Если отгадывающий выходит из комнаты, игра отменяется.</p>' +
      '<p><b>Dota-крокодил.</b></p>' +
      '<ol>' +
      '<li><b>Слова.</b> В игре 5 случайных слов из колоды «Крокодила»: герои, предметы, способности, крипы и боссы, объекты на карте, руны, варды и механики, нейтральные артефакты и сценки. Ведущие сменяются по кругу: каждый по очереди объясняет своё слово, остальные угадывают.</li>' +
      '<li><b>Рисунок и подсказки (90 секунд).</b> Ведущий видит слово, его категорию и сложность, а остальные — нет. Ведущий рисует слово на общей доске: остальные видят каждый штрих вживую. Если рисовать неудобно, можно написать текстовую подсказку в ленту (до 160 символов), но называть само слово, однокоренные и принятые синонимы нельзя — сервер отклонит такую подсказку.</li>' +
      '<li><b>Догадки.</b> Остальные пишут варианты в ленту (до 60 символов) сколько угодно раз. Ответ засчитывается без учёта регистра, ё/е, апострофов и пунктуации; принимаются синонимы и частые варианты написания. Первое верное совпадение сразу закрывает ход.</li>' +
      '<li><b>Разгадка (20 секунд).</b> Все видят слово, рисунок ведущего, кто угадал, и ленту подсказок. Угадавший получает <b>+2</b>, ведущий — <b>+1</b>. Если время вышло или слово пропустили (ведущий или хост), очков никому. Хост открывает следующее слово сразу, либо через 20 секунд оно сменится само.</li>' +
      '</ol>' +
      '<p><b>Очки в «Dota-крокодиле».</b> Угадал слово — <b>+2</b> угадавшему и <b>+1</b> ведущему. После 5 слов побеждает тот, у кого больше всех очков за игру; при равенстве — ничья. Если игроков остаётся меньше 3, игра отменяется.</p>' +
      '<p><b>Дота-квиз.</b></p>' +
      '<ol>' +
      '<li><b>Вопросы.</b> В игре 5 вопросов. На каждом показывается описание героя или предмета Dota 2 и 4 варианта ответа: правильный и три приманки из той же категории. Правильный вариант сервер не раскрывает, пока никто не ответил или не вышло время.</li>' +
      '<li><b>Ответ (25 секунд).</b> Все игроки одновременно выбирают один из четырёх вариантов. Ответ нельзя поменять. Правильный ответ даёт <b>+2</b>, а тот, кто первым прислал верный вариант, получает ещё <b>+1</b> бонусом за скорость.</li>' +
      '<li><b>Разгадка (20 секунд).</b> Как только ответили все (или вышло время), вопрос сразу раскрывается: видны правильный ответ, кто что выбрал, кто был первым верным и сколько очков получил каждый. Хост открывает следующий вопрос, или через 20 секунд он сменится сам.</li>' +
      '</ol>' +
      '<p><b>Очки в «Дота-квизе».</b> Верный ответ — <b>+2</b>, первый верный — ещё <b>+1</b>. Ошибиться или не успеть — 0 очков за вопрос. После 5 вопросов побеждает тот, у кого больше всех очков за игру; при равенстве — ничья. Если игроков остаётся меньше 3, игра отменяется.</p>' +
      '<p><b>Кодовые имена: Dota 2.</b></p>' +
      '<ol>' +
      '<li><b>Команды и поле.</b> Игроки делятся на две команды — Radiant и Dire, в каждой случайный капитан. На поле 5×5 лежат 25 случайных слов Dota 2: у команды, которая ходит первой, 9 своих карточек, у второй — 8, ещё 7 нейтральных и 1 Убийца. Капитаны обеих команд видят ключ-карту (где чьи слова), оперативники — только слова.</li>' +
      '<li><b>Подсказка капитана (120 секунд).</b> Капитан ходящей команды даёт подсказку строго из одного слова и числа от 1 до 9: слово-ассоциация и сколько своих слов она объединяет. Нельзя называть слова с поля и однокоренные. Пока капитан не дал подсказку, команда не открывает карточки.</li>' +
      '<li><b>Оперативники (90 секунд).</b> Оперативники ходящей команды по очереди открывают карточки: можно сделать на одну попытку больше, чем назвал капитан. Своя карточка — цвет команды, можно открывать дальше; карточка соперника — она засчитывается сопернику, и ход сразу переходит к нему; нейтральная — ход переходит сопернику; Убийца — команда мгновенно проигрывает. Если в команде только капитан, он открывает карточки сам.</li>' +
      '<li><b>Конец хода.</b> Команда может добровольно закончить ход после хотя бы одной открытой карточки. Капитан во время отгадывания не подсказывает и сохраняет каменное лицо.</li>' +
      '<li><b>Победа.</b> Побеждает команда, которая первой откроет все свои карточки, либо та, чьи соперники открыли Убийцу. Каждый игрок победившей команды получает <b>+3</b> очка. Если игроков остаётся меньше 3 или одна из команд опустела, игра отменяется.</li>' +
      '</ol>' +
      '<p><b>Совет.</b> В «Кто шпион?» не называй тему прямо — иначе шпион сразу всё поймёт. В «Два фактах и лжи» делай ложь правдоподобной: чем ближе она к правде, тем сложнее угадать. В «Кто я?» задавай вопросы от общего к частному: сначала категория, потом сторона, роль и способности. В «Dota-крокодиле» рисуй узнаваемые детали и не трать время на мелкие штрихи — следи за догадками в ленте. В «Дота-квизе» читай описание до конца и отвечай быстро: за первый верный ответ дают бонус. В «Кодовых именах» капитан должен связать подсказкой 2–3 своих слова, а оперативники — не открывать всё подряд: иногда лучше вовремя остановиться.</p>';
  }

  function handleAction(action, data, formEl) {
    data = data || {};
    switch (action) {
      case 'reload-info':
        boot();
        break;
      case 'cookie-settings':
        storeDel(CONSENT_KEY);
        if (state.pixelId) {
          if (state.analyticsReady) {
            location.reload();
          } else {
            showConsentBanner(true);
          }
        } else {
          toast('Аналитика на сайте не подключена.', 'ok');
        }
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
      case 'mode':
        if (data.mode === 'spy' || data.mode === 'facts' || data.mode === 'whoami' || data.mode === 'croc' || data.mode === 'quiz' || data.mode === 'codenames') postAction('/api/mode', { mode: data.mode });
        break;
      case 'facts-submit': {
        var claims = [];
        for (var fi = 0; fi < 3; fi++) {
          var inp = $('fact-input-' + fi);
          claims.push(inp ? String(inp.value || '') : '');
        }
        for (var ci = 0; ci < 3; ci++) {
          if (!claims[ci].trim()) {
            setFormError('facts', 'Заполни все три утверждения.');
            var empty = $('fact-input-' + ci);
            if (empty) empty.focus();
            return;
          }
        }
        var norm = claims.map(function (c) { return c.trim().replace(/\s+/g, ' ').toLowerCase(); });
        if (norm[0] === norm[1] || norm[0] === norm[2] || norm[1] === norm[2]) {
          setFormError('facts', 'Все три утверждения должны отличаться.');
          return;
        }
        var lieEl = appEl.querySelector('.fact-lie:checked');
        var lieVal = lieEl ? Number(lieEl.getAttribute('data-idx')) : null;
        if (lieVal === null || !(lieVal === 0 || lieVal === 1 || lieVal === 2)) {
          setFormError('facts', 'Отметь, какое из трёх утверждений — ложь.');
          return;
        }
        setFormError('facts', '');
        postAction('/api/facts', { claims: claims, lie: lieVal }, 'Факты сохранены');
        break;
      }
      case 'lie': {
        var lieIndex = Number(data.index);
        if (lieIndex === 0 || lieIndex === 1 || lieIndex === 2) {
          postAction('/api/lie', { index: lieIndex });
        }
        break;
      }
      case 'facts-next':
        postAction('/api/facts-next', null);
        break;
      case 'whoami-submit': {
        var whoInput = $('whoami-input');
        var whoText = whoInput ? String(whoInput.value || '').trim() : '';
        if (!whoText) {
          setFormError('whoami', 'Напиши вариант, кем может быть отгадывающий.');
          if (whoInput) whoInput.focus();
          return;
        }
        setFormError('whoami', '');
        var hadWho = !!(state.room && state.room.you && state.room.you.whoami_candidate);
        postAction('/api/whoami', { text: whoText }, hadWho ? 'Вариант обновлён' : 'Вариант отправлен');
        break;
      }
      case 'whoami-vote':
        if (data.cid && !(state.room && state.room.you && state.room.you.whoami_vote === data.cid)) {
          postAction('/api/whoami-vote', { candidate_id: data.cid });
        }
        break;
      case 'whoami-pick':
        if (data.cid) {
          state.whoamiPick = data.cid;
          render();
        }
        break;
      case 'whoami-guess':
        if (data.cid) {
          state.whoamiPick = data.cid;
          postAction('/api/whoami-guess', { candidate_id: data.cid });
        }
        break;
      case 'croc-color': {
        var colorIdx = Number(data.color);
        var colorLim = crocBoardLimits(state.room);
        if (colorIdx >= 0 && colorIdx < colorLim.colors) {
          state.crocTool = colorIdx;
          render();
        }
        break;
      }
      case 'croc-width': {
        var brushW = Number(data.width);
        var widthLim = crocBoardLimits(state.room);
        if (brushW >= widthLim.minW && brushW <= widthLim.maxW) {
          state.crocWidth = brushW;
          render();
        }
        break;
      }
      case 'croc-clear': {
        if (!crocCanDraw() || state.crocClearing || state.acting || !state.session) break;
        state.crocClearing = true;
        crocSetDrawError('');
        postAction('/api/croc-clear', null, '', function (ok, res) {
          state.crocClearing = false;
          if (ok) {
            crocDropLocalDrawing();
            if (state.room) syncCrocBoard(state.room, true);
            crocSetDrawError('');
          } else if (res && res.message) {
            crocSetDrawError(res.message);
          }
        });
        break;
      }
      case 'croc-clue': {
        var clueInput = $('croc-clue-input');
        var clueText = clueInput ? String(clueInput.value || '').trim() : '';
        if (!clueText) {
          setFormError('croc', 'Напиши подсказку для слова.');
          if (clueInput) clueInput.focus();
          return;
        }
        setFormError('croc', '');
        postAction('/api/croc-clue', { text: clueText }, 'Подсказка отправлена', function (ok, res) {
          if (ok) {
            state.crocClueDraft = null;
            setFormError('croc', '');
            render();
          } else if (res && res.message) {
            setFormError('croc', res.message);
          }
        });
        break;
      }
      case 'croc-guess': {
        var crocGuessInput = $('croc-guess-input');
        var crocGuessText = crocGuessInput ? String(crocGuessInput.value || '').trim() : '';
        if (!crocGuessText) {
          setFormError('croc-guess', 'Введи вариант ответа.');
          if (crocGuessInput) crocGuessInput.focus();
          return;
        }
        setFormError('croc-guess', '');
        postAction('/api/croc-guess', { guess: crocGuessText }, '', function (ok, res) {
          if (ok) {
            state.crocGuessDraft = null;
            setFormError('croc-guess', '');
            if (res && res.state && res.state.phase === 'croc_clue') render();
          } else if (res && res.message) {
            setFormError('croc-guess', res.message);
          }
        });
        break;
      }
      case 'croc-skip':
        if (window.confirm('Пропустить это слово? Очков за него никто не получит.')) {
          postAction('/api/croc-skip', null);
        }
        break;
      case 'croc-next':
        postAction('/api/croc-next', null);
        break;
      case 'quiz-answer':
        if (data.option && !(state.room && state.room.you && state.room.you.quiz_answer)) {
          postAction('/api/quiz-answer', { option_id: data.option });
        }
        break;
      case 'quiz-next':
        postAction('/api/quiz-next', null);
        break;
      case 'codenames-clue': {
        var cnWordInput = $('cn-clue-word');
        var cnNumInput = $('cn-clue-number');
        var cnWord = cnWordInput ? String(cnWordInput.value || '').trim() : '';
        var cnNumRaw = cnNumInput ? String(cnNumInput.value || '').trim() : '';
        var cnNum = Number(cnNumRaw);
        if (!cnWord) {
          setFormError('cn-clue', 'Напиши подсказку одним словом.');
          if (cnWordInput) cnWordInput.focus();
          return;
        }
        if (cnWord.split(/\s+/).length !== 1) {
          setFormError('cn-clue', 'Подсказка должна быть ровно из одного слова.');
          if (cnWordInput) cnWordInput.focus();
          return;
        }
        if (!/^\d+$/.test(cnNumRaw) || cnNum < 1 || cnNum > 9) {
          setFormError('cn-clue', 'Число в подсказке — от 1 до 9.');
          if (cnNumInput) cnNumInput.focus();
          return;
        }
        setFormError('cn-clue', '');
        postAction('/api/codenames-clue', { word: cnWord, number: cnNum }, 'Подсказка передана', function (ok, res) {
          if (ok) {
            state.codenamesClueDraft = null;
            setFormError('cn-clue', '');
          } else if (res && res.message) {
            setFormError('cn-clue', res.message);
          }
        });
        break;
      }
      case 'codenames-guess': {
        var cnIdx = Number(data.index);
        if (data.index !== undefined && data.index !== null && cnIdx >= 0 && cnIdx % 1 === 0) {
          postAction('/api/codenames-guess', { index: cnIdx });
        }
        break;
      }
      case 'codenames-end-turn':
        if (window.confirm('Закончить ход и передать его соперникам?')) {
          postAction('/api/codenames-end-turn', null, 'Ход передан соперникам');
        }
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
    var factAuthorId = opts.highlightFactAuthor || null;
    var guesserId = opts.guesserId || null;
    var explainerId = opts.explainerId || null;
    var votedMap = {};
    (opts.votedIds || room.voted_ids || []).forEach(function (id) { votedMap[id] = true; });
    var html = '<ul class="player-list">';
    room.players.forEach(function (p) {
      var cls = 'player-item';
      if (p.id === youId) cls += ' is-you';
      if (opts.highlightAsker && p.id === askerId) cls += ' is-asker';
      if (factAuthorId && p.id === factAuthorId) cls += ' is-fact-author';
      if (guesserId && p.id === guesserId) cls += ' is-asker';
      if (explainerId && p.id === explainerId) cls += ' is-asker';
      html += '<li class="' + cls + '">';
      html += '<span class="avatar ' + avatarClass(p.id) + '">' + esc(initial(p.name)) + '</span>';
      html += '<div class="player-info"><div class="player-name">' + esc(p.name);
      if (p.is_host) html += '<span class="host-tag">Хост</span>';
      if (p.id === youId) html += '<span class="you-tag">Ты</span>';
      if (opts.highlightAsker && p.id === askerId) html += '<span class="asker-mark">спрашивает</span>';
      if (factAuthorId && p.id === factAuthorId) html += '<span class="fact-mark">автор</span>';
      if (guesserId && p.id === guesserId) html += '<span class="asker-mark">отгадывает</span>';
      if (explainerId && p.id === explainerId) html += '<span class="asker-mark">объясняет</span>';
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
    html += '<span class="hero-eyebrow eyebrow">Вечеринка для компании · телефон или ПК · 6 игр</span>';
    html += '<h1 class="hero-title">Кто шпион? <span class="text-radiant">Dota 2</span> <span class="text-dire">edition</span></h1>';
    html += '<p class="hero-lead">Шесть игр для компании по Dota 2. «Кто шпион?» — все мирные знают тему, а шпион вычисляет её по вашим ответам. «Два факта и ложь» — каждый пишет о себе три утверждения про Dota 2, одно из них ложное, а остальные угадывают, где подвох. «Кто я?» — остальные придумывают и голосуют, кем ты являешься, а ты отгадываешь это вопросами «да/нет». «Dota-крокодил» — ведущий рисует слово на доске и подсказывает, а остальные угадывают его в ленте. «Дота-квиз» — все одновременно угадывают героя или предмет по описанию из четырёх вариантов. «Кодовые имена» — две команды, капитаны и поле 5×5 из слов Dota 2: подсказка «слово — число» и открытые карточки. Играйте с телефонов или ПК в одной комнате.</p>';
    html += '</section>';

    if (themesLeft <= 0) {
      html += '<div class="notice home-notice">В колоде пока нет тем для «Кто шпион?». Добавьте темы в колоду, чтобы эта игра стала доступна.</div>';
    }

    html += '<div class="home-grid">';
    html += '<form class="card home-card" data-action="create" novalidate autocomplete="off">';
    html += '<div><div class="eyebrow">Новая игра</div><h2>Создать комнату</h2></div>';
    html += '<div class="field"><label for="home-name">Твоё имя</label><input class="input" id="home-name" name="name" maxlength="18" placeholder="Например, Invoker" value="' + esc(prefillName) + '" autocomplete="off" autocapitalize="words"></div>';
    html += '<button type="submit" class="btn primary big wide">Создать комнату</button>';
    html += '<p class="hint error" id="create-err"></p>';
    html += '<p class="hint">Ты станешь хостом: сможешь выбрать игру, менять длительность обсуждения, начинать голосование и запускать следующий раунд. В колоде ' + esc(themeTotal) + ' тем Dota 2 для «Кто шпион?» — в каждой новой комнате колода полная, поэтому темы могут повторяться в разных комнатах.</p>';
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
    html += '<div class="step-card"><span class="step-num">3</span><div><b>Играйте</b><p>От 3 до 12 игроков. В лобби хост выбирает игру: «Кто шпион?», «Два факта и ложь», «Кто я?», «Dota-крокодил», «Дота-квиз» или «Кодовые имена». Очки копятся в комнате.</p></div></div>';
    html += '</div>';

    html += '<footer class="home-footer">';
    html += '<a href="/privacy">Политика конфиденциальности</a>';
    html += '<a href="/terms">Условия использования</a>';
    html += '<button type="button" class="link-btn" data-action="cookie-settings">Настройки аналитики</button>';
    html += '</footer>';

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
      html += '<div class="notice">Темы закончились: в этой комнате сыграны все ' + esc(themesTotal) + ' тем колоды. Создайте новую комнату — там колода снова полная, — или выберите другую игру.</div>';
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
    html += '<div><div class="field-label">Игра</div><div class="seg seg-mode">';
    [['spy', 'Кто шпион?'], ['facts', 'Два факта и ложь'], ['whoami', 'Кто я?'], ['croc', 'Dota-крокодил'], ['quiz', 'Дота-квиз'], ['codenames', 'Кодовые имена']].forEach(function (m) {
      var active = room.mode === m[0] ? ' active' : '';
      html += '<button type="button" class="seg-btn' + active + '" data-action="mode" data-mode="' + m[0] + '"' + (isHost ? '' : ' disabled') + '>' + m[1] + '</button>';
    });
    html += '</div>';
    if (!isHost) html += '<p class="hint">Игру выбирает хост комнаты.</p>';
    html += '</div>';

    var isFacts = room.mode === 'facts';
    var isWhoami = room.mode === 'whoami';
    var isCroc = room.mode === 'croc';
    var isQuiz = room.mode === 'quiz';
    var isCodenames = room.mode === 'codenames';
    var isCustom = isFacts || isWhoami || isCroc || isQuiz || isCodenames;
    var isTeamGame = isCustom;
    if (!isCustom) {
      html += '<div><div class="field-label">Длительность обсуждения</div><div class="seg">';
      (room.settings.round_choices || []).forEach(function (sec) {
        var label = sec === 180 ? '3 минуты' : sec === 300 ? '5 минут' : '8 минут';
        var active = sec === room.settings.round_seconds ? ' active' : '';
        html += '<button type="button" class="seg-btn' + active + '" data-action="settings" data-seconds="' + esc(sec) + '"' + (isHost ? '' : ' disabled') + '>' + label + '</button>';
      });
      html += '</div>';
      if (!isHost) html += '<p class="hint">Длительность раунда меняет хост комнаты.</p>';
      html += '</div>';
    }

    if (isHost) {
      var enoughPlayers = room.players.length >= room.min_players;
      var canStart = enoughPlayers && (isCustom || !noThemes);
      var startLabel = isCustom ? 'Начать игру' : 'Начать раунд';
      html += '<button type="button" class="btn primary big wide" data-action="start"' + (canStart ? '' : ' disabled') + '>' + startLabel + '</button>';
      if (!enoughPlayers) {
        html += '<p class="hint">Кнопка станет активной, когда наберётся ' + esc(room.min_players) + ' игрока.</p>';
      } else if (!isCustom && noThemes) {
        html += '<p class="hint">Старт «Кто шпион?» недоступен: в этой комнате сыграны все темы. Создайте новую комнату (там колода полная) или выберите другую игру — в «Два факта и ложь», «Кто я?», «Dota-крокодил», «Дота-квиз» и «Кодовые имена» темы не нужны.</p>';
      }
    } else {
      var waitText = isCustom ? 'Ждём, пока хост начнёт игру. Пока можно повторить правила.' : 'Ждём, пока хост начнёт раунд. Пока можно повторить правила.';
      html += '<div class="waiting-box"><span class="pulse-dot"></span><span>' + waitText + '</span></div>';
    }

    if (isFacts) {
      html += '<p class="hint">Игра «Два факта и ложь»: темы из колоды не расходуются. В колоде <b>' + esc(themesTotal) + '</b> тем, в этой комнате осталось <b>' + esc(themesLeft) + '</b> — они пригодятся в «Кто шпион?».</p>';
      html += '<div class="mini-rules">';
      html += '<div><b>1.</b> Каждый пишет о себе три утверждения про Dota 2: два правдивых и одно ложное — и тайно отмечает, где ложь. На это 3 минуты.</div>';
      html += '<div><b>2.</b> Авторы по очереди показывают свои тройки. Остальные за 45 секунд угадывают, какое утверждение ложное; можно передумать, пока не ответят все.</div>';
      html += '<div><b>3.</b> Угадал ложь — +1. Автор получает +1 за каждого, кто поверил в его ложь. После всех карточек побеждает тот, у кого больше всех очков за игру.</div>';
      html += '</div>';
    } else if (isWhoami) {
      html += '<p class="hint">Игра «Кто я?»: темы из колоды не расходуются. В колоде <b>' + esc(themesTotal) + '</b> тем, в этой комнате осталось <b>' + esc(themesLeft) + '</b> — они пригодятся в «Кто шпион?».</p>';
      html += '<div class="mini-rules">';
      html += '<div><b>1.</b> Случайный игрок становится отгадывающим — он не знает, кем является. Остальные за 90 секунд присылают по одному варианту, кем он может быть: герой, предмет, кто угодно из Dota 2.</div>';
      html += '<div><b>2.</b> Все, кроме отгадывающего, за 45 секунд голосуют, какой вариант станет загаданным. Отгадывающий не видит голосов и выбранного варианта — только список.</div>';
      html += '<div><b>3.</b> Отгадывающий спрашивает «да/нет» и в конце выбирает вариант. Угадал — +3 очка ему. Не угадал или не успел — по +1 каждому из остальных.</div>';
      html += '</div>';
    } else if (isCroc) {
      html += '<p class="hint">Игра «Dota-крокодил»: темы из колоды не расходуются. В колоде <b>' + esc(themesTotal) + '</b> тем, в этой комнате осталось <b>' + esc(themesLeft) + '</b> — они пригодятся в «Кто шпион?».</p>';
      html += '<div class="mini-rules">';
      html += '<div><b>1.</b> В игре 5 случайных слов из колоды «Крокодила»: герои, предметы, способности, крипы, объекты карты, руны, варды, нейтральные артефакты и сценки. Ведущие сменяются по кругу.</div>';
      html += '<div><b>2.</b> Ведущий видит слово, а остальные — нет. Он рисует слово на общей доске (90 секунд) или пишет подсказки в ленту, не называя слово и однокоренные. Остальные пишут догадки в ленту.</div>';
      html += '<div><b>3.</b> Первое верное совпадение закрывает ход: +2 угадавшему и +1 ведущему. Время вышло или слово пропустили — без очков. После 5 слов побеждает тот, у кого больше всех очков за игру.</div>';
      html += '</div>';
    } else if (isQuiz) {
      html += '<p class="hint">Игра «Дота-квиз»: темы из колоды не расходуются. В колоде <b>' + esc(themesTotal) + '</b> тем, в этой комнате осталось <b>' + esc(themesLeft) + '</b> — они пригодятся в «Кто шпион?».</p>';
      html += '<div class="mini-rules">';
      html += '<div><b>1.</b> В игре 5 вопросов. На каждом — описание героя или предмета Dota 2 и 4 варианта ответа: правильный и три приманки из той же категории.</div>';
      html += '<div><b>2.</b> Все одновременно выбирают вариант (25 секунд). Ответ нельзя поменять. Верный ответ даёт +2, а первый верно ответивший получает ещё +1 за скорость.</div>';
      html += '<div><b>3.</b> Когда ответили все, вопрос раскрывается: видно правильный ответ, кто что выбрал и очки. После 5 вопросов побеждает тот, у кого больше всех очков за игру.</div>';
      html += '</div>';
    } else if (isCodenames) {
      html += '<p class="hint">Игра «Кодовые имена: Dota 2»: темы из колоды не расходуются. В колоде <b>' + esc(themesTotal) + '</b> тем, в этой комнате осталось <b>' + esc(themesLeft) + '</b> — они пригодятся в «Кто шпион?».</p>';
      html += '<div class="mini-rules">';
      html += '<div><b>1.</b> Игроки делятся на две команды — Radiant и Dire, в каждой случайный капитан. На поле 5×5: у ходящей первой команды 9 своих карточек, у второй — 8, ещё 7 нейтральных и 1 Убийца. Ключ-карту видят только капитаны.</div>';
      html += '<div><b>2.</b> Капитан ходящей команды даёт подсказку «одно слово — число» (нельзя слова с поля и однокоренные). Оперативники открывают карточки: можно на одну попытку больше, чем названо. Своя — продолжаем, чужая или нейтральная — ход переходит сопернику, Убийца — мгновенное поражение.</div>';
      html += '<div><b>3.</b> После хотя бы одной открытой карточки ход можно закончить добровольно. Побеждает команда, первой открывшая все свои карточки (или если соперник открыл Убийцу); каждый победитель получает +3 очка. Если в команде один игрок — капитан открывает карточки сам.</div>';
      html += '</div>';
    } else {
      html += '<p class="hint">Тем в колоде: <b>' + esc(themesTotal) + '</b> · осталось в этой комнате: <b>' + esc(themesLeft) + '</b>. Внутри комнаты темы не повторяются, а в новой комнате колода снова полная.</p>';
      html += '<div class="mini-rules">';
      html += '<div><b>1.</b> Все мирные видят одну тему, а шпион — нет. Он знает только, что он шпион.</div>';
      html += '<div><b>2.</b> Задавайте вопросы по кругу. Первый спрашивающий выбирается случайно — шпион тоже может им стать, но чуть реже.</div>';
      html += '<div><b>3.</b> Поймали шпиона — у него 60 секунд, чтобы вслепую назвать тему. Мирные видят тему и догадку и большинством решают, угадал ли он. Не поймали — побеждает он.</div>';
      html += '</div>';
    }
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
  //  «Два факта и ложь»: написание фактов                               //
  // ------------------------------------------------------------------ //

  function ensureFactsDraft() {
    var room = state.room;
    if (!room) return null;
    if (!state.factsDraft || state.factsDraft.code !== room.code || state.factsDraft.round !== room.round_number) {
      var saved = room.you.facts || null;
      state.factsDraft = {
        code: room.code,
        round: room.round_number,
        claims: saved ? saved.claims.slice() : ['', '', ''],
        lie: saved ? saved.lie : null
      };
    }
    return state.factsDraft;
  }

  function factsPlaceholder(i) {
    if (i === 0) return 'Например: у меня 3000 MMR';
    if (i === 1) return 'Например: мой любимый герой — Pudge';
    return 'Например: я ни разу не покупал Aegis';
  }

  function renderFactsWriting(room) {
    var saved = room.you.facts || null;
    var draft = state.factsDraft;
    var claims = ['', '', ''];
    var lie = null;
    if (draft && draft.code === room.code && draft.round === room.round_number) {
      claims = draft.claims.slice();
      lie = draft.lie;
    } else if (saved) {
      claims = saved.claims.slice();
      lie = saved.lie;
    }
    var submitted = room.facts_submitted_count || 0;
    var total = room.facts_total || room.players.length;
    var pct = total ? Math.round((submitted / total) * 100) : 0;
    var maxLen = (room.fact_constraints && room.fact_constraints.max_len) || 120;

    var html = gameHead(room, 'Два факта и ложь', '');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<form class="card facts-form-card" data-action="facts-submit" novalidate autocomplete="off">';
    html += '<div class="vote-head"><div><div class="eyebrow">Пишем факты</div><h2>Три утверждения о себе</h2><p class="hint">Два утверждения должны быть правдой, одно — ложью. Отметь ложное: остальные увидят только три утверждения и будут искать, где подвох.</p></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на факты</div></div></div>';
    html += '<div class="vote-progress"><span>Прислали факты: <b>' + esc(submitted) + ' из ' + esc(total) + '</b></span><span class="bar"><span class="bar-fill" style="width:' + pct + '%"></span></span></div>';
    for (var i = 0; i < 3; i++) {
      var active = lie === i;
      html += '<div class="fact-row' + (active ? ' is-lie' : '') + '">';
      html += '<span class="fact-num">' + (i + 1) + '</span>';
      html += '<input class="input fact-input" id="fact-input-' + i + '" data-idx="' + i + '" maxlength="' + esc(maxLen) + '" placeholder="' + esc(factsPlaceholder(i)) + '" value="' + esc(claims[i] || '') + '" autocapitalize="sentences">';
      html += '<label class="lie-toggle' + (active ? ' selected' : '') + '"><input type="radio" name="fact-lie" class="fact-lie" data-idx="' + i + '"' + (active ? ' checked' : '') + '><span class="lie-box" aria-hidden="true">' + (active ? '✓' : '') + '</span><span class="lie-text">Это ложь</span></label>';
      html += '</div>';
    }
    html += '<button type="submit" class="btn primary big wide">' + (saved ? 'Обновить факты' : 'Сохранить факты') + '</button>';
    html += '<p class="hint error" id="facts-err"></p>';
    if (saved) {
      html += '<p class="hint facts-saved">Факты сохранены. Пока остальные пишут, можно изменить формулировки или отметить другую ложь.</p>';
    } else {
      html += '<p class="hint">Пока не пришлют факты все, свои можно менять сколько угодно. Если время выйдет, в игре останутся только те, кто успел.</p>';
    }
    html += '</form>';
    html += '<section class="card tip-card"><b>Как придумать хорошие факты</b><p>Правда должна звучать правдоподобно, а ложь — так, чтобы в неё хотелось поверить. Например: «Мой любимый герой — Invoker», «Я собираю Aghanim\'s Scepter на Pudge», «Я выиграл 10 рейтинговых подряд». Чем ближе ложь к правде, тем сложнее угадать.</p></section>';
    html += '</div>';
    html += '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + esc(total) + '</span></h2></div>' +
      playersListHtml(room, { showVoted: true, votedIds: room.facts_submitted_ids }) +
      '<div class="legend"><span class="voted-mark">✓</span> уже прислал факты</div></aside>';
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Два факта и ложь»: угадываем ложь                                 //
  // ------------------------------------------------------------------ //

  function renderFactsGuessing(room) {
    var you = room.you;
    var isAuthor = you.id === room.fact_author_id;
    var authorName = room.fact_author_name || playerName(room, room.fact_author_id);
    var total = room.fact_total || 0;
    var guessed = room.fact_guessed_count || 0;
    var pct = total ? Math.round((guessed / total) * 100) : 0;
    var claims = room.fact_claims || [];
    var chosen = you.fact_guess;
    var hasChoice = chosen === 0 || chosen === 1 || chosen === 2;
    var number = room.fact_number || 1;
    var authorsTotal = room.fact_authors_total || 1;

    var html = gameHead(room, 'Два факта и ложь · Карточка ' + number + ' из ' + authorsTotal, '');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card guess-card facts-guess-card">';
    html += '<div class="facts-author-line"><span class="avatar ' + avatarClass(room.fact_author_id) + '">' + esc(initial(authorName)) + '</span><div class="facts-author-name"><div class="eyebrow">Утверждения о себе</div><h2>' + esc(authorName) + (isAuthor ? ' <span class="tag neutral">это ты</span>' : '') + '</h2></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на выбор</div></div></div>';
    if (isAuthor) {
      html += '<p class="hint">Остальные угадывают, какое из твоих утверждений — ложь. Твоя ложь подсвечена, но другие её не видят. Ждём их выбор.</p>';
      html += '<div class="vote-progress facts-progress"><span>Выбрали: <b>' + esc(guessed) + ' из ' + esc(total) + '</b></span><span class="bar"><span class="bar-fill" style="width:' + pct + '%"></span></span></div>';
    } else {
      html += '<p class="hint">Одно из трёх утверждений — ложь. Выбери его. Можно передумать, пока не ответят все.</p>';
    }
    html += '<div class="claim-list">';
    claims.forEach(function (text, i) {
      if (isAuthor) {
        var isLie = you.fact_lie === i;
        html += '<div class="claim-item static' + (isLie ? ' is-lie' : ' is-truth') + '">';
        html += '<span class="fact-num">' + (i + 1) + '</span>';
        html += '<div class="claim-text">' + esc(text) + '</div>';
        html += '<span class="claim-tag ' + (isLie ? 'lie' : 'truth') + '">' + (isLie ? 'ложь' : 'правда') + '</span>';
        html += '</div>';
      } else {
        var selected = chosen === i;
        html += '<button type="button" class="claim-item selectable' + (selected ? ' selected' : '') + '" data-action="lie" data-index="' + i + '">';
        html += '<span class="fact-num">' + (i + 1) + '</span>';
        html += '<span class="claim-text">' + esc(text) + '</span>';
        html += '<span class="claim-mark">' + (selected ? 'твой выбор' : 'это ложь?') + '</span>';
        html += '</button>';
      }
    });
    html += '</div>';
    if (!isAuthor) {
      html += '<div class="vote-progress facts-progress"><span>Угадали: <b>' + esc(guessed) + ' из ' + esc(total) + '</b></span><span class="bar"><span class="bar-fill" style="width:' + pct + '%"></span></span></div>';
      if (hasChoice) {
        html += '<p class="hint judge-hint">Ты выбрал утверждение <b>' + (chosen + 1) + '</b>. Можно передумать, пока не ответят все.</p>';
      } else {
        html += '<p class="hint judge-hint">Выбери утверждение, которое считаешь ложью. Если угадаешь — +1 очко.</p>';
      }
    }
    html += '</section>';
    html += '<section class="card tip-card"><b>Как угадать</b><p>Автор старается замаскировать ложь под правду. Подумай, что он мог придумать, чтобы вас запутать. Автор получает +1 за каждого, кто поверил в его ложь.</p></section>';
    html += '</div>';
    html += '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + esc(room.players.length) + '</span></h2></div>' +
      playersListHtml(room, { showVoted: true, votedIds: room.fact_guessed_ids, highlightFactAuthor: room.fact_author_id }) +
      '<div class="legend"><span class="voted-mark">✓</span> уже выбрал · автор не угадывает</div></aside>';
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Два факта и ложь»: разоблачение                                   //
  // ------------------------------------------------------------------ //

  function renderFactsReveal(room) {
    var you = room.you;
    var isHost = you.is_host;
    var authorName = room.fact_author_name || playerName(room, room.fact_author_id);
    var claims = room.fact_claims || [];
    var lie = room.fact_lie;
    var guesses = room.fact_guesses || [];
    var number = room.fact_number || 1;
    var authorsTotal = room.fact_authors_total || 1;
    var isLast = number >= authorsTotal;
    var missed = Math.max(0, (room.fact_total || 0) - (room.fact_guessed_count || 0));

    var html = gameHead(room, 'Разоблачение · Карточка ' + number + ' из ' + authorsTotal, 'radiant');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card guess-card facts-reveal-card">';
    html += '<div class="facts-author-line"><span class="avatar ' + avatarClass(room.fact_author_id) + '">' + esc(initial(authorName)) + '</span><div class="facts-author-name"><div class="eyebrow">Где была ложь</div><h2>' + esc(authorName) + '</h2></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">' + (isHost ? 'до автоперехода' : 'до следующей карточки') + '</div></div></div>';
    html += '<div class="claim-list">';
    claims.forEach(function (text, i) {
      var isLie = i === lie;
      var picked = guesses.filter(function (g) { return g.guess === i; });
      html += '<div class="claim-item static ' + (isLie ? 'is-lie' : 'is-truth') + '">';
      html += '<span class="fact-num">' + (i + 1) + '</span>';
      html += '<div class="claim-body"><div class="claim-text">' + esc(text) + '</div>';
      if (picked.length) {
        html += '<div class="votes-wrap claim-picks">';
        picked.forEach(function (g) {
          if (isLie) html += '<span class="vote-chip judge-yes">' + esc(g.voter_name) + ' <span class="arrow">→</span> <span class="target">угадал(а) +1</span></span>';
          else html += '<span class="vote-chip judge-no">' + esc(g.voter_name) + ' <span class="arrow">→</span> <span class="target">поверил(а) в ложь</span></span>';
        });
        html += '</div>';
      } else if (!isLie) {
        html += '<div class="claim-none">Никто не выбрал это утверждение.</div>';
      }
      html += '</div>';
      html += '<span class="claim-tag ' + (isLie ? 'lie' : 'truth') + '">' + (isLie ? 'ложь' : 'правда') + '</span>';
      html += '</div>';
    });
    html += '</div>';
    if (guesses.length === 0) {
      html += '<p class="hint claim-missed">Никто не успел выбрать — автору и угадывающим очков не досталось.</p>';
    } else if (missed > 0) {
      html += '<p class="hint claim-missed">Не успели выбрать: ' + esc(missed) + '. Они не получают очков, а автору за них ничего не начисляется.</p>';
    }
    html += '<div class="turn-points"><span class="turn-points-label">Очки за карточку</span><div class="votes-wrap">';
    if (room.fact_turn_points && room.fact_turn_points.length) {
      room.fact_turn_points.forEach(function (r) {
        html += '<span class="point-chip"><b>+' + esc(r.points) + '</b> ' + esc(playerName(room, r.id)) + '</span>';
      });
    } else {
      html += '<span class="hint">Никто не заработал очков на этой карточке.</span>';
    }
    html += '</div></div>';
    if (isHost) {
      html += '<div class="vote-foot facts-next-row"><span>' + (isLast ? 'Это была последняя карточка.' : 'Дальше — карточка ' + (number + 1) + ' из ' + authorsTotal + '.') + '</span>';
      html += '<button type="button" class="btn primary" data-action="facts-next">' + (isLast ? 'К итогам игры' : 'Следующая карточка') + '</button></div>';
    } else {
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>' + (isLast ? 'Ждём, пока хост откроет итоги игры.' : 'Ждём, пока хост откроет следующую карточку.') + '</span></div>';
    }
    html += '</section>';
    html += '<section class="card tip-card"><b>Как считаются очки</b><p>Каждый, кто выбрал ложное утверждение, получает +1. Автор получает +1 за каждого, кто поверил в ложь и выбрал правдивое утверждение. Кто не успел выбрать — не приносит очков ни себе, ни автору. Через 45 секунд карточка сменится сама.</p></section>';
    html += '</div>';
    html += '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + esc(room.players.length) + '</span></h2></div>' +
      playersListHtml(room, {}) + '</aside>';
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Два факта и ложь»: итоги игры                                     //
  // ------------------------------------------------------------------ //

  function factsSummaryHtml(room) {
    var html = '';
    (room.facts_summary || []).forEach(function (card, idx) {
      html += '<div class="summary-card">';
      html += '<div class="summary-author"><span class="fact-num">' + (idx + 1) + '</span><span class="player-name">' + esc(card.author_name) + '</span></div>';
      html += '<div class="claim-list compact">';
      (card.claims || []).forEach(function (text, i) {
        var isLie = i === card.lie;
        var picks = (card.guesses || []).filter(function (g) { return g.guess === i; }).map(function (g) { return g.voter_name; });
        html += '<div class="claim-item static compact ' + (isLie ? 'is-lie' : 'is-truth') + '">';
        html += '<span class="fact-num">' + (i + 1) + '</span>';
        html += '<div class="claim-body"><div class="claim-text">' + esc(text) + '</div>';
        if (picks.length) html += '<div class="claim-picks-inline">' + (isLie ? 'Угадали: ' : 'Поверили: ') + esc(picks.join(', ')) + '</div>';
        html += '</div>';
        html += '<span class="claim-tag ' + (isLie ? 'lie' : 'truth') + '">' + (isLie ? 'ложь' : 'правда') + '</span>';
        html += '</div>';
      });
      html += '</div></div>';
    });
    if (!(room.facts_summary || []).length) html += '<p class="hint">Карточек нет.</p>';
    return html;
  }

  function renderFactsResult(room) {
    var you = room.you;
    var isHost = you.is_host;
    var winner = null;
    (room.players || []).forEach(function (p) { if (p.id === room.facts_winner_id) winner = p; });

    var html = gameHead(room, 'Два факта и ложь · Итоги', winner ? 'radiant' : '');
    html += '<section class="result-hero ' + (winner ? 'facts' : 'neutral') + '">';
    html += '<div class="result-kicker">Игра ' + esc(room.round_number) + ' · Два факта и ложь</div>';
    html += '<h1>' + (winner ? 'Победил ' + esc(winner.name) + '!' : 'Ничья!') + '</h1>';
    html += '<p>' + esc(room.result_reason) + '</p>';
    html += '</section>';

    html += '<div class="result-grid">';

    var plus = {};
    (room.round_points || []).forEach(function (r) { plus[r.id] = r.points; });
    var sorted = room.players.slice().sort(function (a, b) { return b.score - a.score; });
    html += '<section class="card score-card">';
    html += '<div class="card-head"><h2>Счёт</h2><span class="count">за все игры</span></div>';
    html += '<ul class="score-list">';
    sorted.forEach(function (p) {
      var won = p.id === room.facts_winner_id;
      html += '<li class="score-item' + (won ? ' is-winner' : '') + '">';
      html += '<span class="avatar ' + avatarClass(p.id) + '">' + esc(initial(p.name)) + '</span>';
      html += '<span class="player-name">' + esc(p.name);
      if (p.id === you.id) html += '<span class="you-tag">Ты</span>';
      if (p.is_host) html += '<span class="host-tag">Хост</span>';
      if (won) html += '<span class="winner-tag">победитель</span>';
      html += '</span>';
      if (plus[p.id]) html += '<span class="score-plus">+' + esc(plus[p.id]) + ' за игру</span>';
      html += '<span class="score-total">' + esc(p.score) + ' ★</span>';
      html += '</li>';
    });
    html += '</ul>';
    var enoughPlayers = room.players.length >= room.min_players;
    html += '<div class="result-actions">';
    if (isHost) {
      html += '<button type="button" class="btn primary big" data-action="start"' + (enoughPlayers ? '' : ' disabled') + '>Играть ещё</button>';
      html += '<button type="button" class="btn secondary" data-action="to-lobby">В лобби</button>';
    } else {
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>Ждём, пока хост запустит новую игру.</span></div>';
    }
    html += '</div>';
    if (!enoughPlayers) html += '<p class="hint game-note">Для новой игры нужно минимум ' + esc(room.min_players) + ' игрока.</p>';
    html += '<p class="hint game-note">В лобби хост может сменить игру: «Кто шпион?», «Два факта и ложь», «Кто я?», «Dota-крокодил», «Дота-квиз» или «Кодовые имена».</p>';
    html += '</section>';

    html += '<section class="card facts-summary-card">';
    html += '<div class="card-head"><h2>Карточки</h2><span class="count">' + esc((room.facts_summary || []).length) + '</span></div>';
    html += factsSummaryHtml(room);
    html += '</section>';

    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Кто я?»: общие куски                                               //
  // ------------------------------------------------------------------ //

  function ensureWhoamiDraft() {
    var room = state.room;
    if (!room) return null;
    if (!state.whoamiDraft || state.whoamiDraft.code !== room.code || state.whoamiDraft.round !== room.round_number) {
      state.whoamiDraft = {
        code: room.code,
        round: room.round_number,
        text: room.you.whoami_candidate || ''
      };
    }
    return state.whoamiDraft;
  }

  function whoamiCandBtn(c, i, action, selected, mark, subHtml) {
    var html = '<button type="button" class="claim-item selectable' + (selected ? ' selected' : '') + '" data-action="' + action + '" data-cid="' + esc(c.id) + '">';
    html += '<span class="fact-num">' + (i + 1) + '</span>';
    html += '<span class="claim-body"><span class="claim-text">' + esc(c.text) + '</span>';
    html += '<span class="whoami-cand-author">' + subHtml + '</span></span>';
    html += '<span class="claim-mark">' + esc(mark) + '</span>';
    html += '</button>';
    return html;
  }

  function whoamiCandStatic(c, i, opts) {
    opts = opts || {};
    var html = '<div class="claim-item static' + (opts.chosen ? ' is-chosen' : '') + '">';
    html += '<span class="fact-num">' + (i + 1) + '</span>';
    html += '<div class="claim-body"><div class="claim-text">' + esc(c.text) + '</div>';
    html += '<div class="whoami-cand-author">предложил(а): ' + esc(c.author_name) + (opts.mine ? ' · это ты' : '') + '</div>';
    if (opts.voters) {
      if (opts.voters.length) {
        html += '<div class="votes-wrap whoami-voters">' + opts.voters.map(function (v) {
          return '<span class="vote-chip">' + esc(v.voter_name) + '</span>';
        }).join('') + '</div>';
      } else {
        html += '<div class="claim-none">Никто не голосовал.</div>';
      }
    }
    html += '</div>';
    if (opts.chosen) html += '<span class="claim-tag chosen">загадан</span>';
    html += '</div>';
    return html;
  }

  function whoamiPlayersAside(room, legendHtml, opts) {
    opts = opts || {};
    return '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + esc(room.players.length) + '</span></h2></div>' +
      playersListHtml(room, opts) +
      (legendHtml ? '<div class="legend">' + legendHtml + '</div>' : '') + '</aside>';
  }

  // ------------------------------------------------------------------ //
  //  «Кто я?»: предложение вариантов                                    //
  // ------------------------------------------------------------------ //

  function renderWhoamiSubmit(room) {
    var you = room.you;
    var isGuesser = !!you.is_whoami_guesser;
    var guesserName = room.whoami_guesser_name || playerName(room, room.whoami_guesser_id);
    var maxLen = (room.whoami_constraints && room.whoami_constraints.max_len) || 40;
    var submitted = room.whoami_submitted_count || 0;
    var total = room.whoami_suggesters_total || Math.max(0, room.players.length - 1);
    var pct = total ? Math.round((submitted / total) * 100) : 0;
    var cands = room.whoami_candidates || [];

    var html = gameHead(room, 'Кто я? · Варианты', 'whoami');
    html += '<div class="game-grid"><div class="game-main">';
    if (isGuesser) {
      html += '<section class="card guess-card whoami-card">';
      html += '<div class="vote-head"><div><div class="eyebrow">Ты отгадываешь</div><h2>Ты — загадка для остальных</h2>';
      html += '<p class="hint">Остальные придумывают, кем ты можешь быть, и скоро проголосуют, какой вариант станет загаданным. Ты видишь только список вариантов — какой из них выберут, узнаешь, когда придёт время отгадывать.</p></div>';
      html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на варианты</div></div></div>';
      html += '<div class="vote-progress"><span>Прислали варианты: <b>' + esc(submitted) + ' из ' + esc(total) + '</b></span><span class="bar"><span class="bar-fill" style="width:' + pct + '%"></span></span></div>';
      if (cands.length) {
        html += '<div class="claim-list whoami-cands">';
        cands.forEach(function (c, i) { html += whoamiCandStatic(c, i, {}); });
        html += '</div>';
      } else {
        html += '<p class="hint">Пока никто не предложил вариант. Как только кто-то пришлёт вариант, он появится здесь.</p>';
      }
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>Ждём, пока остальные предложат варианты…</span></div>';
      html += '</section>';
      html += '<section class="card tip-card"><b>Твоя задача</b><p>Когда остальные выберут, кем ты будешь, ты сможешь задавать им вопросы, на которые можно ответить только «да» или «нет». Например: «Я герой?», «Я из Radiant?», «Я предмет?». Потом выбери вариант из списка — попытка одна.</p></section>';
    } else {
      var saved = you.whoami_candidate || '';
      var draft = state.whoamiDraft;
      var value = (draft && draft.code === room.code && draft.round === room.round_number) ? draft.text : saved;
      html += '<form class="card facts-form-card whoami-form-card" data-action="whoami-submit" novalidate autocomplete="off">';
      html += '<div class="vote-head"><div><div class="eyebrow">Кто я? · Предлагаем варианты</div><h2>Кем может быть ' + esc(guesserName) + '?</h2>';
      html += '<p class="hint">Придумай один вариант, кем может быть ' + esc(guesserName) + ' в мире Dota 2: герой, предмет, игрок — что угодно. Когда варианты пришлют все, вы проголосуете, какой из них станет загаданным.</p></div>';
      html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на варианты</div></div></div>';
      html += '<div class="vote-progress"><span>Прислали варианты: <b>' + esc(submitted) + ' из ' + esc(total) + '</b></span><span class="bar"><span class="bar-fill" style="width:' + pct + '%"></span></span></div>';
      html += '<label class="field-label" for="whoami-input">Твой вариант</label>';
      html += '<input class="input whoami-input" id="whoami-input" maxlength="' + esc(maxLen) + '" placeholder="Например: Pudge, Invoker, Aegis…" value="' + esc(value) + '" autocapitalize="sentences">';
      html += '<button type="submit" class="btn primary big wide">' + (saved ? 'Обновить вариант' : 'Предложить вариант') + '</button>';
      html += '<p class="hint error" id="whoami-err"></p>';
      if (saved) {
        html += '<p class="hint facts-saved">Вариант сохранён: «' + esc(saved) + '». Пока не пришлют варианты все, его можно изменить.</p>';
      } else {
        html += '<p class="hint">Один игрок — один вариант, до ' + esc(maxLen) + ' символов. Если не все успеют, в голосование попадут только присланные варианты.</p>';
      }
      if (cands.length) {
        html += '<div class="whoami-submitted"><div class="field-label">Уже предложили</div><div class="votes-wrap">';
        cands.forEach(function (c) {
          html += '<span class="vote-chip whoami-chip' + (c.id === you.id ? ' own' : '') + '">' + esc(c.text) + ' <span class="chip-author">— ' + esc(c.author_name) + (c.id === you.id ? ' (ты)' : '') + '</span></span>';
        });
        html += '</div></div>';
      }
      html += '</form>';
      html += '<section class="card tip-card"><b>Как придумать вариант</b><p>Подойдёт кто или что угодно из Dota 2: герой (Pudge, Invoker), предмет (Aegis, Rapier), персонаж или игрок. Выбирайте варианты, которые интересно отгадывать вопросами «да/нет».</p></section>';
    }
    html += '</div>';
    html += whoamiPlayersAside(room, '<span class="voted-mark">✓</span> уже предложил вариант · «отгадывает» — не предлагает',
      { showVoted: true, votedIds: room.whoami_submitted_ids, guesserId: room.whoami_guesser_id });
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Кто я?»: голосование за загаданный вариант                        //
  // ------------------------------------------------------------------ //

  function renderWhoamiVote(room) {
    var you = room.you;
    var isGuesser = !!you.is_whoami_guesser;
    var guesserName = room.whoami_guesser_name || playerName(room, room.whoami_guesser_id);
    var cands = room.whoami_candidates || [];
    var voted = room.whoami_voted_count || 0;
    var total = room.whoami_suggesters_total || Math.max(0, room.players.length - 1);
    var pct = total ? Math.round((voted / total) * 100) : 0;

    var html = gameHead(room, 'Кто я? · Голосование', 'whoami');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card guess-card whoami-card">';
    if (isGuesser) {
      html += '<div class="vote-head"><div><div class="eyebrow">Ты отгадываешь</div><h2>Остальные выбирают, кем ты будешь</h2>';
      html += '<p class="hint">Сейчас они голосуют, какой из вариантов станет загаданным. Кто за что голосует и какой вариант лидирует, тебе не покажут. Ты узнаешь загаданное, когда начнёшь задавать вопросы «да/нет».</p></div>';
      html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на голосование</div></div></div>';
      html += '<div class="claim-list whoami-cands">';
      cands.forEach(function (c, i) { html += whoamiCandStatic(c, i, {}); });
      html += '</div>';
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>Ждём, пока остальные проголосуют…</span></div>';
      html += '</section>';
      html += '<section class="card tip-card"><b>Готовься</b><p>Как только голосование закончится, ты сможешь спрашивать у остальных: «Я герой?», «Я предмет?», «Я ношу это с собой?». Отвечать они будут только «да» или «нет». Потом у тебя будет один финальный ответ.</p></section>';
    } else {
      html += '<div class="vote-head"><div><div class="eyebrow">Кто я? · Голосование</div><h2>Какой вариант загадываем?</h2>';
      html += '<p class="hint">Выбери, кем станет <b>' + esc(guesserName) + '</b>. Он не увидит, кто за что голосует и какой вариант выбран, — только список вариантов. Как только проголосуют все, начнётся отгадывание.</p></div>';
      html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на голосование</div></div></div>';
      html += '<div class="vote-progress"><span>Проголосовали: <b>' + esc(voted) + ' из ' + esc(total) + '</b></span><span class="bar"><span class="bar-fill" style="width:' + pct + '%"></span></span></div>';
      html += '<div class="claim-list whoami-cands">';
      cands.forEach(function (c, i) {
        var selected = you.whoami_vote === c.id;
        html += whoamiCandBtn(c, i, 'whoami-vote', selected, selected ? 'твой выбор' : 'выбрать',
          'предложил(а): ' + esc(c.author_name) + (c.id === you.id ? ' · это ты' : ''));
      });
      html += '</div>';
      if (you.whoami_vote) {
        var myCand = null;
        cands.forEach(function (c) { if (c.id === you.whoami_vote) myCand = c; });
        html += '<p class="hint judge-hint">Ты выбрал(а): <b>' + esc(myCand ? myCand.text : '—') + '</b>. Можно передумать, пока не проголосуют все.</p>';
      } else {
        html += '<p class="hint judge-hint">Выбери вариант, который станет загаданным. Если никто не успеет или голоса разделятся, вариант выберется случайно.</p>';
      }
      html += '</section>';
      html += '<section class="card tip-card"><b>Как голосовать</b><p>Выбирай вариант, который интереснее всего отгадывать вопросами «да/нет» и на который можно ответить только «да» или «нет». Если все проголосуют раньше времени, голосование сразу закончится.</p></section>';
    }
    html += '</div>';
    html += whoamiPlayersAside(room, '<span class="voted-mark">✓</span> уже проголосовал · «отгадывает» — не голосует',
      { showVoted: true, votedIds: room.whoami_voted_ids, guesserId: room.whoami_guesser_id });
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Кто я?»: отгадывание                                              //
  // ------------------------------------------------------------------ //

  function renderWhoamiGuess(room) {
    var you = room.you;
    var isGuesser = !!you.is_whoami_guesser;
    var guesserName = room.whoami_guesser_name || playerName(room, room.whoami_guesser_id);
    var cands = room.whoami_candidates || [];
    var identity = room.whoami_identity_text || '';
    var pick = state.whoamiPick;

    var html = gameHead(room, 'Кто я? · Отгадывание', 'whoami');
    html += '<div class="game-grid"><div class="game-main">';
    if (isGuesser) {
      var pickCand = null;
      cands.forEach(function (c) { if (c.id === pick) pickCand = c; });
      html += '<section class="card guess-card whoami-card">';
      html += '<div class="vote-head"><div><div class="eyebrow">Ты отгадываешь</div><h2>Кто ты?</h2>';
      html += '<p class="hint">Остальные уже выбрали, кем ты будешь, но тебе это не покажут. Задавай им вопросы, на которые можно ответить только «да» или «нет»: «Я герой?», «Я из Radiant?», «Я предмет?». Когда будешь готов(а), выбери вариант и подтверди ответ — попытка одна.</p></div>';
      html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на ответ</div></div></div>';
      html += '<div class="claim-list whoami-cands">';
      cands.forEach(function (c, i) {
        var selected = pick === c.id;
        html += whoamiCandBtn(c, i, 'whoami-pick', selected, selected ? 'твой ответ' : 'выбрать',
          'предложил(а): ' + esc(c.author_name));
      });
      html += '</div>';
      if (pickCand) {
        html += '<p class="hint judge-hint">Ты выбираешь: <b>' + esc(pickCand.text) + '</b>. Если это правильный ответ — <b>+3 очка</b>, если нет — по <b>+1 очку</b> остальным. Передумать после подтверждения будет нельзя.</p>';
      } else {
        html += '<p class="hint judge-hint">Сначала выбери вариант, кем ты являешься. Угадаешь — <b>+3 очка</b>, не угадаешь — по <b>+1 очку</b> каждому из остальных.</p>';
      }
      html += '<button type="button" class="btn primary big wide whoami-confirm"' + (pickCand ? '' : ' disabled') + ' data-action="whoami-guess" data-cid="' + esc(pickCand ? pickCand.id : '') + '">' + (pickCand ? 'Я — ' + esc(pickCand.text) + '! Это мой финальный ответ' : 'Сначала выбери вариант') + '</button>';
      html += '</section>';
      html += '<section class="card tip-card"><b>Совет</b><p>Не спеши с финальным ответом: сначала сузь круг вопросов. Спрашивай про категорию (герой, предмет, способность), сторону (Radiant / Dire), роль и способности. Когда останется один-два варианта — выбирай.</p></section>';
    } else {
      html += '<section class="card guess-card whoami-card whoami-reveal-card">';
      html += '<div class="vote-head"><div><div class="eyebrow">Загаданный ответ · это знаете только вы</div><h2><span class="whoami-identity">' + esc(identity || '—') + '</span></h2>';
      html += '<p class="hint"><b>' + esc(guesserName) + '</b> пока не знает, кто он. Отвечай на его вопросы только «да» или «нет» — вслух или в общем чате. Не подсказывай слишком явно!</p></div>';
      html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на ответ</div></div></div>';
      html += '<div class="claim-list whoami-cands">';
      cands.forEach(function (c, i) {
        var chosen = identity !== '' && c.text === identity;
        html += whoamiCandStatic(c, i, { chosen: chosen, mine: c.id === you.id });
      });
      html += '</div>';
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>Ждём, пока ' + esc(guesserName) + ' задаёт вопросы и даёт финальный ответ…</span></div>';
      html += '<p class="hint judge-hint">Если ' + esc(guesserName) + ' угадает — <b>+3 очка</b> ему. Если ошибётся или не успеет — по <b>+1 очку</b> каждому из вас.</p>';
      html += '</section>';
      html += '<section class="card tip-card"><b>Как отвечать</b><p>На вопросы отгадывающего отвечай честно и только «да» или «нет» — вслух или в общем чате. Игра держится на честности: не называй ответ прямо.</p></section>';
    }
    html += '</div>';
    html += whoamiPlayersAside(room, '', { guesserId: room.whoami_guesser_id });
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Кто я?»: итоги игры                                               //
  // ------------------------------------------------------------------ //

  function renderWhoamiResult(room) {
    var you = room.you;
    var isHost = you.is_host;
    var winner = null;
    (room.players || []).forEach(function (p) { if (p.id === room.whoami_winner_id) winner = p; });
    var guesserName = room.whoami_guesser_name || playerName(room, room.whoami_guesser_id);
    var identity = room.whoami_identity_text;
    var guess = room.whoami_guess;
    var guessed = room.whoami_guessed;
    var cands = room.whoami_candidates || [];
    var votes = room.whoami_votes || [];

    var html = gameHead(room, 'Кто я? · Итоги', winner ? 'radiant' : '');
    html += '<section class="result-hero ' + (winner ? 'facts' : 'neutral') + '">';
    html += '<div class="result-kicker">Игра ' + esc(room.round_number) + ' · Кто я?</div>';
    html += '<h1>' + (winner ? 'Победил ' + esc(winner.name) + '!' : 'Ничья!') + '</h1>';
    html += '<p>' + esc(room.result_reason) + '</p>';
    html += '</section>';

    html += '<div class="result-grid">';
    var plus = {};
    (room.round_points || []).forEach(function (r) { plus[r.id] = r.points; });
    var sorted = room.players.slice().sort(function (a, b) { return b.score - a.score; });
    html += '<section class="card score-card">';
    html += '<div class="card-head"><h2>Счёт</h2><span class="count">за все игры</span></div>';
    html += '<ul class="score-list">';
    sorted.forEach(function (p) {
      var won = p.id === room.whoami_winner_id;
      html += '<li class="score-item' + (won ? ' is-winner' : '') + '">';
      html += '<span class="avatar ' + avatarClass(p.id) + '">' + esc(initial(p.name)) + '</span>';
      html += '<span class="player-name">' + esc(p.name);
      if (p.id === you.id) html += '<span class="you-tag">Ты</span>';
      if (p.is_host) html += '<span class="host-tag">Хост</span>';
      if (won) html += '<span class="winner-tag">победитель</span>';
      html += '</span>';
      if (plus[p.id]) html += '<span class="score-plus">+' + esc(plus[p.id]) + ' за игру</span>';
      html += '<span class="score-total">' + esc(p.score) + ' ★</span>';
      html += '</li>';
    });
    html += '</ul>';
    var enoughPlayers = room.players.length >= room.min_players;
    html += '<div class="result-actions">';
    if (isHost) {
      html += '<button type="button" class="btn primary big" data-action="start"' + (enoughPlayers ? '' : ' disabled') + '>Играть ещё</button>';
      html += '<button type="button" class="btn secondary" data-action="to-lobby">В лобби</button>';
    } else {
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>Ждём, пока хост запустит новую игру.</span></div>';
    }
    html += '</div>';
    if (!enoughPlayers) html += '<p class="hint game-note">Для новой игры нужно минимум ' + esc(room.min_players) + ' игрока.</p>';
    html += '<p class="hint game-note">В лобби хост может сменить игру: «Кто шпион?», «Два факта и ложь», «Кто я?», «Dota-крокодил», «Дота-квиз» или «Кодовые имена».</p>';
    html += '</section>';

    html += '<section class="card whoami-summary-card">';
    html += '<div class="card-head"><h2>Что было загадано</h2><span class="count">Кто я?</span></div>';
    if (identity) {
      html += '<div class="whoami-answer-row">';
      html += '<div class="whoami-answer"><div class="eyebrow">Загаданный ответ</div><div class="whoami-answer-text">' + esc(identity) + '</div></div>';
      html += '<div class="whoami-answer"><div class="eyebrow">Отвечал(а) ' + esc(guesserName) + '</div><div class="whoami-answer-text small">' + (guess ? esc(guess) : 'не успел(а) ответить') + '</div></div>';
      html += '</div>';
      var verdict;
      if (guessed === true) verdict = '<span class="whoami-verdict ok">Угадал(а)! +3 очка</span>';
      else if (room.whoami_timed_out) verdict = '<span class="whoami-verdict fail">Не успел(а) ответить — по +1 очку остальным</span>';
      else verdict = '<span class="whoami-verdict fail">Не угадал(а) — по +1 очку остальным</span>';
      html += '<p class="hint whoami-verdict-line">' + verdict + '</p>';
      html += '<div class="claim-list whoami-cands">';
      cands.forEach(function (c, i) {
        var cv = votes.filter(function (v) { return v.candidate_id === c.id; });
        html += whoamiCandStatic(c, i, {
          chosen: c.text === identity, mine: c.id === you.id,
          voters: votes.length ? cv : null
        });
      });
      html += '</div>';
      if (!votes.length) html += '<p class="hint">Голосования не было: вариант был один.</p>';
    } else {
      html += '<p class="hint">' + esc(room.result_reason) + '</p>';
    }
    html += '</section>';

    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Dota-крокодил»                                                     //
  // ------------------------------------------------------------------ //

  function crocDraftKey(room) {
    return room.code + ':' + room.round_number + ':' + (room.croc_turn || 0) + ':' + room.phase;
  }

  // ------------------------------------------------------------------ //
  //  «Dota-крокодил»: доска для рисования                                //
  // ------------------------------------------------------------------ //

  function crocBoardKey(room) {
    if (!room) return '';
    return room.code + ':' + room.round_number + ':' + (room.croc_turn || 0) + ':' +
      room.phase + ':' + (room.croc_draw_gen || 0);
  }

  function crocBoardLimits(room) {
    var c = (room && room.croc_constraints) || {};
    return {
      w: Number(c.draw_w) || 1000,
      h: Number(c.draw_h) || 640,
      colors: Number(c.draw_colors) || CROC_COLORS.length,
      minW: Number(c.draw_min_width) || 2,
      maxW: Number(c.draw_max_width) || 32,
      maxStrokes: Number(c.draw_max_strokes) || 400,
      maxPoints: Number(c.draw_max_points) || 6000,
      maxReq: Number(c.draw_max_points_per_request) || 600
    };
  }

  function crocColorCss(idx) {
    idx = Number(idx);
    if (idx === 7) return '#ffffff'; // ластик
    if (!(idx >= 0 && idx < CROC_COLORS.length)) idx = 0;
    return CROC_COLORS[idx];
  }

  function crocSetDrawError(msg) {
    state.crocDrawError = msg || '';
    var el = $('croc-draw-err');
    if (el) el.textContent = state.crocDrawError;
  }

  function crocTrackSidSeq(room) {
    var max = Number(state.crocSidSeq) || 0;
    ((room && room.croc_draw) || []).forEach(function (s) {
      if (Number(s.id) > max) max = Number(s.id);
    });
    (state.crocPending || []).forEach(function (s) {
      if (Number(s.sid) > max) max = Number(s.sid);
    });
    state.crocSidSeq = max;
  }

  // Сброс локальных (ещё не подтверждённых сервером) штрихов при смене слова/фазы/поколения доски.
  function crocDropLocalDrawing() {
    state.crocPending = [];
    state.crocActive = null;
    state.crocPointerId = null;
    state.crocEpoch = (Number(state.crocEpoch) || 0) + 1; // ответы старых запросов игнорируются
    state.crocSending = false;
    if (state.crocFlushTimer) {
      clearTimeout(state.crocFlushTimer);
      state.crocFlushTimer = null;
    }
    crocSetDrawError('');
  }

  // Убирает неудавшийся штрих из локальных и перерисовывает доску по серверу.
  function crocRemovePendingStroke(stroke) {
    var idx = state.crocPending.indexOf(stroke);
    if (idx !== -1) state.crocPending.splice(idx, 1);
    if (state.crocActive === stroke) {
      state.crocActive = null;
      state.crocPointerId = null;
    }
    if (state.room) syncCrocBoard(state.room, true);
  }

  function crocCanDraw() {
    var room = state.room;
    return !!(room && room.phase === 'croc_clue' && room.you && room.you.is_croc_explainer && $('croc-board'));
  }

  function drawCrocStroke(ctx, stroke) {
    var pts = (stroke && stroke.p) || [];
    if (pts.length < 2) return;
    var color = crocColorCss(stroke.c);
    var w = Math.max(1, Number(stroke.w) || 8);
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = w;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    if (pts.length === 2) {
      ctx.beginPath();
      ctx.arc(pts[0], pts[1], w / 2, 0, Math.PI * 2);
      ctx.fill();
      return;
    }
    ctx.beginPath();
    ctx.moveTo(pts[0], pts[1]);
    for (var i = 2; i < pts.length; i += 2) ctx.lineTo(pts[i], pts[i + 1]);
    ctx.stroke();
  }

  function paintCrocBoard(room, canvas) {
    canvas = canvas || $('croc-board');
    if (!canvas) return;
    var ctx = canvas.getContext && canvas.getContext('2d');
    if (!ctx) return;
    var lim = crocBoardLimits(room);
    if (canvas.width !== lim.w) canvas.width = lim.w;
    if (canvas.height !== lim.h) canvas.height = lim.h;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    var pending = state.crocPending || [];
    var pendingIds = {};
    for (var i = 0; i < pending.length; i++) pendingIds[pending[i].sid] = true;
    var strokes = (room && room.croc_draw) || [];
    for (var j = 0; j < strokes.length; j++) {
      // Локальный штрих ведущего уже нарисован целиком — серверную копию пропускаем,
      // чтобы не было рывков, пока очередная порция точек ещё в пути.
      if (pendingIds[strokes[j].id]) continue;
      drawCrocStroke(ctx, strokes[j]);
    }
    for (var k = 0; k < pending.length; k++) drawCrocStroke(ctx, pending[k]);
    var wrap = canvas.parentNode;
    if (wrap && wrap.classList) wrap.classList.toggle('has-ink', strokes.length > 0 || pending.length > 0);
  }

  function syncCrocBoard(room, force) {
    if (!room) return;
    var canvas = $('croc-board');
    if (!canvas) return;
    var key = crocBoardKey(room);
    var ver = room.croc_draw_version == null ? 0 : room.croc_draw_version;
    if (!force && canvas._crocKey === key && canvas._crocVer === ver) return;
    canvas._crocKey = key;
    canvas._crocVer = ver;
    crocTrackSidSeq(room);
    paintCrocBoard(room, canvas);
  }

  function crocEventPoint(ev, canvas, room) {
    var rect = canvas.getBoundingClientRect();
    if (!rect || !rect.width || !rect.height) return null;
    var lim = crocBoardLimits(room);
    var x = Math.round((ev.clientX - rect.left) / rect.width * lim.w);
    var y = Math.round((ev.clientY - rect.top) / rect.height * lim.h);
    return [Math.max(0, Math.min(lim.w, x)), Math.max(0, Math.min(lim.h, y))];
  }

  function crocFlushSoon(ms) {
    if (state.crocFlushTimer) return;
    state.crocFlushTimer = setTimeout(function () {
      state.crocFlushTimer = null;
      crocFlush();
    }, ms == null ? 140 : ms);
  }

  function crocFindSendable() {
    for (var i = 0; i < state.crocPending.length; i++) {
      var s = state.crocPending[i];
      if (!s.sending && !s.failed && s.sent < s.p.length / 2) return s;
    }
    return null;
  }

  function crocFlush() {
    if (state.crocSending) return;
    var s = state.session;
    var room = state.room;
    if (!s || !room) return;
    var stroke = crocFindSendable();
    if (!stroke) return;
    if (!crocCanDraw()) {
      crocDropLocalDrawing();
      return;
    }
    var lim = crocBoardLimits(room);
    var totalPairs = stroke.p.length / 2;
    var take = Math.min(lim.maxReq, totalPairs - stroke.sent);
    if (take <= 0) return;
    var offset = stroke.sent;
    var chunk = stroke.p.slice(offset * 2, (offset + take) * 2);
    var reqKey = crocBoardKey(room);
    var epoch = state.crocEpoch;
    stroke.sending = true;
    state.crocSending = true;
    stroke.sent = offset + take;
    api('POST', '/api/croc-draw', {
      code: s.code, player_id: s.player_id, token: s.token, gen: stroke.gen,
      stroke_id: stroke.sid, color: stroke.c, width: stroke.w, offset: offset, points: chunk
    }).then(function (res) {
      if (epoch !== state.crocEpoch) return; // доска уже сменилась/очищена — запрос устарел
      state.crocSending = false;
      stroke.sending = false;
      if (state.session !== s) return;
      setOffline(false);
      if (state.crocPendingKey !== reqKey || state.crocPending.indexOf(stroke) === -1) {
        // Ответ отменённого/старого хода: не откатываем состояние назад.
        if (res && res.state && crocBoardKey(res.state) === state.crocPendingKey) applyState(res.state);
        schedulePoll(150);
        crocFlush();
        return;
      }
      stroke.acked = offset + take;
      if (stroke.done && stroke.acked >= stroke.p.length / 2) {
        var idx = state.crocPending.indexOf(stroke);
        if (idx !== -1) state.crocPending.splice(idx, 1);
      }
      if (res && res.state) applyState(res.state);
      else if (state.room) syncCrocBoard(state.room, true);
      crocFlush();
    }, function (err) {
      if (epoch !== state.crocEpoch) {
        if (err && err.network && state.session === s) setOffline(true);
        return; // ответ на запрос старого поколения доски
      }
      state.crocSending = false;
      stroke.sending = false;
      if (state.session !== s) return;
      if (state.crocPendingKey !== reqKey || state.crocPending.indexOf(stroke) === -1) {
        if (err && err.network) setOffline(true);
        crocFlush();
        return;
      }
      stroke.sent = offset; // повторная отправка того же куска безопасна (offset)
      if (err && err.network) {
        setOffline(true);
        crocSetDrawError('Нет связи — рисунок отправится, когда связь вернётся.');
        crocFlushSoon(900);
        return;
      }
      // Сервер отклонил порцию (лимит, конфликт, устаревшее поколение, права):
      // убираем неподтверждённый локальный штрих, чтобы не показывать его только себе.
      crocRemovePendingStroke(stroke);
      crocSetDrawError((err && err.message) || 'Не удалось сохранить рисунок.');
      var code = err && err.code;
      if (code !== 'draw_full') schedulePoll(300);
    });
  }

  function crocOnPointerDown(ev) {
    if (!crocCanDraw() || state.crocClearing) return;
    var canvas = $('croc-board');
    if (!canvas || ev.target !== canvas) return;
    if (ev.pointerType === 'mouse' && ev.button !== 0) return;
    if (state.crocActive) return;
    var room = state.room;
    var pt = crocEventPoint(ev, canvas, room);
    if (!pt) return;
    ev.preventDefault();
    var lim = crocBoardLimits(room);
    var tool = Number(state.crocTool);
    if (!(tool >= 0 && tool < lim.colors)) tool = 0;
    var width = Math.max(lim.minW, Math.min(lim.maxW, Number(state.crocWidth) || 8));
    var stroke = {
      sid: ++state.crocSidSeq, gen: Number(room.croc_draw_gen) || 0,
      c: tool, w: width, p: [pt[0], pt[1]], sent: 0, acked: 0, sending: false, done: false
    };
    state.crocPending.push(stroke);
    state.crocActive = stroke;
    state.crocPointerId = ev.pointerId;
    if (!state.crocPendingKey) state.crocPendingKey = crocBoardKey(room);
    crocSetDrawError('');
    var ctx = canvas.getContext && canvas.getContext('2d');
    if (ctx) drawCrocStroke(ctx, stroke);
    var wrap = canvas.parentNode;
    if (wrap && wrap.classList) wrap.classList.add('has-ink');
    crocFlushSoon(80);
  }

  function crocOnPointerMove(ev) {
    var stroke = state.crocActive;
    if (!stroke || ev.pointerId !== state.crocPointerId) return;
    if (ev.pointerType === 'mouse' && ev.buttons != null && (ev.buttons & 1) === 0) {
      crocFinishStroke(ev);
      return;
    }
    var canvas = $('croc-board');
    if (!canvas) return;
    var pt = crocEventPoint(ev, canvas, state.room);
    if (!pt) return;
    ev.preventDefault();
    var last = stroke.p.length - 2;
    var lx = stroke.p[last];
    var ly = stroke.p[last + 1];
    var dx = pt[0] - lx;
    var dy = pt[1] - ly;
    if (dx * dx + dy * dy < 4) return;
    stroke.p.push(pt[0], pt[1]);
    var ctx = canvas.getContext && canvas.getContext('2d');
    if (ctx) {
      ctx.strokeStyle = crocColorCss(stroke.c);
      ctx.lineWidth = stroke.w;
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      ctx.beginPath();
      ctx.moveTo(lx, ly);
      ctx.lineTo(pt[0], pt[1]);
      ctx.stroke();
    }
    if (stroke.p.length / 2 - stroke.sent >= 90) crocFlush();
    else crocFlushSoon(140);
  }

  function crocFinishStroke(ev) {
    if (!state.crocActive) return;
    if (ev && ev.pointerId != null && ev.pointerId !== state.crocPointerId) return;
    var stroke = state.crocActive;
    stroke.done = true;
    state.crocActive = null;
    state.crocPointerId = null;
    if (state.crocFlushTimer) {
      clearTimeout(state.crocFlushTimer);
      state.crocFlushTimer = null;
    }
    crocFlush();
  }

  function crocBoardHtml(room, opts) {
    opts = opts || {};
    var editable = !!opts.editable;
    var hasInk = ((room.croc_draw || []).length > 0) || (editable && state.crocPending.length > 0);
    var html = '';
    if (editable) html += crocToolsHtml(room);
    html += '<div class="croc-board-wrap' + (editable ? ' is-editable' : ' is-readonly') + (hasInk ? ' has-ink' : '') + '">';
    html += '<canvas id="croc-board" class="croc-board" width="' + esc(crocBoardLimits(room).w) + '" height="' + esc(crocBoardLimits(room).h) + '" aria-label="Доска для рисования"' + (editable ? '' : ' aria-readonly="true"') + '>Твой браузер не поддерживает рисование на доске.</canvas>';
    var emptyText = editable ? 'Нарисуй здесь слово — остальные увидят рисунок вживую.' : (opts.emptyText || 'Ведущий ещё не начал рисовать.');
    html += '<div class="croc-board-empty" aria-hidden="true"><span>' + esc(emptyText) + '</span></div>';
    html += '</div>';
    if (editable) {
      html += '<p class="hint error croc-draw-error" id="croc-draw-err">' + esc(state.crocDrawError || '') + '</p>';
      html += '<p class="hint croc-draw-hint">Рисуй мышью или пальцем: остальные видят доску вживую. Ластик стирает белым, «Очистить» убирает весь рисунок.</p>';
    }
    return html;
  }

  function crocToolsHtml(room) {
    var lim = crocBoardLimits(room);
    var names = ['Чёрный', 'Красный', 'Оранжевый', 'Зелёный', 'Синий', 'Фиолетовый', 'Серый', 'Ластик'];
    var html = '<div class="croc-tools" role="toolbar" aria-label="Кисти и ластик">';
    html += '<div class="croc-tool-group"><span class="croc-tool-label">Цвет</span><div class="croc-swatches">';
    for (var i = 0; i < lim.colors && i < CROC_COLORS.length; i++) {
      var active = Number(state.crocTool) === i;
      if (i === 7) {
        html += '<button type="button" class="croc-tool-btn croc-eraser-btn' + (active ? ' is-active' : '') + '" data-action="croc-color" data-color="7" aria-pressed="' + (active ? 'true' : 'false') + '" title="Ластик">Ластик</button>';
      } else {
        html += '<button type="button" class="croc-swatch' + (active ? ' is-active' : '') + '" data-action="croc-color" data-color="' + i + '" style="--swatch:' + esc(CROC_COLORS[i]) + '" aria-label="' + esc(names[i] || ('Цвет ' + (i + 1))) + '" aria-pressed="' + (active ? 'true' : 'false') + '" title="' + esc(names[i] || ('Цвет ' + (i + 1))) + '"></button>';
      }
    }
    html += '</div></div>';
    html += '<div class="croc-tool-group"><span class="croc-tool-label">Кисть</span><div class="croc-widths">';
    CROC_WIDTHS.forEach(function (w) {
      if (w < lim.minW || w > lim.maxW) return;
      var on = Number(state.crocWidth) === w;
      var dot = Math.max(5, Math.round(w * 0.55));
      html += '<button type="button" class="croc-width-btn' + (on ? ' is-active' : '') + '" data-action="croc-width" data-width="' + w + '" aria-label="Толщина ' + w + '" aria-pressed="' + (on ? 'true' : 'false') + '" title="Толщина ' + w + '"><span style="width:' + dot + 'px;height:' + dot + 'px"></span></button>';
    });
    html += '</div></div>';
    html += '<button type="button" class="btn ghost small croc-clear-btn" data-action="croc-clear">Очистить</button>';
    html += '</div>';
    return html;
  }

  function crocWordCardHtml(word, opts) {
    opts = opts || {};
    if (!word) return '';
    var html = '<div class="croc-word-card' + (opts.clue ? ' is-clue' : '') + '">';
    html += '<div class="eyebrow">' + (opts.clue ? 'Твоё слово · объясни его, не называя' : 'Загаданное слово') + '</div>';
    html += '<div class="croc-word-name">' + esc(word.name) + '</div>';
    html += '<div class="croc-word-tags">';
    if (word.category_label) html += '<span class="tag neutral">' + esc(word.category_label) + '</span>';
    if (word.difficulty_label) html += '<span class="tag neutral">' + esc(word.difficulty_label) + '</span>';
    html += '</div>';
    html += '</div>';
    return html;
  }

  function crocFeedHtml(room, emptyText) {
    var feed = room.croc_feed || [];
    if (!feed.length) return '<p class="hint croc-feed-empty">' + esc(emptyText || 'Пока в ленте пусто.') + '</p>';
    var html = '<ul class="croc-feed">';
    feed.forEach(function (item) {
      var kindLabel = item.kind === 'clue' ? 'подсказка' : (item.kind === 'correct' ? 'в точку!' : 'догадка');
      var cls = 'croc-feed-item kind-' + esc(item.kind);
      if (item.author_id === room.you.id) cls += ' is-mine';
      html += '<li class="' + cls + '">';
      html += '<div class="croc-feed-meta"><span class="croc-feed-kind">' + kindLabel + '</span><span class="croc-feed-author">' + esc(item.author_name) + '</span></div>';
      html += '<div class="croc-feed-text">' + esc(item.text) + '</div>';
      html += '</li>';
    });
    html += '</ul>';
    return html;
  }

  function crocPlayersAside(room, legendHtml) {
    return '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + esc(room.players.length) + '</span></h2></div>' +
      playersListHtml(room, { explainerId: room.croc_explainer_id }) +
      (legendHtml ? '<div class="legend">' + legendHtml + '</div>' : '') + '</aside>';
  }

  function renderCrocClue(room) {
    var you = room.you;
    var isExplainer = !!you.is_croc_explainer;
    var isHost = you.is_host;
    var explainerName = room.croc_explainer_name || playerName(room, room.croc_explainer_id);
    var turn = room.croc_turn || 1;
    var total = room.croc_total || 0;
    var constraints = room.croc_constraints || {};
    var clueMax = constraints.clue_max_len || 160;
    var guessMax = constraints.guess_max_len || 60;
    var dk = crocDraftKey(room);

    var html = gameHead(room, 'Dota-крокодил · Слово ' + turn + ' из ' + total, '');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card croc-card">';
    html += '<div class="vote-head"><div><div class="eyebrow">Dota-крокодил · Слово ' + esc(turn) + ' из ' + esc(total) + '</div>';
    html += '<h2>' + (isExplainer ? 'Ты рисуешь слово' : esc(explainerName) + ' рисует слово') + '</h2>';
    html += '<p class="hint">' + (isExplainer
      ? 'Нарисуй загаданное слово на доске — остальные видят рисунок вживую и пишут догадки в ленту. Само слово и однокоренные на доске не пиши. Если рисовать неудобно, ниже можно подсказать текстом.'
      : 'Смотри на доску ведущего и пиши догадки в ленту. Ошибаться можно сколько угодно раз — первое верное совпадение сразу закроет ход.') + '</p></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на рисунок и догадки</div></div></div>';

    if (isExplainer) {
      html += crocWordCardHtml(you.croc_word, { clue: true });
    }

    html += '<div class="croc-board-block"><div class="field-label">' + (isExplainer ? 'Доска · рисуй слово' : 'Доска ведущего') + '</div>';
    html += crocBoardHtml(room, {
      editable: isExplainer,
      emptyText: 'Ведущий ещё не начал рисовать — подсказки могут появиться в ленте.'
    });
    html += '</div>';

    html += '<div class="croc-feed-wrap"><div class="field-label">Лента хода</div>';
    html += crocFeedHtml(room, isExplainer
      ? 'Рисунок увидят все. Текстовые подсказки и догадки появятся здесь.'
      : (room.croc_draw && room.croc_draw.length
        ? 'Рисунок уже на доске — пиши первую догадку.'
        : 'Ждём, пока ведущий начнёт рисовать или подскажет текстом.'));
    html += '</div>';

    if (isExplainer) {
      var clueDraft = state.crocClueDraft && state.crocClueDraft.key === dk ? state.crocClueDraft.text : '';
      html += '<details class="croc-text-fallback"' + (state.crocTextOpen ? ' open' : '') + '>';
      html += '<summary class="croc-text-toggle">Подсказать текстом (если рисовать неудобно)</summary>';
      html += '<form class="croc-form" data-action="croc-clue" novalidate autocomplete="off">';
      html += '<label class="field-label" for="croc-clue-input">Новая текстовая подсказка</label>';
      html += '<div class="croc-form-row"><input class="input" id="croc-clue-input" maxlength="' + esc(clueMax) + '" placeholder="Например: предмет, который снимает дебаффы…" value="' + esc(clueDraft) + '" autocapitalize="sentences"><button type="submit" class="btn primary">Подсказать</button></div>';
      html += '<p class="hint error" id="croc-err"></p>';
      html += '<p class="hint">До ' + esc(clueMax) + ' символов. Подсказку и догадки видят все игроки комнаты.</p>';
      html += '</form></details>';
    } else {
      var guessDraft = state.crocGuessDraft && state.crocGuessDraft.key === dk ? state.crocGuessDraft.text : '';
      html += '<form class="croc-form" data-action="croc-guess" novalidate autocomplete="off">';
      html += '<label class="field-label" for="croc-guess-input">Твоя догадка</label>';
      html += '<div class="croc-form-row"><input class="input" id="croc-guess-input" maxlength="' + esc(guessMax) + '" placeholder="Например: Pudge, Aegis, Хук…" value="' + esc(guessDraft) + '" autocapitalize="sentences"><button type="submit" class="btn primary">Угадать</button></div>';
      html += '<p class="hint error" id="croc-guess-err"></p>';
      html += '<p class="hint">До ' + esc(guessMax) + ' символов. Регистр, ё/е, апострофы и пунктуация не важны; синонимы и частые варианты написания принимаются.</p>';
      html += '</form>';
    }

    if (isExplainer || isHost) {
      html += '<div class="croc-skip-row"><button type="button" class="btn ghost small danger-text" data-action="croc-skip">Пропустить слово</button><span class="hint">Слово раскроется без очков — пригодится, если объяснить не выходит.</span></div>';
    }
    html += '</section>';

    if (isExplainer) {
      html += '<section class="card tip-card"><b>Как рисовать</b><p>Рисуй предметы, способности и сценки так, чтобы свои поняли: для героя — силуэт и узнаваемые детали, для предмета — что он делает, для сценки — ситуацию на карте. Не пиши само слово и однокоренные — за это отвечает ведущий, а догадки пишут остальные.</p></section>';
    } else {
      html += '<section class="card tip-card"><b>Как угадывать</b><p>Смотри на рисунок и пиши версии сразу, даже если не уверен: неверные догадки не штрафуются. Если ведущий нарисовал конкретный предмет или героя — пробуй и сленговое название, и полное имя.</p></section>';
    }

    html += '</div>';
    html += crocPlayersAside(room, '<span class="asker-mark">рисует</span> ведущий этого слова');
    html += '</div>';
    return html;
  }

  function renderCrocReveal(room) {
    var isHost = room.you.is_host;
    var turn = room.croc_turn || 1;
    var total = room.croc_total || 0;
    var word = room.croc_word;
    var guessedBy = room.croc_guessed_by_id;
    var guessedName = room.croc_guessed_by_name || (guessedBy ? playerName(room, guessedBy) : '');
    var explainerName = room.croc_explainer_name || playerName(room, room.croc_explainer_id);
    var headline = guessedBy ? 'Слово разгадано!' : (room.croc_timed_out ? 'Время вышло' : 'Слово пропущено');
    var note = guessedBy
      ? '<b>' + esc(guessedName) + '</b> угадал(а) слово: +2 очка угадавшему и +1 ведущему.'
      : 'В этом ходу никто не получил очков.';

    var html = gameHead(room, 'Dota-крокодил · Разгадка', guessedBy ? 'radiant' : '');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card croc-card croc-reveal">';
    html += '<div class="vote-head"><div><div class="eyebrow">Слово ' + esc(turn) + ' из ' + esc(total) + ' · Разгадка</div>';
    html += '<h2>' + headline + '</h2>';
    html += '<p class="hint">' + note + '</p></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">до следующего слова</div></div></div>';

    html += '<div class="croc-reveal-grid">';
    html += crocWordCardHtml(word, {});
    html += '<div class="croc-reveal-info">';
    html += '<div class="reveal-row"><div class="reveal-label">Ведущий</div><div class="reveal-value">' + esc(explainerName) + '</div></div>';
    html += '<div class="reveal-row"><div class="reveal-label">Угадал(а)</div><div class="reveal-value">' + (guessedBy ? esc(guessedName) : '—') + '</div></div>';
    html += '</div></div>';

    if (room.croc_draw && room.croc_draw.length) {
      html += '<div class="croc-board-block croc-reveal-board"><div class="field-label">Рисунок ведущего</div>';
      html += crocBoardHtml(room, { editable: false, emptyText: '' });
      html += '</div>';
    }

    html += '<div class="croc-feed-wrap"><div class="field-label">Лента хода</div>';
    html += crocFeedHtml(room, 'В этом ходу не было ни подсказок, ни догадок.');
    html += '</div>';
    html += '</section>';

    if (isHost) {
      html += '<div class="croc-actions"><button type="button" class="btn primary big" data-action="croc-next">' + (turn >= total ? 'Показать итоги' : 'Следующее слово') + '</button><span class="hint">Или подожди — слово сменится само.</span></div>';
    } else {
      html += '<div class="waiting-box"><span class="pulse-dot"></span><span>Ждём, пока хост откроет следующее слово…</span></div>';
      html += '<p class="hint">Если хост не нажмёт кнопку, следующее слово начнётся само, когда выйдет время.</p>';
    }

    html += '</div>';
    html += crocPlayersAside(room, '<span class="asker-mark">объяснял(а)</span> ведущий этого слова');
    html += '</div>';
    return html;
  }

  function renderCrocResult(room) {
    var you = room.you;
    var isHost = you.is_host;
    var winner = null;
    (room.players || []).forEach(function (p) { if (p.id === room.croc_winner_id) winner = p; });
    var summary = room.croc_summary || [];

    var html = gameHead(room, 'Dota-крокодил · Итоги', winner ? 'radiant' : '');
    html += '<section class="result-hero ' + (winner ? 'facts' : 'neutral') + '">';
    html += '<div class="result-kicker">Игра ' + esc(room.round_number) + ' · Dota-крокодил</div>';
    html += '<h1>' + (winner ? 'Победил ' + esc(winner.name) + '!' : 'Ничья!') + '</h1>';
    html += '<p>' + esc(room.result_reason) + '</p>';
    html += '</section>';

    html += '<div class="result-grid">';
    var plus = {};
    (room.round_points || []).forEach(function (r) { plus[r.id] = r.points; });
    var sorted = room.players.slice().sort(function (a, b) { return b.score - a.score; });
    html += '<section class="card score-card">';
    html += '<div class="card-head"><h2>Счёт</h2><span class="count">за все игры</span></div>';
    html += '<ul class="score-list">';
    sorted.forEach(function (p) {
      var won = p.id === room.croc_winner_id;
      html += '<li class="score-item' + (won ? ' is-winner' : '') + '">';
      html += '<span class="avatar ' + avatarClass(p.id) + '">' + esc(initial(p.name)) + '</span>';
      html += '<span class="player-name">' + esc(p.name);
      if (p.id === you.id) html += '<span class="you-tag">Ты</span>';
      if (p.is_host) html += '<span class="host-tag">Хост</span>';
      if (won) html += '<span class="winner-tag">победитель</span>';
      html += '</span>';
      if (plus[p.id]) html += '<span class="score-plus">+' + esc(plus[p.id]) + ' за игру</span>';
      html += '<span class="score-total">' + esc(p.score) + ' ★</span>';
      html += '</li>';
    });
    html += '</ul>';
    var enoughPlayers = room.players.length >= room.min_players;
    html += '<div class="result-actions">';
    if (isHost) {
      html += '<button type="button" class="btn primary big" data-action="start"' + (enoughPlayers ? '' : ' disabled') + '>Играть ещё</button>';
      html += '<button type="button" class="btn secondary" data-action="to-lobby">В лобби</button>';
    } else {
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>Ждём, пока хост запустит новую игру.</span></div>';
    }
    html += '</div>';
    if (!enoughPlayers) html += '<p class="hint game-note">Для новой игры нужно минимум ' + esc(room.min_players) + ' игрока.</p>';
    html += '<p class="hint game-note">В лобби хост может сменить игру: «Кто шпион?», «Два факта и ложь», «Кто я?», «Dota-крокодил», «Дота-квиз» или «Кодовые имена».</p>';
    html += '</section>';

    html += '<section class="card croc-summary-card">';
    html += '<div class="card-head"><h2>Как играли</h2><span class="count">' + summary.length + ' слов</span></div>';
    if (!summary.length) {
      html += '<p class="hint">' + esc(room.result_reason) + '</p>';
    } else {
      html += '<ul class="croc-summary">';
      summary.forEach(function (t, i) {
        var ptsHtml = '';
        (t.points || []).forEach(function (x) {
          ptsHtml += '<span class="croc-point">' + esc(playerName(room, x.id)) + ' +' + esc(x.points) + '</span>';
        });
        html += '<li class="croc-summary-item">';
        html += '<span class="fact-num">' + (i + 1) + '</span>';
        html += '<div class="croc-summary-body">';
        html += '<div class="croc-summary-word">' + esc(t.word_name) + '</div>';
        html += '<div class="croc-summary-meta">';
        if (t.category_label) html += '<span class="tag neutral">' + esc(t.category_label) + '</span>';
        if (t.difficulty_label) html += '<span class="tag neutral">' + esc(t.difficulty_label) + '</span>';
        html += '<span class="croc-summary-person">ведущий: ' + esc(t.explainer_name) + '</span>';
        if (t.guessed_by_id) {
          html += '<span class="croc-summary-person is-guessed">угадал(а): ' + esc(t.guessed_by_name || playerName(room, t.guessed_by_id)) + '</span>';
        } else if (t.skipped) {
          html += '<span class="croc-summary-person">пропущено</span>';
        } else {
          html += '<span class="croc-summary-person">время вышло</span>';
        }
        html += '</div>';
        if (ptsHtml) html += '<div class="croc-points">' + ptsHtml + '</div>';
        html += '</div></li>';
      });
      html += '</ul>';
    }
    html += '</section>';

    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Дота-квиз»: вопрос, разгадка, итоги                               //
  // ------------------------------------------------------------------ //

  function quizOptionLetter(i) {
    return 'ABCD'.charAt(i) || String(i + 1);
  }

  function renderQuizQuestion(room) {
    var you = room.you;
    var total = room.quiz_total || 5;
    var number = room.quiz_number || 1;
    var options = room.quiz_options || [];
    var chosen = you.quiz_answer;
    var hasChoice = chosen !== null && chosen !== undefined;
    var totalPlayers = room.quiz_participants_total || room.players.length;
    var answeredIds = room.quiz_answered_ids || [];
    var answered = room.quiz_answered_count || 0;
    var pct = totalPlayers ? Math.round((answered / totalPlayers) * 100) : 0;

    var html = gameHead(room, 'Дота-квиз · Вопрос ' + number + ' из ' + total, 'quiz');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card quiz-card">';
    html += '<div class="vote-head"><div><div class="eyebrow">Вопрос ' + esc(number) + ' из ' + esc(total) + ' · ' + esc(room.quiz_category_label || 'Dota 2') + '</div><h2>Угадай по описанию</h2><p class="hint">' + (hasChoice ? 'Ответ принят и зафиксирован. Ждём остальных — правильный вариант откроется, когда ответят все или выйдет время.' : 'Выбери один из четырёх вариантов. Ответ нельзя поменять: за верный +2, а первый верный получит ещё +1 за скорость.') + '</p></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на ответ</div></div></div>';
    html += '<div class="quiz-desc-wrap"><span class="tag quiz-cat">' + esc(room.quiz_category_label || 'Dota 2') + '</span><div class="quiz-desc">' + esc(room.quiz_description || '') + '</div></div>';
    html += '<div class="quiz-options">';
    options.forEach(function (o, i) {
      var selected = hasChoice && o.id === chosen;
      var cls = 'quiz-option' + (selected ? ' selected' : '');
      html += '<button type="button" class="' + cls + '" data-action="quiz-answer" data-option="' + esc(o.id) + '"' + (hasChoice ? ' disabled' : '') + '>';
      html += '<span class="quiz-opt-key">' + quizOptionLetter(i) + '</span>';
      html += '<span class="quiz-opt-name">' + esc(o.name) + '</span>';
      html += '<span class="quiz-opt-mark">' + (selected ? 'твой выбор' : (hasChoice ? '' : 'выбрать')) + '</span>';
      html += '</button>';
    });
    html += '</div>';
    html += '<div class="vote-progress quiz-progress"><span>Ответили: <b>' + esc(answered) + ' из ' + esc(totalPlayers) + '</b></span><span class="bar"><span class="bar-fill" style="width:' + pct + '%"></span></span></div>';
    html += '</section>';
    html += '<section class="card tip-card"><b>Как отвечать</b><p>Читай описание до конца: в нём могут быть способности, роли или особенности предмета. Если сомневаешься — вспомни, кому из героев или какой вещи это точно подходит. Быстрый верный ответ приносит бонус +1.</p></section>';
    html += '</div>';
    html += '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + esc(totalPlayers) + '</span></h2></div>' +
      playersListHtml(room, { showVoted: true, votedIds: answeredIds }) +
      '<div class="legend"><span class="voted-mark">✓</span> уже ответил(а) · правильный ответ скрыт до разгадки</div></aside>';
    html += '</div>';
    return html;
  }

  function renderQuizReveal(room) {
    var you = room.you;
    var isHost = you.is_host;
    var total = room.quiz_total || 5;
    var number = room.quiz_number || 1;
    var isLast = number >= total;
    var options = room.quiz_options || [];
    var correctId = room.quiz_correct_id;
    var answers = room.quiz_answers || [];
    var timedOut = !!room.quiz_timed_out;
    var firstName = room.quiz_first_correct_name;
    var answeredIds = room.quiz_answered_ids || [];
    var correctCount = 0;
    answers.forEach(function (a) { if (a.correct) correctCount++; });

    var html = gameHead(room, 'Дота-квиз · Разгадка ' + number + ' из ' + total, 'radiant');
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card quiz-card quiz-reveal-card">';
    html += '<div class="vote-head"><div><div class="eyebrow">Разгадка · вопрос ' + esc(number) + ' из ' + esc(total) + ' · ' + esc(room.quiz_category_label || 'Dota 2') + '</div><h2>Правильный ответ: <span class="quiz-correct">' + esc(room.quiz_correct_name || '—') + '</span></h2></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">' + (isHost ? 'до автоперехода' : 'до след. вопроса') + '</div></div></div>';
    html += '<div class="quiz-desc-wrap"><div class="quiz-desc small">' + esc(room.quiz_description || '') + '</div></div>';
    html += '<div class="quiz-options reveal">';
    options.forEach(function (o, i) {
      var correct = o.id === correctId;
      var picks = answers.filter(function (a) { return a.option_id === o.id; });
      var cls = 'quiz-option static' + (correct ? ' is-correct' : '') + (!correct && picks.length ? ' is-wrong' : '');
      html += '<div class="' + cls + '">';
      html += '<span class="quiz-opt-key">' + quizOptionLetter(i) + '</span>';
      html += '<div class="quiz-opt-body"><div class="quiz-opt-name">' + esc(o.name) + '</div>';
      if (picks.length) {
        html += '<div class="votes-wrap quiz-picks">';
        picks.forEach(function (a) {
          if (correct) {
            html += '<span class="vote-chip judge-yes">' + esc(a.player_name) + ' <span class="arrow">→</span> <span class="target">' + (a.points ? '+' + esc(a.points) : 'верно, 0') + '</span></span>';
          } else {
            html += '<span class="vote-chip judge-no">' + esc(a.player_name) + ' <span class="arrow">→</span> <span class="target">мимо</span></span>';
          }
        });
        html += '</div>';
      } else if (correct) {
        html += '<div class="claim-none">Никто не выбрал этот вариант.</div>';
      }
      html += '</div>';
      html += '<span class="quiz-opt-mark' + (correct ? ' correct' : '') + '">' + (correct ? 'правильный ответ' : '') + '</span>';
      html += '</div>';
    });
    html += '</div>';
    html += '<div class="quiz-reveal-notes">';
    if (timedOut) html += '<span class="tag bad">время вышло — ответили не все</span>';
    if (firstName) html += '<span class="tag ok">первым(ой) верно: ' + esc(firstName) + ' · +1 за скорость</span>';
    else if (correctCount === 0) html += '<span class="tag neutral">верно не ответил никто</span>';
    html += '</div>';
    html += '<div class="quiz-actions">';
    if (isHost) {
      html += '<button type="button" class="btn primary big" data-action="quiz-next">' + (isLast ? 'Показать итоги' : 'Следующий вопрос') + '</button>';
    } else {
      html += '<div class="waiting-box"><span class="pulse-dot"></span><span>Ждём, пока хост откроет ' + (isLast ? 'итоги' : 'следующий вопрос') + '. Через 20 секунд всё переключится само.</span></div>';
    }
    html += '</div>';
    html += '<p class="hint game-note">Верный ответ: +2 (первому верно ответившему — +3 с бонусом за скорость).</p>';
    html += '</section>';
    html += '</div>';
    html += '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + esc(room.players.length) + '</span></h2></div>' +
      playersListHtml(room, { showVoted: true, votedIds: answeredIds }) +
      '<div class="legend"><span class="voted-mark">✓</span> уже ответил(а)</div></aside>';
    html += '</div>';
    return html;
  }

  function renderQuizResult(room) {
    var you = room.you;
    var isHost = you.is_host;
    var winner = null;
    room.players.forEach(function (p) { if (p.id === room.quiz_winner_id) winner = p; });
    var summary = room.quiz_summary || [];
    var plus = {};
    (room.round_points || []).forEach(function (r) { plus[r.id] = r.points; });

    var html = gameHead(room, 'Дота-квиз · Итоги', winner ? 'radiant' : '');
    html += '<section class="result-hero ' + (winner ? 'facts' : 'neutral') + '">';
    html += '<div class="result-kicker">Игра ' + esc(room.round_number) + ' · Дота-квиз</div>';
    html += '<h1>' + (winner ? 'Победил ' + esc(winner.name) + '!' : 'Ничья!') + '</h1>';
    html += '<p>' + esc(room.result_reason) + '</p>';
    html += '</section>';

    html += '<div class="result-grid">';
    var sorted = room.players.slice().sort(function (a, b) { return b.score - a.score; });
    html += '<section class="card score-card">';
    html += '<div class="card-head"><h2>Счёт</h2><span class="count">за все игры</span></div>';
    html += '<ul class="score-list">';
    sorted.forEach(function (p) {
      var won = p.id === room.quiz_winner_id;
      html += '<li class="score-item' + (won ? ' is-winner' : '') + '">';
      html += '<span class="avatar ' + avatarClass(p.id) + '">' + esc(initial(p.name)) + '</span>';
      html += '<span class="player-name">' + esc(p.name);
      if (p.id === you.id) html += '<span class="you-tag">Ты</span>';
      if (p.is_host) html += '<span class="host-tag">Хост</span>';
      if (won) html += '<span class="winner-tag">победитель</span>';
      html += '</span>';
      if (plus[p.id]) html += '<span class="score-plus">+' + esc(plus[p.id]) + ' за игру</span>';
      html += '<span class="score-total">' + esc(p.score) + ' ★</span>';
      html += '</li>';
    });
    html += '</ul>';
    var enoughPlayers = room.players.length >= room.min_players;
    html += '<div class="result-actions">';
    if (isHost) {
      html += '<button type="button" class="btn primary big" data-action="start"' + (enoughPlayers ? '' : ' disabled') + '>Играть ещё</button>';
      html += '<button type="button" class="btn secondary" data-action="to-lobby">В лобби</button>';
    } else {
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>Ждём, пока хост запустит новую игру или сменит её в лобби.</span></div>';
    }
    html += '</div>';
    if (!enoughPlayers) html += '<p class="hint game-note">Для новой игры нужно минимум ' + esc(room.min_players) + ' игрока.</p>';
    html += '<p class="hint game-note">В лобби хост может сменить игру: «Кто шпион?», «Два факта и ложь», «Кто я?», «Dota-крокодил», «Дота-квиз» или «Кодовые имена».</p>';
    html += '</section>';

    html += '<section class="card quiz-summary-card">';
    html += '<div class="card-head"><h2>Как отвечали</h2><span class="count">' + esc(summary.length) + ' вопр.</span></div>';
    if (!summary.length) {
      html += '<p class="hint">' + esc(room.result_reason) + '</p>';
    } else {
      html += '<ul class="quiz-summary">';
      summary.forEach(function (q) {
        html += '<li class="quiz-summary-item">';
        html += '<div class="quiz-summary-head"><span class="fact-num">' + esc(q.number) + '</span><div class="quiz-summary-title"><div class="quiz-summary-correct">' + esc(q.correct_name) + '</div><div class="quiz-summary-meta"><span class="tag neutral">' + esc(q.category_label) + '</span>';
        if (q.timed_out) html += '<span class="tag bad">время вышло</span>';
        if (q.first_correct_name) html += '<span class="tag ok">первым(ой) верно: ' + esc(q.first_correct_name) + '</span>';
        html += '</div></div></div>';
        html += '<div class="quiz-summary-desc">' + esc(q.description) + '</div>';
        html += '<div class="quiz-summary-answers">';
        var answers = q.answers || [];
        if (!answers.length) html += '<span class="hint">Нет данных об ответах.</span>';
        answers.forEach(function (a) {
          var cls = a.correct ? 'judge-yes' : (a.option_id ? 'judge-no' : '');
          html += '<span class="vote-chip ' + cls + '">' + esc(a.player_name) + ' <span class="arrow">→</span> <span class="target">' + (a.option_name ? esc(a.option_name) : 'не ответил(а)') + '</span>' + (a.points ? ' <b>+' + esc(a.points) + '</b>' : '') + '</span>';
        });
        html += '</div></li>';
      });
      html += '</ul>';
    }
    html += '</section>';
    html += '</div>';
    return html;
  }

  // ------------------------------------------------------------------ //
  //  «Кодовые имена: Dota 2»: подсказка, отгадывание, итоги            //
  // ------------------------------------------------------------------ //

  function cnTeamLabel(team) {
    return team === 'radiant' ? 'Radiant' : (team === 'dire' ? 'Dire' : '—');
  }

  function cnTeamClass(team) {
    return team === 'radiant' ? 'radiant' : (team === 'dire' ? 'dire' : 'neutral');
  }

  function cnOwnerLabel(owner) {
    if (owner === 'radiant') return 'Radiant';
    if (owner === 'dire') return 'Dire';
    if (owner === 'neutral') return 'нейтральная';
    if (owner === 'assassin') return 'Убийца';
    return '';
  }

  function cnClueKey(room) {
    if (!room) return '';
    return room.code + ':' + room.round_number + ':' + (room.phase || '') + ':' + (room.codenames_log ? room.codenames_log.length : 0);
  }

  function cnTeamsHtml(room) {
    var teams = room.codenames_teams || {};
    var rem = room.codenames_remaining || {};
    var turn = room.codenames_turn_team;
    var html = '<div class="cn-teams">';
    ['radiant', 'dire'].forEach(function (team) {
      var members = teams[team] || [];
      var cls = 'cn-team ' + team + (team === turn ? ' is-turn' : '');
      html += '<div class="' + cls + '"><div class="cn-team-head"><span class="cn-team-name">' + cnTeamLabel(team) + '</span>';
      if (team === turn) html += '<span class="tag ok">ходит</span>';
      html += '<span class="cn-team-left">осталось: <b>' + esc(rem[team] != null ? rem[team] : 0) + '</b></span></div>';
      html += '<div class="cn-team-members">';
      members.forEach(function (m) {
        html += '<span class="cn-member' + (m.is_captain ? ' is-captain' : '') + (m.id === room.you.id ? ' is-you' : '') + '">' + esc(m.name) + (m.is_captain ? ' <b>капитан</b>' : '') + '</span>';
      });
      html += '</div></div>';
    });
    html += '</div>';
    return html;
  }

  function cnBoardHtml(room, interactive) {
    var you = room.you;
    var canGuess = !!interactive && !!you.codenames_can_guess;
    var board = room.codenames_board || [];
    var html = '<div class="cn-board' + (canGuess ? ' is-interactive' : '') + '">';
    board.forEach(function (card) {
      var showOwner = card.owner !== null && card.owner !== undefined;
      var cls = 'cn-card ' + (showOwner ? 'cn-owner-' + card.owner : 'cn-hidden');
      if (card.revealed) cls += ' is-revealed';
      if (canGuess && !card.revealed) cls += ' is-clickable';
      var clickable = canGuess && !card.revealed;
      html += clickable
        ? '<button type="button" class="' + cls + '" data-action="codenames-guess" data-index="' + esc(card.index) + '">'
        : '<div class="' + cls + '">';
      html += '<span class="cn-card-word">' + esc(card.word) + '</span>';
      if (showOwner) html += '<span class="cn-card-owner">' + esc(cnOwnerLabel(card.owner)) + '</span>';
      if (clickable) html += '<span class="cn-card-mark">открыть</span>';
      else if (card.revealed) html += '<span class="cn-card-mark">открыта</span>';
      html += clickable ? '</button>' : '</div>';
    });
    html += '</div>';
    return html;
  }

  function cnLegendHtml(room) {
    var isCap = !!room.you.codenames_is_captain;
    var html = '<div class="cn-legend">';
    html += '<span class="cn-leg"><span class="cn-dot cn-owner-radiant"></span>Radiant</span>';
    html += '<span class="cn-leg"><span class="cn-dot cn-owner-dire"></span>Dire</span>';
    html += '<span class="cn-leg"><span class="cn-dot cn-owner-neutral"></span>нейтральная</span>';
    html += '<span class="cn-leg"><span class="cn-dot cn-owner-assassin"></span>Убийца</span>';
    var note = room.phase === 'result'
      ? 'В итогах ключ-карта открыта всем.'
      : (isCap ? 'Ты капитан и видишь ключ-карту.' : 'Ты оперативник: цвета скрыты, пока карточка не открыта.');
    html += '<span class="cn-legend-note">' + note + '</span>';
    html += '</div>';
    return html;
  }

  function cnLogHtml(room) {
    var log = room.codenames_log || [];
    if (!log.length) return '<p class="hint">Ходов ещё не было — всё только начинается.</p>';
    var reasons = {
      neutral: 'нейтральная карточка',
      opponent_card: 'карточка соперника',
      limit: 'попытки кончились',
      voluntary: 'команда закончила ход',
      clue_timeout: 'время на подсказку вышло',
      guess_timeout: 'время на отгадывание вышло'
    };
    var items = log.slice(-14).reverse();
    var html = '<ul class="cn-log">';
    items.forEach(function (e) {
      var cls = 'cn-log-item';
      var text = '';
      if (e.type === 'clue') {
        cls += ' is-clue';
        text = '<b>' + esc(e.captain_name) + '</b> <span class="cn-log-team ' + cnTeamClass(e.team) + '">' + cnTeamLabel(e.team) + '</span> даёт подсказку: «<b>' + esc(e.word) + ' — ' + esc(e.number) + '</b>»';
      } else if (e.type === 'guess') {
        cls += ' is-guess';
        text = '<b>' + esc(e.player_name) + '</b> открыл(а) «' + esc(e.word) + '» — <span class="cn-log-owner cn-owner-text-' + esc(e.owner) + '">' + esc(cnOwnerLabel(e.owner)) + '</span>';
      } else if (e.type === 'turn_end') {
        cls += ' is-end';
        text = 'Ход команды <span class="cn-log-team ' + cnTeamClass(e.team) + '">' + cnTeamLabel(e.team) + '</span> завершён: ' + esc(reasons[e.reason] || e.reason);
      }
      html += '<li class="' + cls + '">' + text + '</li>';
    });
    html += '</ul>';
    return html;
  }

  function cnPlayerSub(room, p) {
    var team = null;
    var isCap = false;
    var teams = room.codenames_teams || {};
    ['radiant', 'dire'].forEach(function (t) {
      (teams[t] || []).forEach(function (m) {
        if (m.id === p.id) { team = t; isCap = !!m.is_captain; }
      });
    });
    if (!team) return '';
    return '<span class="cn-sub-team ' + team + '">' + cnTeamLabel(team) + (isCap ? ' · капитан' : ' · оперативник') + '</span>';
  }

  function cnAsideHtml(room) {
    return '<aside class="card game-players"><div class="card-head"><h2>Игроки <span class="count">' + esc(room.players.length) + '</span></h2></div>' +
      playersListHtml(room, { subHtml: function (p) { return cnPlayerSub(room, p); } }) +
      '<div class="legend"><span>★</span> очки за все игры</div></aside>';
  }

  function renderCodenamesClue(room) {
    var you = room.you;
    var turn = room.codenames_turn_team;
    var turnLabel = cnTeamLabel(turn);
    var caps = room.codenames_captains || {};
    var cap = caps[turn] || null;
    var clueMax = (room.codenames_constraints && room.codenames_constraints.clue_max_len) || 40;
    var draft = state.codenamesClueDraft;
    var draftWord = draft ? draft.word : '';
    var draftNumber = draft && draft.number ? draft.number : '2';

    var html = gameHead(room, 'Кодовые имена · Подсказка', cnTeamClass(turn) === 'neutral' ? '' : cnTeamClass(turn));
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card cn-main-card">';
    html += '<div class="vote-head"><div><div class="eyebrow">Ход команды ' + esc(turnLabel) + ' · подсказка</div><h2>' + (you.codenames_can_clue ? 'Ты капитан — дай подсказку' : 'Капитан придумывает подсказку') + '</h2></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на подсказку</div></div></div>';
    html += cnTeamsHtml(room);
    if (you.codenames_can_clue) {
      html += '<form class="cn-clue-form" data-action="codenames-clue" novalidate autocomplete="off">';
      html += '<div class="cn-clue-row">';
      html += '<div class="field cn-clue-word-field"><label for="cn-clue-word">Подсказка · одно слово</label><input class="input" id="cn-clue-word" name="word" maxlength="' + esc(clueMax) + '" placeholder="Например: Вода" value="' + esc(draftWord) + '" autocapitalize="off"></div>';
      html += '<div class="field cn-clue-num-field"><label for="cn-clue-number">Число</label><input class="input" id="cn-clue-number" name="number" type="number" inputmode="numeric" min="1" max="9" step="1" value="' + esc(draftNumber) + '"></div>';
      html += '</div>';
      html += '<button type="submit" class="btn primary big wide">Дать подсказку</button>';
      html += '<p class="hint error" id="cn-clue-err"></p>';
      html += '<p class="hint">Подсказка — строго одно слово и число от 1 до 9. Нельзя называть слова с поля и однокоренные. Например: «Холод — 2». Число — сколько своих слов объединяет подсказка; оперативники смогут открыть на одну карточку больше.</p>';
      html += '</form>';
    } else if (you.codenames_is_captain) {
      html += '<div class="waiting-box"><span class="pulse-dot"></span><span>Сейчас подсказку даёт капитан команды ' + esc(turnLabel) + (cap ? ' — ' + esc(cap.name) : '') + '. Ждём его ход; ключ-карта у тебя перед глазами.</span></div>';
    } else {
      html += '<div class="waiting-box"><span class="pulse-dot"></span><span>Капитан твоей команды ' + (cap ? '<b>' + esc(cap.name) + '</b> ' : '') + 'придумывает подсказку. Потом вы с оперативниками будете открывать карточки.</span></div>';
    }
    html += '<div class="cn-board-block"><div class="cn-board-title"><b>Поле 5×5</b><span>25 слов Dota 2</span></div>';
    html += cnBoardHtml(room, false);
    html += cnLegendHtml(room);
    html += '</div>';
    html += '<div class="cn-log-block"><div class="cn-board-title"><b>Ход игры</b><span>видят все</span></div>' + cnLogHtml(room) + '</div>';
    html += '</section>';
    html += '</div>';
    html += cnAsideHtml(room);
    html += '</div>';
    return html;
  }

  function renderCodenamesGuess(room) {
    var you = room.you;
    var turn = room.codenames_turn_team;
    var turnLabel = cnTeamLabel(turn);
    var caps = room.codenames_captains || {};
    var clueWord = room.codenames_clue_word || '—';
    var clueNumber = room.codenames_clue_number || 0;
    var left = room.codenames_guesses_left || 0;
    var made = room.codenames_turn_guesses || 0;
    var cap = caps[turn] || null;

    var html = gameHead(room, 'Кодовые имена · Отгадывание', cnTeamClass(turn) === 'neutral' ? '' : cnTeamClass(turn));
    html += '<div class="game-grid"><div class="game-main">';
    html += '<section class="card cn-main-card">';
    html += '<div class="vote-head"><div><div class="eyebrow">Ход команды ' + esc(turnLabel) + ' · оперативники</div><h2>Подсказка: <span class="cn-clue-badge">' + esc(clueWord) + ' — ' + esc(clueNumber) + '</span></h2></div>';
    html += '<div class="vote-time"><div class="timer small" data-timer>--:--</div><div class="timer-label">на отгадывание</div></div></div>';
    html += cnTeamsHtml(room);
    html += '<div class="cn-clue-info"><span>Открыто в этом ходу: <b>' + esc(made) + '</b></span><span>Осталось попыток: <b>' + esc(left) + '</b></span><span>Подсказку дал(а): <b>' + esc(cap ? cap.name : '—') + '</b></span></div>';
    if (you.codenames_can_guess) {
      html += '<p class="hint cn-turn-hint"><b>Твой ход!</b> Открывай карточки на поле. Своя карточка — можно продолжать; чужая или нейтральная — ход перейдёт сопернику; Убийца — сразу поражение. Попыток осталось: <b>' + esc(left) + '</b>.</p>';
      if (you.codenames_can_end_turn) {
        html += '<div class="cn-end-row"><button type="button" class="btn secondary" data-action="codenames-end-turn">Закончить ход</button><span class="hint">Можно остановиться после хотя бы одной открытой карточки.</span></div>';
      } else {
        html += '<p class="hint">Сначала открой хотя бы одну карточку — после этого можно будет добровольно закончить ход.</p>';
      }
    } else if (you.codenames_is_captain) {
      html += '<div class="waiting-box"><span class="pulse-dot"></span><span>Ты капитан — сохраняй каменное лицо и не подсказывай оперативникам. Открыть карточки могут только они.</span></div>';
    } else {
      html += '<div class="waiting-box"><span class="pulse-dot"></span><span>Сейчас оперативники команды ' + esc(turnLabel) + ' открывают карточки. Дождись своего хода.</span></div>';
    }
    html += '<div class="cn-board-block"><div class="cn-board-title"><b>Поле 5×5</b><span>' + (you.codenames_can_guess ? 'нажимай на карточки' : 'карточки открывают оперативники ходящей команды') + '</span></div>';
    html += cnBoardHtml(room, true);
    html += cnLegendHtml(room);
    html += '</div>';
    html += '<div class="cn-log-block"><div class="cn-board-title"><b>Ход игры</b><span>видят все</span></div>' + cnLogHtml(room) + '</div>';
    html += '</section>';
    html += '</div>';
    html += cnAsideHtml(room);
    html += '</div>';
    return html;
  }

  function renderCodenamesResult(room) {
    var you = room.you;
    var isHost = you.is_host;
    var winTeam = room.codenames_winner_team || room.winner;
    var winLabel = cnTeamLabel(winTeam);
    var winClass = cnTeamClass(winTeam);
    var summaryLog = room.codenames_log || [];

    var html = gameHead(room, 'Кодовые имена · Итоги', winClass === 'neutral' ? '' : winClass);
    html += '<section class="result-hero ' + winClass + '">';
    html += '<div class="result-kicker">Игра ' + esc(room.round_number) + ' · Кодовые имена: Dota 2</div>';
    html += '<h1>Победа команды ' + esc(winLabel) + '!</h1>';
    html += '<p>' + esc(room.result_reason) + '</p>';
    html += '</section>';

    html += '<div class="result-grid">';
    var plus = {};
    (room.round_points || []).forEach(function (r) { plus[r.id] = r.points; });
    var winners = {};
    (((room.codenames_teams || {})[winTeam]) || []).forEach(function (m) { winners[m.id] = true; });
    var sorted = room.players.slice().sort(function (a, b) { return b.score - a.score; });
    html += '<section class="card score-card">';
    html += '<div class="card-head"><h2>Счёт</h2><span class="count">за все игры</span></div>';
    html += '<ul class="score-list">';
    sorted.forEach(function (p) {
      var won = !!winners[p.id];
      html += '<li class="score-item' + (won ? ' is-winner' : '') + '">';
      html += '<span class="avatar ' + avatarClass(p.id) + '">' + esc(initial(p.name)) + '</span>';
      html += '<span class="player-name">' + esc(p.name);
      if (p.id === you.id) html += '<span class="you-tag">Ты</span>';
      if (p.is_host) html += '<span class="host-tag">Хост</span>';
      if (won) html += '<span class="winner-tag">победитель</span>';
      html += '</span>';
      if (plus[p.id]) html += '<span class="score-plus">+' + esc(plus[p.id]) + ' за игру</span>';
      html += '<span class="score-total">' + esc(p.score) + ' ★</span>';
      html += '</li>';
    });
    html += '</ul>';
    var enoughPlayers = room.players.length >= room.min_players;
    html += '<div class="result-actions">';
    if (isHost) {
      html += '<button type="button" class="btn primary big" data-action="start"' + (enoughPlayers ? '' : ' disabled') + '>Играть ещё</button>';
      html += '<button type="button" class="btn secondary" data-action="to-lobby">В лобби</button>';
    } else {
      html += '<div class="waiting-box result-wait"><span class="pulse-dot"></span><span>Ждём, пока хост запустит новую игру или сменит её в лобби.</span></div>';
    }
    html += '</div>';
    if (!enoughPlayers) html += '<p class="hint game-note">Для новой игры нужно минимум ' + esc(room.min_players) + ' игрока.</p>';
    html += '<p class="hint game-note">В лобби хост может сменить игру: «Кто шпион?», «Два факта и ложь», «Кто я?», «Dota-крокодил», «Дота-квиз» или «Кодовые имена».</p>';
    html += '</section>';

    html += '<section class="card cn-result-card">';
    html += '<div class="card-head"><h2>Поле и команды</h2><span class="count">' + esc((room.codenames_board || []).length) + ' карточек</span></div>';
    html += cnTeamsHtml(room);
    html += cnBoardHtml(room, false);
    html += cnLegendHtml(room);
    html += '<div class="cn-log-block"><div class="cn-board-title"><b>Ход игры</b><span>' + esc(summaryLog.length) + ' событий</span></div>' + cnLogHtml(room) + '</div>';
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
      case 'facts_writing': html = renderFactsWriting(room); break;
      case 'facts_guessing': html = renderFactsGuessing(room); break;
      case 'facts_reveal': html = renderFactsReveal(room); break;
      case 'whoami_submit': html = renderWhoamiSubmit(room); break;
      case 'whoami_vote': html = renderWhoamiVote(room); break;
      case 'whoami_guess': html = renderWhoamiGuess(room); break;
      case 'croc_clue': html = renderCrocClue(room); break;
      case 'croc_reveal': html = renderCrocReveal(room); break;
      case 'quiz_question': html = renderQuizQuestion(room); break;
      case 'quiz_reveal': html = renderQuizReveal(room); break;
      case 'codenames_clue': html = renderCodenamesClue(room); break;
      case 'codenames_guess': html = renderCodenamesGuess(room); break;
      case 'result':
        html = room.mode === 'facts' ? renderFactsResult(room)
          : room.mode === 'whoami' ? renderWhoamiResult(room)
          : room.mode === 'croc' ? renderCrocResult(room)
          : room.mode === 'quiz' ? renderQuizResult(room)
          : room.mode === 'codenames' ? renderCodenamesResult(room)
          : renderResult(room);
        break;
      default:
        html = '<section class="card center-card"><h2>Неизвестная фаза</h2><p class="hint">Обнови страницу — возможно, сервер обновился.</p></section>';
    }
    var active = document.activeElement;
    var focusId = active && active.id && appEl.contains(active) &&
      (active.tagName === 'INPUT' || active.tagName === 'TEXTAREA') ? active.id : null;
    var selStart = null;
    var selEnd = null;
    if (focusId && typeof active.selectionStart === 'number') {
      selStart = active.selectionStart;
      selEnd = active.selectionEnd;
    }
    appEl.innerHTML = html;
    if (focusId) {
      var again = $(focusId);
      if (again) {
        again.focus();
        if (selStart != null) {
          try { again.setSelectionRange(selStart, selEnd); } catch (e) { /* not a text input */ }
        }
      }
    }
    syncCrocBoard(room, true);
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
      var toggle = ev.target && ev.target.closest ? ev.target.closest('summary.croc-text-toggle') : null;
      if (toggle && appEl.contains(toggle)) {
        state.crocTextOpen = !state.crocTextOpen;
      }
      var el = ev.target && ev.target.closest ? ev.target.closest('[data-action]') : null;
      if (!el || !appEl.contains(el)) return;
      if (el.disabled) return;
      if (el.tagName === 'FORM') return;
      ev.preventDefault();
      handleAction(el.getAttribute('data-action'), el.dataset);
    });

    appEl.addEventListener('pointerdown', crocOnPointerDown);
    window.addEventListener('pointermove', crocOnPointerMove, { passive: false });
    window.addEventListener('pointerup', crocFinishStroke);
    window.addEventListener('pointercancel', crocFinishStroke);
    window.addEventListener('blur', function () { crocFinishStroke(null); });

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
      } else if (t && t.classList && t.classList.contains('fact-input')) {
        var draft = ensureFactsDraft();
        if (draft) {
          var idx = Number(t.getAttribute('data-idx'));
          if (idx === 0 || idx === 1 || idx === 2) draft.claims[idx] = t.value;
        }
      } else if (t && t.id === 'whoami-input') {
        var whoDraft = ensureWhoamiDraft();
        if (whoDraft) whoDraft.text = t.value;
      } else if (t && t.id === 'croc-clue-input' && state.room) {
        state.crocClueDraft = { key: crocDraftKey(state.room), text: t.value };
      } else if (t && t.id === 'croc-guess-input' && state.room) {
        state.crocGuessDraft = { key: crocDraftKey(state.room), text: t.value };
      } else if (t && (t.id === 'cn-clue-word' || t.id === 'cn-clue-number') && state.room) {
        state.codenamesClueDraft = {
          key: cnClueKey(state.room),
          word: $('cn-clue-word') ? $('cn-clue-word').value : '',
          number: $('cn-clue-number') ? $('cn-clue-number').value : ''
        };
      }
    });

    appEl.addEventListener('change', function (ev) {
      var t = ev.target;
      if (!t || !t.classList || !t.classList.contains('fact-lie')) return;
      var draft = ensureFactsDraft();
      if (draft) draft.lie = Number(t.getAttribute('data-idx'));
      var rows = appEl.querySelectorAll('.fact-row');
      for (var i = 0; i < rows.length; i++) {
        var radio = rows[i].querySelector('.fact-lie');
        var on = radio === t;
        rows[i].classList.toggle('is-lie', on);
        var lab = rows[i].querySelector('.lie-toggle');
        if (lab) lab.classList.toggle('selected', on);
        var box = rows[i].querySelector('.lie-box');
        if (box) box.textContent = on ? '✓' : '';
      }
    });

    document.addEventListener('click', function (ev) {
      var el = ev.target && ev.target.closest ? ev.target.closest('[data-modal-close]') : null;
      if (el) closeModal();
      var consentBtn = ev.target && ev.target.closest ? ev.target.closest('[data-consent]') : null;
      if (consentBtn) {
        ev.preventDefault();
        setAnalyticsConsent(consentBtn.getAttribute('data-consent') === 'grant');
      }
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

  // ------------------------------------------------------------------ //
  //  Аналитика (TikTok Pixel) — грузится только с согласия и при        //
  //  заданном TIKTOK_PIXEL_ID на сервере.                               //
  // ------------------------------------------------------------------ //

  function pixelIdFromInfo(info) {
    var a = info && info.analytics;
    var id = a && typeof a.tiktok_pixel_id === 'string' ? a.tiktok_pixel_id : '';
    return /^[A-Za-z0-9_-]{1,40}$/.test(id) ? id : '';
  }

  function showConsentBanner(show) {
    var el = $('consent-banner');
    if (el) el.classList.toggle('hidden', !show);
  }

  function loadTikTokPixel(id) {
    if (!id || state.analyticsReady) return;
    var w = window;
    var ttq = w.ttq = w.ttq || [];
    if (!ttq._spyInit) {
      var methods = ['page', 'track', 'identify', 'instances', 'debug', 'on', 'off', 'once',
        'ready', 'alias', 'group', 'enableCookie', 'disableCookie', 'holdConsent',
        'revokeConsent', 'grantConsent'];
      ttq.methods = methods;
      ttq.setAndDefer = function (target, method) {
        target[method] = function () { target.push([method].concat(Array.prototype.slice.call(arguments, 0))); };
      };
      for (var i = 0; i < methods.length; i++) ttq.setAndDefer(ttq, methods[i]);
      ttq.instance = function (pid) {
        var inst = ttq._i[pid] || [];
        for (var j = 0; j < methods.length; j++) ttq.setAndDefer(inst, methods[j]);
        return inst;
      };
      ttq._spyInit = true;
    }
    ttq.load = function (pid, opts) {
      var base = '//analytics.tiktok.com/i18n/pixel/events.js';
      ttq._i = ttq._i || {};
      ttq._i[pid] = ttq._i[pid] || [];
      ttq._i[pid]._u = base;
      ttq._t = ttq._t || {};
      ttq._t[pid] = +new Date();
      ttq._o = ttq._o || {};
      ttq._o[pid] = opts || {};
      ttq._loaded = ttq._loaded || {};
      if (ttq._loaded[pid]) return;
      ttq._loaded[pid] = true;
      var script = document.createElement('script');
      script.type = 'text/javascript';
      script.async = true;
      script.src = base + '?sdkid=' + encodeURIComponent(pid) + '&lib=ttq';
      var first = document.getElementsByTagName('script')[0];
      if (first && first.parentNode) first.parentNode.insertBefore(script, first);
      else document.head.appendChild(script);
    };
    ttq.load(id);
    ttq.page();
    state.analyticsReady = true;
  }

  function initAnalytics(info) {
    var id = pixelIdFromInfo(info);
    state.pixelId = id;
    state.analyticsReady = false;
    if (!id) {
      showConsentBanner(false);
      return;
    }
    var choice = storeGet(CONSENT_KEY);
    if (choice === 'granted') {
      showConsentBanner(false);
      loadTikTokPixel(id);
    } else if (choice === 'denied') {
      showConsentBanner(false);
    } else {
      showConsentBanner(true);
    }
  }

  function setAnalyticsConsent(grant) {
    storeSet(CONSENT_KEY, grant ? 'granted' : 'denied');
    showConsentBanner(false);
    if (grant && state.pixelId) loadTikTokPixel(state.pixelId);
  }

  function trackEvent(name, props) {
    if (!state.analyticsReady) return;
    try {
      if (window.ttq && typeof window.ttq.track === 'function') {
        window.ttq.track(name, props || {});
      }
    } catch (e) { /* аналитика не должна ломать игру */ }
  }

  function boot() {
    appEl.innerHTML = '<div class="loading-box"><span class="spinner" aria-hidden="true"></span><span>Загружаем игру…</span></div>';
    api('GET', '/api/info').then(function (info) {
      state.info = info;
      initAnalytics(info);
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
