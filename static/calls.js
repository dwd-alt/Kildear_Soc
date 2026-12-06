/* Kildear Calls 2.0 — глобальные WebRTC-звонки с любого экрана.
 *
 * Что умеет:
 *  - входящий звонок: модальное окно у получателя на любой странице;
 *  - исходящий: окно «вызываем…» у звонящего, оба видят состояние;
 *  - после принятия у ОБОИХ открывается полноэкранное окно звонка;
 *  - видео (удалённое + своё), переключение микрофона и камеры,
 *    демонстрация экрана (getDisplayMedia + replaceTrack), завершение;
 *  - аудиозвонок, fallback на аудио, если камера недоступна;
 *  - возобновление после перезагрузки через ?call=<id>.
 */
(function () {
    'use strict';

    if (window.KDCalls) return;

    const state = {
        call: null,            // {id, peerId, peerName, avatar, type, role, config}
        pc: null,
        localStream: null,
        remoteStream: null,
        cameraTrack: null,
        screenTrack: null,
        videoSender: null,
        pendingCandidates: [],
        remoteSet: false,
        ringtone: null,
        timer: null,
        startedAt: 0,
        muted: false,
        cameraOn: true,
        sharing: false,
        hasRemoteVideo: false,
        socket: null,
        incomingTimeout: null,
        outgoingTimeout: null,
        mediaPromise: null,
    };

    const DEFAULT_CONFIG = {
        iceServers: [
            { urls: 'stun:stun.l.google.com:19302' },
            { urls: 'stun:stun1.l.google.com:19302' },
        ],
    };

    const AVATAR = '/static/default_avatar.png';

    /* ── Утилиты ────────────────────────────────────────────────────────── */

    function $(id) {
        return document.getElementById(id);
    }

    function csrf() {
        const meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.content : '';
    }

    async function api(url, options) {
        const opts = Object.assign({ headers: {} }, options || {});
        opts.headers['X-CSRFToken'] = csrf();
        if (opts.body && !(opts.body instanceof FormData)) {
            opts.headers['Content-Type'] = 'application/json';
        }
        const res = await fetch(url, opts);
        let data = {};
        try { data = await res.json(); } catch (e) { /* пустой ответ */ }
        if (!res.ok) {
            const err = new Error(data.error || ('HTTP ' + res.status));
            err.status = res.status;
            throw err;
        }
        return data;
    }

    function toastSafe(message, type) {
        if (typeof toast === 'function') {
            try { toast(message, type || 'info'); return; } catch (e) { /* ignore */ }
        }
        if (window.KD_PRO && KD_PRO.toast) {
            KD_PRO.toast(message, type || 'info');
            return;
        }
        console.log('[call]', message);
    }

    /* ── Разметка и стили ───────────────────────────────────────────────── */

    function injectUI() {
        if ($('kdCallStage')) return;
        const style = document.createElement('style');
        style.id = 'kdCallStyles';
        style.textContent = [
            '.kd-modal{position:fixed;inset:0;background:rgba(4,4,10,.78);z-index:10060;display:none;',
            'align-items:center;justify-content:center;backdrop-filter:blur(8px);padding:20px}',
            '.kd-modal.open{display:flex}',
            '.kd-card{width:340px;max-width:92vw;background:#12121f;color:#e8e8f2;border-radius:22px;',
            'padding:30px 26px;text-align:center;box-shadow:0 30px 80px rgba(0,0,0,.6);',
            'border:1px solid rgba(255,255,255,.09);animation:kdPop .18s ease}',
            '@keyframes kdPop{from{transform:scale(.94);opacity:.4}to{transform:scale(1);opacity:1}}',
            '.kd-card img{width:96px;height:96px;border-radius:50%;object-fit:cover;margin-bottom:14px;',
            'border:3px solid rgba(124,111,255,.35);background:#0b0b14}',
            '.kd-name{font-size:19px;font-weight:700;margin:0 0 4px}',
            '.kd-sub{color:#9aa0b4;font-size:13px;margin:0 0 22px}',
            '.kd-actions{display:flex;gap:16px;justify-content:center}',

            '.kd-round{width:58px;height:58px;border-radius:50%;border:none;cursor:pointer;font-size:20px;',
            'color:#fff;display:flex;align-items:center;justify-content:center;transition:transform .15s,background .15s}',
            '.kd-round:hover{transform:scale(1.06)}',
            '.kd-round.accept{background:#22c55e}',
            '.kd-round.reject{background:#ef4444}',
            '.kd-round.cancel{background:#3a3a4d}',

            '.kd-stage{position:fixed;inset:0;z-index:10070;display:none;background:#05050a;color:#fff;',
            'flex-direction:column;overflow:hidden}',
            '.kd-stage.open{display:flex}',
            '.kd-remote-video{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;',
            'background:#000;opacity:0;transition:opacity .25s;z-index:1}',
            '.kd-remote-video.visible{opacity:1}',
            '.kd-audio-view{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;',
            'justify-content:center;gap:10px;z-index:1;',
            'background:radial-gradient(circle at 50% 30%,rgba(124,111,255,.22),transparent 55%),#08080f}',
            '.kd-audio-view.hidden{display:none}',
            '.kd-audio-view img{width:132px;height:132px;border-radius:50%;object-fit:cover;',
            'border:3px solid rgba(124,111,255,.4);box-shadow:0 14px 40px rgba(0,0,0,.5)}',
            '.kd-stage-name{font-size:22px;font-weight:700}',
            '.kd-stage-status{font-size:13px;color:#9aa0b4}',

            '.kd-stage-top{position:absolute;top:18px;left:0;right:0;z-index:4;display:flex;',
            'justify-content:center;gap:10px;align-items:center;pointer-events:none}',
            '.kd-stage-top .pill{background:rgba(10,10,18,.72);border:1px solid rgba(255,255,255,.1);',
            'padding:6px 14px;border-radius:99px;font-size:12.5px;font-variant-numeric:tabular-nums;',
            'display:flex;align-items:center;gap:7px}',
            '.kd-live-dot{width:7px;height:7px;border-radius:50%;background:#22c55e;animation:kdPulse 1.4s infinite}',
            '@keyframes kdPulse{0%,100%{opacity:1}50%{opacity:.35}}',

            '.kd-local-wrap{position:absolute;right:20px;bottom:108px;width:184px;height:132px;z-index:3;',
            'border-radius:14px;overflow:hidden;background:#0b0b14;border:1px solid rgba(255,255,255,.14);',
            'box-shadow:0 14px 34px rgba(0,0,0,.5);display:none}',
            '.kd-local-wrap.visible{display:block}',
            '.kd-local-wrap video{width:100%;height:100%;object-fit:cover;transform:scaleX(-1)}',
            '.kd-local-wrap.sharing video{transform:none;object-fit:contain}',
            '.kd-local-off{position:absolute;inset:0;display:none;align-items:center;justify-content:center;',
            'flex-direction:column;gap:6px;color:#9aa0b4;font-size:11px;background:#0b0b14}',
            '.kd-local-off.show{display:flex}',
            '.kd-local-wrap .tag{position:absolute;left:8px;bottom:7px;font-size:10px;color:#cfcfdd;',
            'background:rgba(0,0,0,.55);padding:2px 7px;border-radius:6px}',

            '.kd-controls{position:absolute;left:0;right:0;bottom:22px;z-index:4;display:flex;',
            'justify-content:center;gap:12px;flex-wrap:wrap;padding:0 16px}',
            '.kd-ctrl{min-width:74px;padding:9px 12px;border-radius:14px;border:1px solid rgba(255,255,255,.12);',
            'background:rgba(18,18,31,.86);color:#e8e8f2;cursor:pointer;display:flex;flex-direction:column;',
            'align-items:center;gap:5px;font-size:11px;transition:background .15s,border-color .15s;font-family:inherit}',
            '.kd-ctrl i{font-size:17px}',
            '.kd-ctrl:hover{background:rgba(124,111,255,.2);border-color:rgba(124,111,255,.4)}',
            '.kd-ctrl.off{background:rgba(239,68,68,.16);border-color:rgba(239,68,68,.4);color:#ffb4b4}',
            '.kd-ctrl.active{background:rgba(0,212,255,.18);border-color:rgba(0,212,255,.45);color:#9fe9ff}',
            '.kd-ctrl.end{background:#ef4444;border-color:#ef4444;color:#fff;font-weight:600}',
            '.kd-ctrl.end:hover{background:#dc2626}',
            '.kd-ctrl[hidden]{display:none}',

            '@media (max-width:720px){',
            '.kd-local-wrap{width:120px;height:92px;right:12px;bottom:150px}',
            '.kd-controls{gap:8px;bottom:14px}',
            '.kd-ctrl{min-width:58px;padding:8px 9px;font-size:10px}',
            '.kd-audio-view img{width:104px;height:104px}',
            '}',
        ].join('');
        document.head.appendChild(style);

        const incoming = document.createElement('div');
        incoming.className = 'kd-modal';
        incoming.id = 'kdIncomingCall';
        incoming.innerHTML =
            '<div class="kd-card">' +
            '  <img id="kdIncomingAvatar" src="' + AVATAR + '" alt="">' +
            '  <h3 class="kd-name" id="kdIncomingName">Входящий звонок</h3>' +
            '  <p class="kd-sub" id="kdIncomingType">Аудиозвонок</p>' +
            '  <div class="kd-actions">' +
            '    <button class="kd-round reject" id="kdRejectBtn" title="Отклонить">' +
            '      <i class="fa-solid fa-phone-slash"></i></button>' +
            '    <button class="kd-round accept" id="kdAcceptBtn" title="Принять">' +
            '      <i class="fa-solid fa-phone"></i></button>' +
            '  </div>' +
            '</div>';
        document.body.appendChild(incoming);

        const outgoing = document.createElement('div');
        outgoing.className = 'kd-modal';
        outgoing.id = 'kdOutgoingCall';
        outgoing.innerHTML =
            '<div class="kd-card">' +
            '  <img id="kdOutgoingAvatar" src="' + AVATAR + '" alt="">' +
            '  <h3 class="kd-name" id="kdOutgoingName">Звонок</h3>' +
            '  <p class="kd-sub" id="kdOutgoingType">Вызываем…</p>' +
            '  <div class="kd-actions">' +
            '    <button class="kd-round cancel" id="kdCancelBtn" title="Отменить">' +
            '      <i class="fa-solid fa-phone-slash"></i></button>' +
            '  </div>' +
            '</div>';
        document.body.appendChild(outgoing);

        const stage = document.createElement('div');
        stage.className = 'kd-stage';
        stage.id = 'kdCallStage';
        stage.innerHTML =
            '<video class="kd-remote-video" id="kdRemoteVideo" autoplay playsinline></video>' +
            '<div class="kd-audio-view" id="kdAudioView">' +
            '  <img id="kdStageAvatar" src="' + AVATAR + '" alt="">' +
            '  <div class="kd-stage-name" id="kdStageName">Звонок</div>' +
            '  <div class="kd-stage-status" id="kdStageStatus">Соединение…</div>' +
            '</div>' +
            '<div class="kd-stage-top">' +
            '  <span class="pill"><span class="kd-live-dot" id="kdLiveDot" style="display:none"></span>' +
            '  <span id="kdStageTimer">00:00</span></span>' +
            '</div>' +
            '<div class="kd-local-wrap" id="kdLocalWrap">' +
            '  <video id="kdLocalVideo" autoplay playsinline muted></video>' +
            '  <div class="kd-local-off" id="kdLocalOff"><i class="fa-solid fa-video-slash"></i>' +
            '  <span>Камера выключена</span></div>' +
            '  <span class="tag" id="kdLocalTag">Вы</span>' +
            '</div>' +
            '<div class="kd-controls">' +
            '  <button class="kd-ctrl" id="kdMicBtn" title="Микрофон"><i class="fa-solid fa-microphone"></i>' +
            '  <span>Микрофон</span></button>' +
            '  <button class="kd-ctrl" id="kdCamBtn" title="Камера"><i class="fa-solid fa-video"></i>' +
            '  <span>Камера</span></button>' +
            '  <button class="kd-ctrl" id="kdScreenBtn" title="Демонстрация экрана">' +
            '  <i class="fa-solid fa-display"></i><span>Экран</span></button>' +
            '  <button class="kd-ctrl end" id="kdEndBtn" title="Завершить"><i class="fa-solid fa-phone-slash"></i>' +
            '  <span>Завершить</span></button>' +
            '</div>';
        document.body.appendChild(stage);

        $('kdRejectBtn').onclick = function () { rejectIncoming(false); };
        $('kdAcceptBtn').onclick = function () { acceptIncoming(); };
        $('kdCancelBtn').onclick = function () { hangup(true); };
        $('kdEndBtn').onclick = function () { hangup(false); };
        $('kdMicBtn').onclick = function () { toggleMute(); };
        $('kdCamBtn').onclick = function () { toggleCamera(); };
        $('kdScreenBtn').onclick = function () { toggleScreen(); };
    }

    /* ── Звук ───────────────────────────────────────────────────────────── */

    let audioCtx = null;
    let ringInterval = null;

    function beep(freq, when, dur) {
        if (!audioCtx) return;
        try {
            const osc = audioCtx.createOscillator();
            const gain = audioCtx.createGain();
            osc.frequency.value = freq;
            gain.gain.setValueAtTime(0.0001, when);
            gain.gain.exponentialRampToValueAtTime(0.12, when + 0.02);
            gain.gain.exponentialRampToValueAtTime(0.0001, when + dur);
            osc.connect(gain).connect(audioCtx.destination);
            osc.start(when);
            osc.stop(when + dur + 0.05);
        } catch (e) { /* ignore */ }
    }

    function startRingtone() {
        try {
            audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
            if (audioCtx.state === 'suspended') audioCtx.resume();
            const play = function () {
                const t = audioCtx.currentTime;
                beep(880, t, 0.24);
                beep(660, t + 0.34, 0.24);
            };
            play();
            ringInterval = setInterval(play, 1600);
        } catch (e) { /* без звука */ }
    }

    function stopRingtone() {
        if (ringInterval) clearInterval(ringInterval);
        ringInterval = null;
    }

    /* ── Модальные окна и сцена ─────────────────────────────────────────── */

    function showIncoming(data) {
        $('kdIncomingAvatar').src = data.caller_avatar || AVATAR;
        $('kdIncomingName').textContent =
            data.caller_display_name || data.caller_username || 'Входящий звонок';
        $('kdIncomingType').textContent =
            data.type === 'video' ? 'Видеозвонок' : 'Аудиозвонок';
        $('kdIncomingCall').classList.add('open');
        startRingtone();
        // На телефоне дополнительно вибрируем — звук может быть заблокирован
        // браузером до первого касания страницы.
        if (navigator.vibrate) {
            try { navigator.vibrate([500, 250, 500, 250, 500]); } catch (e) { /* ignore */ }
        }
        try { document.title = '📞 Входящий звонок — Kildear'; } catch (e) { /* ignore */ }
    }

    function hideIncoming() {
        const modal = $('kdIncomingCall');
        if (modal) modal.classList.remove('open');
        stopRingtone();
        if (navigator.vibrate) {
            try { navigator.vibrate(0); } catch (e) { /* ignore */ }
        }
        try { document.title = 'Chat with @' + (state.call ? state.call.peerName : '') + ' — Kildear'; } catch (e) { /* ignore */ }
    }

    function showOutgoing() {
        $('kdOutgoingAvatar').src = (state.call && state.call.avatar) || AVATAR;
        $('kdOutgoingName').textContent = (state.call && state.call.peerName) || 'Звонок';
        $('kdOutgoingType').textContent =
            state.call && state.call.type === 'video' ? 'Видеозвонок · вызываем…' : 'Аудиозвонок · вызываем…';
        $('kdOutgoingCall').classList.add('open');
        startRingtone();
    }

    function hideOutgoing() {
        const modal = $('kdOutgoingCall');
        if (modal) modal.classList.remove('open');
        if (!state.call || state.call.role === 'caller') stopRingtone();
    }

    function showStage() {
        $('kdCallStage').classList.add('open');
        setStatus('Соединение…');
        updateStageIdentity();
        updateControls();
        updateLocalPreview();
    }

    function hideStage() {
        const stage = $('kdCallStage');
        if (stage) stage.classList.remove('open');
    }

    function updateStageIdentity() {
        const call = state.call || {};
        $('kdStageAvatar').src = call.avatar || AVATAR;
        $('kdStageName').textContent = call.peerName || 'Звонок';
        updateControls();
    }

    function setStatus(text) {
        const el = $('kdStageStatus');
        if (el) el.textContent = text;
    }

    function updateTimer() {
        if (!state.startedAt) return;
        const sec = Math.floor((Date.now() - state.startedAt) / 1000);
        const mm = String(Math.floor(sec / 60)).padStart(2, '0');
        const ss = String(sec % 60).padStart(2, '0');
        const el = $('kdStageTimer');
        if (el) el.textContent = mm + ':' + ss;
    }

    function startCallTimer() {
        if (state.startedAt) return;
        state.startedAt = Date.now();
        state.timer = setInterval(updateTimer, 1000);
        setStatus('Идёт звонок');
        const dot = $('kdLiveDot');
        if (dot) dot.style.display = 'inline-block';
        toastSafe('Звонок начат', 'success');
    }

    /* ── Медиа ──────────────────────────────────────────────────────────── */

    async function getMedia(type) {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            throw new Error('Браузер не поддерживает звонки');
        }
        const audio = {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
        };
        try {
            return await navigator.mediaDevices.getUserMedia({
                audio: audio,
                video: type === 'video' ? { width: { ideal: 1280 }, height: { ideal: 720 } } : false,
            });
        } catch (error) {
            if (type === 'video') {
                toastSafe('Камера недоступна — продолжаем без видео', 'warning');
                if (state.call) state.call.type = 'audio';
                return navigator.mediaDevices.getUserMedia({ audio: audio, video: false });
            }
            throw error;
        }
    }

    function remoteVideoEl() { return $('kdRemoteVideo'); }
    function localVideoEl() { return $('kdLocalVideo'); }

    function attachRemote() {
        const video = remoteVideoEl();
        if (!video || !state.remoteStream) return;
        video.srcObject = state.remoteStream;
        const hasVideo = state.remoteStream.getVideoTracks().some(function (track) {
            return track.readyState === 'live';
        });
        state.hasRemoteVideo = hasVideo;
        video.classList.toggle('visible', hasVideo);
        $('kdAudioView').classList.toggle('hidden', hasVideo);
        if (hasVideo) setStatus('Идёт звонок');
        const playPromise = video.play();
        if (playPromise && playPromise.catch) playPromise.catch(function () { /* ждём клика */ });
    }

    function updateLocalPreview() {
        const wrap = $('kdLocalWrap');
        const video = localVideoEl();
        if (!wrap || !video) return;
        const screenTrack = state.screenTrack && state.screenTrack.readyState === 'live';
        const cameraLive = state.cameraTrack && state.cameraTrack.readyState === 'live' && state.cameraOn;
        if (screenTrack) {
            video.srcObject = new MediaStream([state.screenTrack]);
            wrap.classList.add('visible', 'sharing');
            $('kdLocalTag').textContent = 'Экран';
            $('kdLocalOff').classList.remove('show');
        } else if (cameraLive) {
            video.srcObject = new MediaStream([state.cameraTrack]);
            wrap.classList.add('visible');
            wrap.classList.remove('sharing');
            $('kdLocalTag').textContent = 'Вы';
            $('kdLocalOff').classList.remove('show');
        } else {
            video.srcObject = null;
            const isVideoCall = state.call && state.call.type === 'video';
            wrap.classList.toggle('visible', isVideoCall);
            wrap.classList.remove('sharing');
            $('kdLocalOff').classList.toggle('show', isVideoCall);
        }
    }

    function updateControls() {
        const mic = $('kdMicBtn');
        const cam = $('kdCamBtn');
        const screen = $('kdScreenBtn');
        if (!mic) return;
        mic.classList.toggle('off', state.muted);
        mic.querySelector('i').className = state.muted
            ? 'fa-solid fa-microphone-slash' : 'fa-solid fa-microphone';
        mic.querySelector('span').textContent = state.muted ? 'Вкл. микрофон' : 'Микрофон';

        const isVideo = !!(state.videoSender || (state.call && state.call.type === 'video'));
        if (cam) {
            cam.hidden = !isVideo;
            cam.classList.toggle('off', !state.cameraOn);
            cam.querySelector('i').className = state.cameraOn
                ? 'fa-solid fa-video' : 'fa-solid fa-video-slash';
            cam.querySelector('span').textContent = state.cameraOn ? 'Камера' : 'Вкл. камеру';
        }
        if (screen) {
            screen.hidden = !state.videoSender;
            screen.classList.toggle('active', state.sharing);
            screen.querySelector('span').textContent = state.sharing ? 'Стоп экран' : 'Экран';
        }
    }

    function cleanupPeer() {
        if (state.timer) clearInterval(state.timer);
        state.timer = null;
        if (state.incomingTimeout) clearTimeout(state.incomingTimeout);
        if (state.outgoingTimeout) clearTimeout(state.outgoingTimeout);
        state.incomingTimeout = null;
        state.outgoingTimeout = null;
        if (state.pc) {
            try { state.pc.close(); } catch (e) { /* ignore */ }
            state.pc = null;
        }
        ['localStream', 'screenTrack'].forEach(function (key) {
            const stream = state[key];
            if (stream) {
                try { stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) { /* ignore */ }
            }
            state[key] = null;
        });
        if (state.remoteStream) {
            try { state.remoteStream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) { /* ignore */ }
            state.remoteStream = null;
        }
        state.cameraTrack = null;
        state.videoSender = null;
        state.mediaPromise = null;
        state.pendingCandidates = [];
        state.remoteSet = false;
        state.startedAt = 0;
        state.muted = false;
        state.cameraOn = true;
        state.sharing = false;
        state.hasRemoteVideo = false;
        state.call = null;
        lastSignalId = 0;

        const remote = remoteVideoEl();
        if (remote) { remote.srcObject = null; remote.classList.remove('visible'); }
        const local = localVideoEl();
        if (local) local.srcObject = null;
        const wrap = $('kdLocalWrap');
        if (wrap) wrap.classList.remove('visible', 'sharing');
        const dot = $('kdLiveDot');
        if (dot) dot.style.display = 'none';
        const timer = $('kdStageTimer');
        if (timer) timer.textContent = '00:00';
        hideStage();
        hideIncoming();
        hideOutgoing();
        stopRingtone();
    }

    /* ── PeerConnection ─────────────────────────────────────────────────── */

    async function setupPeer(type, config) {
        state.mediaPromise = state.mediaPromise || getMedia(type);
        state.localStream = await state.mediaPromise;

        state.pc = new RTCPeerConnection(config || DEFAULT_CONFIG);
        limitBitrate(state.pc);

        state.localStream.getTracks().forEach(function (track) {
            const sender = state.pc.addTrack(track, state.localStream);
            if (track.kind === 'video') {
                state.videoSender = sender;
                state.cameraTrack = track;
                state.cameraOn = track.enabled;
            }
        });

        state.pc.onicecandidate = function (event) {
            if (event.candidate) {
                sendSignal({ type: 'candidate', candidate: event.candidate });
            }
        };

        state.pc.ontrack = function (event) {
            if (!state.remoteStream) state.remoteStream = new MediaStream();
            const exists = state.remoteStream.getTracks().some(function (t) {
                return t.id === event.track.id;
            });
            if (!exists) state.remoteStream.addTrack(event.track);
            event.track.onunmute = attachRemote;
            attachRemote();
        };

        state.pc.onconnectionstatechange = function () {
            if (!state.pc) return;
            if (state.pc.connectionState === 'failed') {
                toastSafe('Соединение прервано', 'error');
                hangup(false);
            }
        };

        updateLocalPreview();
        updateControls();
    }

    function limitBitrate(pc) {
        // Мягко ограничиваем видео, чтобы звонок работал на слабом интернете
        try {
            const senders = pc.getSenders ? pc.getSenders() : [];
            senders.forEach(function (sender) {
                if (!sender.track || sender.track.kind !== 'video') return;
                const params = sender.getParameters();
                if (!params.encodings || !params.encodings.length) params.encodings = [{}];
                params.encodings[0].maxBitrate = 900000;
                sender.setParameters(params).catch(function () { /* ignore */ });
            });
        } catch (e) { /* ignore */ }
    }

    async function flushCandidates() {
        if (!state.pc || !state.remoteSet) return;
        for (const candidate of state.pendingCandidates) {
            try { await state.pc.addIceCandidate(new RTCIceCandidate(candidate)); } catch (e) { /* ignore */ }
        }
        state.pendingCandidates = [];
    }

    let lastSignalId = 0;

    function socketReady() {
        return !!(state.socket && state.socket.connected);
    }

    function sendSignal(payload) {
        if (!state.call) return;
        if (socketReady()) {
            state.socket.emit('call_signal', { call_id: state.call.id, payload: payload });
            return;
        }
        // WebSocket недоступен — отправляем сигнал по HTTP
        api('/api/call/' + state.call.id + '/signal', {
            method: 'POST',
            body: JSON.stringify({ payload: payload }),
        }).catch(function () { /* ignore */ });
    }

    async function pollSignals() {
        if (!state.call || socketReady()) return;
        try {
            const data = await api('/api/call/' + state.call.id +
                '/signals?after=' + lastSignalId);
            const signals = (data && data.signals) || [];
            for (const item of signals) {
                if (item.id > lastSignalId) lastSignalId = item.id;
                await handleSignal({ call_id: state.call.id, payload: item.payload });
            }
        } catch (error) { /* ignore */ }
    }

    async function makeOffer() {
        if (!state.pc || !state.call) return;
        const offer = await state.pc.createOffer();
        await state.pc.setLocalDescription(offer);
        sendSignal({ type: 'offer', sdp: state.pc.localDescription });
    }

    /* ── Исходящий звонок ───────────────────────────────────────────────── */

    async function startOutgoing(peerId, peerName, type, avatar) {
        if (state.call) {
            toastSafe('Вы уже в звонке', 'warning');
            return;
        }
        const callType = type === 'video' ? 'video' : 'audio';
        const resolvedAvatar = avatar
            || (window.KD && String(window.KD.partnerId) === String(peerId) && window.KD.partnerAvatar)
            || (document.querySelector('.chat-avatar img') || {}).src
            || AVATAR;
        try {
            const result = await api('/call/start', {
                method: 'POST',
                body: JSON.stringify({ callee_id: peerId, type: callType }),
            });
            state.call = {
                id: result.call_id,
                peerId: peerId,
                peerName: peerName,
                avatar: resolvedAvatar,
                type: callType,
                role: 'caller',
                config: result.webrtc_config,
            };
            showOutgoing();
            await setupPeer(callType, result.webrtc_config || DEFAULT_CONFIG);
            state.outgoingTimeout = setTimeout(function () {
                if (state.call && state.call.role === 'caller' && !state.startedAt) {
                    toastSafe('Собеседник не отвечает', 'info');
                    hangup(false);
                }
            }, 60000);
        } catch (error) {
            const failedId = state.call ? state.call.id : null;
            toastSafe(error.message || 'Не удалось позвонить', 'error');
            cleanupPeer();
            if (failedId) {
                api('/call/' + failedId + '/end', { method: 'POST' }).catch(function () {});
            }
        }
    }

    /* ── Входящий звонок ────────────────────────────────────────────────── */

    function onIncoming(data) {
        if (!data) return;
        // Уже показываем этот же звонок — второй раз не открываем
        if (state.call && Number(state.call.id) === Number(data.call_id)) return;

        // Если остался «мусорный» state.call от прошлого звонка (нет соединения,
        // окна не открыты) — сбрасываем, иначе входящий будет молча отклонён.
        if (state.call) {
            const stageOpen = $('kdCallStage') && $('kdCallStage').classList.contains('open');
            const incomingOpen = $('kdIncomingCall') && $('kdIncomingCall').classList.contains('open');
            const outgoingOpen = $('kdOutgoingCall') && $('kdOutgoingCall').classList.contains('open');
            if (!state.pc && !stageOpen && !incomingOpen && !outgoingOpen) {
                cleanupPeer();
            } else {
                api('/call/' + data.call_id + '/reject', { method: 'POST' }).catch(function () {});
                return;
            }
        }
        state.call = {
            id: data.call_id,
            peerId: data.caller_id,
            peerName: data.caller_display_name || data.caller_username,
            avatar: data.caller_avatar || AVATAR,
            type: data.type === 'video' ? 'video' : 'audio',
            role: 'callee',
            config: data.webrtc_config,
        };
        showIncoming(data);
        state.incomingTimeout = setTimeout(function () {
            if (state.call && state.call.role === 'callee' && !state.startedAt) {
                rejectIncoming(true);
            }
        }, 45000);
    }

    function acceptedByPeer() {
        if (!state.call) return;
        if (state.outgoingTimeout) clearTimeout(state.outgoingTimeout);
        state.outgoingTimeout = null;
        hideOutgoing();
        showStage();
        setStatus('Соединение…');
    }

    async function acceptIncoming() {
        if (!state.call) return;
        if (state.incomingTimeout) clearTimeout(state.incomingTimeout);
        state.incomingTimeout = null;
        hideIncoming();
        showStage();
        try {
            await api('/call/' + state.call.id + '/accept', { method: 'POST' });
            await setupPeer(state.call.type, state.call.config);
            sendSignal({ type: 'ready' });
            setStatus('Соединение…');
        } catch (error) {
            toastSafe(error.message || 'Не удалось принять звонок', 'error');
            hangup(false);
        }
    }

    async function rejectIncoming(auto) {
        if (!state.call) return;
        if (state.incomingTimeout) clearTimeout(state.incomingTimeout);
        state.incomingTimeout = null;
        const callId = state.call.id;
        hideIncoming();
        cleanupPeer();
        try {
            await api('/call/' + callId + '/reject', { method: 'POST' });
        } catch (e) { /* ignore */ }
        if (!auto) toastSafe('Звонок отклонён', 'info');
    }

    async function hangup(silent) {
        const call = state.call;
        cleanupPeer();
        if (call) {
            try {
                await api('/call/' + call.id + '/end', { method: 'POST' });
            } catch (e) { /* ignore */ }
        }
        if (!silent) toastSafe('Звонок завершён', 'info');
    }

    /* ── Кнопки управления ──────────────────────────────────────────────── */

    function toggleMute() {
        if (!state.localStream) return;
        state.muted = !state.muted;
        state.localStream.getAudioTracks().forEach(function (track) {
            track.enabled = !state.muted;
        });
        updateControls();
        toastSafe(state.muted ? 'Микрофон выключен' : 'Микрофон включён', 'info');
    }

    function toggleCamera() {
        if (!state.cameraTrack) return;
        state.cameraOn = !state.cameraOn;
        state.cameraTrack.enabled = state.cameraOn;
        updateLocalPreview();
        updateControls();
        toastSafe(state.cameraOn ? 'Камера включена' : 'Камера выключена', 'info');
    }

    async function toggleScreen() {
        if (!state.pc || !state.videoSender) {
            toastSafe('Демонстрация экрана доступна в видеозвонке', 'info');
            return;
        }
        if (state.sharing) {
            stopScreen();
            return;
        }
        if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
            toastSafe('Браузер не поддерживает демонстрацию экрана', 'error');
            return;
        }
        try {
            const display = await navigator.mediaDevices.getDisplayMedia({
                video: { frameRate: { ideal: 15, max: 30 } },
                audio: false,
            });
            const track = display.getVideoTracks()[0];
            if (!track) return;
            state.screenTrack = track;
            await state.videoSender.replaceTrack(track);
            state.sharing = true;
            track.onended = function () { stopScreen(true); };
            updateLocalPreview();
            updateControls();
            toastSafe('Демонстрация экрана началась', 'success');
        } catch (error) {
            if (error && error.name !== 'NotAllowedError') {
                toastSafe('Не удалось начать демонстрацию', 'error');
            }
        }
    }

    function stopScreen(fromBrowser) {
        if (!state.sharing) return;
        const track = state.screenTrack;
        state.screenTrack = null;
        state.sharing = false;
        if (track) {
            track.onended = null;
            try { track.stop(); } catch (e) { /* ignore */ }
        }
        if (state.videoSender) {
            const track2 = state.cameraTrack && state.cameraTrack.readyState === 'live'
                ? state.cameraTrack : null;
            state.videoSender.replaceTrack(track2).catch(function () { /* ignore */ });
        }
        updateLocalPreview();
        updateControls();
        if (!fromBrowser) toastSafe('Демонстрация остановлена', 'info');
    }

    /* ── Сигналы ────────────────────────────────────────────────────────── */

    async function handleSignal(data) {
        if (!state.call || Number(data.call_id) !== Number(state.call.id)) return;
        const payload = data.payload || {};
        try {
            if (payload.type === 'ready') {
                if (state.call.role === 'caller') await makeOffer();
                return;
            }
            if (payload.type === 'offer') {
                if (!state.pc) return;
                showStage();
                await state.pc.setRemoteDescription(new RTCSessionDescription(payload.sdp));
                state.remoteSet = true;
                await flushCandidates();
                const answer = await state.pc.createAnswer();
                await state.pc.setLocalDescription(answer);
                sendSignal({ type: 'answer', sdp: state.pc.localDescription });
                startCallTimer();
                return;
            }
            if (payload.type === 'answer') {
                if (!state.pc) return;
                await state.pc.setRemoteDescription(new RTCSessionDescription(payload.sdp));
                state.remoteSet = true;
                await flushCandidates();
                startCallTimer();
                return;
            }
            if (payload.type === 'candidate') {
                if (state.pc && state.remoteSet) {
                    try { await state.pc.addIceCandidate(new RTCIceCandidate(payload.candidate)); } catch (e) { /* ignore */ }
                } else {
                    state.pendingCandidates.push(payload.candidate);
                }
            }
        } catch (error) {
            console.warn('[call] signal error', error);
        }
    }

    /* ── Socket ─────────────────────────────────────────────────────────── */

    function initSocket() {
        if (typeof io !== 'function') {
            // Socket.IO ещё не загрузился — подождём и подключимся позже.
            // Пока работает HTTP-поллинг, звонки не теряются.
            window.addEventListener('kdsocketready', function () {
                if (!state.socket) initSocket();
            }, { once: true });
            return;
        }
        state.socket = io();

        state.socket.on('incoming_call', onIncoming);
        state.socket.on('call_signal', handleSignal);
        // После переподключения могли пропустить входящий — проверим сразу
        state.socket.on('connect', function () {
            setTimeout(pollCalls, 300);
        });
        state.socket.on('call_accepted', function (data) {
            if (!state.call || Number(data.call_id) !== Number(state.call.id)) return;
            if (state.call.role !== 'caller') return;
            acceptedByPeer();
        });
        state.socket.on('call_rejected', function (data) {
            if (state.call && Number(data.call_id) === Number(state.call.id)) {
                toastSafe('Собеседник отклонил звонок', 'info');
                cleanupPeer();
            }
        });
        state.socket.on('call_ended', function (data) {
            if (state.call && Number(data.call_id) === Number(state.call.id)) {
                const duration = data && data.duration ? data.duration : 0;
                const text = duration > 0
                    ? 'Звонок завершён · ' + Math.floor(duration / 60) + ' мин ' + (duration % 60) + ' с'
                    : 'Звонок завершён';
                toastSafe(text, 'info');
                cleanupPeer();
            }
        });
    }

    /* ── Поллинг-фолбэк (если WebSocket недоступен) ─────────────────────── */

    let pollTimer = null;
    let pollBusy = false;

    function isRingingShown() {
        const modal = $('kdIncomingCall');
        return !!(modal && modal.classList.contains('open'));
    }

    async function pollCalls() {
        if (pollBusy) return;
        pollBusy = true;
        try {
            if (state.call) {
                await pollSignals();
            }
            // Если WebSocket подключён, входящий придёт по нему — не дублируем запрос.
            // Поллинг остаётся страховкой для заблокированных сетей.
            if (!state.call && !socketReady()) {
                // Нет активного звонка — ищем входящий
                const data = await api('/api/calls/incoming');
                if (data && data.call) {
                    onIncoming(data.call);
                }
                return;
            }

            if (state.call.role === 'caller' && !state.startedAt) {
                // Исходящий ещё звонит — узнаём, приняли ли
                const info = await api('/call/' + state.call.id);
                if (info.status === 'ongoing') {
                    acceptedByPeer();
                } else if (info.status === 'rejected') {
                    toastSafe('Собеседник отклонил звонок', 'info');
                    cleanupPeer();
                } else if (info.status === 'missed') {
                    toastSafe('Собеседник не ответил', 'info');
                    cleanupPeer();
                } else if (info.status === 'completed') {
                    cleanupPeer();
                }
                return;
            }

            if (state.call.role === 'callee' && !state.startedAt && isRingingShown()) {
                // Входящий показан — проверяем, не отменил ли звонящий
                const info = await api('/call/' + state.call.id);
                if (['rejected', 'missed', 'completed'].indexOf(info.status) !== -1) {
                    hideIncoming();
                    cleanupPeer();
                    toastSafe('Звонок отменён', 'info');
                }
                return;
            }

            if (state.call.role === 'callee' && !state.startedAt && !isRingingShown()) {
                // Окно почему-то закрыто, а звонок ещё идёт — показываем снова
                const data = await api('/api/calls/incoming');
                if (data && data.call && Number(data.call.call_id) === Number(state.call.id)) {
                    showIncoming(data.call);
                }
                return;
            }

            if (state.startedAt) {
                // Идёт разговор — следим, не завершил ли собеседник
                const info = await api('/call/' + state.call.id);
                if (['completed', 'rejected', 'missed'].indexOf(info.status) !== -1) {
                    cleanupPeer();
                    toastSafe('Звонок завершён', 'info');
                }
            }
        } catch (error) {
            /* тихо: сеть может моргать */
        } finally {
            pollBusy = false;
        }
    }

    function startPolling() {
        if (pollTimer) return;
        // На страницах без авторизации не опрашиваем сервер зря
        if (!document.querySelector('.sidebar-user') && !document.getElementById('currentUserId')) {
            return;
        }
        const loop = function () {
            pollTimer = setTimeout(async function () {
                await pollCalls();
                loop();
            }, state.call ? 1200 : 4000);
        };
        pollCalls();
        loop();
    }

    document.addEventListener('visibilitychange', function () {
        if (!document.hidden) pollCalls();
    });

    /* ── Возобновление после перезагрузки ───────────────────────────────── */

    async function resume(callId) {
        if (state.call && Number(state.call.id) === Number(callId)) return;
        try {
            const info = await api('/call/' + callId);
            if (info.status !== 'ongoing') {
                toastSafe('Звонок уже завершён', 'info');
                return;
            }
            state.call = {
                id: info.id,
                peerId: info.peer.id,
                peerName: info.peer.display_name,
                avatar: info.peer.avatar,
                type: info.type,
                role: info.role,
                config: info.webrtc_config,
            };
            showStage();
            await setupPeer(info.type, info.webrtc_config || DEFAULT_CONFIG);
            if (info.role === 'caller') {
                await makeOffer();
            } else {
                sendSignal({ type: 'ready' });
            }
        } catch (error) {
            console.warn('resume call failed', error);
        }
    }

    /* ── Инициализация ──────────────────────────────────────────────────── */

    function init() {
        injectUI();
        initSocket();
        startPolling();

        document.querySelectorAll('[data-kd-call]').forEach(function (button) {
            button.addEventListener('click', function (event) {
                event.preventDefault();
                startOutgoing(
                    button.getAttribute('data-peer-id'),
                    button.getAttribute('data-peer-name'),
                    button.getAttribute('data-kd-call') || 'audio',
                    button.getAttribute('data-peer-avatar')
                );
            });
        });

        const params = new URLSearchParams(window.location.search);
        const callId = params.get('call');
        if (callId) {
            resume(callId).then(function () {
                params.delete('call');
                const query = params.toString();
                history.replaceState(null, '', window.location.pathname + (query ? '?' + query : ''));
            });
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }

    window.KDCalls = {
        start: startOutgoing,
        hangup: hangup,
        resume: resume,
        isActive: function () { return !!state.call; },
    };
})();
