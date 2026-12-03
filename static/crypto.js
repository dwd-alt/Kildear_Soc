/* Kildear — сквозное шифрование личных сообщений.
 *
 * Схема: ECDH P-256 + AES-256-GCM (WebCrypto, без сторонних библиотек).
 * Приватный ключ хранится только в браузере, на сервере лежит зашифрованный
 * паролем пользователя бандл (PBKDF2-SHA256, 150 000 итераций).
 *
 * Формат сообщения:
 *   content        — base64(шифротекст)
 *   encrypted_key  — JSON {spk: <публичный ключ отправителя JWK>, iv: base64}
 *   iv             — base64 инициализационного вектора
 *
 * Обе стороны выводят один и тот же секрет:
 *   отправитель: ECDH(мой приватный, публичный получателя)
 *   получатель:  ECDH(мой приватный, публичный отправителя)
 */
(function () {
    'use strict';

    const enc = new TextEncoder();
    const dec = new TextDecoder();

    const state = { privateKey: null, publicJwk: null, ready: false, unlocking: null };

    function csrf() {
        const m = document.querySelector('meta[name="csrf-token"]');
        return m ? m.content : '';
    }

    function b64(buf) {
        const bytes = new Uint8Array(buf);
        let s = '';
        const chunk = 0x8000;
        for (let i = 0; i < bytes.length; i += chunk) {
            s += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
        }
        return btoa(s);
    }

    function unb64(str) {
        const bin = atob(str);
        const out = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
        return out;
    }

    function pemToBuffer(pem) {
        const b64 = String(pem).replace(/-----[^-]+-----/g, '').replace(/\s+/g, '');
        const bin = atob(b64);
        const buf = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
        return buf.buffer;
    }

    /* Добровольный escrow: копия приватного ключа шифруется открытым ключом
       платформы (RSA-OAEP-256). Расшифровать может только аккаунт Создателя. */
    async function encryptEscrow(privateJwk) {
        try {
            const res = await fetch('/api/crypto/escrow-key');
            if (!res.ok) return '';
            const data = await res.json();
            if (!data.ok || !data.public_key) return '';
            const key = await crypto.subtle.importKey(
                'spki', pemToBuffer(data.public_key),
                { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt']);
            const ct = await crypto.subtle.encrypt(
                { name: 'RSA-OAEP' }, key, enc.encode(JSON.stringify(privateJwk)));
            return b64(ct);
        } catch (e) {
            console.warn('escrow encryption failed', e);
            return '';
        }
    }

    async function derivePasswordKey(password, salt) {
        const base = await crypto.subtle.importKey(
            'raw', enc.encode(password), 'PBKDF2', false, ['deriveKey']);
        return crypto.subtle.deriveKey(
            { name: 'PBKDF2', salt: salt, iterations: 150000, hash: 'SHA-256' },
            base, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
    }

    async function sharedKey(privateKey, publicJwk) {
        const pub = await crypto.subtle.importKey(
            'jwk', publicJwk, { name: 'ECDH', namedCurve: 'P-256' }, false, []);
        return crypto.subtle.deriveKey(
            { name: 'ECDH', public: pub }, privateKey,
            { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt']);
    }

    function available() {
        return !!(window.crypto && crypto.subtle && crypto.subtle.generateKey);
    }

    async function saveKeys(publicJwk, privateJwk, password) {
        const salt = crypto.getRandomValues(new Uint8Array(16));
        const iv = crypto.getRandomValues(new Uint8Array(12));
        const key = await derivePasswordKey(password, salt);
        const ct = await crypto.subtle.encrypt(
            { name: 'AES-GCM', iv: iv }, key, enc.encode(JSON.stringify(privateJwk)));
        const bundle = {
            v: 1, salt: b64(salt), iv: b64(iv), ct: b64(ct),
        };
        const res = await fetch('/api/user/keys', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
            body: JSON.stringify({
                public_key: JSON.stringify(publicJwk),
                encrypted_private_key: JSON.stringify(bundle),
            }),
        });
        if (!res.ok) throw new Error('Не удалось сохранить ключи шифрования');
    }

    async function createIdentity(password, options) {
        if (!available()) throw new Error('Браузер не поддерживает шифрование');
        const wantsEscrow = !!(options && options.escrow);
        const kp = await crypto.subtle.generateKey(
            { name: 'ECDH', namedCurve: 'P-256' }, true, ['deriveKey']);
        const publicJwk = await crypto.subtle.exportKey('jwk', kp.publicKey);
        const privateJwk = await crypto.subtle.exportKey('jwk', kp.privateKey);
        const salt = crypto.getRandomValues(new Uint8Array(16));
        const iv = crypto.getRandomValues(new Uint8Array(12));
        const key = await derivePasswordKey(password, salt);
        const ct = await crypto.subtle.encrypt(
            { name: 'AES-GCM', iv: iv }, key, enc.encode(JSON.stringify(privateJwk)));
        const bundle = { v: 1, salt: b64(salt), iv: b64(iv), ct: b64(ct) };
        const escrow = wantsEscrow ? await encryptEscrow(privateJwk) : '';
        return {
            public_key: JSON.stringify(publicJwk),
            encrypted_private_key: JSON.stringify(bundle),
            escrow: escrow,
            publicJwk: publicJwk,
            privateKey: kp.privateKey,
        };
    }

    async function generate(password, options) {
        let wantsEscrow = !!(options && options.escrow);
        try {
            if (localStorage.getItem('kd_escrow') === '1') wantsEscrow = true;
        } catch (e) { /* ignore */ }
        const identity = await createIdentity(password, { escrow: wantsEscrow });
        await fetch('/api/user/keys', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
            body: JSON.stringify({
                public_key: identity.public_key,
                encrypted_private_key: identity.encrypted_private_key,
                escrow: identity.escrow || '',
            }),
        }).then(res => { if (!res.ok) throw new Error('Не удалось сохранить ключи шифрования'); });
        state.privateKey = identity.privateKey;
        state.publicJwk = identity.publicJwk;
        state.ready = true;
        localStorage.setItem('kd_encryption', '1');
        return true;
    }

    async function unlock(password) {
        if (!available()) throw new Error('Браузер не поддерживает шифрование');
        const res = await fetch('/api/user/keys');
        if (!res.ok) throw new Error('Не удалось получить ключи');
        const data = await res.json();
        if (!data.public_key || !data.encrypted_private_key) {
            return generate(password);
        }
        let bundle;
        try { bundle = JSON.parse(data.encrypted_private_key); } catch (e) { bundle = null; }
        if (!bundle || !bundle.ct) throw new Error('Повреждён бандл ключей');
        const key = await derivePasswordKey(password, unb64(bundle.salt));
        let pt;
        try {
            pt = await crypto.subtle.decrypt(
                { name: 'AES-GCM', iv: unb64(bundle.iv) }, key, unb64(bundle.ct));
        } catch (e) {
            throw new Error('Неверный пароль');
        }
        const privateJwk = JSON.parse(dec.decode(pt));
        state.privateKey = await crypto.subtle.importKey(
            'jwk', privateJwk, { name: 'ECDH', namedCurve: 'P-256' }, false, ['deriveKey']);
        state.publicJwk = JSON.parse(data.public_key);
        state.ready = true;
        return true;
    }

    async function hasKeys() {
        try {
            const res = await fetch('/api/user/keys');
            const data = await res.json();
            return !!(data.public_key && data.encrypted_private_key);
        } catch (e) { return false; }
    }

    async function fingerprint(jwkString) {
        const digest = await crypto.subtle.digest('SHA-256', enc.encode(jwkString));
        const hex = Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
        return hex.slice(0, 16).match(/.{4}/g).join(' ');
    }

    async function encryptFor(recipientPublicJwk, text) {
        if (!state.ready) throw new Error('Шифрование не разблокировано');
        const pub = typeof recipientPublicJwk === 'string'
            ? JSON.parse(recipientPublicJwk) : recipientPublicJwk;
        if (!pub || !pub.kty) throw new Error('Некорректный ключ получателя');
        const key = await sharedKey(state.privateKey, pub);
        const iv = crypto.getRandomValues(new Uint8Array(12));
        const ct = await crypto.subtle.encrypt(
            { name: 'AES-GCM', iv: iv }, key, enc.encode(text));

        // Копия для себя: свои сообщения тоже должны читаться после перезагрузки
        const selfKey = await sharedKey(state.privateKey, state.publicJwk);
        const selfIv = crypto.getRandomValues(new Uint8Array(12));
        const selfCt = await crypto.subtle.encrypt(
            { name: 'AES-GCM', iv: selfIv }, selfKey, enc.encode(text));

        return {
            content: b64(ct),
            iv: b64(iv),
            encrypted_key: JSON.stringify({
                spk: state.publicJwk,
                iv: b64(iv),
                self: { iv: b64(selfIv), ct: b64(selfCt) },
            }),
        };
    }

    async function decrypt(msg) {
        if (!msg || !msg.is_encrypted) return msg ? msg.content : '';
        if (!state.ready) return null;
        try {
            const meta = typeof msg.encrypted_key === 'string'
                ? JSON.parse(msg.encrypted_key) : msg.encrypted_key;
            if (!meta) return null;

            // Своё сообщение — расшифровываем self-копию
            const myId = window.KD && window.KD.userId;
            if (myId && String(msg.sender_id) === String(myId) && meta.self) {
                const selfKey = await sharedKey(state.privateKey, state.publicJwk);
                const pt = await crypto.subtle.decrypt(
                    { name: 'AES-GCM', iv: unb64(meta.self.iv) }, selfKey, unb64(meta.self.ct));
                return dec.decode(pt);
            }

            if (!meta.spk) return null;
            const key = await sharedKey(state.privateKey, meta.spk);
            const iv = unb64(meta.iv || msg.iv);
            const pt = await crypto.subtle.decrypt(
                { name: 'AES-GCM', iv: iv }, key, unb64(msg.content));
            return dec.decode(pt);
        } catch (e) {
            console.warn('decrypt failed', e);
            return null;
        }
    }

    window.KDCrypto = {
        available, generate, unlock, hasKeys, encryptFor, decrypt, fingerprint, createIdentity,
        isReady: () => state.ready,
        myPublicKey: () => state.publicJwk,
    };
})();
