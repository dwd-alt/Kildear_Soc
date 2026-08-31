/**
 * Kildear — main.js
 * Полная версия с поддержкой отправки и отображения фото в чате
 * Добавлены: просмотр изображений, медиа в сообщениях
 */

/* ── CSRF Token ──────────────────────────────────────────────────────────── */
function getCSRF() {
    const m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.content : (window._csrf || '');
}

/* ── Fetch helper ────────────────────────────────────────────────────────── */
async function kFetch(url, opts = {}) {
    const defaults = {
        credentials: 'same-origin',
        headers: {
            'X-CSRFToken': getCSRF(),
            'Content-Type': 'application/json',
            ...opts.headers,
        },
    };

    if (opts.body instanceof FormData) {
        delete defaults.headers['Content-Type'];
    }

    try {
        const res = await fetch(url, { ...defaults, ...opts });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return await res.json();
    } catch (error) {
        console.error('Fetch error:', error);
        throw error;
    }
}

/* ── Toast notifications ─────────────────────────────────────────────────── */
function toast(msg, type = 'info', duration = 4000) {
    let container = document.getElementById('flashContainer');
    if (!container) {
        container = document.createElement('div');
        container.id = 'flashContainer';
        container.className = 'flash-container';
        document.body.appendChild(container);
    }
    const el = document.createElement('div');
    el.className = `flash flash-${type}`;
    const icons = {
        success: 'circle-check',
        error: 'circle-xmark',
        info: 'circle-info',
        warning: 'triangle-exclamation'
    };
    el.innerHTML = `<i class="fa-solid fa-${icons[type] || 'circle-info'}"></i> ${msg}`;
    el.style.cursor = 'pointer';
    el.onclick = () => el.remove();
    container.appendChild(el);
    setTimeout(() => el.remove(), duration);
}

/* ── Call Manager ────────────────────────────────────────────────────────── */
class CallManager {
    constructor() {
        this.peerConnection = null;
        this.localStream = null;
        this.remoteStream = null;
        this.currentCall = null;
        this.callType = null;
        this.room = null;
        this.isMuted = false;
        this.isVideoEnabled = true;

        this.iceServers = {
            iceServers: [
                { urls: 'stun:stun.l.google.com:19302' },
                { urls: 'stun:stun1.l.google.com:19302' },
                { urls: 'stun:stun2.l.google.com:19302' },
                { urls: 'stun:stun3.l.google.com:19302' },
                { urls: 'stun:stun4.l.google.com:19302' }
            ]
        };
    }

    async startCall(partnerId, partnerUsername, type = 'audio') {
        try {
            const constraints = {
                audio: true,
                video: type === 'video'
            };

            this.localStream = await navigator.mediaDevices.getUserMedia(constraints);
            this.callType = type;

            this.showLocalVideo();

            this.peerConnection = new RTCPeerConnection(this.iceServers);

            this.localStream.getTracks().forEach(track => {
                this.peerConnection.addTrack(track, this.localStream);
            });

            this.peerConnection.ontrack = (event) => {
                this.remoteStream = event.streams[0];
                this.showRemoteVideo();
            };

            this.peerConnection.onicecandidate = (event) => {
                if (event.candidate) {
                    socket.emit('webrtc_ice_candidate', {
                        room: this.room,
                        candidate: event.candidate
                    });
                }
            };

            const offer = await this.peerConnection.createOffer();
            await this.peerConnection.setLocalDescription(offer);

            const response = await kFetch('/call/start', {
                method: 'POST',
                body: JSON.stringify({
                    callee_id: partnerId,
                    type: type
                })
            });

            if (response.success) {
                this.currentCall = response.call_id;
                this.room = [currentUserId, partnerId].sort().join('_');

                socket.emit('webrtc_offer', {
                    room: this.room,
                    offer: offer
                });

                toast(`Calling ${partnerUsername}...`, 'info');
                this.showCallModal('outgoing', partnerUsername);
            }
        } catch (error) {
            console.error('Error starting call:', error);
            toast('Could not start call. Please check permissions.', 'error');
        }
    }

    async acceptCall(offer, callerId, callerUsername, type) {
        try {
            const constraints = {
                audio: true,
                video: type === 'video'
            };

            this.localStream = await navigator.mediaDevices.getUserMedia(constraints);
            this.callType = type;

            this.showLocalVideo();

            this.peerConnection = new RTCPeerConnection(this.iceServers);

            this.localStream.getTracks().forEach(track => {
                this.peerConnection.addTrack(track, this.localStream);
            });

            this.peerConnection.ontrack = (event) => {
                this.remoteStream = event.streams[0];
                this.showRemoteVideo();
            };

            this.peerConnection.onicecandidate = (event) => {
                if (event.candidate) {
                    socket.emit('webrtc_ice_candidate', {
                        room: this.room,
                        candidate: event.candidate
                    });
                }
            };

            await this.peerConnection.setRemoteDescription(new RTCSessionDescription(offer));
            const answer = await this.peerConnection.createAnswer();
            await this.peerConnection.setLocalDescription(answer);

            socket.emit('webrtc_answer', {
                room: this.room,
                answer: answer
            });

            await kFetch(`/call/${this.currentCall}/accept`, {
                method: 'POST'
            });

            this.showCallModal('connected', callerUsername);
        } catch (error) {
            console.error('Error accepting call:', error);
            toast('Could not accept call.', 'error');
        }
    }

    async endCall() {
        if (this.peerConnection) {
            this.peerConnection.close();
            this.peerConnection = null;
        }

        if (this.localStream) {
            this.localStream.getTracks().forEach(track => track.stop());
            this.localStream = null;
        }

        if (this.currentCall) {
            await kFetch(`/call/${this.currentCall}/end`, {
                method: 'POST'
            });
            this.currentCall = null;
        }

        this.hideCallModal();
        toast('Call ended', 'info');
    }

    toggleMute() {
        if (this.localStream) {
            const audioTracks = this.localStream.getAudioTracks();
            audioTracks.forEach(track => {
                track.enabled = !track.enabled;
            });
            this.isMuted = !this.isMuted;

            const muteBtn = document.getElementById('muteBtn');
            if (muteBtn) {
                muteBtn.innerHTML = this.isMuted ?
                    '<i class="fa-solid fa-microphone-slash"></i>' :
                    '<i class="fa-solid fa-microphone"></i>';
            }
        }
    }

    toggleVideo() {
        if (this.localStream && this.callType === 'video') {
            const videoTracks = this.localStream.getVideoTracks();
            videoTracks.forEach(track => {
                track.enabled = !track.enabled;
            });
            this.isVideoEnabled = !this.isVideoEnabled;

            const videoBtn = document.getElementById('videoBtn');
            if (videoBtn) {
                videoBtn.innerHTML = this.isVideoEnabled ?
                    '<i class="fa-solid fa-video"></i>' :
                    '<i class="fa-solid fa-video-slash"></i>';
            }
        }
    }

    showLocalVideo() {
        let localVideo = document.getElementById('localVideo');
        if (!localVideo) {
            const videoContainer = document.createElement('div');
            videoContainer.id = 'localVideoContainer';
            videoContainer.innerHTML = `
                <video id="localVideo" autoplay muted playsinline></video>
            `;
            document.body.appendChild(videoContainer);
            localVideo = document.getElementById('localVideo');
        }
        localVideo.srcObject = this.localStream;
    }

    showRemoteVideo() {
        let remoteVideo = document.getElementById('remoteVideo');
        if (!remoteVideo) {
            const videoContainer = document.createElement('div');
            videoContainer.id = 'remoteVideoContainer';
            videoContainer.innerHTML = `
                <video id="remoteVideo" autoplay playsinline></video>
            `;
            document.body.appendChild(videoContainer);
            remoteVideo = document.getElementById('remoteVideo');
        }
        remoteVideo.srcObject = this.remoteStream;
    }

    showCallModal(type, username) {
        let modal = document.getElementById('callModal');
        if (!modal) {
            modal = document.createElement('div');
            modal.id = 'callModal';
            modal.className = 'call-modal';
            modal.innerHTML = `
                <div class="call-modal-content">
                    <div class="call-avatar">
                        <img src="" alt="User" id="callAvatar">
                    </div>
                    <div class="call-info">
                        <h3 id="callUsername"></h3>
                        <p id="callStatus"></p>
                        <div id="callDuration">00:00</div>
                    </div>
                    <div class="call-controls">
                        <button class="call-btn mute" id="muteBtn" onclick="callManager.toggleMute()">
                            <i class="fa-solid fa-microphone"></i>
                        </button>
                        <button class="call-btn end-call" onclick="callManager.endCall()">
                            <i class="fa-solid fa-phone"></i>
                        </button>
                    </div>
                </div>
            `;
            document.body.appendChild(modal);
        }

        document.getElementById('callUsername').textContent = username;
        document.getElementById('callAvatar').src = document.querySelector('.chat-partner-avatar img')?.src || '/static/default_avatar.png';
        document.getElementById('callStatus').textContent = type === 'outgoing' ? 'Calling...' : 'Connected';
        modal.classList.add('active');
    }

    hideCallModal() {
        const modal = document.getElementById('callModal');
        if (modal) {
            modal.classList.remove('active');
        }

        const localContainer = document.getElementById('localVideoContainer');
        const remoteContainer = document.getElementById('remoteVideoContainer');
        if (localContainer) localContainer.remove();
        if (remoteContainer) remoteContainer.remove();
    }
}

/* ── Voice Message Recorder ──────────────────────────────────────────────── */
class VoiceRecorder {
    constructor() {
        this.mediaRecorder = null;
        this.audioChunks = [];
        this.isRecording = false;
        this.stream = null;
        this.recordingTimer = null;
        this.recordingDuration = 0;
        this.onComplete = null;
    }

    async startRecording() {
        try {
            this.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            this.mediaRecorder = new MediaRecorder(this.stream);
            this.audioChunks = [];
            this.recordingDuration = 0;

            this.mediaRecorder.ondataavailable = event => {
                this.audioChunks.push(event.data);
            };

            this.mediaRecorder.onstop = () => {
                const audioBlob = new Blob(this.audioChunks, { type: 'audio/webm' });
                if (this.onComplete) {
                    this.onComplete(audioBlob, this.recordingDuration);
                }
                this.stream.getTracks().forEach(track => track.stop());
            };

            this.mediaRecorder.start();
            this.isRecording = true;

            this.recordingTimer = setInterval(() => {
                this.recordingDuration++;
                this.updateRecordingDisplay();
            }, 1000);

            return true;
        } catch (error) {
            console.error('Error starting recording:', error);
            toast('Could not access microphone', 'error');
            return false;
        }
    }

    stopRecording() {
        if (this.mediaRecorder && this.isRecording) {
            this.mediaRecorder.stop();
            this.isRecording = false;
            clearInterval(this.recordingTimer);
        }
    }

    cancelRecording() {
        if (this.mediaRecorder && this.isRecording) {
            this.mediaRecorder.stop();
            this.isRecording = false;
            clearInterval(this.recordingTimer);
            this.audioChunks = [];
            this.stream.getTracks().forEach(track => track.stop());
        }
    }

    updateRecordingDisplay() {
        const minutes = Math.floor(this.recordingDuration / 60);
        const seconds = this.recordingDuration % 60;
        const display = `${minutes.toString().padStart(2, '0')}:${seconds.toString().padStart(2, '0')}`;

        const timerEl = document.getElementById('voiceTimer');
        if (timerEl) timerEl.textContent = display;
    }
}

/* ── QR Code Functions ───────────────────────────────────────────────────── */
async function showMyQRCode() {
    const modal = document.getElementById('qrModal');
    if (!modal) return;

    modal.style.display = 'flex';
    const container = document.getElementById('qrCodeContainer');
    if (container) container.innerHTML = '<div class="loader"></div>';

    try {
        const response = await fetch('/qr/generate', {
            method: 'POST',
            headers: {
                'X-CSRFToken': getCSRF()
            }
        });
        const data = await response.json();

        if (data.success && container) {
            window.currentQRCodeData = data.qr_code;
            window.currentQRUsername = data.username;
            container.innerHTML = `<img src="${data.qr_code}" alt="QR Code" style="width: 250px; height: 250px; display: block; margin: 0 auto;">`;
        } else if (container) {
            container.innerHTML = '<p style="color: var(--danger);">Failed to generate QR code</p>';
        }
    } catch (error) {
        console.error('Error:', error);
        if (container) container.innerHTML = '<p style="color: var(--danger);">Error generating QR code</p>';
    }
}

function closeQRModal() {
    const modal = document.getElementById('qrModal');
    if (modal) {
        modal.style.display = 'none';
    }
}

function downloadQRCode() {
    if (window.currentQRCodeData) {
        const link = document.createElement('a');
        link.download = `kildear_${window.currentQRUsername}_qrcode.png`;
        link.href = window.currentQRCodeData;
        link.click();
        toast('QR code downloaded!', 'success');
    }
}

async function shareQRCode() {
    if (window.currentQRCodeData) {
        const response = await fetch(window.currentQRCodeData);
        const blob = await response.blob();
        const file = new File([blob], `kildear_qrcode.png`, { type: 'image/png' });

        if (navigator.share) {
            try {
                await navigator.share({
                    title: 'My Kildear QR Code',
                    text: `Scan my QR code to connect on Kildear!`,
                    files: [file]
                });
                toast('Shared successfully!', 'success');
            } catch (err) {
                console.log('Share cancelled:', err);
            }
        } else {
            const link = `${window.location.origin}/qr/scan`;
            navigator.clipboard.writeText(link);
            toast('Share link copied to clipboard!', 'success');
        }
    }
}

/* ── Initialize global objects ───────────────────────────────────────────── */
const callManager = new CallManager();
const voiceRecorder = new VoiceRecorder();

/* ── Socket.IO setup ─────────────────────────────────────────────────────── */
let socket = null;

function initSocketIO() {
    if (typeof io === 'undefined') {
        console.error('Socket.IO not loaded');
        return;
    }

    socket = io();

    socket.on('connect', () => {
        console.log('Socket.IO connected');
        socket.emit('join_user_room');
    });

    socket.on('new_notification', (data) => {
        updateNotificationBadge();
        toast(data.text, 'info');
        playNotificationSound();
    });

    socket.on('new_message', (data) => {
        updateMessageBadge();
        const currentChatPartner = document.getElementById('partnerUsername')?.value;
        if (currentChatPartner === data.sender_username) {
            // Добавляем сообщение в текущий чат
            const container = document.getElementById('chatMessages');
            if (container) {
                const isOwn = data.sender_id === currentUserId;
                const msgEl = createMessageElement(data, isOwn);
                container.appendChild(msgEl);
                container.scrollTop = container.scrollHeight;
                markMessagesRead(data.sender_username);
            }
        } else {
            // Показываем уведомление
            const preview = data.media_type === 'image' ? '📷 Photo' : (data.content || 'Message');
            toast(`New message from ${data.sender_username}: ${preview}`, 'info');
        }
    });

    socket.on('new_voice_message', (data) => {
        updateVoiceBadge();
        const currentChatPartner = document.getElementById('partnerUsername')?.value;
        if (currentChatPartner !== data.sender_username) {
            toast(`Voice message from ${data.sender_username}`, 'info');
        }
        if (typeof appendVoiceMessage === 'function') {
            appendVoiceMessage(data);
        }
    });

    socket.on('incoming_call', async (data) => {
        if (confirm(`Incoming ${data.type} call from ${data.caller_username}. Accept?`)) {
            callManager.room = [currentUserId, data.caller_id].sort().join('_');
            callManager.currentCall = data.call_id;
            await callManager.acceptCall(data.offer, data.caller_id, data.caller_username, data.type);
        } else {
            await kFetch(`/call/${data.call_id}/reject`, { method: 'POST' });
        }
    });

    socket.on('call_accepted', () => {
        toast('Call accepted!', 'success');
        callManager.showCallModal('connected', document.getElementById('callUsername')?.textContent || '');
    });

    socket.on('call_rejected', () => {
        toast('Call rejected', 'info');
        callManager.endCall();
    });

    socket.on('call_ended', () => {
        toast('Call ended', 'info');
        callManager.endCall();
    });

    socket.on('message_edited', (data) => {
        const msgEl = document.querySelector(`.message[data-id="${data.message_id}"] .message-text`);
        if (msgEl) {
            msgEl.textContent = data.new_content;
            const editBadge = document.querySelector(`.message[data-id="${data.message_id}"] .message-edited`);
            if (editBadge) {
                editBadge.textContent = `(edited ${data.edit_count})`;
            }
        }
    });

    socket.on('message_deleted', (data) => {
        const msgEl = document.querySelector(`.message[data-id="${data.message_id}"]`);
        if (msgEl) {
            msgEl.style.display = 'none';
        }
    });
}

/* ── Badge updates ───────────────────────────────────────────────────────── */
async function updateNotificationBadge() {
    try {
        const data = await kFetch('/api/unread_counts');
        const badge = document.querySelector('.nav-item[href="/notifications"] .nav-badge');
        if (badge) {
            if (data.notifications > 0) {
                badge.textContent = data.notifications;
                badge.style.display = 'inline';
            } else {
                badge.style.display = 'none';
            }
        }
    } catch (error) {
        console.error('Error updating badge:', error);
    }
}

async function updateMessageBadge() {
    try {
        const data = await kFetch('/api/unread_counts');
        const badge = document.querySelector('.nav-item[href="/chat"] .nav-badge');
        if (badge) {
            if (data.messages > 0) {
                badge.textContent = data.messages;
                badge.style.display = 'inline';
            } else {
                badge.style.display = 'none';
            }
        }
    } catch (error) {
        console.error('Error updating badge:', error);
    }
}

async function updateVoiceBadge() {
    try {
        const data = await kFetch('/api/unread_counts');
    } catch (error) {
        console.error('Error updating badge:', error);
    }
}

/* ── СОЗДАНИЕ ЭЛЕМЕНТА СООБЩЕНИЯ С ПОДДЕРЖКОЙ ИЗОБРАЖЕНИЙ ─────────────────── */
function createMessageElement(msg, isOwn) {
    const div = document.createElement('div');
    div.className = `message ${isOwn ? 'message-own' : 'message-other'}`;
    div.dataset.id = msg.id;

    // Формируем содержимое сообщения
    let contentHtml = '';

    // 1. Если это изображение
    if (msg.media_type === 'image' && msg.media_url) {
        contentHtml += `
            <div class="message-image">
                <img src="${msg.media_url}"
                     alt="Image"
                     loading="lazy"
                     onclick="openImageViewer('${msg.media_url}')"
                     onerror="this.style.display='none'">
            </div>
        `;
    }

    // 2. Текстовое содержимое
    if (msg.content) {
        contentHtml += `<div class="message-text">${escHtml(msg.content)}</div>`;
    }

    // 3. Если только текст (без медиа)
    if (!msg.media_url && msg.content) {
        contentHtml = `<div class="message-text">${escHtml(msg.content)}</div>`;
    }

    // 4. Если только медиа без текста - уже добавлено выше

    // Строим полный HTML сообщения
    div.innerHTML = `
        <div class="message-avatar">
            <img src="${msg.sender_avatar || '/static/default_avatar.png'}" alt="${escHtml(msg.sender_username)}">
        </div>
        <div class="message-content">
            <div class="message-header">
                <span class="message-username">${escHtml(msg.sender_username)}</span>
                <span class="message-time">${msg.time || msg.created_at}</span>
                ${msg.is_read && !isOwn ? '<span class="message-read">✓✓</span>' : ''}
                ${msg.is_edited ? '<span class="message-edited">(edited)</span>' : ''}
            </div>
            ${contentHtml}
            ${msg.reply_to ? `
                <div class="message-reply">
                    <span class="reply-to">↩️ ${escHtml(msg.reply_to.sender_username)}: ${escHtml(msg.reply_to.content)}</span>
                </div>
            ` : ''}
            <div class="message-actions">
                ${isOwn ? `
                    <button onclick="editMessage(${msg.id})" class="msg-action" title="Edit">✏️</button>
                    <button onclick="deleteMessage(${msg.id})" class="msg-action" title="Delete">🗑️</button>
                ` : ''}
                <button onclick="forwardMessage(${msg.id})" class="msg-action" title="Forward">↗️</button>
                <button onclick="replyToMessage(${msg.id})" class="msg-action" title="Reply">↩️</button>
            </div>
        </div>
    `;

    div.style.animation = 'msgIn 0.2s ease';
    return div;
}

/* ── ФУНКЦИЯ ДЛЯ ЗАГРУЗКИ ИСТОРИИ СООБЩЕНИЙ ────────────────────────────── */
async function loadMessages(username) {
    try {
        const data = await kFetch(`/api/messages/${username}`);
        const container = document.getElementById('chatMessages');
        if (!container) return;

        container.innerHTML = '';

        if (data.messages && data.messages.length > 0) {
            data.messages.forEach(msg => {
                const isOwn = msg.sender_id === currentUserId;
                const el = createMessageElement(msg, isOwn);
                container.appendChild(el);
            });
        } else {
            container.innerHTML = '<div class="chat-empty">No messages yet. Say hello! 👋</div>';
        }

        container.scrollTop = container.scrollHeight;
    } catch (error) {
        console.error('Error loading messages:', error);
        const container = document.getElementById('chatMessages');
        if (container) {
            container.innerHTML = '<div class="chat-error">Failed to load messages. Please refresh.</div>';
        }
    }
}

/* ── ПРОСМОТР ИЗОБРАЖЕНИЙ В ПОЛНОЭКРАННОМ РЕЖИМЕ ────────────────────────── */
function openImageViewer(imageUrl) {
    // Удаляем старый просмотрщик
    const existing = document.getElementById('imageViewer');
    if (existing) existing.remove();

    const viewer = document.createElement('div');
    viewer.id = 'imageViewer';
    viewer.className = 'image-viewer';
    viewer.innerHTML = `
        <div class="image-viewer-overlay" onclick="closeImageViewer()"></div>
        <div class="image-viewer-content">
            <button class="image-viewer-close" onclick="closeImageViewer()">✕</button>
            <img src="${imageUrl}" alt="Full size image" loading="lazy">
        </div>
    `;
    document.body.appendChild(viewer);
    document.body.style.overflow = 'hidden';
}

function closeImageViewer() {
    const viewer = document.getElementById('imageViewer');
    if (viewer) {
        viewer.remove();
        document.body.style.overflow = '';
    }
}

/* ── ОТПРАВКА ИЗОБРАЖЕНИЯ В ЧАТ ──────────────────────────────────────────── */
async function sendImageMessage(username) {
    const input = document.getElementById('imageInput');
    if (!input || !input.files || input.files.length === 0) {
        toast('Please select an image', 'warning');
        return;
    }

    const file = input.files[0];

    // Проверяем тип файла
    if (!file.type.startsWith('image/')) {
        toast('Please select an image file', 'error');
        input.value = '';
        return;
    }

    // Проверяем размер (максимум 10MB)
    if (file.size > 10 * 1024 * 1024) {
        toast('Image too large. Maximum 10MB.', 'error');
        input.value = '';
        return;
    }

    const formData = new FormData();
    formData.append('image', file);

    try {
        const response = await fetch(`/api/messages/${username}/send_image`, {
            method: 'POST',
            headers: {
                'X-CSRFToken': getCSRF()
            },
            body: formData
        });

        const data = await response.json();

        if (data.success) {
            // Добавляем сообщение в чат
            const container = document.getElementById('chatMessages');
            if (container) {
                const msgData = data.message;
                const isOwn = true;
                const el = createMessageElement(msgData, isOwn);
                container.appendChild(el);
                container.scrollTop = container.scrollHeight;
            }
            input.value = '';
            toast('Image sent!', 'success');
        } else {
            toast(data.error || 'Failed to send image', 'error');
        }
    } catch (error) {
        console.error('Error sending image:', error);
        toast('Failed to send image', 'error');
    }
}

/* ── ОТМЕТКА СООБЩЕНИЙ КАК ПРОЧИТАННЫХ ──────────────────────────────────── */
async function markMessagesRead(username) {
    try {
        await kFetch(`/api/messages/${username}/read`, { method: 'POST' });
    } catch (error) {
        console.error('Error marking messages as read:', error);
    }
}

/* ── ДЕЙСТВИЯ С СООБЩЕНИЯМИ ──────────────────────────────────────────────── */
async function editMessage(messageId) {
    const newContent = prompt('Edit message:', document.querySelector(`.message[data-id="${messageId}"] .message-text`)?.textContent || '');
    if (newContent === null) return;
    if (!newContent.trim()) {
        toast('Message cannot be empty', 'error');
        return;
    }

    try {
        const data = await kFetch(`/api/messages/${messageId}/edit`, {
            method: 'POST',
            body: JSON.stringify({ content: newContent.trim() })
        });

        if (data.success) {
            const msgEl = document.querySelector(`.message[data-id="${messageId}"] .message-text`);
            if (msgEl) {
                msgEl.textContent = data.content;
            }
            const editBadge = document.querySelector(`.message[data-id="${messageId}"] .message-edited`);
            if (editBadge) {
                editBadge.textContent = `(edited ${data.edit_count})`;
            } else {
                const header = document.querySelector(`.message[data-id="${messageId}"] .message-header`);
                if (header) {
                    const badge = document.createElement('span');
                    badge.className = 'message-edited';
                    badge.textContent = '(edited)';
                    header.appendChild(badge);
                }
            }
            toast('Message edited', 'success');
        }
    } catch (error) {
        toast('Failed to edit message', 'error');
    }
}

async function deleteMessage(messageId) {
    if (!confirm('Delete this message?')) return;

    try {
        const data = await kFetch(`/api/messages/${messageId}/delete`, {
            method: 'POST'
        });

        if (data.success) {
            const msgEl = document.querySelector(`.message[data-id="${messageId}"]`);
            if (msgEl) {
                msgEl.style.display = 'none';
            }
            toast('Message deleted', 'info');
        }
    } catch (error) {
        toast('Failed to delete message', 'error');
    }
}

async function forwardMessage(messageId) {
    const targetUsername = prompt('Enter username to forward this message to:');
    if (!targetUsername) return;

    try {
        const data = await kFetch(`/api/messages/${messageId}/forward`, {
            method: 'POST',
            body: JSON.stringify({ target_username: targetUsername.trim() })
        });

        if (data.success) {
            toast('Message forwarded!', 'success');
        }
    } catch (error) {
        toast('Failed to forward message', 'error');
    }
}

function replyToMessage(messageId) {
    const input = document.querySelector('.chat-input-area textarea');
    if (input) {
        input.focus();
        input.dataset.replyTo = messageId;
        const replyIndicator = document.getElementById('replyIndicator');
        if (replyIndicator) {
            const msg = document.querySelector(`.message[data-id="${messageId}"] .message-text`);
            replyIndicator.innerHTML = `
                <span>Replying to: ${msg ? msg.textContent : 'Message'}</span>
                <button onclick="cancelReply()">✕</button>
            `;
            replyIndicator.style.display = 'flex';
        }
    }
}

function cancelReply() {
    const replyIndicator = document.getElementById('replyIndicator');
    if (replyIndicator) {
        replyIndicator.style.display = 'none';
        replyIndicator.innerHTML = '';
    }
    const input = document.querySelector('.chat-input-area textarea');
    if (input) {
        delete input.dataset.replyTo;
    }
}

/* ── ОТПРАВКА ТЕКСТОВОГО СООБЩЕНИЯ ──────────────────────────────────────── */
async function sendMessage(username) {
    const input = document.querySelector('.chat-input-area textarea');
    if (!input) return;

    const content = input.value.trim();
    if (!content) return;

    const replyToId = input.dataset.replyTo ? parseInt(input.dataset.replyTo) : null;

    try {
        const data = await kFetch(`/api/messages/${username}/send`, {
            method: 'POST',
            body: JSON.stringify({
                content: content,
                reply_to_id: replyToId
            })
        });

        if (data.success) {
            const container = document.getElementById('chatMessages');
            if (container) {
                const isOwn = true;
                const el = createMessageElement(data.message, isOwn);
                container.appendChild(el);
                container.scrollTop = container.scrollHeight;
            }
            input.value = '';
            cancelReply();
        }
    } catch (error) {
        toast('Failed to send message', 'error');
    }
}

/* ── ПОСТЫ ────────────────────────────────────────────────────────────────── */
async function likePost(postId) {
    try {
        const data = await kFetch(`/post/${postId}/like`, { method: 'POST' });
        const btn = document.getElementById(`like-btn-${postId}`);
        const count = document.getElementById(`like-count-${postId}`);

        if (btn) {
            btn.classList.toggle('liked', data.liked);
            const icon = btn.querySelector('i');
            if (icon) icon.className = data.liked ? 'fa-solid fa-heart' : 'fa-regular fa-heart';
        }
        if (count) count.textContent = data.count;
    } catch (e) {
        toast('Could not process like.', 'error');
    }
}

async function followUser(username, btn) {
    try {
        const data = await kFetch(`/follow/${username}`, { method: 'POST' });
        if (btn) {
            btn.textContent = data.following ? '✓ Following' : '+ Follow';
            btn.classList.toggle('following', data.following);
        }
        const fc = document.getElementById('follower-count');
        if (fc) fc.textContent = data.followers;

        if (data.following) {
            toast(`You are now following ${username}!`, 'success');
        }
    } catch (e) {
        toast('Could not update follow status.', 'error');
    }
}

function sharePost(postId) {
    const url = `${window.location.origin}/post/${postId}`;
    if (navigator.share) {
        navigator.share({ url, title: 'Check this post on Kildear' }).catch(() => {});
    } else {
        navigator.clipboard.writeText(url)
            .then(() => toast('Link copied to clipboard!', 'success'))
            .catch(() => toast('Could not copy link.', 'error'));
    }
}

function confirmDeletePost(postId) {
    if (!confirm('Delete this post? This cannot be undone.')) return;
    const form = document.createElement('form');
    form.method = 'POST';
    form.action = `/post/${postId}/delete`;
    const csrf = document.createElement('input');
    csrf.type = 'hidden';
    csrf.name = 'csrf_token';
    csrf.value = getCSRF();
    form.appendChild(csrf);
    document.body.appendChild(form);
    form.submit();
}

/* ── КОММЕНТАРИИ ──────────────────────────────────────────────────────────── */
function initCommentForm(postId) {
    const form = document.getElementById(`comment-form-${postId}`);
    if (!form) return;

    form.addEventListener('submit', async e => {
        e.preventDefault();
        const fd = new FormData(form);

        try {
            const data = await kFetch(`/post/${postId}/comment`, {
                method: 'POST',
                body: fd,
                headers: {}
            });

            if (data.id) {
                const list = document.getElementById(`comments-list-${postId}`);
                if (list) {
                    const el = buildCommentEl(data);
                    list.appendChild(el);
                }
                form.reset();
                const cnt = document.getElementById(`comment-count-${postId}`);
                if (cnt) cnt.textContent = parseInt(cnt.textContent || 0) + 1;
            } else {
                toast(data.error || 'Failed to post comment.', 'error');
            }
        } catch(err) {
            toast('Failed to post comment.', 'error');
        }
    });
}

function buildCommentEl(data) {
    const el = document.createElement('div');
    el.className = 'comment-item';
    el.id = `comment-${data.id}`;
    el.innerHTML = `
        <img src="${data.avatar}" class="avatar avatar-xs" alt="${data.username}"/>
        <div class="comment-body">
            <span class="comment-username">@${data.username}</span>
            <span class="comment-text">${escHtml(data.content)}</span>
            <span class="comment-time">${data.created_at}</span>
        </div>`;
    el.style.animation = 'msgIn 0.25s ease';
    return el;
}

/* ── КАНАЛЫ ────────────────────────────────────────────────────────────────── */
async function toggleSubscribe(slug, btn) {
    try {
        const data = await kFetch(`/channels/${slug}/subscribe`, { method: 'POST' });
        if (btn) {
            btn.textContent = data.subscribed ? '✓ Subscribed' : '+ Subscribe';
        }
        const sc = document.getElementById('sub-count');
        if (sc) sc.textContent = data.count;
    } catch(e) {
        toast('Failed to update subscription.', 'error');
    }
}

/* ── БЛОКИРОВКА ───────────────────────────────────────────────────────────── */
async function blockUser(userId) {
    if (!confirm('Are you sure you want to block this user?')) return;
    try {
        const data = await kFetch(`/user/${userId}/block`, { method: 'POST' });
        if (data.success) {
            toast('User blocked', 'success');
            location.reload();
        }
    } catch(e) {
        toast('Failed to block user.', 'error');
    }
}

async function unblockUser(userId) {
    try {
        const data = await kFetch(`/user/${userId}/unblock`, { method: 'POST' });
        if (data.success) {
            toast('User unblocked', 'success');
            location.reload();
        }
    } catch(e) {
        toast('Failed to unblock user.', 'error');
    }
}

/* ── НАСТРОЙКИ ────────────────────────────────────────────────────────────── */
async function saveSettings(form) {
    const formData = new FormData(form);
    const data = {};
    formData.forEach((value, key) => {
        if (key === 'default_scale' || key === 'sound_volume' || key === 'auto_delete_messages') {
            data[key] = parseInt(value);
        } else if (value === 'on' || value === 'true') {
            data[key] = true;
        } else if (value === 'off' || value === 'false') {
            data[key] = false;
        } else {
            data[key] = value;
        }
    });

    try {
        const response = await fetch('/settings/update', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': getCSRF()
            },
            body: JSON.stringify(data)
        });
        const result = await response.json();
        if (result.success) {
            toast('Settings saved!', 'success');

            if (data.language) {
                window.location.reload();
            }

            if (data.default_scale) {
                document.documentElement.style.fontSize = (data.default_scale / 100) + 'rem';
            }
        } else {
            toast('Error saving settings', 'error');
        }
    } catch (error) {
        console.error('Error:', error);
        toast('Error saving settings', 'error');
    }
}

function initSettingsForm() {
    const form = document.getElementById('settings-form');
    if (form) {
        form.addEventListener('submit', async (e) => {
            e.preventDefault();
            await saveSettings(form);
        });
    }

    const volumeSlider = document.querySelector('.volume-slider');
    if (volumeSlider) {
        volumeSlider.addEventListener('input', (e) => {
            const value = e.target.value;
            const valueSpan = e.target.closest('.setting-item')?.querySelector('.volume-value');
            if (valueSpan) valueSpan.textContent = value + '%';
        });
    }
}

/* ── АДМИНИСТРИРОВАНИЕ ────────────────────────────────────────────────────── */
async function toggleBan(userId, username, isBanned) {
    const action = isBanned ? 'unban' : 'ban';
    if (!confirm(`Are you sure you want to ${action} ${username}?`)) return;

    try {
        const response = await fetch(`/admin/user/${userId}/toggle-ban`, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCSRF() }
        });

        if (response.ok) {
            toast(`User ${username} ${isBanned ? 'unbanned' : 'banned'}`, 'success');
            location.reload();
        }
    } catch (error) {
        toast('Failed to update user status', 'error');
    }
}

async function toggleAdmin(userId, username, isAdmin) {
    const action = isAdmin ? 'remove admin from' : 'make admin';
    if (!confirm(`Are you sure you want to ${action} ${username}?`)) return;

    try {
        const response = await fetch(`/admin/user/${userId}/toggle-admin`, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCSRF() }
        });

        if (response.ok) {
            toast(`User ${username} ${isAdmin ? 'is no longer admin' : 'is now admin'}`, 'success');
            location.reload();
        }
    } catch (error) {
        toast('Failed to update admin status', 'error');
    }
}

async function toggleModerator(userId, username, isModerator) {
    const action = isModerator ? 'remove moderator from' : 'make moderator';
    if (!confirm(`Are you sure you want to ${action} ${username}?`)) return;

    try {
        const response = await fetch(`/admin/user/${userId}/toggle-moderator`, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCSRF() }
        });

        if (response.ok) {
            toast(`User ${username} ${isModerator ? 'is no longer moderator' : 'is now moderator'}`, 'success');
            location.reload();
        }
    } catch (error) {
        toast('Failed to update moderator status', 'error');
    }
}

async function reviewReport(reportId, action) {
    const formData = new FormData();
    formData.append('action', action);

    try {
        const response = await fetch(`/admin/report/${reportId}/review`, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCSRF() },
            body: formData
        });

        if (response.ok) {
            toast('Report reviewed', 'success');
            location.reload();
        }
    } catch (error) {
        toast('Failed to review report', 'error');
    }
}

/* ── ВЕРИФИКАЦИЯ И ЗАЯВКИ ────────────────────────────────────────────────── */
async function submitVerificationRequest(form) {
    const formData = new FormData(form);
    const reason = formData.get('reason');

    if (!reason || reason.length < 10) {
        toast('Please provide a detailed reason (minimum 10 characters)', 'error');
        return false;
    }

    try {
        const response = await fetch('/verification/request', {
            method: 'POST',
            headers: { 'X-CSRFToken': getCSRF() },
            body: formData
        });

        if (response.ok) {
            toast('Verification request submitted!', 'success');
            setTimeout(() => {
                window.location.href = '/';
            }, 1500);
            return true;
        } else {
            const data = await response.json();
            toast(data.error || 'Failed to submit request', 'error');
            return false;
        }
    } catch (error) {
        toast('Error submitting request', 'error');
        return false;
    }
}

async function submitAdminApplication(form) {
    const formData = new FormData(form);
    const position = formData.get('position');
    const contacts = formData.get('contacts');
    const about = formData.get('about');

    if (!position) {
        toast('Please select a position', 'error');
        return false;
    }

    if (!contacts) {
        toast('Please provide contact information', 'error');
        return false;
    }

    if (!about || about.length < 50) {
        toast('Please provide more details about yourself (minimum 50 characters)', 'error');
        return false;
    }

    try {
        const response = await fetch('/apply', {
            method: 'POST',
            headers: { 'X-CSRFToken': getCSRF() },
            body: formData
        });

        if (response.ok) {
            toast('Application submitted successfully!', 'success');
            setTimeout(() => {
                window.location.href = '/';
            }, 1500);
            return true;
        } else {
            const data = await response.json();
            toast(data.error || 'Failed to submit application', 'error');
            return false;
        }
    } catch (error) {
        toast('Error submitting application', 'error');
        return false;
    }
}

/* ── КАСТОМНЫЕ АВАТАРКИ/ОБЛОЖКИ ──────────────────────────────────────────── */
async function uploadCustomAvatar(file) {
    if (!file) return;

    const formData = new FormData();
    formData.append('avatar', file);

    try {
        const response = await fetch('/profile/upload-avatar', {
            method: 'POST',
            headers: { 'X-CSRFToken': getCSRF() },
            body: formData
        });

        if (response.ok) {
            toast('Avatar uploaded successfully!', 'success');
            location.reload();
        } else {
            const data = await response.json();
            toast(data.error || 'Failed to upload avatar', 'error');
        }
    } catch (error) {
        toast('Error uploading avatar', 'error');
    }
}

async function uploadCustomCover(file) {
    if (!file) return;

    const formData = new FormData();
    formData.append('cover', file);

    try {
        const response = await fetch('/profile/upload-cover', {
            method: 'POST',
            headers: { 'X-CSRFToken': getCSRF() },
            body: formData
        });

        if (response.ok) {
            toast('Cover uploaded successfully!', 'success');
            location.reload();
        } else {
            const data = await response.json();
            toast(data.error || 'Failed to upload cover', 'error');
        }
    } catch (error) {
        toast('Error uploading cover', 'error');
    }
}

/* ── ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ─────────────────────────────────────────────── */
function escHtml(s) {
    if (!s) return '';
    return String(s)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

function showToast(message, type = 'info') {
    toast(message, type);
}

function playNotificationSound() {
    const audio = new Audio('/static/notification.mp3');
    audio.play().catch(() => {});
}

function timeAgo(dateStr) {
    const now = new Date();
    const then = new Date(dateStr);
    const secs = Math.floor((now - then) / 1000);

    if (secs < 60) return 'just now';
    if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
    if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
    if (secs < 604800) return `${Math.floor(secs / 86400)}d ago`;
    return then.toLocaleDateString();
}

function initRelativeTimes() {
    document.querySelectorAll('[data-time]').forEach(el => {
        el.textContent = timeAgo(el.dataset.time);
    });
}

function openModal(id) {
    const m = document.getElementById(id);
    if (m) {
        m.classList.add('open');
        document.body.style.overflow = 'hidden';
    }
}

function closeModal(id) {
    const m = document.getElementById(id);
    if (m) {
        m.classList.remove('open');
        document.body.style.overflow = '';
    }
}

/* ── ФОРМА ПОСТА ───────────────────────────────────────────────────────────── */
function initPostForm() {
    const preview = document.getElementById('media-preview');
    const input = document.getElementById('post-media-input');
    if (!input || !preview) return;

    document.querySelectorAll('[data-trigger-file]').forEach(btn => {
        btn.addEventListener('click', () => input.click());
    });

    input.addEventListener('change', () => {
        const file = input.files[0];
        if (!file) {
            preview.innerHTML = '';
            preview.style.display = 'none';
            return;
        }

        const url = URL.createObjectURL(file);
        const isVideo = file.type.startsWith('video/');

        preview.innerHTML = isVideo
            ? `<video src="${url}" controls style="max-width:100%;max-height:280px;border-radius:10px;"></video>`
            : `<img src="${url}" style="max-width:100%;max-height:280px;border-radius:10px;object-fit:cover;"/>`;
        preview.style.display = 'block';

        const clrBtn = document.createElement('button');
        clrBtn.type = 'button';
        clrBtn.className = 'btn btn-sm btn-danger';
        clrBtn.style.marginTop = '8px';
        clrBtn.innerHTML = '<i class="fa-solid fa-xmark"></i> Remove';
        clrBtn.onclick = () => {
            input.value = '';
            preview.innerHTML = '';
            preview.style.display = 'none';
        };
        preview.appendChild(clrBtn);
    });

    const ta = document.getElementById('post-content');
    if (ta) {
        ta.addEventListener('input', () => {
            ta.style.height = 'auto';
            ta.style.height = Math.min(ta.scrollHeight, 200) + 'px';
        });
    }
}

function initCharCounter(inputId, counterId, max) {
    const input = document.getElementById(inputId);
    const counter = document.getElementById(counterId);
    if (!input || !counter) return;

    const update = () => {
        const remaining = max - input.value.length;
        counter.textContent = remaining;
        counter.style.color = remaining < 20 ? 'var(--warning)'
                            : remaining < 0 ? 'var(--danger)'
                            : 'var(--text-dim)';
    };

    input.addEventListener('input', update);
    update();
}

function initLazyImages() {
    if (!('IntersectionObserver' in window)) return;

    const obs = new IntersectionObserver(entries => {
        entries.forEach(e => {
            if (!e.isIntersecting) return;
            const img = e.target;
            if (img.dataset.src) {
                img.src = img.dataset.src;
                delete img.dataset.src;
            }
            obs.unobserve(img);
        });
    }, { rootMargin: '300px' });

    document.querySelectorAll('img[data-src]').forEach(img => obs.observe(img));
}

function initColorPicker() {
    const picker = document.getElementById('accent-color-picker');
    const preview = document.getElementById('color-preview');
    if (!picker) return;

    picker.addEventListener('input', () => {
        if (preview) preview.style.background = picker.value;
        document.documentElement.style.setProperty('--primary', picker.value);
    });
}

function initDropZone(zoneId, inputId) {
    const zone = document.getElementById(zoneId);
    const input = document.getElementById(inputId);
    if (!zone || !input) return;

    ['dragenter', 'dragover'].forEach(ev => {
        zone.addEventListener(ev, e => {
            e.preventDefault();
            zone.classList.add('drag-over');
        });
    });

    ['dragleave', 'drop'].forEach(ev => {
        zone.addEventListener(ev, e => {
            e.preventDefault();
            zone.classList.remove('drag-over');
        });
    });

    zone.addEventListener('drop', e => {
        const files = e.dataTransfer.files;
        if (files.length) {
            const dt = new DataTransfer();
            dt.items.add(files[0]);
            input.files = dt.files;
            input.dispatchEvent(new Event('change'));
        }
    });

    zone.addEventListener('click', () => input.click());
}

/* ── ГОРЯЧИЕ КЛАВИШИ ──────────────────────────────────────────────────────── */
document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
        e.preventDefault();
        const s = document.querySelector('input[name="q"]');
        if (s) s.focus();
    }

    if (e.key === 'Escape') {
        closeImageViewer();
        document.querySelectorAll('.modal.open, .media-overlay.open, .call-modal.active').forEach(el => {
            el.classList.remove('open', 'active');
        });
        document.body.style.overflow = '';

        if (callManager.currentCall) {
            callManager.endCall();
        }

        if (voiceRecorder.isRecording) {
            voiceRecorder.cancelRecording();
        }

        closeQRModal();
        cancelReply();
    }

    // Отправка по Enter (если не Shift+Enter)
    if (e.key === 'Enter' && !e.shiftKey) {
        const input = document.querySelector('.chat-input-area textarea');
        if (input && document.activeElement === input) {
            e.preventDefault();
            const username = document.getElementById('partnerUsername')?.value;
            if (username) {
                sendMessage(username);
            }
        }
    }
});

/* ── ПЕРЕХОДЫ МЕЖДУ СТРАНИЦАМИ ───────────────────────────────────────────── */
function initPageTransitions() {
    document.querySelectorAll('a[href]').forEach(a => {
        if (a.href && a.href.startsWith(window.location.origin)
            && !a.target && !a.download) {
            a.addEventListener('click', e => {
                if (e.metaKey || e.ctrlKey || e.shiftKey) return;
                document.body.style.opacity = '0.6';
                document.body.style.transition = 'opacity 0.15s ease';
            });
        }
    });

    window.addEventListener('pageshow', () => {
        document.body.style.opacity = '1';
    });
}

/* ── ОПРОС УВЕДОМЛЕНИЙ ────────────────────────────────────────────────────── */
let notifTimer = null;

function startNotifPolling(intervalMs = 30000) {
    async function poll() {
        try {
            await Promise.all([
                updateNotificationBadge(),
                updateMessageBadge(),
                updateVoiceBadge()
            ]);
        } catch(e) {}
    }

    poll();
    notifTimer = setInterval(poll, intervalMs);
}

/* ── ЗАПИСЬ ГОЛОСОВЫХ СООБЩЕНИЙ ──────────────────────────────────────────── */
function initVoiceRecorder(buttonId, onComplete) {
    const button = document.getElementById(buttonId);
    if (!button) return;

    voiceRecorder.onComplete = onComplete;

    let recordingUI = null;

    button.addEventListener('click', async () => {
        if (voiceRecorder.isRecording) {
            voiceRecorder.stopRecording();
            if (recordingUI) {
                recordingUI.remove();
                recordingUI = null;
            }
        } else {
            const success = await voiceRecorder.startRecording();
            if (success) {
                showRecordingUI();
            }
        }
    });

    function showRecordingUI() {
        recordingUI = document.createElement('div');
        recordingUI.className = 'voice-recording-ui';
        recordingUI.innerHTML = `
            <div class="voice-recording-indicator">
                <span class="recording-dot"></span>
                <span id="voiceTimer">00:00</span>
                <button class="btn btn-sm btn-danger" onclick="voiceRecorder.cancelRecording(); this.parentElement.parentElement.remove();">
                    <i class="fa-solid fa-times"></i>
                </button>
            </div>
        `;
        const inputArea = document.querySelector('.chat-input-area');
        if (inputArea) inputArea.appendChild(recordingUI);
    }
}

/* ── СТИЛИ ДЛЯ ИЗОБРАЖЕНИЙ И ПРОСМОТРЩИКА ────────────────────────────────── */
const imageViewerStyles = `
<style>
/* ── Сообщения с изображениями ───────────────────────────────────────────── */
.message-image {
    margin: 5px 0;
    max-width: 300px;
}

.message-image img {
    width: 100%;
    height: auto;
    max-height: 400px;
    border-radius: 10px;
    cursor: pointer;
    transition: opacity 0.2s, transform 0.2s;
    object-fit: contain;
    background: rgba(0,0,0,0.05);
}

.message-image img:hover {
    opacity: 0.9;
    transform: scale(1.01);
}

/* ── Полноэкранный просмотрщик ────────────────────────────────────────────── */
.image-viewer {
    position: fixed;
    top: 0;
    left: 0;
    width: 100%;
    height: 100%;
    z-index: 99999;
    display: flex;
    align-items: center;
    justify-content: center;
    animation: fadeIn 0.2s ease;
}

.image-viewer-overlay {
    position: absolute;
    top: 0;
    left: 0;
    width: 100%;
    height: 100%;
    background: rgba(0, 0, 0, 0.9);
}

.image-viewer-content {
    position: relative;
    z-index: 1;
    max-width: 92%;
    max-height: 92%;
    display: flex;
    align-items: center;
    justify-content: center;
}

.image-viewer-content img {
    max-width: 100%;
    max-height: 88vh;
    object-fit: contain;
    border-radius: 8px;
    box-shadow: 0 10px 50px rgba(0, 0, 0, 0.7);
    background: rgba(0,0,0,0.3);
}

.image-viewer-close {
    position: absolute;
    top: -50px;
    right: 0;
    background: rgba(255,255,255,0.15);
    border: none;
    color: white;
    font-size: 30px;
    width: 50px;
    height: 50px;
    border-radius: 50%;
    cursor: pointer;
    opacity: 0.7;
    transition: opacity 0.2s, background 0.2s;
    display: flex;
    align-items: center;
    justify-content: center;
}

.image-viewer-close:hover {
    opacity: 1;
    background: rgba(255,255,255,0.25);
}

/* ── Кнопка загрузки изображения в чате ──────────────────────────────────── */
.chat-image-upload {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 8px 14px;
    background: var(--bg-card);
    border: 2px dashed var(--border);
    border-radius: 10px;
    cursor: pointer;
    transition: border-color 0.2s, background 0.2s;
}

.chat-image-upload:hover {
    border-color: var(--primary);
    background: rgba(124,111,255,0.05);
}

.chat-image-upload i {
    font-size: 18px;
    color: var(--primary);
}

/* ── Анимации ──────────────────────────────────────────────────────────────── */
@keyframes fadeIn {
    from { opacity: 0; transform: scale(0.95); }
    to { opacity: 1; transform: scale(1); }
}

@keyframes msgIn {
    from { opacity: 0; transform: translateY(8px); }
    to { opacity: 1; transform: translateY(0); }
}

/* ── Адаптивность ──────────────────────────────────────────────────────────── */
@media (max-width: 600px) {
    .message-image {
        max-width: 200px;
    }

    .image-viewer-content img {
        max-height: 70vh;
    }

    .image-viewer-close {
        top: 10px;
        right: 10px;
        width: 40px;
        height: 40px;
        font-size: 22px;
        background: rgba(0,0,0,0.5);
    }
}

/* ── Остальные стили ──────────────────────────────────────────────────────── */
.verification-badge {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    background: linear-gradient(135deg, #1da1f2, #0d8bd9);
    color: white;
    padding: 2px 8px;
    border-radius: 20px;
    font-size: 11px;
    font-weight: 600;
}

.verified-icon {
    color: #1da1f2;
    margin-left: 4px;
}

.admin-banner, .verification-banner {
    background: linear-gradient(135deg, rgba(124,111,255,0.1), rgba(124,111,255,0.05));
    border: 1px solid rgba(124,111,255,0.2);
    border-radius: 12px;
    padding: 16px;
    margin-bottom: 20px;
    display: flex;
    align-items: center;
    gap: 15px;
    flex-wrap: wrap;
}

.admin-banner i, .verification-banner i {
    font-size: 32px;
    color: var(--primary);
}

.admin-banner div, .verification-banner div {
    flex: 1;
}

.admin-banner h4, .verification-banner h4 {
    margin: 0 0 5px 0;
    font-size: 16px;
}

.admin-banner p, .verification-banner p {
    margin: 0;
    font-size: 13px;
    color: var(--text-dim);
}

.custom-upload-section {
    margin-bottom: 20px;
    padding-bottom: 20px;
    border-bottom: 1px solid var(--border);
}

.custom-upload-preview {
    margin-bottom: 15px;
}

.custom-upload-preview img {
    border-radius: 50%;
    width: 100px;
    height: 100px;
    object-fit: cover;
}

.custom-cover-preview img {
    width: 100%;
    max-height: 150px;
    object-fit: cover;
    border-radius: 10px;
}

.expiration-badge {
    font-size: 11px;
    color: var(--warning);
    background: rgba(255,193,7,0.1);
    padding: 2px 8px;
    border-radius: 12px;
    display: inline-flex;
    align-items: center;
    gap: 4px;
}

.permission-indicator {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: rgba(76,175,80,0.1);
    color: #4caf50;
    padding: 4px 10px;
    border-radius: 20px;
    font-size: 12px;
}

.permission-indicator.locked {
    background: rgba(244,67,54,0.1);
    color: #f44336;
}

.loader {
    width: 40px;
    height: 40px;
    border: 3px solid rgba(124,111,255,0.3);
    border-top-color: var(--primary);
    border-radius: 50%;
    animation: spin 0.8s linear infinite;
    margin: 20px auto;
}

@keyframes spin {
    to { transform: rotate(360deg); }
}
</style>
`;

/* ── ИНИЦИАЛИЗАЦИЯ ────────────────────────────────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => {
    initSocketIO();
    initPostForm();
    initLazyImages();
    initRelativeTimes();
    initColorPicker();
    initPageTransitions();
    initSettingsForm();

    initCharCounter('post-content', 'post-char-count', 2000);

    initDropZone('avatar-drop', 'avatar-input');
    initDropZone('cover-drop', 'cover-input');

    document.querySelectorAll('[id^="comment-form-"]').forEach(form => {
        const id = form.id.replace('comment-form-', '');
        initCommentForm(id);
    });

    // Инициализация кнопки отправки изображения
    const imageBtn = document.getElementById('imageUploadBtn');
    if (imageBtn) {
        imageBtn.addEventListener('click', () => {
            const input = document.getElementById('imageInput');
            if (input) input.click();
        });
    }

    const imageInput = document.getElementById('imageInput');
    if (imageInput) {
        imageInput.addEventListener('change', () => {
            const username = document.getElementById('partnerUsername')?.value;
            if (username) {
                sendImageMessage(username);
            }
        });
    }

    // Инициализация кнопки отправки текстового сообщения
    const sendBtn = document.getElementById('sendMessageBtn');
    if (sendBtn) {
        sendBtn.addEventListener('click', () => {
            const username = document.getElementById('partnerUsername')?.value;
            if (username) {
                sendMessage(username);
            }
        });
    }

    // Enter для отправки сообщения в чате
    const chatInput = document.querySelector('.chat-input-area textarea');
    if (chatInput) {
        chatInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                const username = document.getElementById('partnerUsername')?.value;
                if (username) {
                    sendMessage(username);
                }
            }
        });
    }

    setTimeout(() => {
        document.querySelectorAll('.flash').forEach(f => f.remove());
    }, 5000);

    startNotifPolling();

    // Добавляем стили для просмотра изображений
    if (!document.querySelector('#kildear-image-styles')) {
        const styleTag = document.createElement('style');
        styleTag.id = 'kildear-image-styles';
        styleTag.textContent = imageViewerStyles;
        document.head.appendChild(styleTag);
    }

    // Глобальные функции для использования в HTML
    window.showMyQRCode = showMyQRCode;
    window.closeQRModal = closeQRModal;
    window.downloadQRCode = downloadQRCode;
    window.shareQRCode = shareQRCode;
    window.submitVerificationRequest = submitVerificationRequest;
    window.submitAdminApplication = submitAdminApplication;
    window.uploadCustomAvatar = uploadCustomAvatar;
    window.uploadCustomCover = uploadCustomCover;
    window.toggleModerator = toggleModerator;
    window.openImageViewer = openImageViewer;
    window.closeImageViewer = closeImageViewer;
    window.sendImageMessage = sendImageMessage;
    window.sendMessage = sendMessage;
    window.editMessage = editMessage;
    window.deleteMessage = deleteMessage;
    window.forwardMessage = forwardMessage;
    window.replyToMessage = replyToMessage;
    window.cancelReply = cancelReply;
    window.loadMessages = loadMessages;
});