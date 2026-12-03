"""Kildear PRO — расширение социальной сети.

Модуль подключается в конце ``app.py`` вызовом ``kildear_pro.install(globals())``
и добавляет:

* международное соответствие (Устав ООН, ВДПЧ, МПГПП, КПР, DSA, GDPR) —
  документы, согласия, апелляции, отчёты о прозрачности;
* защиту от атак: WAF, репутация IP, proof-of-work, антиспам и антифлуд;
* роли «Создатель» и «Разработчик», хранилище ключей шифрования (escrow);
* особую защиту выбранных аккаунтов (force-2FA, IP-лок, автозаморозка);
* Центр управления с 40+ действиями администратора/разработчика;
* 20 языков интерфейса, улучшенный мессенджер и палитру команд ботов.

Модуль не импортирует ``app`` (это сломало бы запуск ``python app.py``):
все общие объекты передаются через ``install(globals())``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta
from functools import wraps
from typing import Any, Dict, List, Optional, Tuple

from kildear_i18n import (
    DEFAULT_LANGUAGE,
    LANGUAGES,
    RTL_LANGUAGES,
    TRANSLATIONS,
    catalog,
    get_language,
    language_dir,
    translate,
)
import kildear_mail as mailer

logger = logging.getLogger(__name__)

_INSTALLED = False
_BOUND = False

# Имена, которые модуль забирает из пространства имён app.py.
NEEDED = (
    "app", "db", "socketio", "limiter", "login_mgr", "csrf",
    "User", "UserSettings", "Message", "Post", "Comment", "Group", "Channel",
    "Notification", "AuditLog", "SiteSetting", "LoginHistory", "Report",
    "SpamPattern", "BotUpdate", "IPBan", "Call", "VoiceMessage", "Bookmark",
    "Poll", "PollOption", "PollVote", "PostReaction", "CommentLike",
    "InfoBanner", "PendingPost", "PendingComment",
    "datetime", "timedelta", "timezone", "json", "os", "re", "time",
    "secrets", "hashlib", "hmac", "base64", "uuid", "io", "logging",
    "request", "session", "redirect", "url_for", "flash", "jsonify", "abort",
    "render_template", "current_user", "login_required", "login_user",
    "logout_user", "generate_csrf", "send_file", "make_response",
    "generate_password_hash", "check_password_hash",
    "func", "or_", "and_", "text",
    "is_production", "is_render", "instance_dir", "basedir", "logger",
    "audit", "get_client_ip", "mask_sensitive_data", "escape_html",
    "is_safe_url", "check_ip_block", "block_ip", "get_setting", "set_setting",
    "site_flags", "is_spam", "notify_mentions", "bot_commands_list",
    "bot_public", "bot_deliver_update", "bot_reply", "_hash_bot_token",
    "generate_bot_token", "track_failure", "login_register_fail",
    "login_clear_fails", "login_is_locked", "_finish_login", "verify_totp",
    "totp_uri", "generate_totp_secret", "db_storage_bytes", "storage_over_quota",
    "bot_auth_bot", "bot_deliver_update", "_bot_api_error",
    "ensure_indexes", "cleanup_old_data", "vacuum_database", "purge_media_storage",
    "safe_validate_password", "safe_validate_username", "safe_validate_email",
    "UPLOAD_FOLDER", "PRESET_AVATARS", "ALLOW_MEDIA", "ALLOW_AVATARS",
    "DB_QUOTA_MB", "BASE_URL", "is_windows",
)

for _name in NEEDED:
    globals().setdefault(_name, None)


def _bind(g: Dict[str, Any]) -> None:
    """Копирует нужные имена из app.py в глобальные переменные модуля."""
    global _BOUND
    missing = []
    for name in NEEDED:
        if name in g:
            globals()[name] = g[name]
        elif globals().get(name) is None:
            missing.append(name)
    if missing:
        logger.warning("Kildear PRO: не найдены имена из app.py: %s", ", ".join(missing))
    _BOUND = True


# ──────────────────────────────────────────────────────────────────────────────
#  Шифрование: мастер-ключ, AES-256-GCM, escrow-ключ
# ──────────────────────────────────────────────────────────────────────────────

MASTER_KEY_ENV = "KILDEAR_MASTER_KEY"
_MASTER_KEY: Optional[bytes] = None
_ESCROW_KEY = None


def _instance_path(filename: str) -> str:
    base = globals().get("instance_dir") or os.path.join(os.getcwd(), "instance")
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, filename)


def master_key() -> bytes:
    """32-байтовый мастер-ключ: из окружения либо из instance/master_key."""
    global _MASTER_KEY
    if _MASTER_KEY:
        return _MASTER_KEY
    raw = (os.environ.get(MASTER_KEY_ENV) or "").strip()
    if raw:
        try:
            if re.fullmatch(r"[0-9a-fA-F]{64}", raw):
                _MASTER_KEY = bytes.fromhex(raw)
            else:
                _MASTER_KEY = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        except Exception as exc:
            logger.error("Некорректный %s: %s", MASTER_KEY_ENV, exc)
    if not _MASTER_KEY:
        path = _instance_path("master_key")
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as fh:
                    value = fh.read().strip()
                if re.fullmatch(r"[0-9a-fA-F]{64}", value):
                    _MASTER_KEY = bytes.fromhex(value)
            if not _MASTER_KEY:
                _MASTER_KEY = secrets.token_bytes(32)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(_MASTER_KEY.hex())
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
                logger.warning("Создан мастер-ключ %s (не публикуйте его)", path)
        except OSError as exc:
            logger.error("Не удалось прочитать мастер-ключ: %s", exc)
            _MASTER_KEY = secrets.token_bytes(32)
    return _MASTER_KEY


def _aesgcm():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM
    except Exception:  # pragma: no cover - резервная схема
        return None


def secretbox_encrypt(plaintext: str, aad: bytes = b"kildear") -> str:
    """Шифрует строку. Формат: ``k1.<nonce_b64>.<ciphertext_b64>``."""
    if plaintext is None:
        return ""
    data = str(plaintext).encode("utf-8")
    nonce = secrets.token_bytes(12)
    aes = _aesgcm()
    if aes:
        ct = aes(master_key()).encrypt(nonce, data, aad)
        return "k1.%s.%s" % (
            base64.urlsafe_b64encode(nonce).decode().rstrip("="),
            base64.urlsafe_b64encode(ct).decode().rstrip("="),
        )
    # Резерв: HMAC-SHA256 keystream + Encrypt-then-MAC.
    key = hashlib.sha256(master_key() + b"|stream").digest()
    stream = bytearray()
    counter = 0
    while len(stream) < len(data):
        stream += hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    ct = bytes(a ^ b for a, b in zip(data, stream))
    tag = hmac.new(hashlib.sha256(master_key() + b"|mac").digest(),
                   aad + nonce + ct, hashlib.sha256).digest()
    return "k0.%s.%s" % (
        base64.urlsafe_b64encode(nonce + tag).decode().rstrip("="),
        base64.urlsafe_b64encode(ct).decode().rstrip("="),
    )


def secretbox_decrypt(token: str, aad: bytes = b"kildear") -> Optional[str]:
    if not token or not isinstance(token, str) or "." not in token:
        return None
    try:
        version, part1, part2 = token.split(".", 2)
        raw1 = base64.urlsafe_b64decode(part1 + "=" * (-len(part1) % 4))
        ct = base64.urlsafe_b64decode(part2 + "=" * (-len(part2) % 4))
        if version == "k1":
            aes = _aesgcm()
            if not aes:
                return None
            return aes(master_key()).decrypt(raw1, ct, aad).decode("utf-8")
        if version == "k0":
            nonce, tag = raw1[:12], raw1[12:]
            expected = hmac.new(hashlib.sha256(master_key() + b"|mac").digest(),
                                aad + nonce + ct, hashlib.sha256).digest()
            if not hmac.compare_digest(tag, expected):
                return None
            key = hashlib.sha256(master_key() + b"|stream").digest()
            stream = bytearray()
            counter = 0
            while len(stream) < len(ct):
                stream += hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
                counter += 1
            return bytes(a ^ b for a, b in zip(ct, stream)).decode("utf-8")
    except Exception as exc:
        logger.debug("secretbox_decrypt failed: %s", exc)
    return None


def escrow_key():
    """RSA-ключ платформы для добровольного восстановления ключей (опция)."""
    global _ESCROW_KEY
    if _ESCROW_KEY is not None:
        return _ESCROW_KEY
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
    except Exception:
        return None
    path = _instance_path("escrow_key.pem")
    try:
        if os.path.exists(path):
            with open(path, "rb") as fh:
                _ESCROW_KEY = serialization.load_pem_private_key(fh.read(), password=None)
        else:
            _ESCROW_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            pem = _ESCROW_KEY.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
            with open(path, "wb") as fh:
                fh.write(pem)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except Exception as exc:
        logger.error("escrow key: %s", exc)
        return None
    return _ESCROW_KEY


def escrow_public_pem() -> str:
    key = escrow_key()
    if not key:
        return ""
    from cryptography.hazmat.primitives import serialization
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def escrow_decrypt(blob_b64: str) -> Optional[str]:
    key = escrow_key()
    if not key or not blob_b64:
        return None
    try:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        ct = base64.b64decode(blob_b64)
        pt = key.decrypt(
            ct,
            padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),
                         algorithm=hashes.SHA256(), label=None),
        )
        return pt.decode("utf-8")
    except Exception as exc:
        logger.warning("escrow_decrypt failed: %s", exc)
        return None


def fingerprint_of(value: str) -> str:
    digest = hashlib.sha256((value or "").encode("utf-8")).hexdigest()
    return " ".join(digest[i:i + 4] for i in range(0, 16, 4)).upper()


# ──────────────────────────────────────────────────────────────────────────────
#  Пароли и антибрутфорс
# ──────────────────────────────────────────────────────────────────────────────

COMMON_PASSWORDS = {
    "password", "123456", "12345678", "qwerty", "qwerty123", "111111", "123456789",
    "letmein", "admin", "welcome", "monkey", "dragon", "football", "iloveyou",
    "master", "sunshine", "princess", "login", "abc123", "password1", "qazwsx",
    "пароль", "йцукен", "1234567890", "1q2w3e4r", "qwertyuiop", "superman",
    "trustno1", "starwars", "whatever", "zaq12wsx", "222222", "555555",
}


def password_report(password: str, username: str = "") -> Dict[str, Any]:
    """Оценка пароля 0–4 и список проблем (для индикатора в UI)."""
    password = password or ""
    issues: List[str] = []
    score = 0
    if len(password) >= 8:
        score += 1
    else:
        issues.append("минимум 8 символов")
    if len(password) >= 12:
        score += 1
    if re.search(r"[a-zа-я]", password) and re.search(r"[A-ZА-Я]", password):
        score += 1
    else:
        issues.append("заглавные и строчные буквы")
    if re.search(r"\d", password):
        score += 1
    else:
        issues.append("цифра")
    if re.search(r"[^\w\s]", password):
        score += 1
    else:
        issues.append("спецсимвол")
    lowered = password.lower()
    if lowered in COMMON_PASSWORDS:
        score = 0
        issues.append("этот пароль слишком распространён")
    if username and username.lower() in lowered:
        score = max(0, score - 2)
        issues.append("не используйте логин в пароле")
    if re.fullmatch(r"(.)\1{5,}", password) or password in "0123456789abcdef":
        score = 0
        issues.append("слишком простой шаблон")
    return {"score": min(score, 5), "issues": issues}


def _brute_key(ip: str, identifier: str = "") -> str:
    return f"{ip}|{(identifier or '').lower()[:60]}"


_BRUTE: Dict[str, List[float]] = {}


def brute_register(ip: str, identifier: str = "", ok: bool = False) -> None:
    key = _brute_key(ip, identifier)
    now = time.time()
    if ok:
        _BRUTE.pop(key, None)
        return
    bucket = [t for t in _BRUTE.get(key, []) if now - t < 900]
    bucket.append(now)
    _BRUTE[key] = bucket


def brute_locked(ip: str, identifier: str = "") -> bool:
    bucket = _BRUTE.get(_brute_key(ip, identifier), [])
    now = time.time()
    recent = [t for t in bucket if now - t < 900]
    return len(recent) >= 8


# ──────────────────────────────────────────────────────────────────────────────
#  i18n
# ──────────────────────────────────────────────────────────────────────────────

_LANG_CACHE: Dict[str, str] = {}


def resolve_language() -> str:
    """Язык: сессия → настройки пользователя → cookie → Accept-Language."""
    try:
        code = session.get("language")
    except Exception:
        code = None
    if not code and current_user is not None and getattr(current_user, "is_authenticated", False):
        try:
            code = current_user.get_settings().language
        except Exception:
            code = None
    if not code:
        try:
            code = request.cookies.get("kd_lang")
        except Exception:
            code = None
    if not code:
        try:
            best = request.accept_languages.best_match([l["code"] for l in LANGUAGES])
            code = best
        except Exception:
            code = None
    code = (code or DEFAULT_LANGUAGE).lower()
    if code not in TRANSLATIONS:
        code = DEFAULT_LANGUAGE
    return code


def t(key: str, lang: Optional[str] = None, **kwargs) -> str:
    value = translate(key, lang or resolve_language())
    for name, replacement in (kwargs or {}).items():
        value = value.replace("{" + name + "}", str(replacement))
    return value


# ──────────────────────────────────────────────────────────────────────────────
#  Юридические документы (Устав ООН / ВДПЧ / МПГПП / КПР / DSA / GDPR)
# ──────────────────────────────────────────────────────────────────────────────

COMPLIANCE_VERSION = "2026.11"
LEGAL_UPDATED = "1 ноября 2026 г."

LEGAL_DOCS: Dict[str, Dict[str, Any]] = {
    "terms": {
        "title": "Условия использования",
        "title_en": "Terms of Service",
        "icon": "fa-file-contract",
        "version": COMPLIANCE_VERSION,
        "summary": "Базовые правила сервиса, возрастные ограничения и порядок "
                   "разрешения споров в соответствии с международными стандартами.",
        "basis": ["Устав ООН", "ВДПЧ ст. 19", "МПГПП ст. 19", "DSA (Регламент ЕС 2022/2065)"],
        "sections": [
            ("1. Общие положения", [
                "Kildear — платформа для обмена сообщениями, публикациями и медиа. "
                "Используя сервис, вы заключаете соглашение с оператором платформы.",
                "Настоящие Условия составлены с учётом Всеобщей декларации прав человека "
                "(ст. 19 — свобода убеждений и их выражения), Международного пакта о "
                "гражданских и политических правах (ст. 19–20) и Регламента ЕС о цифровых "
                "услугах (DSA). Ограничения свободы выражения допускаются только на "
                "основаниях, установленных законом, и только в целях, признанных "
                "необходимыми в демократическом обществе.",
                "Оператор не является судом и не подменяет государственные органы: "
                "запросы об удалении контента рассматриваются по прозрачной процедуре "
                "(см. «Уведомление и действие»).",
            ]),
            ("2. Возраст и дееспособность", [
                "Минимальный возраст — 13 лет. Для пользователей из ЕС и Великобритании "
                "минимальный возраст — 16 лет, если национальное законодательство не "
                "устанавливает иное (GDPR ст. 8, Конвенция о правах ребёнка ст. 17).",
                "Регистрируясь, вы подтверждаете, что достигли указанного возраста и "
                "обладаете правоспособностью заключать соглашение.",
            ]),
            ("3. Ваш аккаунт", [
                "Вы отвечаете за сохранность пароля и устройств. Включите двухфакторную "
                "аутентификацию — это обязательное требование для аккаунтов персонала.",
                "Запрещено создавать аккаунты для обхода блокировки, выдавать себя за "
                "других лиц и передавать аккаунт третьим лицам.",
            ]),
            ("4. Допустимое использование", [
                "Запрещены: разжигание ненависти и призывы к насилию (МПГПП ст. 20), "
                "сексуальная эксплуатация детей, террористическая пропаганда, угрозы, "
                "травля, мошенничество, распространение вредоносного кода, нарушение "
                "авторских прав и вмешательство в работу платформы.",
                "Платформа вправе ограничить доступ к контенту, но обязана сообщить "
                "причину, правовое основание и порядок обжалования (DSA ст. 17).",
            ]),
            ("5. Ваш контент", [
                "Права на публикуемый контент остаются у вас. Вы предоставляете "
                "платформе неисключительную лицензию на хранение, отображение и "
                "техническую обработку контента для работы сервиса.",
                "Личные сообщения по умолчанию защищены сквозным шифрованием; ключи "
                "хранятся в зашифрованном виде и недоступны сотрудникам без вашего "
                "добровольного согласия на восстановление.",
            ]),
            ("6. Санкции и обжалование", [
                "Меры применяются соразмерно нарушению: предупреждение, ограничение "
                "функций, заморозка, блокировка. Каждая мера фиксируется в журнале с "
                "указанием основания и срока.",
                "Вы можете обжаловать любую меру в течение 6 месяцев через раздел "
                "«Апелляции». Ответ предоставляется в течение 14 дней.",
            ]),
            ("7. Ответственность и споры", [
                "Сервис предоставляется «как есть». Оператор не отвечает за контент "
                "пользователей, но реагирует на обоснованные уведомления о нарушениях.",
                "Споры разрешаются путём переговоров, затем — в компетентном суде по "
                "месту нахождения оператора, если иное не требуется императивными "
                "нормами законодательства потребителя.",
            ]),
        ],
    },
    "privacy": {
        "title": "Политика конфиденциальности",
        "title_en": "Privacy Policy",
        "icon": "fa-user-shield",
        "version": COMPLIANCE_VERSION,
        "summary": "Какие данные мы собираем, зачем, сколько храним и как вы можете "
                   "ими управлять (GDPR, Конвенция 108+).",
        "basis": ["GDPR ст. 5–22", "Конвенция 108+", "ВДПЧ ст. 12", "МПГПП ст. 17"],
        "sections": [
            ("1. Какие данные обрабатываются", [
                "Учётные данные: логин, e-mail, хеш пароля, дата регистрации. Пароль "
                "хранится только в виде необратимого хеша PBKDF2-SHA256.",
                "Технические данные: IP-адрес, тип устройства и браузера, журналы "
                "входов и действий, необходимые для безопасности и предотвращения "
                "злоупотреблений.",
                "Контент: публикации, сообщения, реакции, подписки. При включённом "
                "сквозном шифровании содержимое личных сообщений недоступно серверу.",
            ]),
            ("2. Правовые основания", [
                "Исполнение договора (ст. 6(1)(b) GDPR) — работа аккаунта и мессенджера.",
                "Законные интересы (ст. 6(1)(f)) — безопасность, антиспам, защита от атак.",
                "Согласие (ст. 6(1)(a)) — необязательные cookies, аналитика, "
                "восстановление ключей шифрования. Согласие можно отозвать в любой момент.",
            ]),
            ("3. Сроки хранения", [
                "Аккаунт — пока он существует. После удаления данные обезличиваются в "
                "течение 30 дней, резервные копии — до 90 дней.",
                "Журналы входов — 90 дней, журналы безопасности — 180 дней, "
                "уведомления — 30 дней.",
            ]),
            ("4. Ваши права", [
                "Доступ, исправление, экспорт (JSON), удаление, ограничение обработки, "
                "возражение и переносимость. Экспорт доступен в разделе "
                "«Настройки → Экспорт данных», удаление — «Настройки → Аккаунт».",
                "Жалобы принимаются по адресу privacy@kildear.ru; вы также вправе "
                "обратиться в надзорный орган своей страны.",
            ]),
            ("5. Передача третьим лицам", [
                "Мы не продаём данные. Передача возможна только поставщикам "
                "инфраструктуры (хостинг, доставка e-mail) на основании договоров "
                "обработки, а также по законному запросу компетентного органа.",
                "Трансграничная передача осуществляется с использованием стандартных "
                "договорных условий (SCC) и оценок воздействия.",
            ]),
            ("6. Безопасность", [
                "Шифрование при передаче (TLS), AES-256-GCM для секретов, PBKDF2 для "
                "паролей, 2FA, ограничение попыток входа, журналирование доступа к "
                "ключам, регулярные резервные копии.",
                "Об инцидентах, затрагивающих ваши права, мы уведомляем в течение 72 "
                "часов (GDPR ст. 33–34).",
            ]),
        ],
    },
    "community": {
        "title": "Правила сообщества",
        "title_en": "Community Guidelines",
        "icon": "fa-people-group",
        "version": COMPLIANCE_VERSION,
        "summary": "Что можно и нельзя публиковать. Правила опираются на стандарты "
                   "ООН в области прав человека.",
        "basis": ["ВДПЧ ст. 19–20", "МПГПП ст. 19–20", "КПР ст. 13, 17", "Рабатский план действий"],
        "sections": [
            ("Свобода выражения и её пределы", [
                "Мы защищаем право делиться мнениями, критиковать власть и обсуждать "
                "спорные темы. Критика, сатира и непопулярные взгляды не являются "
                "нарушением.",
                "Ограничения допустимы только при наличии реального вреда: призывы к "
                "насилию, разжигание ненависти, угрозы, преследование, дезинформация о "
                "выборах и здоровье, повлекшая вред.",
            ]),
            ("Запрещено", [
                "Сексуализированный контент с участием несовершеннолетних (немедленная "
                "передача компетентным органам), террористическая пропаганда, "
                "инструкции по изготовлению оружия и наркотиков.",
                "Травля, доксинг, угрозы, обмен интимными изображениями без согласия, "
                "мошенничество, спам и накрутки, вредоносные ссылки.",
            ]),
            ("Модерация", [
                "Решения принимают люди; автоматика только помечает контент. Вы "
                "получаете уведомление с причиной, основанием и сроком.",
                "Апелляция рассматривается другим сотрудником, чтобы исключить "
                "предвзятость.",
            ]),
        ],
    },
    "cookies": {
        "title": "Cookies и локальное хранилище",
        "title_en": "Cookies Policy",
        "icon": "fa-cookie-bite",
        "version": COMPLIANCE_VERSION,
        "summary": "Какие cookie нужны для работы, а какие — только с вашего согласия.",
        "basis": ["GDPR ст. 6–7", "ePrivacy Directive 2002/58/EC"],
        "sections": [
            ("Обязательные", [
                "Сессия входа, CSRF-токен, выбор языка и темы, защита от подмены "
                "сессии. Без них сервис не работает, поэтому согласие не требуется.",
            ]),
            ("Необязательные", [
                "Аналитика использования и запоминание подсказок. Включаются только "
                "после явного согласия; отказ не ограничивает функциональность.",
            ]),
            ("Управление", [
                "Баннер согласия появляется при первом визите. Изменить решение можно "
                "в разделе «Конфиденциальность» или очистив cookies в браузере.",
            ]),
        ],
    },
    "dmca": {
        "title": "Авторские права",
        "title_en": "Copyright & DMCA",
        "icon": "fa-copyright",
        "version": COMPLIANCE_VERSION,
        "summary": "Порядок уведомления о нарушении авторских прав и встречного "
                   "уведомления.",
        "basis": ["Бернская конвенция", "DMCA §512", "DSA ст. 16"],
        "sections": [
            ("Уведомление", [
                "Укажите произведение, ссылку на нарушающий материал, подтверждение "
                "прав, контактные данные и заявление о добросовестности.",
                "Заведомо ложное уведомление влечёт ответственность. Мы уведомляем "
                "автора контента и даём возможность возразить.",
            ]),
            ("Встречное уведомление", [
                "Автор может подтвердить правомерность использования. При наличии "
                "спора контент может быть восстановлен в течение 10–14 дней, если "
                "правообладатель не обратился в суд.",
            ]),
            ("Повторные нарушения", [
                "Аккаунты, систематически нарушающие права, блокируются.",
            ]),
        ],
    },
    "dsa": {
        "title": "Уведомление и действие (DSA)",
        "title_en": "Notice & Action",
        "icon": "fa-scale-balanced",
        "version": COMPLIANCE_VERSION,
        "summary": "Как сообщить о незаконном контенте и что произойдёт дальше.",
        "basis": ["DSA ст. 14–17, 20, 23"],
        "sections": [
            ("Как подать уведомление", [
                "Кнопка «Пожаловаться» на посте, комментарии, профиле или в чате. "
                "Укажите категорию, описание и, при необходимости, правовое основание.",
                "Анонимные уведомления принимаются, но приоритет — у подписанных.",
            ]),
            ("Что происходит дальше", [
                "Подтверждение получения — сразу, решение — как правило, в течение "
                "72 часов. Автор контента получает мотивированное уведомление.",
                "Доступ к контенту может быть ограничен на время проверки, если есть "
                "риск серьёзного вреда.",
            ]),
            ("Прозрачность", [
                "Количество уведомлений, категории, сроки и доля удовлетворённых "
                "публикуются в отчёте о прозрачности дважды в год.",
            ]),
        ],
    },
    "child-safety": {
        "title": "Защита детей",
        "title_en": "Child Safety",
        "icon": "fa-child-reaching",
        "version": COMPLIANCE_VERSION,
        "summary": "Нулевая терпимость к эксплуатации детей и особые меры защиты "
                   "несовершеннолетних.",
        "basis": ["Конвенция о правах ребёнка ст. 3, 17, 34", "Факультативный протокол о торговле детьми"],
        "sections": [
            ("Нулевая терпимость", [
                "Любой материал о сексуальной эксплуатации детей удаляется немедленно, "
                "аккаунт блокируется без права восстановления, материалы передаются в "
                "уполномоченные организации (NCMEC/INHOPE) и правоохранительные органы.",
            ]),
            ("Защита несовершеннолетних", [
                "Для аккаунтов младше 18 лет ограничены рекомендации, геолокация, "
                "личные сообщения от незнакомых взрослых и таргетированная реклама.",
                "Предусмотрены инструменты родительского контроля и режим «только "
                "подписчики».",
            ]),
            ("Обращение", [
                "Экстренные случаи: safety@kildear.ru. Мы отвечаем в течение 24 часов.",
            ]),
        ],
    },
    "sanctions": {
        "title": "Санкции, заморозка и апелляции",
        "title_en": "Sanctions & Appeals",
        "icon": "fa-gavel",
        "version": COMPLIANCE_VERSION,
        "summary": "Какие меры применяются, на какой срок и как их обжаловать.",
        "basis": ["DSA ст. 17, 20", "МПГПП ст. 19(3)", "ВДПЧ ст. 10"],
        "sections": [
            ("Виды мер", [
                "Предупреждение — уведомление без ограничений.",
                "Ограничение — нельзя писать, комментировать или публиковать.",
                "Заморозка — аккаунт доступен только для чтения и подачи апелляции.",
                "Блокировка — вход запрещён; данные сохраняются 180 дней для апелляции.",
            ]),
            ("Сроки", [
                "Мера применяется на срок от 24 часов до бессрочно — в зависимости от "
                "тяжести и повторности. Срок и основание указываются в уведомлении.",
            ]),
            ("Апелляция", [
                "Подаётся из аккаунта или по e-mail в течение 6 месяцев. "
                "Рассматривает сотрудник, не принимавший первоначальное решение.",
                "Ответ — до 14 дней, в сложных случаях — до 30 дней с уведомлением о "
                "продлении.",
            ]),
        ],
    },
}

LEGAL_ORDER = ["terms", "privacy", "community", "cookies", "dmca", "dsa", "child-safety", "sanctions"]

# ──────────────────────────────────────────────────────────────────────────────
#  Модели
# ──────────────────────────────────────────────────────────────────────────────

def _define_models() -> None:
    """Определяет новые таблицы. Вызывается до db.create_all()."""

    class AccountProtection(db.Model):
        """Особая защита аккаунта (включается разработчиком/создателем)."""
        __tablename__ = "account_protection"
        id = db.Column(db.Integer, primary_key=True)
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, unique=True, index=True)
        enabled = db.Column(db.Boolean, default=False)
        level = db.Column(db.String(16), default="standard")  # standard | elevated | maximum
        reason = db.Column(db.String(300), default="")
        enabled_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        enabled_at = db.Column(db.DateTime, nullable=True)
        updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
        force_2fa = db.Column(db.Boolean, default=False)
        login_alerts = db.Column(db.Boolean, default=True)
        auto_freeze = db.Column(db.Boolean, default=True)
        ip_lock = db.Column(db.Boolean, default=False)
        ip_allowlist = db.Column(db.Text, default="[]")
        session_bind = db.Column(db.Boolean, default=True)
        lockdown = db.Column(db.Boolean, default=False)
        notes = db.Column(db.Text, default="")
        last_review_at = db.Column(db.DateTime, nullable=True)

        user = db.relationship("User", foreign_keys=[user_id])
        enabler = db.relationship("User", foreign_keys=[enabled_by])

    class SecurityEvent(db.Model):
        """События безопасности: атаки, блокировки, аномалии."""
        __tablename__ = "security_event"
        id = db.Column(db.Integer, primary_key=True)
        kind = db.Column(db.String(60), nullable=False, index=True)
        severity = db.Column(db.String(16), default="info", index=True)
        ip = db.Column(db.String(45), default="", index=True)
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        path = db.Column(db.String(300), default="")
        method = db.Column(db.String(10), default="")
        user_agent = db.Column(db.String(200), default="")
        detail = db.Column(db.Text, default="")
        resolved = db.Column(db.Boolean, default=False)
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
        user = db.relationship("User", foreign_keys=[user_id])

    class IPReputation(db.Model):
        """Репутация IP-адреса: баллы, страйки, автоблокировка."""
        __tablename__ = "ip_reputation"
        id = db.Column(db.Integer, primary_key=True)
        ip = db.Column(db.String(45), nullable=False, unique=True, index=True)
        score = db.Column(db.Integer, default=0)
        strikes = db.Column(db.Integer, default=0)
        requests = db.Column(db.Integer, default=0)
        blocked_until = db.Column(db.DateTime, nullable=True)
        reason = db.Column(db.String(200), default="")
        last_kind = db.Column(db.String(60), default="")
        first_seen = db.Column(db.DateTime, default=datetime.utcnow)
        last_seen = db.Column(db.DateTime, default=datetime.utcnow)

    class ModerationAction(db.Model):
        """Любая санкция с основанием, сроком и правом на апелляцию."""
        __tablename__ = "moderation_action"
        id = db.Column(db.Integer, primary_key=True)
        actor_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        target_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
        action = db.Column(db.String(40), nullable=False, index=True)
        reason = db.Column(db.String(500), default="")
        legal_basis = db.Column(db.String(200), default="")
        duration_hours = db.Column(db.Integer, default=0)
        expires_at = db.Column(db.DateTime, nullable=True)
        public_note = db.Column(db.String(300), default="")
        appealable = db.Column(db.Boolean, default=True)
        reversed_at = db.Column(db.DateTime, nullable=True)
        reversed_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
        actor = db.relationship("User", foreign_keys=[actor_id])
        target = db.relationship("User", foreign_keys=[target_user_id])

    class Appeal(db.Model):
        """Апелляция пользователя на санкцию или удаление контента."""
        __tablename__ = "appeal"
        id = db.Column(db.Integer, primary_key=True)
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
        action_id = db.Column(db.Integer, db.ForeignKey("moderation_action.id"), nullable=True)
        kind = db.Column(db.String(40), default="sanction")
        text = db.Column(db.Text, nullable=False)
        status = db.Column(db.String(20), default="pending", index=True)
        decision = db.Column(db.Text, default="")
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
        reviewed_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        reviewed_at = db.Column(db.DateTime, nullable=True)
        ip = db.Column(db.String(45), default="")
        user = db.relationship("User", foreign_keys=[user_id])
        reviewer = db.relationship("User", foreign_keys=[reviewed_by])
        action = db.relationship("ModerationAction", foreign_keys=[action_id])

    class KeyVaultEntry(db.Model):
        """Копия ключей шифрования пользователя (публичная часть + escrow)."""
        __tablename__ = "key_vault_entry"
        id = db.Column(db.Integer, primary_key=True)
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
        label = db.Column(db.String(80), default="Основной ключ")
        key_type = db.Column(db.String(40), default="ecdh-p256")
        public_key = db.Column(db.Text, default="")
        encrypted_private_key = db.Column(db.Text, default="")
        escrow_blob = db.Column(db.Text, default="")
        fingerprint = db.Column(db.String(64), default="")
        is_escrowed = db.Column(db.Boolean, default=False)
        status = db.Column(db.String(20), default="active")
        created_at = db.Column(db.DateTime, default=datetime.utcnow)
        rotated_at = db.Column(db.DateTime, nullable=True)
        user = db.relationship("User", foreign_keys=[user_id])

    class VaultAccessLog(db.Model):
        """Аудит доступа к ключам: кто, когда, зачем и с каким результатом."""
        __tablename__ = "vault_access_log"
        id = db.Column(db.Integer, primary_key=True)
        entry_id = db.Column(db.Integer, db.ForeignKey("key_vault_entry.id"), nullable=True)
        actor_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        action = db.Column(db.String(30), default="list")
        reason = db.Column(db.String(300), default="")
        ip = db.Column(db.String(45), default="")
        success = db.Column(db.Boolean, default=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
        actor = db.relationship("User", foreign_keys=[actor_id])
        entry = db.relationship("KeyVaultEntry", foreign_keys=[entry_id])

    class ConsentRecord(db.Model):
        """Согласия на cookies/аналитику/восстановление ключей."""
        __tablename__ = "consent_record"
        id = db.Column(db.Integer, primary_key=True)
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        anon_id = db.Column(db.String(64), default="", index=True)
        kind = db.Column(db.String(30), nullable=False)
        granted = db.Column(db.Boolean, default=False)
        version = db.Column(db.String(20), default=COMPLIANCE_VERSION)
        ip = db.Column(db.String(45), default="")
        user_agent = db.Column(db.String(200), default="")
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    class LegalAcceptance(db.Model):
        """Факт принятия юридического документа (с версией и IP)."""
        __tablename__ = "legal_acceptance"
        id = db.Column(db.Integer, primary_key=True)
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
        document = db.Column(db.String(40), nullable=False)
        version = db.Column(db.String(20), nullable=False)
        ip = db.Column(db.String(45), default="")
        accepted_at = db.Column(db.DateTime, default=datetime.utcnow)
        user = db.relationship("User", foreign_keys=[user_id])

    class Broadcast(db.Model):
        """Системное объявление для всех пользователей."""
        __tablename__ = "broadcast"
        id = db.Column(db.Integer, primary_key=True)
        title = db.Column(db.String(200), nullable=False)
        body = db.Column(db.Text, default="")
        level = db.Column(db.String(20), default="info")
        is_active = db.Column(db.Boolean, default=True)
        created_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow)
        expires_at = db.Column(db.DateTime, nullable=True)
        author = db.relationship("User", foreign_keys=[created_by])

    class FeatureFlag(db.Model):
        """Флаги функций: можно включать/выключать без перезапуска."""
        __tablename__ = "feature_flag"
        key = db.Column(db.String(60), primary_key=True)
        value = db.Column(db.Text, default="")
        description = db.Column(db.String(300), default="")
        updated_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    class BotStat(db.Model):
        """Аналитика ботов: команды, сообщения, ошибки."""
        __tablename__ = "bot_stat"
        id = db.Column(db.Integer, primary_key=True)
        bot_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
        kind = db.Column(db.String(20), default="command")
        command = db.Column(db.String(60), default="")
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)

    class EmailVerification(db.Model):
        """Одноразовый токен подтверждения e-mail (хранится только хеш)."""
        __tablename__ = "email_verification"
        id = db.Column(db.Integer, primary_key=True)
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
        email = db.Column(db.String(120), nullable=False)
        token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
        expires_at = db.Column(db.DateTime, nullable=False)
        used_at = db.Column(db.DateTime, nullable=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
        ip = db.Column(db.String(45), default="")
        user = db.relationship("User", foreign_keys=[user_id])

    class PasswordReset(db.Model):
        """Одноразовый токен сброса пароля (хранится только SHA-256)."""
        __tablename__ = "password_reset"
        id = db.Column(db.Integer, primary_key=True)
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
        token_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
        expires_at = db.Column(db.DateTime, nullable=False)
        used_at = db.Column(db.DateTime, nullable=True)
        created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
        ip = db.Column(db.String(45), default="")
        user = db.relationship("User", foreign_keys=[user_id])

    globals().update({
        "AccountProtection": AccountProtection,
        "SecurityEvent": SecurityEvent,
        "IPReputation": IPReputation,
        "ModerationAction": ModerationAction,
        "Appeal": Appeal,
        "KeyVaultEntry": KeyVaultEntry,
        "VaultAccessLog": VaultAccessLog,
        "ConsentRecord": ConsentRecord,
        "LegalAcceptance": LegalAcceptance,
        "Broadcast": Broadcast,
        "FeatureFlag": FeatureFlag,
        "BotStat": BotStat,
        "EmailVerification": EmailVerification,
        "PasswordReset": PasswordReset,
    })


# ──────────────────────────────────────────────────────────────────────────────
#  События безопасности и репутация IP
# ──────────────────────────────────────────────────────────────────────────────

def pro_event(kind: str, severity: str = "info", detail: Any = "", *,
              user_id: Optional[int] = None, ip: Optional[str] = None,
              commit: bool = True) -> None:
    """Записывает событие безопасности, никогда не ломая запрос."""
    try:
        event = SecurityEvent(
            kind=str(kind)[:60],
            severity=str(severity)[:16],
            ip=(ip or get_client_ip() or "")[:45],
            user_id=user_id or (current_user.id if getattr(current_user, "is_authenticated", False) else None),
            path=(request.path or "")[:300] if request else "",
            method=(request.method or "")[:10] if request else "",
            user_agent=(request.headers.get("User-Agent", "") or "")[:200] if request else "",
            detail=str(detail)[:4000],
        )
        db.session.add(event)
        if commit:
            db.session.commit()
    except Exception as exc:
        try:
            db.session.rollback()
        except Exception:
            pass
        logger.debug("pro_event failed: %s", exc)


_REP_CACHE: Dict[str, Tuple[float, Optional[datetime]]] = {}


def _rep_row(ip: str, create: bool = False) -> Optional["IPReputation"]:
    if not ip:
        return None
    row = IPReputation.query.filter_by(ip=ip).first()
    if not row and create:
        row = IPReputation(ip=ip, first_seen=datetime.utcnow())
        db.session.add(row)
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
            row = IPReputation.query.filter_by(ip=ip).first()
    return row


def rep_blocked(ip: str) -> bool:
    cached = _REP_CACHE.get(ip)
    now = time.time()
    if cached and now - cached[0] < 20:
        until = cached[1]
        return bool(until and until > datetime.utcnow())
    row = _rep_row(ip)
    until = row.blocked_until if row else None
    _REP_CACHE[ip] = (now, until)
    return bool(until and until > datetime.utcnow())


def rep_block(ip: str, minutes: int = 30, reason: str = "", kind: str = "auto") -> None:
    if not ip:
        return
    row = _rep_row(ip, create=True)
    if not row:
        return
    until = datetime.utcnow() + timedelta(minutes=max(1, int(minutes)))
    if not row.blocked_until or row.blocked_until < until:
        row.blocked_until = until
    row.reason = (reason or row.reason or "Автоматическая блокировка")[:200]
    row.last_kind = kind
    row.last_seen = datetime.utcnow()
    db.session.commit()
    _REP_CACHE[ip] = (time.time(), row.blocked_until)
    pro_event("ip_blocked", "warning", f"{reason} ({minutes} мин)", ip=ip)


def rep_unblock(ip: str) -> None:
    row = _rep_row(ip)
    if row:
        row.blocked_until = None
        row.score = 0
        row.strikes = 0
        db.session.commit()
        _REP_CACHE.pop(ip, None)


def rep_strike(ip: str, kind: str, weight: int = 10, autoblock: bool = True) -> int:
    """Добавляет страйк. Возвращает текущий счёт."""
    row = _rep_row(ip, create=True)
    if not row:
        return 0
    row.strikes = (row.strikes or 0) + 1
    row.score = min(100, (row.score or 0) + max(1, weight))
    row.last_kind = str(kind)[:60]
    row.last_seen = datetime.utcnow()
    if autoblock and row.score >= 60 and not rep_blocked(ip):
        duration = min(1440, 15 * (2 ** min(4, row.strikes // 3)))
        row.blocked_until = datetime.utcnow() + timedelta(minutes=duration)
        row.reason = f"Автоблокировка: {kind}"
        _REP_CACHE[ip] = (time.time(), row.blocked_until)
    db.session.commit()
    return row.score


# ──────────────────────────────────────────────────────────────────────────────
#  WAF
# ──────────────────────────────────────────────────────────────────────────────

WAF_RULES = [
    ("sqli-union", re.compile(r"\bunion\b[\s/*]+(?:all\s+)?\bselect\b", re.I), "high"),
    ("sqli-boolean", re.compile(r"(?:\bor\b|\band\b)\s+['\"]?\d+['\"]?\s*=\s*['\"]?\d+", re.I), "high"),
    ("sqli-time", re.compile(r"\b(?:sleep|benchmark|pg_sleep)\s*\(\s*\d", re.I), "high"),
    ("sqli-stack", re.compile(r";\s*(?:drop|alter|truncate)\s+(?:table|database)", re.I), "critical"),
    ("xss-script", re.compile(r"<\s*script[^>]*>", re.I), "medium"),
    ("xss-handler", re.compile(r"\bon(?:error|load|click|mouseover)\s*=", re.I), "medium"),
    ("xss-js-uri", re.compile(r"javascript\s*:\s*[a-z(]", re.I), "medium"),
    ("traversal", re.compile(r"(?:\.\./){2,}|/etc/(?:passwd|shadow)|boot\.ini", re.I), "high"),
    ("rce", re.compile(r"(?:;\s*|\|\s*)(?:cat|curl|wget|nc|bash|sh)\s+/", re.I), "critical"),
    ("log4j", re.compile(r"\$\{\s*jndi\s*:", re.I), "critical"),
    ("php-eval", re.compile(r"(?:eval|base64_decode|system)\s*\(\s*\$", re.I), "high"),
    ("scanner-path", re.compile(r"/(?:wp-admin|wp-login|xmlrpc\.php|phpmyadmin|actuator|\.git/config|\.env)", re.I), "medium"),
]

# Эндпоинты со свободным текстом: там WAF только логирует, но не блокирует,
# чтобы не мешать людям обсуждать безопасность и код.
FREE_TEXT_RULES = (
    "/post/", "/comment/", "/api/messages/", "/groups/", "/channels/",
    "/bots/create", "/report/", "/verification/", "/appeal", "/profile/edit",
    "/settings/", "/admin/banners", "/moderator/",
)


def waf_scan(value: str) -> List[Tuple[str, str]]:
    if not value:
        return []
    hits: List[Tuple[str, str]] = []
    sample = value[:8000]
    for name, pattern, severity in WAF_RULES:
        if pattern.search(sample):
            hits.append((name, severity))
    return hits


def _is_free_text_path(path: str) -> bool:
    return any(path.startswith(prefix) for prefix in FREE_TEXT_RULES)


THREAT_LEVELS = ("normal", "elevated", "high", "lockdown")
_THREAT = {"ts": 0.0, "level": "normal"}


def threat_level() -> str:
    now = time.time()
    if now - _THREAT["ts"] > 20:
        try:
            level = (get_setting("threat_level", "normal") or "normal").lower()
        except Exception:
            level = "normal"
        _THREAT["level"] = level if level in THREAT_LEVELS else "normal"
        _THREAT["ts"] = now
    return _THREAT["level"]


def set_threat_level(level: str) -> None:
    level = (level or "normal").lower()
    if level not in THREAT_LEVELS:
        level = "normal"
    set_setting("threat_level", level)
    _THREAT["ts"] = 0


# ──────────────────────────────────────────────────────────────────────────────
#  Proof-of-work challenge (при высоком уровне угрозы)
# ──────────────────────────────────────────────────────────────────────────────

CHALLENGE_COOKIE = "kd_pass"
CHALLENGE_TTL = 12 * 3600


def challenge_difficulty() -> int:
    return {"normal": 0, "elevated": 3, "high": 4, "lockdown": 5}.get(threat_level(), 4)


def _sign_challenge(payload: str) -> str:
    return hmac.new(master_key(), payload.encode(), hashlib.sha256).hexdigest()[:24]


def challenge_token() -> str:
    ts = str(int(time.time()))
    nonce = secrets.token_hex(8)
    payload = f"{ts}.{nonce}"
    return f"{payload}.{_sign_challenge(payload)}"


def challenge_cookie_value(seed: str, nonce: str) -> str:
    payload = f"{int(time.time())}.{seed}.{nonce}"
    return f"{payload}.{_sign_challenge(payload)}"


def challenge_cookie_valid() -> bool:
    raw = request.cookies.get(CHALLENGE_COOKIE) or ""
    parts = raw.split(".")
    if len(parts) != 4:
        return False
    ts, seed, nonce, sig = parts
    try:
        age = time.time() - int(ts)
    except ValueError:
        return False
    if age < 0 or age > CHALLENGE_TTL:
        return False
    if not hmac.compare_digest(sig, _sign_challenge(f"{ts}.{seed}.{nonce}")):
        return False
    difficulty = challenge_difficulty()
    if difficulty <= 0:
        return True
    digest = hashlib.sha256(f"{seed}:{nonce}".encode()).hexdigest()
    return digest.startswith("0" * difficulty)


# ──────────────────────────────────────────────────────────────────────────────
#  Особая защита аккаунтов и санкции
# ──────────────────────────────────────────────────────────────────────────────

def protection_of(user, create: bool = False) -> Optional["AccountProtection"]:
    if not user or getattr(user, "is_bot", False):
        return None
    row = AccountProtection.query.filter_by(user_id=user.id).first()
    if not row and create:
        row = AccountProtection(user_id=user.id, enabled=False, level="standard",
                                ip_allowlist="[]", updated_at=datetime.utcnow())
        db.session.add(row)
        db.session.commit()
    return row


def _parse_ip_list(raw: str) -> List[str]:
    try:
        values = json.loads(raw or "[]")
        if isinstance(values, list):
            return [str(v).strip() for v in values if str(v).strip()][:50]
    except Exception:
        pass
    return [v.strip() for v in str(raw or "").split(",") if v.strip()][:50]


def ip_allowed(protection, ip: str) -> bool:
    if not protection or not protection.ip_lock:
        return True
    allow = _parse_ip_list(protection.ip_allowlist)
    if not allow:
        return True
    ip = (ip or "").strip()
    if ip in allow:
        return True
    for rule in allow:
        if rule.endswith("*") and ip.startswith(rule[:-1]):
            return True
        if "/" in rule:
            try:
                import ipaddress
                if ipaddress.ip_address(ip) in ipaddress.ip_network(rule, strict=False):
                    return True
            except Exception:
                continue
    return False


def protection_enabled(user) -> bool:
    row = protection_of(user)
    return bool(row and row.enabled)


def sanction(actor, target, action: str, reason: str = "", hours: int = 0,
             legal_basis: str = "", notify: bool = True,
             public_note: str = "") -> Tuple[bool, str]:
    """Применяет санкцию, пишет ModerationAction/аудит/уведомление.

    action: freeze | unfreeze | block | unblock | restrict | unrestrict |
            shadowban | unshadowban | mute | verify | unverify
    """
    if not target:
        return False, "Пользователь не найден"
    now = datetime.utcnow()
    expires = now + timedelta(hours=hours) if hours else None
    try:
        if action == "freeze":
            target.is_frozen = True
            target.frozen_at = now
            target.frozen_reason = (reason or "Нарушение правил")[:300]
            target.frozen_by = getattr(actor, "id", None)
        elif action == "unfreeze":
            target.is_frozen = False
            target.frozen_at = None
            target.frozen_reason = ""
            target.frozen_by = None
        elif action == "block":
            target.is_banned = True
        elif action == "unblock":
            target.is_banned = False
        elif action == "restrict":
            target.is_restricted = True
            target.restrict_reason = (reason or "")[:300]
        elif action == "unrestrict":
            target.is_restricted = False
            target.restrict_reason = ""
        elif action == "shadowban":
            target.is_shadow_banned = True
        elif action == "unshadowban":
            target.is_shadow_banned = False
        elif action == "verify":
            target.is_verified = True
        elif action == "unverify":
            target.is_verified = False
        else:
            return False, f"Неизвестное действие: {action}"

        record = ModerationAction(
            actor_id=getattr(actor, "id", None), target_user_id=target.id,
            action=action, reason=(reason or "")[:500],
            legal_basis=(legal_basis or "Правила сообщества")[:200],
            duration_hours=int(hours or 0), expires_at=expires,
            public_note=(public_note or "")[:300],
        )
        db.session.add(record)
        if notify:
            labels = {
                "freeze": "Аккаунт заморожен", "unfreeze": "Заморозка снята",
                "block": "Аккаунт заблокирован", "unblock": "Блокировка снята",
                "restrict": "Ограничены публикации", "unrestrict": "Ограничение снято",
                "shadowban": "Публикации скрыты", "unshadowban": "Публикации снова видны",
                "verify": "Профиль подтверждён", "unverify": "Подтверждение снято",
            }
            db.session.add(Notification(
                user_id=target.id, type="system",
                text=(f"{labels.get(action, action)}. {reason or ''} "
                      f"Обжалование: /appeal")[:300],
            ))
        db.session.commit()
        audit(f"mod_{action}", "user", target.id, f"{target.username}: {(reason or '')[:200]}")
        pro_event(f"moderation_{action}", "warning" if action in ("block", "freeze") else "info",
                  detail=f"target={target.username}; reason={reason}", commit=False)
        db.session.commit()
        return True, "Готово"
    except Exception as exc:
        db.session.rollback()
        logger.error("sanction failed: %s", exc)
        return False, "Ошибка применения санкции"


def _expire_sanctions() -> None:
    """Снимает истёкшие санкции (вызывается фоновой задачей)."""
    now = datetime.utcnow()
    try:
        rows = ModerationAction.query.filter(
            ModerationAction.expires_at.isnot(None),
            ModerationAction.expires_at < now,
            ModerationAction.reversed_at.is_(None),
        ).limit(200).all()
        for row in rows:
            target = db.session.get(User, row.target_user_id) if row.target_user_id else None
            if target:
                if row.action == "freeze" and target.is_frozen:
                    target.is_frozen = False
                    target.frozen_reason = ""
                if row.action == "restrict" and target.is_restricted:
                    target.is_restricted = False
                if row.action == "block" and target.is_banned:
                    target.is_banned = False
            row.reversed_at = now
        if rows:
            db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.debug("expire sanctions: %s", exc)


# ──────────────────────────────────────────────────────────────────────────────
#  Согласия и юридические акцепты
# ──────────────────────────────────────────────────────────────────────────────

def record_consent(kind: str, granted: bool, user=None, anon_id: str = "") -> None:
    try:
        db.session.add(ConsentRecord(
            user_id=getattr(user, "id", None),
            anon_id=(anon_id or request.cookies.get("kd_anon", ""))[:64],
            kind=kind[:30], granted=bool(granted), version=COMPLIANCE_VERSION,
            ip=(get_client_ip() or "")[:45],
            user_agent=(request.headers.get("User-Agent", "") or "")[:200],
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()


def consent_given(kind: str, user=None) -> bool:
    query = ConsentRecord.query.filter_by(kind=kind, granted=True)
    if user is not None and getattr(user, "is_authenticated", False):
        return query.filter_by(user_id=user.id).count() > 0
    anon = request.cookies.get("kd_anon", "")
    if anon:
        return query.filter_by(anon_id=anon).count() > 0
    return False


def accept_legal(user, documents: Optional[List[str]] = None) -> None:
    if not user:
        return
    docs = documents or ["terms", "privacy"]
    ip = (get_client_ip() or "")[:45]
    for doc in docs:
        exists = LegalAcceptance.query.filter_by(
            user_id=user.id, document=doc, version=COMPLIANCE_VERSION).first()
        if not exists:
            db.session.add(LegalAcceptance(user_id=user.id, document=doc,
                                           version=COMPLIANCE_VERSION, ip=ip))
    try:
        user.accepted_terms_version = COMPLIANCE_VERSION
        user.accepted_privacy_version = COMPLIANCE_VERSION
    except Exception:
        pass
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()


# ──────────────────────────────────────────────────────────────────────────────
#  Подтверждение e-mail
# ──────────────────────────────────────────────────────────────────────────────

VERIFY_TTL_HOURS = 24
RESET_TTL_MINUTES = 60
RESET_COOLDOWN_SECONDS = 60


def verification_required() -> bool:
    """Нужно ли подтверждение почты прямо сейчас.

    В production без настроенного SMTP требование отключается, чтобы не
    заблокировать регистрацию наглухо. В development письмо пишется в
    instance/outbox, а ссылка показывается в интерфейсе.
    """
    if not feature_on("email_verification", True):
        return False
    if is_production:
        return mailer.smtp_configured()
    return True


def email_is_verified(user) -> bool:
    if not user:
        return False
    if getattr(user, "is_bot", False):
        return True
    if not verification_required():
        return True
    return bool(getattr(user, "email_verified", False))


def _verification_text(name: str, link: str, email: str) -> str:
    return (
        f"Здравствуйте, {name}!\n\n"
        f"Подтвердите адрес {email} в Kildear, перейдя по ссылке:\n{link}\n\n"
        f"Ссылка действует {VERIFY_TTL_HOURS} часа. Если вы не регистрировались — "
        "просто проигнорируйте это письмо.\n\n"
        "— Kildear, безопасность аккаунта"
    )


def issue_verification(user, email: Optional[str] = None, ip: str = "") -> str:
    """Создаёт токен, отправляет письмо и возвращает ссылку подтверждения."""
    if not user:
        return ""
    target = (email or user.email or "").strip().lower()
    if not target or "@" not in target:
        return ""
    try:
        # Старые неиспользованные токены больше не нужны
        EmailVerification.query.filter_by(user_id=user.id, used_at=None).delete()
        raw = secrets.token_urlsafe(32)
        record = EmailVerification(
            user_id=user.id,
            email=target[:120],
            token_hash=hashlib.sha256(raw.encode()).hexdigest(),
            expires_at=datetime.utcnow() + timedelta(hours=VERIFY_TTL_HOURS),
            ip=(ip or get_client_ip() or "")[:45],
        )
        db.session.add(record)
        db.session.commit()
        link = url_for("pro_verify_confirm", token=raw, _external=True)
        display_name = user.display_name or user.username
        try:
            html = render_template("email/verify.html", user=user, link=link,
                                   email=target, hours=VERIFY_TTL_HOURS)
        except Exception:
            html = (f"<p>Здравствуйте, {display_name}!</p>"
                    f"<p>Подтвердите адрес {target}: <a href='{link}'>{link}</a></p>")
        text = _verification_text(display_name, link, target)
        mailer.send(target, "Подтвердите e-mail — Kildear", html, text=text,
                    meta={"kind": "verify", "link": link, "user_id": user.id})
        if not is_production and not mailer.smtp_configured():
            session["_dev_verify_link"] = link
            session["_dev_verify_email"] = target
        pro_event("email_verification_sent", "info", target, user_id=user.id, commit=False)
        db.session.commit()
        return link
    except Exception as exc:
        db.session.rollback()
        logger.error("issue_verification: %s", exc)
        return ""


def consume_verification(token: str) -> Tuple[str, Any]:
    """Проверяет токен. Возвращает (статус, пользователь).

    Статусы: ok | invalid | used | expired | stale | email_taken.
    """
    raw = (token or "").strip()
    if not raw or len(raw) > 200:
        return "invalid", None
    digest = hashlib.sha256(raw.encode()).hexdigest()
    record = EmailVerification.query.filter_by(token_hash=digest).first()
    if not record:
        pro_event("email_verify_invalid", "info", "token not found", commit=False)
        db.session.commit()
        return "invalid", None
    user = db.session.get(User, record.user_id)
    if not user:
        return "invalid", None
    if record.used_at:
        return "used", user
    if record.expires_at < datetime.utcnow():
        return "expired", user
    if record.email and record.email != (user.email or "").lower():
        return "stale", user
    user.email_verified = True
    user.email_verified_at = datetime.utcnow()
    record.used_at = datetime.utcnow()
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        return "invalid", user
    audit("email_verified", "user", user.id, user.email)
    pro_event("email_verified", "info", user.email, user_id=user.id)
    return "ok", user


# ──────────────────────────────────────────────────────────────────────────────
#  Восстановление пароля
# ──────────────────────────────────────────────────────────────────────────────

def _reset_text(name: str, link: str, minutes: int) -> str:
    return (
        f"Здравствуйте, {name}!\n\n"
        "Вы запросили сброс пароля в Kildear. Перейдите по ссылке:\n"
        f"{link}\n\n"
        f"Ссылка действует {minutes} минут и может быть использована один раз. "
        "Если вы не запрашивали сброс — просто проигнорируйте письмо, пароль "
        "останется прежним.\n\n"
        "— Kildear, безопасность аккаунта"
    )


def issue_password_reset(user, ip: str = "") -> str:
    """Создаёт одноразовый токен и отправляет письмо. Возвращает ссылку."""
    if not user or getattr(user, "is_bot", False):
        return ""
    target = (getattr(user, "email", "") or "").strip().lower()
    if not target or "@" not in target:
        return ""
    try:
        recent = PasswordReset.query.filter(
            PasswordReset.user_id == user.id,
            PasswordReset.created_at >= datetime.utcnow() - timedelta(seconds=RESET_COOLDOWN_SECONDS),
        ).first()
        if recent:
            return ""
        PasswordReset.query.filter_by(user_id=user.id, used_at=None).delete()
        raw = secrets.token_urlsafe(32)
        now = datetime.utcnow()
        record = PasswordReset(
            user_id=user.id,
            token_hash=hashlib.sha256(raw.encode()).hexdigest(),
            expires_at=now + timedelta(minutes=RESET_TTL_MINUTES),
            ip=(ip or get_client_ip() or "")[:45],
        )
        db.session.add(record)
        db.session.commit()

        link = url_for("pro_reset_password", token=raw, _external=True)
        name = user.display_name or user.username
        try:
            html = render_template("email/reset_password.html", user=user,
                                   link=link, email=target,
                                   minutes=RESET_TTL_MINUTES)
        except Exception:
            html = (f"<p>Здравствуйте, {name}!</p>"
                    f"<p>Сброс пароля Kildear: <a href='{link}'>{link}</a></p>"
                    f"<p>Ссылка действует {RESET_TTL_MINUTES} минут.</p>")
        text = _reset_text(name, link, RESET_TTL_MINUTES)
        mailer.send(target, "Сброс пароля — Kildear", html, text=text,
                    meta={"kind": "password_reset", "link": link, "user_id": user.id})
        if not is_production and not mailer.smtp_configured():
            session["_dev_reset_link"] = link
            session["_dev_reset_email"] = target
        pro_event("password_reset_requested", "warning", target,
                  user_id=user.id, commit=False)
        db.session.commit()
        return link
    except Exception as exc:
        db.session.rollback()
        logger.error("issue_password_reset: %s", exc)
        return ""


def consume_password_reset(token: str):
    """Проверяет токен. Возвращает (статус, пользователь, запись)."""
    raw = (token or "").strip()
    if not raw or len(raw) > 200:
        return "invalid", None, None
    digest = hashlib.sha256(raw.encode()).hexdigest()
    record = PasswordReset.query.filter_by(token_hash=digest).first()
    if not record:
        return "invalid", None, None
    user = db.session.get(User, record.user_id)
    if not user:
        return "invalid", None, None
    if record.used_at:
        return "used", user, record
    if record.expires_at < datetime.utcnow():
        return "expired", user, record
    return "ok", user, record


def apply_password_reset(user, record, new_password: str) -> bool:
    """Меняет пароль, отзывает все сессии и отправляет уведомление."""
    if not user or not record or not safe_validate_password(new_password):
        return False
    try:
        now = datetime.utcnow()
        user.set_password(new_password)
        user.password_changed_at = now
        user.session_epoch = (getattr(user, "session_epoch", 1) or 1) + 1
        record.used_at = now
        PasswordReset.query.filter_by(user_id=user.id, used_at=None).update(
            {"used_at": now}, synchronize_session=False)
        db.session.commit()

        login_clear_fails(getattr(user, "email", "") or getattr(user, "username", ""))
        audit("password_reset", "user", user.id, user.email)
        pro_event("password_reset_completed", "warning", user.email or "",
                  user_id=user.id, commit=False)
        db.session.commit()

        try:
            html = render_template("email/password_changed.html", user=user)
            text = (f"Здравствуйте, {user.display_name or user.username}!\n\n"
                    "Пароль Kildear изменён. Все активные сессии завершены.\n"
                    "Если это были не вы — немедленно сбросьте пароль ещё раз "
                    "и обратитесь в поддержку: support@kildear.ru")
            mailer.send(user.email, "Пароль Kildear изменён", html, text=text,
                        meta={"kind": "password_changed", "user_id": user.id})
        except Exception as exc:
            logger.warning("password_changed email: %s", exc)
        return True
    except Exception as exc:
        db.session.rollback()
        logger.error("apply_password_reset: %s", exc)
        return False


# ──────────────────────────────────────────────────────────────────────────────
#  Настройки SMTP (хранятся зашифрованными в БД, приоритетнее .env)
# ──────────────────────────────────────────────────────────────────────────────

SMTP_KEYS = ("MAIL_SERVER", "MAIL_PORT", "MAIL_USE_SSL", "MAIL_USE_TLS",
             "MAIL_USERNAME", "MAIL_PASSWORD", "MAIL_DEFAULT_SENDER")
SMTP_SETTING_KEY = "smtp_config_enc"


def load_smtp_config() -> Dict[str, str]:
    raw = get_setting(SMTP_SETTING_KEY, "")
    if not raw:
        return {}
    decoded = secretbox_decrypt(raw, aad=b"smtp")
    if not decoded:
        return {}
    try:
        data = json.loads(decoded)
        return {str(k): str(v) for k, v in data.items() if v not in (None, "")}
    except Exception:
        return {}


def save_smtp_config(config: Dict[str, str]) -> None:
    clean = {k: str(config.get(k, "")) for k in SMTP_KEYS if config.get(k) not in (None, "")}
    set_setting(SMTP_SETTING_KEY, secretbox_encrypt(json.dumps(clean), aad=b"smtp"))


def apply_smtp_config() -> Dict[str, str]:
    config = load_smtp_config()
    mailer.set_overrides(config)
    return config


def smtp_public_config() -> Dict[str, str]:
    """Конфиг для формы: пароль маскируется, пустые поля берутся из .env."""
    stored = load_smtp_config()
    merged: Dict[str, str] = {}
    for key in SMTP_KEYS:
        value = stored.get(key)
        if value in (None, ""):
            value = os.environ.get(key, "")
        merged[key] = "" if key == "MAIL_PASSWORD" else str(value or "")
    merged["_has_password"] = "1" if (stored.get("MAIL_PASSWORD") or os.environ.get("MAIL_PASSWORD")) else ""
    merged["_source"] = "database" if stored else ("env" if mailer.smtp_configured() else "none")
    return merged


# ──────────────────────────────────────────────────────────────────────────────
#  Хранилище ключей
# ──────────────────────────────────────────────────────────────────────────────

def vault_upsert(user, public_key: str, encrypted_private_key: str,
                 escrow_blob: str = "", key_type: str = "ecdh-p256") -> Optional["KeyVaultEntry"]:
    if not user or not public_key:
        return None
    try:
        entry = (KeyVaultEntry.query.filter_by(user_id=user.id, status="active")
                 .order_by(KeyVaultEntry.created_at.desc()).first())
        fp = fingerprint_of(public_key)
        if entry and entry.public_key == public_key:
            if escrow_blob:
                entry.escrow_blob = escrow_blob
                entry.is_escrowed = True
            entry.encrypted_private_key = encrypted_private_key or entry.encrypted_private_key
            entry.fingerprint = fp
        elif entry and entry.public_key != public_key:
            entry.status = "rotated"
            entry.rotated_at = datetime.utcnow()
            entry = KeyVaultEntry(user_id=user.id, public_key=public_key,
                                  encrypted_private_key=encrypted_private_key,
                                  escrow_blob=escrow_blob, is_escrowed=bool(escrow_blob),
                                  fingerprint=fp, key_type=key_type)
            db.session.add(entry)
        elif not entry:
            entry = KeyVaultEntry(user_id=user.id, public_key=public_key,
                                  encrypted_private_key=encrypted_private_key,
                                  escrow_blob=escrow_blob, is_escrowed=bool(escrow_blob),
                                  fingerprint=fp, key_type=key_type)
            db.session.add(entry)
        db.session.commit()
        return entry
    except Exception as exc:
        db.session.rollback()
        logger.warning("vault_upsert: %s", exc)
        return None


# ──────────────────────────────────────────────────────────────────────────────
#  Страницы отказа (без зависимости от шаблонов)
# ──────────────────────────────────────────────────────────────────────────────

def _deny_html(title: str, message: str, code: int = 403, extra: str = "") -> Any:
    html = f"""<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} — Kildear</title>
<style>
body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#07070f;color:#e8e8f2;font-family:'DM Sans',system-ui,sans-serif;padding:24px}}
.card{{max-width:560px;background:#12121f;border:1px solid rgba(255,255,255,.08);
border-radius:20px;padding:36px;text-align:center;box-shadow:0 24px 60px rgba(0,0,0,.45)}}
.i{{font-size:44px;margin-bottom:12px}} h1{{font-size:22px;margin:0 0 10px}}
p{{color:#a5a5bd;line-height:1.55;margin:0 0 18px;font-size:14px}}
a{{display:inline-block;padding:10px 22px;border-radius:10px;background:#7c6fff;
color:#fff;text-decoration:none;font-weight:600;font-size:14px}}
code{{background:rgba(255,255,255,.07);padding:2px 6px;border-radius:6px;font-size:12px}}
</style></head><body><div class="card">
<div class="i">🛡️</div><h1>{title}</h1><p>{message}</p>{extra}
<a href="/">Вернуться на главную</a></div></body></html>"""
    return make_response(html, code)


def _wants_json() -> bool:
    try:
        if request.path.startswith("/api/"):
            return True
        if request.is_json:
            return True
        accept = request.headers.get("Accept", "")
        return "application/json" in accept and "text/html" not in accept
    except Exception:
        return False


def _pro_deny(title: str, message: str, code: int = 403) -> Any:
    if _wants_json():
        return jsonify({"ok": False, "error": title, "detail": message}), code
    return _deny_html(title, message, code)


# ──────────────────────────────────────────────────────────────────────────────
#  Санитайзер контента (усиление штатного is_spam)
# ──────────────────────────────────────────────────────────────────────────────

_SPAM_LINK = re.compile(r"(?:https?://|www\.|t\.me/|@)[^\s]{4,}", re.I)
_REPEAT = re.compile(r"(.)\1{9,}")


def enhanced_is_spam(content: str) -> bool:
    """Дополнительные эвристики поверх штатного фильтра."""
    if not content:
        return False
    try:
        if _ORIG_IS_SPAM and _ORIG_IS_SPAM(content):
            return True
    except Exception:
        pass
    text = str(content)
    lowered = text.lower()
    # Флуд ссылками
    links = _SPAM_LINK.findall(text)
    if len(links) >= 6:
        return True
    # Одно и то же слово много раз
    words = re.findall(r"\w{3,}", lowered)
    if len(words) >= 12:
        unique = len(set(words))
        if unique / max(1, len(words)) < 0.25:
            return True
    # Символьный флуд
    if _REPEAT.search(text) and len(text) > 40:
        return True
    # КАПС-флуд
    letters = [c for c in text if c.isalpha()]
    if len(letters) > 40:
        upper = sum(1 for c in letters if c.isupper())
        if upper / len(letters) > 0.85:
            return True
    # Много упоминаний
    if text.count("@") > 8:
        return True
    # Типовые мошеннические связки
    scam_markers = ("выиграли", "выиграл приз", "перейдите по ссылке и получите",
                    "ваш аккаунт будет удалён", "срочно подтвердите карту",
                    "инвестируйте и получите", "заработок от 100000")
    if sum(1 for marker in scam_markers if marker in lowered) >= 2:
        return True
    return False


# ──────────────────────────────────────────────────────────────────────────────
#  Хуки
# ──────────────────────────────────────────────────────────────────────────────

_EXEMPT_PREFIXES = ("/static/", "/uploads/", "/healthz", "/i18n/", "/api/i18n/")
_CHALLENGE_EXEMPT = {
        "static", "healthz", "login", "login_2fa", "register", "pro_challenge",
    "pro_legal_index", "pro_legal_doc", "pro_transparency", "pro_cookie_consent",
    "index", "pro_frozen", "pro_i18n_json", "pro_i18n_set",
    "pro_manifest", "pro_service_worker", "pro_offline",
    "pro_forgot_password", "pro_reset_password", "pro_quick_search",
}
_FROZEN_WRITE_ALLOWED = {
    "logout", "login", "login_2fa", "pro_appeal_create", "pro_appeals_page",
    "pro_frozen", "pro_keys_page", "pro_keys_escrow", "pro_keys_rotate",
    "pro_cookie_consent", "pro_settings_compliance", "pro_legal_accept",
    "pro_account_delete_cancel", "pro_2fa_setup",
}
_RESTRICTED_PREFIXES = ("/post/create", "/comment", "/groups/", "/channels/",
                        "/poll/", "/report/")
_CANONICAL_REDIRECT = (os.environ.get("CANONICAL_REDIRECT", "1").strip().lower()
                       not in ("0", "false", "no", "off"))


def pro_canonical_host():
    """301 с www.kildear.ru на kildear.ru, если BASE_URL задан на apex-домен."""
    if not _CANONICAL_REDIRECT:
        return None
    host = (request.host or "").split(":")[0].lower()
    if not host.startswith("www."):
        return None
    apex = host[4:]
    base_host = (BASE_URL or "").split("://")[-1].split("/")[0].split(":")[0].lower()
    if base_host != apex:
        return None
    if request.path.startswith(("/static/", "/api/", "/socket.io/")):
        return None
    scheme = (BASE_URL or "").split("://", 1)[0] if "://" in (BASE_URL or "") else request.scheme
    path = request.full_path.rstrip("?")
    return redirect(f"{scheme}://{apex}{path}", code=301)


def _is_staff(user) -> bool:
    return bool(user and getattr(user, "is_authenticated", False) and (
        user.is_admin or user.is_developer or getattr(user, "is_creator", False)))


def pro_before_request():
    """WAF, репутация IP, challenge, состояние аккаунта и особая защита."""
    path = request.path or "/"
    if any(path.startswith(prefix) for prefix in _EXEMPT_PREFIXES):
        return None
    if request.method in ("TRACE", "TRACK", "CONNECT"):
        return _pro_deny("Метод запрещён", "Этот HTTP-метод отключён политикой безопасности.", 405)

    ip = get_client_ip()
    level = threat_level()

    # 1. Репутация IP: блокировка с понятным сообщением
    if rep_blocked(ip):
        pro_event("blocked_request", "warning", path, ip=ip, commit=False)
        return _deny_html(
            "Доступ временно ограничен",
            "С этого IP-адреса зафиксирована подозрительная активность. "
            "Попробуйте позже или обратитесь в поддержку.",
            429,
        )

    # 2. Proof-of-work при повышенной угрозе
    if level in ("high", "lockdown") and request.endpoint not in _CHALLENGE_EXEMPT:
        if not _is_staff(current_user) and not challenge_cookie_valid():
            if _wants_json():
                return jsonify({"ok": False, "error": "challenge_required",
                                "challenge": "/challenge"}), 429
            return redirect(url_for("pro_challenge", next=path))

    # 3. WAF
    try:
        from urllib.parse import unquote_plus
        query = unquote_plus(request.query_string.decode("utf-8", "ignore"))
    except Exception:
        query = ""
    haystack = f"{path}?{query}"
    hits = waf_scan(haystack)
    if not hits:
        content_type = (request.content_type or "").lower()
        if request.method in ("POST", "PUT", "PATCH") and (
                "json" in content_type or "x-www-form-urlencoded" in content_type):
            try:
                raw = request.get_data(cache=True, as_text=True) or ""
            except Exception:
                raw = ""
            if raw:
                hits = waf_scan(raw[:8000])
                if hits and _is_free_text_path(path):
                    # Свободный текст не блокируем, но фиксируем
                    pro_event("waf_suspect_content", "info",
                              f"{hits[0][0]}: {path}", commit=False)
                    hits = []
    if hits:
        name, severity = hits[0]
        rep_strike(ip, f"waf:{name}", 25 if severity in ("high", "critical") else 12)
        pro_event("waf_block", "critical" if severity == "critical" else "warning",
                  f"{name} → {path}", ip=ip)
        return _pro_deny("Запрос отклонён",
                         "Система безопасности распознала в запросе потенциально "
                         "опасную конструкцию и заблокировала его.", 403)

    # 4. Состояние аккаунта
    user = current_user
    if getattr(user, "is_authenticated", False):
        if getattr(user, "is_deleted", False):
            logout_user()
            flash("Аккаунт удалён. Вы можете восстановить его в течение 30 дней.", "info")
            return redirect(url_for("login"))

        # Инвалидация сессий (сброс всех сессий)
        epoch = getattr(user, "session_epoch", 1) or 1
        if session.get("_epoch") != epoch:
            if session.get("_epoch") is None:
                session["_epoch"] = epoch
            else:
                logout_user()
                pro_event("session_revoked", "info", "epoch mismatch", user_id=user.id, commit=False)
                flash("Сессия завершена: администратор сбросил все сессии аккаунта.", "info")
                return redirect(url_for("login"))

        prot = protection_of(user)
        if prot and prot.enabled:
            # IP-лок
            if prot.level == "maximum" and prot.ip_lock and not ip_allowed(prot, ip):
                pro_event("protection_ip_denied", "warning", ip, user_id=user.id)
                return _deny_html(
                    "Доступ только с доверенных адресов",
                    "Для этого аккаунта включена максимальная защита. Вход разрешён "
                    "только с IP-адресов из доверенного списка. Текущий адрес: "
                    f"<code>{ip}</code>. Обратитесь к разработчику.",
                    403,
                )
            # Привязка сессии (IP + User-Agent)
            if prot.level == "maximum" and prot.session_bind:
                bound = session.get("_bind")
                current = hashlib.sha256(
                    f"{ip}|{request.headers.get('User-Agent', '')}".encode()).hexdigest()[:32]
                if not bound:
                    session["_bind"] = current
                elif bound != current:
                    logout_user()
                    pro_event("protection_session_mismatch", "critical",
                              "IP/UA changed", user_id=user.id)
                    flash("Сессия прервана: изменились IP-адрес или устройство. "
                          "Войдите снова.", "error")
                    return redirect(url_for("login"))
            if prot.lockdown and not _is_staff(user):
                if request.endpoint not in _FROZEN_WRITE_ALLOWED:
                    return _pro_deny("Аккаунт заблокирован",
                                     "Для аккаунта включён режим изоляции. "
                                     "Разрешён только вход и подача апелляции.", 403)

        if getattr(user, "must_change_password", False) and request.endpoint not in (
                "pro_settings_security", "logout", "static", "settings_security"):
            if request.method != "GET" or path.startswith("/api/"):
                flash("Смените пароль — этого требует политика безопасности.", "error")
                return redirect(url_for("settings_security"))

        # Заморозка: только чтение + апелляция
        if getattr(user, "is_frozen", False) and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if request.endpoint not in _FROZEN_WRITE_ALLOWED:
                if _wants_json():
                    return jsonify({
                        "ok": False, "error": "account_frozen",
                        "message": "Аккаунт заморожен. Доступно только чтение и апелляция.",
                        "appeal": url_for("pro_appeals_page"),
                    }), 403
                flash("Аккаунт заморожен: публикации и сообщения недоступны. "
                      "Вы можете подать апелляцию.", "error")
                return redirect(url_for("pro_frozen"))

        # Ограничение публикаций
        if getattr(user, "is_restricted", False) and request.method in ("POST", "PUT", "PATCH"):
            if any(path.startswith(prefix) for prefix in _RESTRICTED_PREFIXES):
                if _wants_json():
                    return jsonify({"ok": False, "error": "account_restricted",
                                    "message": "Публикации ограничены модерацией."}), 403
                flash("Публикации временно ограничены. Причина: "
                      f"{user.restrict_reason or 'нарушение правил'}.", "error")
                return redirect(url_for("index"))

        # Обновление активности
        session["_pro_seen"] = int(time.time())
    return None


def pro_after_request(response):
    """Дополнительные заголовки и учёт запросов для репутации IP."""
    try:
        if request.path.startswith("/reset-password/"):
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["Cache-Control"] = "no-store"
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Kildear-Security", "pro")
        if threat_level() in ("high", "lockdown"):
            response.headers["X-Kildear-Threat"] = threat_level()
        # Счётчик запросов для репутации (не чаще раза в 30 секунд на IP)
        ip = get_client_ip()
        if ip and not request.path.startswith("/static/"):
            now = time.time()
            last = _REQ_TOUCH.get(ip, 0)
            if now - last > 30:
                _REQ_TOUCH[ip] = now
                try:
                    row = _rep_row(ip, create=False)
                    if row:
                        row.requests = (row.requests or 0) + 1
                        row.last_seen = datetime.utcnow()
                        db.session.commit()
                except Exception:
                    db.session.rollback()
    except Exception:
        pass
    return response


_REQ_TOUCH: Dict[str, float] = {}


def pro_context() -> Dict[str, Any]:
    """Глобальные переменные для шаблонов."""
    lang = resolve_language()
    lang_meta = get_language(lang)
    staff = _is_staff(current_user)
    pending_appeals = 0
    if staff:
        try:
            pending_appeals = Appeal.query.filter_by(status="pending").count()
        except Exception:
            pending_appeals = 0
    broadcast = None
    try:
        broadcast = (_broadcast_cache_get())
    except Exception:
        broadcast = None
    return {
        "t": t,
        "lang": lang,
        "lang_meta": lang_meta,
        "lang_dir": lang_meta["dir"],
        "languages": LANGUAGES,
        "rtl_languages": RTL_LANGUAGES,
        "legal_docs": LEGAL_DOCS,
        "legal_order": LEGAL_ORDER,
        "compliance_version": COMPLIANCE_VERSION,
        "legal_updated": LEGAL_UPDATED,
        "is_creator": bool(getattr(current_user, "is_creator", False)),
        "is_staff": staff,
        "is_developer": bool(getattr(current_user, "is_developer", False)),
        "threat_level": threat_level(),
        "pending_appeals": pending_appeals,
        "active_broadcast": broadcast,
        "cookie_consent": consent_given("cookies", current_user),
        "email_verification_required": verification_required(),
        "current_email_verified": (
            email_is_verified(current_user)
            if getattr(current_user, "is_authenticated", False) else True
        ),
        "pro_features": _feature_flags(),
    }


_BCAST = {"ts": 0.0, "row": None}


def _broadcast_cache_get():
    now = time.time()
    if now - _BCAST["ts"] > 60:
        row = (Broadcast.query.filter_by(is_active=True)
               .order_by(Broadcast.created_at.desc()).first())
        if row and row.expires_at and row.expires_at < datetime.utcnow():
            row = None
        _BCAST["row"] = row
        _BCAST["ts"] = now
    return _BCAST["row"]


_FEATURES = {"ts": 0.0, "data": {}}


def _feature_flags() -> Dict[str, str]:
    now = time.time()
    if now - _FEATURES["ts"] > 60:
        try:
            rows = FeatureFlag.query.all()
            _FEATURES["data"] = {r.key: r.value for r in rows}
        except Exception:
            _FEATURES["data"] = {}
        _FEATURES["ts"] = now
    return _FEATURES["data"]


def feature_on(key: str, default: bool = True) -> bool:
    value = _feature_flags().get(key)
    if value is None:
        return default
    return str(value).lower() in ("1", "true", "yes", "on")


# ──────────────────────────────────────────────────────────────────────────────
#  Патчи существующих функций (без правки их кода)
# ──────────────────────────────────────────────────────────────────────────────

_ORIG_IS_SPAM = None
_ORIG_TRACK_FAILURE = None
_ORIG_LOGIN_FAIL = None
_ORIG_FINISH_LOGIN = None


def _patched_track_failure(ip: str) -> None:
    try:
        if _ORIG_TRACK_FAILURE:
            _ORIG_TRACK_FAILURE(ip)
    except Exception:
        pass
    try:
        rep_strike(ip, "login_fail", 8)
    except Exception:
        pass


def _patched_login_register_fail(identifier: str) -> None:
    try:
        if _ORIG_LOGIN_FAIL:
            _ORIG_LOGIN_FAIL(identifier)
    except Exception:
        pass
    try:
        brute_register(get_client_ip(), identifier or "", ok=False)
    except Exception:
        pass


def _patched_finish_login(user, remember: bool, ip: str, user_agent: str) -> None:
    if _ORIG_FINISH_LOGIN:
        _ORIG_FINISH_LOGIN(user, remember, ip, user_agent)
    try:
        session["_epoch"] = getattr(user, "session_epoch", 1) or 1
        session["_bind"] = hashlib.sha256(
            f"{ip}|{user_agent}".encode()).hexdigest()[:32]
        session["_login_ts"] = int(time.time())
        session["language"] = getattr(user.get_settings(), "language", DEFAULT_LANGUAGE)
    except Exception:
        pass
    # Уведомление о новом устройстве/адресе
    try:
        previous = (LoginHistory.query.filter_by(user_id=user.id, success=True)
                    .order_by(LoginHistory.created_at.desc()).offset(1).first())
        new_device = (not previous) or (previous.ip_address != ip) or (
            (previous.user_agent or "")[:60] != (user_agent or "")[:60])
        prot = protection_of(user)
        alerts = bool(prot.login_alerts) if prot and prot.enabled else False
        if new_device and alerts:
            db.session.add(Notification(
                user_id=user.id, type="security",
                text=f"Новый вход: {ip} · {(user_agent or 'неизвестное устройство')[:80]}. "
                     "Если это не вы — смените пароль."[:300],
            ))
            db.session.commit()
            pro_event("login_new_device", "info", f"{ip}", user_id=user.id, commit=False)
            db.session.commit()
    except Exception:
        db.session.rollback()
    pro_event("login_success", "info", f"ip={ip}", user_id=user.id, commit=False)
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()


def _wrap_view(endpoint: str, factory) -> None:
    original = app.view_functions.get(endpoint)
    if not original or getattr(original, "_pro_wrapped", False):
        return
    wrapped = factory(original)
    wrapped._pro_wrapped = True
    app.view_functions[endpoint] = wrapped


def _as_response(value):
    """Приводит возврат view к Response (view может вернуть строку или кортеж)."""
    if hasattr(value, "status_code") and hasattr(value, "headers"):
        return value
    try:
        return app.make_response(value)
    except Exception:
        return value


def _make_login_wrapper(original):
    def wrapper(*args, **kwargs):
        if request.method != "POST":
            return original(*args, **kwargs)
        ip = get_client_ip()
        identifier = (request.form.get("identifier") or "").strip()
        if brute_locked(ip, identifier):
            pro_event("brute_force_block", "warning", identifier, ip=ip)
            rep_strike(ip, "brute_force", 20)
            flash("Слишком много попыток входа. Подождите 15 минут.", "error")
            return render_template("login.html"), 429
        response = _as_response(original(*args, **kwargs))
        location = response.headers.get("Location", "") or ""
        success = getattr(response, "status_code", 0) in (301, 302, 303) and "/login" not in location
        brute_register(ip, identifier, ok=success)
        if success:
            try:
                user = current_user if current_user.is_authenticated else None
                prot = protection_of(user)
                if (prot and prot.enabled and prot.level == "maximum"
                        and prot.ip_lock and not ip_allowed(prot, ip)):
                    logout_user()
                    pro_event("protection_login_denied", "warning", ip,
                              user_id=getattr(user, "id", None))
                    flash("Вход разрешён только с доверенного IP-адреса.", "error")
                    return redirect(url_for("login"))
                if prot and prot.enabled and prot.force_2fa and not user.two_factor_enabled:
                    session["_force_2fa_notice"] = True
            except Exception:
                db.session.rollback()
        else:
            _maybe_autofreeze(identifier)
        return response

    return wrapper


def _maybe_autofreeze(identifier: str) -> None:
    """Серия неудачных входов у защищённого аккаунта → заморозка."""
    if not identifier:
        return
    try:
        user = User.query.filter(or_(
            func.lower(User.username) == identifier.lower(),
            func.lower(User.email) == identifier.lower(),
        )).first()
        if not user or user.is_bot:
            return
        prot = protection_of(user)
        if not (prot and prot.enabled and prot.auto_freeze):
            return
        since = datetime.utcnow() - timedelta(minutes=15)
        fails = LoginHistory.query.filter(
            LoginHistory.user_id == user.id,
            LoginHistory.success == False,  # noqa: E712
            LoginHistory.created_at >= since,
        ).count()
        if fails >= 3 and not getattr(user, "is_frozen", False):
            sanction(None, user, "freeze",
                     f"Автозаморозка: {fails} неудачных попыток входа за 15 минут. "
                     "Подайте апелляцию или свяжитесь с поддержкой.",
                     0, "Особая защита аккаунта", notify=True)
            pro_event("auto_freeze", "critical", f"{fails} fails", user_id=user.id)
    except Exception:
        db.session.rollback()


def _make_register_wrapper(original):
    def wrapper(*args, **kwargs):
        if request.method == "GET":
            session["_reg_started"] = time.time()
            return original(*args, **kwargs)
        # Honeypot: скрытое поле, которое заполняют только боты
        if (request.form.get("website") or "").strip():
            pro_event("register_honeypot", "warning", "honeypot filled")
            rep_strike(get_client_ip(), "honeypot", 40)
            return _pro_deny("Регистрация отклонена",
                             "Автоматическая проверка сочла запрос подозрительным.", 400)
        started = session.get("_reg_started") or 0
        if started and time.time() - started < 2:
            pro_event("register_too_fast", "info", "form submitted too fast")
        if not request.form.get("agree_legal"):
            flash("Чтобы продолжить, примите Условия использования и Политику "
                  "конфиденциальности.", "error")
            return render_template("register.html"), 400
        if not request.form.get("age_confirm"):
            flash("Подтвердите, что вам исполнилось 13 лет (16 — для ЕС/Великобритании).",
                  "error")
            return render_template("register.html"), 400
        response = _as_response(original(*args, **kwargs))
        if getattr(response, "status_code", 0) in (301, 302, 303):
            try:
                username = (request.form.get("username") or "").strip()
                created = User.query.filter_by(username=username).first()
                if created:
                    accept_legal(created, ["terms", "privacy"])
                    record_consent("cookies", True, created)
                    record_consent("analytics", False, created)
                    public_key = (request.form.get("public_key") or "").strip()
                    if public_key:
                        vault_upsert(created, public_key,
                                     (request.form.get("encrypted_private_key") or "").strip(),
                                     (request.form.get("escrow") or "").strip())
                        if request.form.get("escrow"):
                            record_consent("key_escrow", True, created)
                    pro_event("register_success", "info", username, user_id=created.id,
                              commit=False)
                    db.session.commit()
            except Exception:
                db.session.rollback()
        return response

    return wrapper


def _make_keys_wrapper(original):
    def wrapper(*args, **kwargs):
        payload = request.get_json(silent=True) or {}
        response = original(*args, **kwargs)
        if response.status_code < 300 and current_user.is_authenticated and payload.get("public_key"):
            entry = vault_upsert(
                current_user,
                str(payload.get("public_key") or ""),
                str(payload.get("encrypted_private_key") or ""),
                str(payload.get("escrow") or ""),
            )
            if entry and payload.get("escrow"):
                record_consent("key_escrow", True, current_user)
                pro_event("vault_escrow", "info", f"entry={entry.id}", user_id=current_user.id)
        return response

    return wrapper


def _patch_qrcode(g: Optional[Dict[str, Any]] = None) -> None:
    """Подхватывает рабочий пакет ``qrcode`` из .deps, если установленный пуст.

    В некоторых окружениях site-packages содержит чужой пакет с тем же именем
    (пустой __init__.py). Тогда QR-коды падают с 500. Здесь мы аккуратно
    загружаем корректную версию из локальной папки .deps.
    """
    try:
        import qrcode as current
        if hasattr(current, "QRCode"):
            return
        deps = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".deps")
        if not os.path.isdir(os.path.join(deps, "qrcode")):
            logger.warning("qrcode: рабочий пакет не найден (нет .deps/qrcode)")
            return
        import sys as _sys
        _sys.path.insert(0, deps)
        try:
            for name in [n for n in _sys.modules if n == "qrcode" or n.startswith("qrcode.")]:
                del _sys.modules[name]
            import qrcode as good  # noqa: F811
        finally:
            try:
                _sys.path.remove(deps)
            except ValueError:
                pass
        if not hasattr(good, "QRCode"):
            logger.warning("qrcode: совместимый пакет тоже не содержит QRCode")
            return
        _sys.modules["qrcode"] = good
        if g is not None:
            g["qrcode"] = good
        logger.info("qrcode: подключён рабочий пакет из .deps")
    except Exception as exc:
        logger.warning("qrcode compat: %s", exc)


def _install_patches(g: Dict[str, Any]) -> None:
    global _ORIG_IS_SPAM, _ORIG_TRACK_FAILURE, _ORIG_LOGIN_FAIL, _ORIG_FINISH_LOGIN
    _ORIG_IS_SPAM = g.get("is_spam")
    _ORIG_TRACK_FAILURE = g.get("track_failure")
    _ORIG_LOGIN_FAIL = g.get("login_register_fail")
    _ORIG_FINISH_LOGIN = g.get("_finish_login")

    g["is_spam"] = enhanced_is_spam
    g["track_failure"] = _patched_track_failure
    g["login_register_fail"] = _patched_login_register_fail
    g["_finish_login"] = _patched_finish_login
    _patch_qrcode(g)

    _wrap_view("login", _make_login_wrapper)
    _wrap_view("register", _make_register_wrapper)

    # /api/user/keys — зеркалим ключи в хранилище
    for rule in app.url_map.iter_rules():
        if rule.rule == "/api/user/keys":
            _wrap_view(rule.endpoint, _make_keys_wrapper)
            break


# ──────────────────────────────────────────────────────────────────────────────
#  Регистрация хуков, фоновые задачи, инициализация
# ──────────────────────────────────────────────────────────────────────────────

_BG_STARTED = False


def _install_hooks() -> None:
    app.before_request(pro_canonical_host)
    app.before_request(pro_before_request)
    app.after_request(pro_after_request)
    app.context_processor(pro_context)
    app.jinja_env.globals["feature_on"] = feature_on
    app.jinja_env.globals["PRO_COMPLIANCE_VERSION"] = COMPLIANCE_VERSION
    app.jinja_env.filters["pro_date"] = lambda value, fmt="%d.%m.%Y": (
        value.strftime(fmt) if value else "—"
    )
    app.jinja_env.filters["pro_dt"] = lambda value, fmt="%d.%m.%Y %H:%M": (
        value.strftime(fmt) if value else "—"
    )


def _background_loop() -> None:
    while True:
        try:
            with app.app_context():
                _expire_sanctions()
        except Exception as exc:
            logger.debug("pro background: %s", exc)
        time.sleep(300)


def pro_init() -> None:
    """Вызывается из init_app() после db.create_all()."""
    global _BG_STARTED
    try:
        defaults = {
            "messenger_v2": ("1", "Улучшенный интерфейс мессенджера"),
            "bot_palette": ("1", "Палитра команд в чате с ботом"),
            "key_escrow": ("1", "Добровольное восстановление ключей"),
            "pow_challenge": ("1", "Proof-of-work при атаке"),
            "strict_registration": ("1", "Возраст и согласия при регистрации"),
            "legal_center": ("1", "Юридический центр"),
            "email_verification": ("1", "Подтверждение e-mail при регистрации"),
            "one_account_per_ip": ("1", "Один аккаунт на один IP"),
        }
        existing = {row.key for row in FeatureFlag.query.all()}
        for key, (value, description) in defaults.items():
            if key not in existing:
                db.session.add(FeatureFlag(key=key, value=value, description=description))
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.debug("pro_init flags: %s", exc)

    try:
        if not get_setting("threat_level", ""):
            env_level = (os.environ.get("THREAT_LEVEL") or "normal").lower()
            set_setting("threat_level",
                        env_level if env_level in THREAT_LEVELS else "normal")
        if not get_setting("legal_version", ""):
            set_setting("legal_version", COMPLIANCE_VERSION)
        if not get_setting("key_vault_enabled", ""):
            set_setting("key_vault_enabled", "1")
    except Exception:
        db.session.rollback()

    # Существующие аккаунты считаем подтверждёнными (нельзя ломать вход людям)
    try:
        if get_setting("email_verified_grandfathered", "0") != "1":
            updated = (User.query.filter(User.email_verified.is_(None))
                       .update({User.email_verified: True}, synchronize_session=False))
            db.session.commit()
            set_setting("email_verified_grandfathered", "1")
            if updated:
                logger.info("Kildear PRO: %s существующих аккаунтов помечены как "
                            "подтверждённые", updated)
    except Exception as exc:
        db.session.rollback()
        logger.debug("email grandfather: %s", exc)

    if is_production and not mailer.smtp_configured():
        logger.warning("Kildear PRO: SMTP не настроен — подтверждение e-mail отключено "
                       "в production, чтобы не блокировать вход")

    try:
        apply_smtp_config()
        if mailer.smtp_configured():
            logger.info("Kildear PRO: SMTP настроен (%s)", mailer.stats().get("server"))
    except Exception as exc:
        logger.warning("Kildear PRO: не удалось применить настройки SMTP: %s", exc)

    # Импорт уже существующих ключей в хранилище (однократно, небольшими порциями)
    try:
        if get_setting("vault_backfilled", "0") != "1":
            rows = (User.query.filter(User.public_key.isnot(None))
                    .filter(User.id > 0).limit(500).all())
            for user in rows:
                if not user.public_key:
                    continue
                exists = KeyVaultEntry.query.filter_by(user_id=user.id, status="active").first()
                if not exists:
                    db.session.add(KeyVaultEntry(
                        user_id=user.id, public_key=user.public_key or "",
                        encrypted_private_key=user.encrypted_private_key or "",
                        fingerprint=fingerprint_of(user.public_key or ""),
                        key_type="ecdh-p256",
                    ))
            db.session.commit()
            set_setting("vault_backfilled", "1")
            logger.info("Kildear PRO: ключи пользователей импортированы в хранилище")
    except Exception as exc:
        db.session.rollback()
        logger.debug("vault backfill: %s", exc)

    if not _BG_STARTED:
        _BG_STARTED = True
        try:
            import threading
            threading.Thread(target=_background_loop, name="kildear-pro-bg",
                             daemon=True).start()
        except Exception:
            pass


def _exempt_bot_api() -> None:
    """Bot API аутентифицируется токеном, поэтому CSRF для неё не нужен.

    Без этого внешние боты получали 400 «CSRF token is missing» на
    sendMessage/setCommands — все POST-методы Bot API были недоступны.
    """
    try:
        count = 0
        for rule in app.url_map.iter_rules():
            if not rule.rule.startswith("/api/bot/"):
                continue
            view = app.view_functions.get(rule.endpoint)
            if view is None:
                continue
            try:
                csrf.exempt(view)
            except Exception:
                setattr(view, "csrf_exempt", True)
            count += 1
        if count:
            logger.info("Bot API: CSRF-исключение для %s маршрутов", count)
    except Exception as exc:
        logger.warning("Bot API CSRF exempt: %s", exc)


def _install_quick_search_routes() -> None:
    """Единый поиск для командной палитры Ctrl+K."""

    @app.route("/api/quick-search")
    @limiter.limit("120 per minute")
    def pro_quick_search():
        if not current_user.is_authenticated:
            return jsonify({"ok": False, "error": "auth_required"}), 401
        query = (request.args.get("q") or "").strip()
        if len(query) < 2:
            return jsonify({"ok": True, "results": []})
        query = query[:60]
        escaped = (query.replace("\\", "\\\\")
                   .replace("%", "\\%")
                   .replace("_", "\\_"))
        like = f"%{escaped}%"
        results = []
        try:
            users = User.query.filter(
                User.is_banned.is_(False),
                User.is_deleted.is_(False),
                or_(User.username.ilike(like, escape="\\"),
                    User.display_name.ilike(like, escape="\\")),
            ).order_by(User.is_verified.desc(), User.is_creator.desc(),
                       User.id.asc()).limit(5).all()
            for user in users:
                badge = ("Создатель" if user.is_creator else
                         "Бот" if user.is_bot else
                         "Проверен" if user.is_verified else "")
                results.append({
                    "type": "user",
                    "title": user.display_name or user.username,
                    "subtitle": f"@{user.username}",
                    "url": url_for("profile", username=user.username),
                    "icon": "fa-robot" if user.is_bot else "fa-user",
                    "badge": badge,
                })

            groups = Group.query.filter(
                Group.name.ilike(like, escape="\\"),
            ).order_by(Group.created_at.desc()).limit(3).all()
            for group in groups:
                results.append({
                    "type": "group",
                    "title": group.name,
                    "subtitle": f"Группа · {group.member_count} участников",
                    "url": url_for("group_detail", slug=group.slug),
                    "icon": "fa-users",
                    "badge": "закрытая" if group.is_private else "",
                })

            channels = Channel.query.filter(
                Channel.name.ilike(like, escape="\\"),
            ).order_by(Channel.created_at.desc()).limit(3).all()
            for channel in channels:
                results.append({
                    "type": "channel",
                    "title": channel.name,
                    "subtitle": "Канал",
                    "url": url_for("channel_detail", slug=channel.slug),
                    "icon": "fa-bullhorn",
                    "badge": "18+" if getattr(channel, "is_nsfw", False) else "",
                })

            posts = Post.query.filter(
                Post.content.ilike(like, escape="\\"),
            ).order_by(Post.created_at.desc()).limit(3).all()
            for post in posts:
                author = db.session.get(User, post.user_id)
                snippet = re.sub(r"\s+", " ", post.content or "").strip()
                results.append({
                    "type": "post",
                    "title": (snippet[:90] + "…") if len(snippet) > 90 else (
                        snippet or f"Пост #{post.id}"),
                    "subtitle": (f"@{author.username}" if author else "Пост")
                                + f" · {post.created_at.strftime('%d.%m.%Y')}",
                    "url": url_for("view_post", post_id=post.id),
                    "icon": "fa-file-lines",
                    "badge": "",
                })
        except Exception:
            logger.exception("quick-search failed")
            return jsonify({"ok": False, "error": "search_failed"}), 500
        return jsonify({"ok": True, "query": query, "results": results})


def _install_pwa_routes() -> None:
    """PWA: манифест, service worker, офлайн-страница и настройки приложения."""

    @app.route("/manifest.webmanifest")
    def pro_manifest():
        path = os.path.join(app.static_folder, "pwa", "manifest.webmanifest")
        response = send_file(path, mimetype="application/manifest+json")
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response

    @app.route("/sw.js")
    def pro_service_worker():
        path = os.path.join(app.static_folder, "sw.js")
        response = send_file(path, mimetype="application/javascript")
        response.headers["Service-Worker-Allowed"] = "/"
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.route("/offline")
    def pro_offline():
        return render_template("offline.html")

    @app.route("/settings/app")
    @login_required
    def pro_settings_app():
        return render_template("settings/app.html")


def install(g: Dict[str, Any]) -> None:
    """Точка входа: вызывается из app.py после объявления всех маршрутов."""
    global _INSTALLED
    if _INSTALLED:
        return
    _bind(g)
    mailer.configure(g.get("instance_dir") or os.path.join(os.getcwd(), "instance"),
                     bool(g.get("is_production")), logger)
    _define_models()
    _install_patches(g)
    _install_hooks()
    _install_routes()
    _install_control_routes()
    _install_email_routes()
    _install_password_reset_routes()
    _install_quick_search_routes()
    _install_pwa_routes()
    _exempt_bot_api()
    g["pro_verification_required"] = verification_required
    g["pro_email_verified"] = email_is_verified
    g["pro_issue_verification"] = issue_verification
    g["pro_event"] = pro_event
    _INSTALLED = True
    logger.info("Kildear PRO: %s языков, %s юридических документов, защита включена",
                len(LANGUAGES), len(LEGAL_DOCS))


# ──────────────────────────────────────────────────────────────────────────────
#  Маршруты: юридический центр, согласия, апелляции, ключи, i18n
# ──────────────────────────────────────────────────────────────────────────────

def _install_routes() -> None:
    """Регистрирует все новые маршруты (декораторы требуют app)."""

    # ── Юридический центр ────────────────────────────────────────────────
    @app.route("/legal")
    def pro_legal_index():
        accepted = set()
        if current_user.is_authenticated:
            rows = LegalAcceptance.query.filter_by(
                user_id=current_user.id, version=COMPLIANCE_VERSION).all()
            accepted = {row.document for row in rows}
        return render_template("legal/index.html", accepted=accepted)

    @app.route("/legal/<slug>")
    def pro_legal_doc(slug):
        doc = LEGAL_DOCS.get(slug)
        if not doc:
            abort(404)
        accepted = False
        if current_user.is_authenticated:
            accepted = bool(LegalAcceptance.query.filter_by(
                user_id=current_user.id, document=slug,
                version=COMPLIANCE_VERSION).first())
        return render_template("legal/document.html", slug=slug, doc=doc, accepted=accepted)

    @app.route("/legal/accept", methods=["POST"])
    @login_required
    def pro_legal_accept():
        accept_legal(current_user, ["terms", "privacy"])
        audit("legal_accept", "user", current_user.id, COMPLIANCE_VERSION)
        flash("Спасибо! Документы приняты.", "success")
        return redirect(request.referrer or url_for("pro_legal_index"))

    @app.route("/transparency")
    def pro_transparency():
        stats: Dict[str, Any] = {}
        try:
            since = datetime.utcnow() - timedelta(days=180)
            stats["users"] = User.query.count()
            stats["posts"] = Post.query.count()
            stats["reports_total"] = Report.query.count()
            stats["reports_pending"] = Report.query.filter_by(status="pending").count()
            stats["reports_resolved"] = Report.query.filter(
                Report.status.in_(("resolved", "reviewed", "actioned"))).count()
            stats["actions_total"] = ModerationAction.query.filter(
                ModerationAction.created_at >= since).count()
            stats["appeals_total"] = Appeal.query.filter(Appeal.created_at >= since).count()
            stats["appeals_resolved"] = Appeal.query.filter(
                Appeal.created_at >= since, Appeal.status != "pending").count()
            stats["blocks"] = IPReputation.query.filter(
                IPReputation.blocked_until.isnot(None)).count()
            rows = (db.session.query(ModerationAction.action, func.count(ModerationAction.id))
                    .filter(ModerationAction.created_at >= since)
                    .group_by(ModerationAction.action).all())
            stats["by_action"] = [(action, count) for action, count in rows]
        except Exception as exc:
            logger.warning("transparency stats: %s", exc)
            db.session.rollback()
        return render_template("legal/transparency.html", stats=stats, period_days=180)

    # ── Cookie-согласие ──────────────────────────────────────────────────
    @app.route("/consent", methods=["POST"])
    @limiter.limit("30 per hour")
    def pro_cookie_consent():
        data = request.get_json(silent=True) or {}
        response = jsonify({"ok": True, "version": COMPLIANCE_VERSION})
        if not request.cookies.get("kd_anon"):
            anon = uuid.uuid4().hex
            response.set_cookie("kd_anon", anon, max_age=365 * 24 * 3600,
                                httponly=True, samesite="Lax")
        for kind in ("cookies", "analytics", "marketing"):
            if kind in data:
                record_consent(kind, bool(data.get(kind)))
        record_consent("banner_seen", True)
        response.set_cookie("kd_consent", COMPLIANCE_VERSION,
                            max_age=365 * 24 * 3600, samesite="Lax")
        return response

    # ── i18n для клиента ─────────────────────────────────────────────────
    @app.route("/i18n/<lang>.json")
    def pro_i18n_json(lang):
        lang = (lang or DEFAULT_LANGUAGE).lower()
        payload = catalog(lang)
        payload["_meta"] = {
            "lang": lang,
            "dir": language_dir(lang),
            "version": 1,
        }
        response = jsonify(payload)
        response.headers["Cache-Control"] = "public, max-age=86400"
        return response

    # ── Proof-of-work ────────────────────────────────────────────────────
    @app.route("/challenge", methods=["GET", "POST"])
    @limiter.limit("60 per minute")
    def pro_challenge():
        if request.method == "POST":
            data = request.get_json(silent=True) or request.form
            seed = str(data.get("seed") or "")
            nonce = str(data.get("nonce") or "")
            difficulty = challenge_difficulty()
            ok = bool(re.fullmatch(r"[0-9a-f]{8,64}", nonce)) and bool(
                re.fullmatch(r"[0-9a-f]{8,64}", seed))
            if ok and difficulty > 0:
                digest = hashlib.sha256(f"{seed}:{nonce}".encode()).hexdigest()
                ok = digest.startswith("0" * difficulty)
            if not ok:
                pro_event("challenge_failed", "info", seed[:32])
                return jsonify({"ok": False, "error": "Проверка не пройдена"}), 400
            response = jsonify({"ok": True})
            response.set_cookie(CHALLENGE_COOKIE, challenge_cookie_value(seed, nonce),
                                max_age=CHALLENGE_TTL, httponly=True, samesite="Lax")
            return response
        seed = secrets.token_hex(8)
        return render_template("legal/challenge.html", seed=seed,
                               difficulty=challenge_difficulty(),
                               next_url=request.args.get("next", "/"))

    # ── Апелляции ────────────────────────────────────────────────────────
    @app.route("/appeals")
    @login_required
    def pro_appeals_page():
        appeals = (Appeal.query.filter_by(user_id=current_user.id)
                   .order_by(Appeal.created_at.desc()).limit(20).all())
        actions = (ModerationAction.query
                   .filter_by(target_user_id=current_user.id)
                   .order_by(ModerationAction.created_at.desc()).limit(10).all())
        return render_template("legal/appeal.html", appeals=appeals, actions=actions)

    @app.route("/appeals", methods=["POST"])
    @login_required
    @limiter.limit("10 per hour")
    def pro_appeal_create():
        text = (request.form.get("text") or "").strip()
        kind = (request.form.get("kind") or "sanction").strip()[:40]
        action_id = request.form.get("action_id")
        if len(text) < 20:
            flash("Опишите ситуацию подробнее (минимум 20 символов).", "error")
            return redirect(url_for("pro_appeals_page"))
        pending = Appeal.query.filter_by(user_id=current_user.id, status="pending").count()
        if pending >= 3:
            flash("У вас уже есть 3 апелляции на рассмотрении.", "error")
            return redirect(url_for("pro_appeals_page"))
        appeal = Appeal(
            user_id=current_user.id, kind=kind, text=text[:4000],
            action_id=int(action_id) if str(action_id or "").isdigit() else None,
            ip=(get_client_ip() or "")[:45],
        )
        db.session.add(appeal)
        db.session.commit()
        audit("appeal_create", "appeal", appeal.id, kind)
        pro_event("appeal_create", "info", f"appeal={appeal.id}", user_id=current_user.id)
        flash("Апелляция отправлена. Ответ придёт в течение 14 дней.", "success")
        return redirect(url_for("pro_appeals_page"))

    @app.route("/frozen")
    @login_required
    def pro_frozen():
        if not current_user.is_frozen:
            return redirect(url_for("index"))
        last = (ModerationAction.query
                .filter_by(target_user_id=current_user.id, action="freeze")
                .order_by(ModerationAction.created_at.desc()).first())
        return render_template("account/frozen.html", action=last)

    # ── Удаление аккаунта ────────────────────────────────────────────────
    @app.route("/account/delete", methods=["POST"])
    @login_required
    def pro_account_delete():
        current_user.deletion_requested_at = datetime.utcnow()
        db.session.commit()
        audit("account_delete_request", "user", current_user.id, "")
        flash("Аккаунт будет удалён через 30 дней. До этого времени запрос можно отменить.",
              "info")
        return redirect(url_for("settings_account"))

    @app.route("/account/delete/cancel", methods=["POST"])
    @login_required
    def pro_account_delete_cancel():
        current_user.deletion_requested_at = None
        db.session.commit()
        flash("Удаление аккаунта отменено.", "success")
        return redirect(url_for("settings_account"))

    # ── Ключи и сессии пользователя ──────────────────────────────────────
    @app.route("/settings/keys")
    @login_required
    def pro_keys_page():
        entry = (KeyVaultEntry.query.filter_by(user_id=current_user.id, status="active")
                 .order_by(KeyVaultEntry.created_at.desc()).first())
        logs = (VaultAccessLog.query.filter_by(actor_id=current_user.id)
                .order_by(VaultAccessLog.created_at.desc()).limit(10).all())
        history = (LoginHistory.query.filter_by(user_id=current_user.id)
                   .order_by(LoginHistory.created_at.desc()).limit(15).all())
        escrow_public = escrow_public_pem()
        return render_template("settings/keys.html", entry=entry, logs=logs,
                               history=history, escrow_public=escrow_public,
                               fingerprint=fingerprint_of(entry.public_key) if entry else "")

    @app.route("/settings/keys/escrow", methods=["POST"])
    @login_required
    def pro_keys_escrow():
        data = request.get_json(silent=True) or request.form
        enabled = bool(data.get("enabled"))
        entry = (KeyVaultEntry.query.filter_by(user_id=current_user.id, status="active")
                 .order_by(KeyVaultEntry.created_at.desc()).first())
        if not entry:
            flash("Сначала включите сквозное шифрование в чате.", "error")
            return redirect(url_for("pro_keys_page"))
        if enabled and not entry.escrow_blob:
            flash("Ключ ещё не передан в хранилище. Откройте чат и разблокируйте шифрование.",
                  "error")
            return redirect(url_for("pro_keys_page"))
        entry.is_escrowed = enabled
        db.session.commit()
        record_consent("key_escrow", enabled, current_user)
        audit("vault_escrow_toggle", "user", current_user.id, str(enabled))
        flash("Настройка восстановления ключей обновлена.", "success")
        return redirect(url_for("pro_keys_page"))

    @app.route("/settings/keys/rotate", methods=["POST"])
    @login_required
    def pro_keys_rotate():
        entry = (KeyVaultEntry.query.filter_by(user_id=current_user.id, status="active")
                 .order_by(KeyVaultEntry.created_at.desc()).first())
        if entry:
            entry.status = "rotated"
            entry.rotated_at = datetime.utcnow()
            db.session.commit()
        audit("vault_rotate", "user", current_user.id, "")
        flash("Ключи помечены для ротации. Откройте чат — новый ключ будет создан "
              "при следующей разблокировке.", "info")
        return redirect(url_for("pro_keys_page"))

    @app.route("/settings/sessions/revoke", methods=["POST"])
    @login_required
    def pro_sessions_revoke():
        current_user.session_epoch = (getattr(current_user, "session_epoch", 1) or 1) + 1
        db.session.commit()
        audit("session_revoke_all", "user", current_user.id, "")
        logout_user()
        flash("Все сессии завершены. Войдите снова.", "success")
        return redirect(url_for("login"))

    # ── API: публичный escrow-ключ ───────────────────────────────────────
    @app.route("/api/crypto/escrow-key")
    def pro_escrow_public_key():
        enabled = get_setting("key_vault_enabled", "1") == "1"
        pem = escrow_public_pem() if enabled else ""
        return jsonify({
            "ok": bool(pem),
            "algorithm": "RSA-OAEP-256",
            "public_key": pem,
            "fingerprint": fingerprint_of(pem) if pem else "",
        })

# ──────────────────────────────────────────────────────────────────────────────
#  Центр управления: реестр из 50+ действий
# ──────────────────────────────────────────────────────────────────────────────

CONTROL_ACTIONS: List[Dict[str, Any]] = [
    # — Аккаунт —
    {"id": "user.freeze", "label": "Заморозить аккаунт", "cat": "account", "icon": "fa-snowflake",
     "perm": "staff", "fields": ["reason", "hours"], "hint": "Только чтение + апелляция"},
    {"id": "user.unfreeze", "label": "Разморозить", "cat": "account", "icon": "fa-sun", "perm": "staff"},
    {"id": "user.block", "label": "Заблокировать", "cat": "account", "icon": "fa-ban",
     "perm": "staff", "danger": True, "fields": ["reason", "hours"]},
    {"id": "user.unblock", "label": "Разблокировать", "cat": "account", "icon": "fa-unlock", "perm": "staff"},
    {"id": "user.restrict", "label": "Ограничить публикации", "cat": "account", "icon": "fa-comment-slash",
     "perm": "staff", "fields": ["reason", "hours"]},
    {"id": "user.unrestrict", "label": "Снять ограничение", "cat": "account", "icon": "fa-comment",
     "perm": "staff"},
    {"id": "user.shadowban", "label": "Скрыть из ленты (shadowban)", "cat": "account",
     "icon": "fa-ghost", "perm": "staff", "fields": ["reason"]},
    {"id": "user.unshadowban", "label": "Вернуть в ленту", "cat": "account", "icon": "fa-eye",
     "perm": "staff"},
    {"id": "user.verify", "label": "Выдать верификацию", "cat": "account", "icon": "fa-circle-check",
     "perm": "staff", "fields": ["reason"]},
    {"id": "user.unverify", "label": "Снять верификацию", "cat": "account", "icon": "fa-circle-xmark",
     "perm": "staff"},
    {"id": "user.verify_email", "label": "Подтвердить e-mail вручную", "cat": "account",
     "icon": "fa-envelope-circle-check", "perm": "staff", "fields": ["reason"]},
    {"id": "user.resend_verification", "label": "Выслать письмо подтверждения", "cat": "account",
     "icon": "fa-paper-plane", "perm": "staff"},
    {"id": "user.notify", "label": "Отправить уведомление", "cat": "account", "icon": "fa-bell",
     "perm": "staff", "fields": ["text"]},
    {"id": "user.force_logout", "label": "Завершить все сессии", "cat": "account", "icon": "fa-right-from-bracket",
     "perm": "staff"},
    {"id": "user.reset_password", "label": "Сбросить пароль", "cat": "account", "icon": "fa-key",
     "perm": "staff", "fields": ["reason"]},
    {"id": "user.reset_2fa", "label": "Сбросить 2FA", "cat": "account", "icon": "fa-shield-halved",
     "perm": "staff", "fields": ["reason"]},
    {"id": "user.grant_uploads", "label": "Разрешить свои аватар/обложку", "cat": "account",
     "icon": "fa-image", "perm": "staff"},
    {"id": "user.revoke_uploads", "label": "Запретить свои аватар/обложку", "cat": "account",
     "icon": "fa-image", "perm": "staff"},
    {"id": "user.delete", "label": "Удалить аккаунт", "cat": "account", "icon": "fa-trash",
     "perm": "staff", "danger": True, "fields": ["reason"]},
    {"id": "user.restore", "label": "Восстановить аккаунт", "cat": "account", "icon": "fa-rotate-left",
     "perm": "staff"},
    {"id": "user.trust_score", "label": "Изменить trust score", "cat": "account", "icon": "fa-gauge",
     "perm": "staff", "fields": ["value"]},
    # — Роли —
    {"id": "role.grant_admin", "label": "Назначить администратором", "cat": "roles", "icon": "fa-user-shield",
     "perm": "developer", "danger": True},
    {"id": "role.revoke_admin", "label": "Снять администратора", "cat": "roles", "icon": "fa-user-minus",
     "perm": "developer", "danger": True},
    {"id": "role.grant_moderator", "label": "Назначить модератором", "cat": "roles", "icon": "fa-shield",
     "perm": "staff"},
    {"id": "role.revoke_moderator", "label": "Снять модератора", "cat": "roles", "icon": "fa-shield",
     "perm": "staff"},
    {"id": "role.grant_curator", "label": "Назначить куратором", "cat": "roles", "icon": "fa-clipboard-check",
     "perm": "staff"},
    {"id": "role.revoke_curator", "label": "Снять куратора", "cat": "roles", "icon": "fa-clipboard-check",
     "perm": "staff"},
    {"id": "role.grant_developer", "label": "Назначить разработчиком", "cat": "roles", "icon": "fa-code",
     "perm": "creator", "danger": True},
    {"id": "role.revoke_developer", "label": "Снять разработчика", "cat": "roles", "icon": "fa-code",
     "perm": "creator", "danger": True},
    {"id": "role.make_creator", "label": "Передать статус Создателя", "cat": "roles", "icon": "fa-crown",
     "perm": "creator", "danger": True},
    {"id": "role.badge_creator", "label": "Бейдж «Создатель»", "cat": "roles", "icon": "fa-crown",
     "perm": "creator"},
    # — Особая защита —
    {"id": "prot.enable", "label": "Включить особую защиту", "cat": "protection", "icon": "fa-shield-halved",
     "perm": "developer", "fields": ["reason", "level"]},
    {"id": "prot.disable", "label": "Выключить особую защиту", "cat": "protection", "icon": "fa-shield",
     "perm": "developer", "fields": ["reason"]},
    {"id": "prot.lockdown_on", "label": "Режим изоляции (lockdown)", "cat": "protection", "icon": "fa-lock",
     "perm": "developer"},
    {"id": "prot.lockdown_off", "label": "Снять изоляцию", "cat": "protection", "icon": "fa-lock-open",
     "perm": "developer"},
    {"id": "prot.ip_allow", "label": "Задать доверенные IP", "cat": "protection", "icon": "fa-network-wired",
     "perm": "developer", "fields": ["text"]},
    {"id": "prot.force_2fa", "label": "Обязательный 2FA", "cat": "protection", "icon": "fa-mobile-screen",
     "perm": "developer", "fields": ["value"]},
    {"id": "prot.review", "label": "Отметить проверку защиты", "cat": "protection", "icon": "fa-clipboard-check",
     "perm": "developer"},
    # — Контент и жалобы —
    {"id": "content.delete_post", "label": "Удалить пост", "cat": "content", "icon": "fa-trash",
     "perm": "staff", "danger": True, "fields": ["post_id", "reason"]},
    {"id": "content.delete_comment", "label": "Удалить комментарий", "cat": "content", "icon": "fa-comment-slash",
     "perm": "staff", "danger": True, "fields": ["comment_id", "reason"]},
    {"id": "content.approve_pending", "label": "Одобрить пост из премодерации", "cat": "content",
     "icon": "fa-check", "perm": "staff", "fields": ["post_id"]},
    {"id": "content.reject_pending", "label": "Отклонить пост из премодерации", "cat": "content",
     "icon": "fa-xmark", "perm": "staff", "fields": ["post_id", "reason"]},
    {"id": "content.resolve_report", "label": "Закрыть жалобу", "cat": "content", "icon": "fa-flag-checkered",
     "perm": "staff", "fields": ["report_id", "text"]},
    {"id": "content.unverify_bot", "label": "Снять верификацию бота", "cat": "content", "icon": "fa-robot",
     "perm": "staff"},
    # — Безопасность —
    {"id": "ip.block", "label": "Заблокировать IP", "cat": "security", "icon": "fa-network-wired",
     "perm": "staff", "danger": True, "fields": ["text", "hours", "reason"]},
    {"id": "ip.unblock", "label": "Разблокировать IP", "cat": "security", "icon": "fa-plug-circle-check",
     "perm": "staff", "fields": ["text"]},
    {"id": "security.threat_level", "label": "Уровень угрозы", "cat": "security", "icon": "fa-triangle-exclamation",
     "perm": "developer", "fields": ["value"]},
    {"id": "security.resolve_event", "label": "Закрыть событие", "cat": "security", "icon": "fa-check-double",
     "perm": "staff", "fields": ["event_id"]},
    # — Система —
    {"id": "system.maintenance_on", "label": "Включить обслуживание", "cat": "system", "icon": "fa-wrench",
     "perm": "developer", "danger": True},
    {"id": "system.maintenance_off", "label": "Выключить обслуживание", "cat": "system", "icon": "fa-power-off",
     "perm": "developer"},
    {"id": "system.registration_open", "label": "Открыть регистрацию", "cat": "system", "icon": "fa-door-open",
     "perm": "developer"},
    {"id": "system.registration_close", "label": "Закрыть регистрацию", "cat": "system", "icon": "fa-door-closed",
     "perm": "developer"},
    {"id": "system.broadcast", "label": "Объявление всем", "cat": "system", "icon": "fa-bullhorn",
     "perm": "developer", "fields": ["text", "reason"]},
    {"id": "system.clear_cache", "label": "Сбросить кэши", "cat": "system", "icon": "fa-broom", "perm": "developer"},
    {"id": "system.vacuum", "label": "Сжать базу (VACUUM)", "cat": "system", "icon": "fa-database",
     "perm": "developer"},
    {"id": "system.backup", "label": "Создать резервную копию", "cat": "system", "icon": "fa-floppy-disk",
     "perm": "developer"},
    {"id": "system.rotate_key", "label": "Ротировать мастер-ключ", "cat": "system", "icon": "fa-key",
     "perm": "creator", "danger": True},
    {"id": "system.flag", "label": "Переключить флаг функции", "cat": "system", "icon": "fa-toggle-on",
     "perm": "developer", "fields": ["text", "value"]},
]

ACTION_MAP = {action["id"]: action for action in CONTROL_ACTIONS}
ACTION_CATEGORIES = {
    "account": ("Аккаунт", "fa-user-gear"),
    "roles": ("Роли и доступ", "fa-user-shield"),
    "protection": ("Особая защита", "fa-shield-halved"),
    "content": ("Контент и жалобы", "fa-flag"),
    "security": ("Безопасность и IP", "fa-triangle-exclamation"),
    "system": ("Система", "fa-sliders"),
}


def _role_level(user) -> int:
    if not user or not getattr(user, "is_authenticated", False):
        return -1
    if getattr(user, "is_creator", False):
        return 4
    if getattr(user, "is_developer", False):
        return 3
    if getattr(user, "is_admin", False):
        return 2
    if getattr(user, "is_curator", False) or getattr(user, "is_moderator", False):
        return 1
    return 0


def has_action_perm(user, perm: str) -> bool:
    level = _role_level(user)
    required = {"staff": 2, "developer": 3, "creator": 4}.get(perm, 2)
    return level >= required


def run_control_action(actor, action_id: str, target, data: Dict[str, Any]) -> Tuple[bool, str]:
    """Выполняет действие Центра управления. Возвращает (ok, сообщение)."""
    action = ACTION_MAP.get(action_id)
    if not action:
        return False, "Неизвестное действие"
    if not has_action_perm(actor, action.get("perm", "staff")):
        return False, "Недостаточно прав для этого действия"

    reason = str(data.get("reason") or "").strip()[:300]
    text = str(data.get("text") or "").strip()
    hours = int(data.get("hours") or 0) if str(data.get("hours") or "0").isdigit() else 0
    value = str(data.get("value") or "").strip()

    if target and getattr(target, "is_creator", False) and not getattr(actor, "is_creator", False):
        if action_id.startswith(("user.", "role.revoke", "prot.", "ip.")):
            return False, "Нельзя применять меры к Создателю"
    if target and target.id == getattr(actor, "id", None) and action_id in (
            "user.freeze", "user.block", "user.restrict", "user.delete", "prot.lockdown_on"):
        return False, "Нельзя применить эту меру к себе"

    if action_id.startswith("role."):
        if not target:
            return False, "Выберите пользователя"
        mapping = {
            "role.grant_admin": ("is_admin", True), "role.revoke_admin": ("is_admin", False),
            "role.grant_moderator": ("is_moderator", True), "role.revoke_moderator": ("is_moderator", False),
            "role.grant_curator": ("is_curator", True), "role.revoke_curator": ("is_curator", False),
            "role.grant_developer": ("is_developer", True), "role.revoke_developer": ("is_developer", False),
            "role.make_creator": ("is_creator", True), "role.badge_creator": ("is_creator", True),
        }
        if action_id == "role.make_creator" and getattr(actor, "is_creator", False):
            # Передать статус: снять с себя
            if target.id != actor.id:
                actor.is_creator = False
        field, flag = mapping[action_id]
        setattr(target, field, flag)
        if flag and field in ("is_admin", "is_developer", "is_curator", "is_moderator"):
            target.is_verified = True
        db.session.commit()
        audit(action_id, "user", target.id, reason)
        return True, f"Роль обновлена: @{target.username}"

    if action_id.startswith("prot."):
        if not target:
            return False, "Выберите пользователя"
        protection = protection_of(target, create=True)
        if action_id == "prot.enable":
            protection.enabled = True
            protection.level = value if value in ("elevated", "maximum") else "elevated"
            protection.force_2fa = protection.level == "maximum"
            protection.ip_lock = protection.level == "maximum"
            protection.enabled_by = actor.id
            protection.enabled_at = datetime.utcnow()
            protection.reason = reason or "Особая защита по решению команды"
        elif action_id == "prot.disable":
            protection.enabled = False
            protection.level = "standard"
            protection.lockdown = False
        elif action_id == "prot.lockdown_on":
            protection.enabled = True
            protection.lockdown = True
        elif action_id == "prot.lockdown_off":
            protection.lockdown = False
        elif action_id == "prot.ip_allow":
            try:
                ips = json.loads(text) if text.startswith("[") else [
                    part.strip() for part in re.split(r"[,\s]+", text) if part.strip()]
            except Exception:
                ips = []
            protection.ip_allowlist = json.dumps(ips[:50], ensure_ascii=False)
            protection.ip_lock = bool(ips)
            protection.enabled = True
        elif action_id == "prot.force_2fa":
            protection.force_2fa = value.lower() in ("1", "true", "on", "yes")
            protection.enabled = True
        elif action_id == "prot.review":
            protection.last_review_at = datetime.utcnow()
        db.session.commit()
        audit(action_id, "user", target.id, f"{protection.level} {reason}")
        return True, "Особая защита обновлена"

    if action_id.startswith("user."):
        if not target:
            return False, "Выберите пользователя"
        mapping = {
            "user.freeze": "freeze", "user.unfreeze": "unfreeze",
            "user.block": "block", "user.unblock": "unblock",
            "user.restrict": "restrict", "user.unrestrict": "unrestrict",
            "user.shadowban": "shadowban", "user.unshadowban": "unshadowban",
            "user.verify": "verify", "user.unverify": "unverify",
        }
        if action_id in mapping:
            ok, message = sanction(actor, target, mapping[action_id], reason, hours,
                                   "Правила сообщества")
            return ok, message
        if action_id == "user.verify_email":
            target.email_verified = True
            target.email_verified_at = datetime.utcnow()
            db.session.commit()
            audit("email_verified_admin", "user", target.id, reason)
            return True, "E-mail отмечен как подтверждённый"
        if action_id == "user.resend_verification":
            link = issue_verification(target)
            if not link:
                return False, "Не удалось отправить письмо"
            return True, ("Письмо отправлено. Ссылка (только вне production): "
                          f"{link}" if not is_production else "Письмо отправлено")
        if action_id == "user.notify":
            if not text:
                return False, "Введите текст уведомления"
            db.session.add(Notification(user_id=target.id, type="system", text=text[:300]))
            db.session.commit()
            return True, "Уведомление отправлено"
        if action_id == "user.force_logout":
            target.session_epoch = (getattr(target, "session_epoch", 1) or 1) + 1
            db.session.commit()
            audit("force_logout", "user", target.id, reason)
            return True, "Все сессии завершены"
        if action_id == "user.reset_password":
            temp = secrets.token_urlsafe(9)
            target.set_password(temp)
            target.must_change_password = True
            target.session_epoch = (getattr(target, "session_epoch", 1) or 1) + 1
            db.session.commit()
            audit("reset_password", "user", target.id, reason)
            return True, f"Временный пароль: {temp} (покажите пользователю один раз)"
        if action_id == "user.reset_2fa":
            target.two_factor_enabled = False
            target.two_factor_secret = None
            db.session.commit()
            audit("reset_2fa", "user", target.id, reason)
            return True, "2FA сброшена"
        if action_id == "user.grant_uploads":
            target.can_upload_custom_avatar = True
            target.can_upload_custom_cover = True
            db.session.commit()
            return True, "Разрешены свои изображения"
        if action_id == "user.revoke_uploads":
            target.can_upload_custom_avatar = False
            target.can_upload_custom_cover = False
            db.session.commit()
            return True, "Свои изображения запрещены"
        if action_id == "user.delete":
            target.is_deleted = True
            target.deletion_requested_at = datetime.utcnow()
            target.is_online = False
            target.session_epoch = (getattr(target, "session_epoch", 1) or 1) + 1
            db.session.commit()
            audit("account_delete_admin", "user", target.id, reason)
            return True, "Аккаунт удалён (можно восстановить)"
        if action_id == "user.restore":
            target.is_deleted = False
            target.deletion_requested_at = None
            db.session.commit()
            return True, "Аккаунт восстановлен"
        if action_id == "user.trust_score":
            try:
                target.trust_score = max(0, min(100, int(value)))
            except ValueError:
                return False, "Нужно число 0–100"
            db.session.commit()
            return True, f"Trust score = {target.trust_score}"
        return False, "Действие не реализовано"

    if action_id.startswith("content."):
        if action_id == "content.delete_post":
            post_id = str(data.get("post_id") or "").strip()
            post = db.session.get(Post, int(post_id)) if post_id.isdigit() else None
            if not post:
                return False, "Пост не найден"
            db.session.delete(post)
            db.session.commit()
            audit("post_delete_admin", "post", int(post_id), reason)
            return True, "Пост удалён"
        if action_id == "content.delete_comment":
            comment_id = str(data.get("comment_id") or "").strip()
            comment = db.session.get(Comment, int(comment_id)) if comment_id.isdigit() else None
            if not comment:
                return False, "Комментарий не найден"
            db.session.delete(comment)
            db.session.commit()
            return True, "Комментарий удалён"
        if action_id in ("content.approve_pending", "content.reject_pending"):
            post_id = str(data.get("post_id") or "").strip()
            pending = (db.session.get(PendingPost, int(post_id))
                       if post_id.isdigit() and "PendingPost" in globals() else None)
            if not pending:
                return False, "Пост премодерации не найден"
            pending.status = "approved" if action_id.endswith("approve_pending") else "rejected"
            pending.moderated_by = actor.id
            pending.moderated_at = datetime.utcnow()
            pending.moderation_comment = reason[:300]
            db.session.commit()
            return True, "Решение по премодерации сохранено"
        if action_id == "content.resolve_report":
            report_id = str(data.get("report_id") or "").strip()
            report = db.session.get(Report, int(report_id)) if report_id.isdigit() else None
            if not report:
                return False, "Жалоба не найдена"
            report.status = "resolved"
            report.reviewed_by = actor.id
            report.reviewed_at = datetime.utcnow()
            db.session.commit()
            return True, "Жалоба закрыта"
        return False, "Действие не реализовано"

    if action_id.startswith("ip."):
        if not text:
            return False, "Укажите IP-адрес"
        ip = text.split()[0][:45]
        if action_id == "ip.block":
            minutes = max(1, hours * 60) if hours else 1440
            rep_block(ip, minutes, reason or "Решение администратора", kind="manual")
            try:
                existing = IPBan.query.filter_by(ip_address=ip).first()
                if existing:
                    existing.is_active = True
                    existing.expires_at = datetime.utcnow() + timedelta(minutes=minutes)
                else:
                    db.session.add(IPBan(ip_address=ip, reason=reason[:200],
                                         expires_at=datetime.utcnow() + timedelta(minutes=minutes)))
                db.session.commit()
            except Exception:
                db.session.rollback()
            return True, f"IP {ip} заблокирован на {minutes} мин"
        if action_id == "ip.unblock":
            rep_unblock(ip)
            try:
                row = IPBan.query.filter_by(ip_address=ip).first()
                if row:
                    row.is_active = False
                    db.session.commit()
            except Exception:
                db.session.rollback()
            return True, f"IP {ip} разблокирован"
        return False, "Действие не реализовано"

    if action_id.startswith("security."):
        if action_id == "security.threat_level":
            if value not in THREAT_LEVELS:
                return False, "Уровень: normal, elevated, high или lockdown"
            set_threat_level(value)
            audit("threat_level", "system", None, value)
            return True, f"Уровень угрозы: {value}"
        if action_id == "security.resolve_event":
            event_id = str(data.get("event_id") or "").strip()
            event = db.session.get(SecurityEvent, int(event_id)) if event_id.isdigit() else None
            if not event:
                return False, "Событие не найдено"
            event.resolved = True
            db.session.commit()
            return True, "Событие закрыто"
        return False, "Действие не реализовано"

    if action_id.startswith("system."):
        if action_id == "system.maintenance_on":
            set_setting("maintenance_mode", "1")
            return True, "Режим обслуживания включён"
        if action_id == "system.maintenance_off":
            set_setting("maintenance_mode", "0")
            return True, "Режим обслуживания выключен"
        if action_id == "system.registration_open":
            set_setting("registration_open", "1")
            return True, "Регистрация открыта"
        if action_id == "system.registration_close":
            set_setting("registration_open", "0")
            return True, "Регистрация закрыта"
        if action_id == "system.broadcast":
            if len(text) < 3:
                return False, "Введите текст объявления"
            title = reason or "Объявление"
            db.session.add(Broadcast(title=title[:200], body=text[:4000],
                                     level=value or "info", created_by=actor.id))
            db.session.commit()
            _BCAST["ts"] = 0
            return True, "Объявление опубликовано"
        if action_id == "system.clear_cache":
            _FEATURES["ts"] = 0
            _THREAT["ts"] = 0
            _BCAST["ts"] = 0
            for cache in (globals().get("_flags_cache"),):
                if isinstance(cache, dict):
                    cache["ts"] = 0
            return True, "Кэши сброшены"
        if action_id == "system.vacuum":
            try:
                vacuum_database()
                return True, "База сжата"
            except Exception as exc:
                return False, f"Ошибка VACUUM: {exc}"
        if action_id == "system.backup":
            try:
                path = _backup_database()
                return True, f"Резервная копия: {os.path.basename(path)}"
            except Exception as exc:
                return False, f"Ошибка резервного копирования: {exc}"
        if action_id == "system.rotate_key":
            try:
                _rotate_master_key()
                return True, "Мастер-ключ ротирован. Все challenge-сессии сброшены."
            except Exception as exc:
                return False, f"Ошибка ротации: {exc}"
        if action_id == "system.flag":
            if not text:
                return False, "Укажите ключ флага"
            key = text.split()[0][:60]
            flag = db.session.get(FeatureFlag, key)
            new_value = "1" if str(value).lower() in ("1", "true", "on", "yes", "вкл") else "0"
            if not flag:
                flag = FeatureFlag(key=key, value=new_value, description="Создан вручную")
                db.session.add(flag)
            else:
                flag.value = new_value
            flag.updated_by = actor.id
            db.session.commit()
            _FEATURES["ts"] = 0
            return True, f"Флаг {key} = {new_value}"
        return False, "Действие не реализовано"

    return False, "Действие не найдено"


def _backup_database() -> str:
    import shutil
    database = db.engine.url.database or ""
    if not database or not os.path.exists(database):
        raise RuntimeError("Резервное копирование доступно только для файловой БД")
    backup_dir = os.path.join(os.path.dirname(database), "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    target = os.path.join(backup_dir, f"kildear-{stamp}.db")
    shutil.copy2(database, target)
    return target


def _rotate_master_key() -> None:
    global _MASTER_KEY
    path = _instance_path("master_key")
    new_key = secrets.token_bytes(32)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(new_key.hex())
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    _MASTER_KEY = new_key


# ──────────────────────────────────────────────────────────────────────────────
#  Декораторы доступа
# ──────────────────────────────────────────────────────────────────────────────

def staff_only(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not _is_staff(current_user):
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def developer_only(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if _role_level(current_user) < 3:
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def creator_only(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not getattr(current_user, "is_creator", False):
            abort(403)
        return view(*args, **kwargs)
    return wrapper


def _install_control_routes() -> None:
    """Центр управления, создатель, безопасность, хранилище ключей, боты."""

    @app.route("/control")
    @login_required
    @staff_only
    def pro_control_dashboard():
        since = datetime.utcnow() - timedelta(hours=24)
        stats = {}
        try:
            stats["users"] = User.query.count()
            stats["bots"] = User.query.filter_by(is_bot=True).count()
            stats["frozen"] = User.query.filter_by(is_frozen=True).count()
            stats["banned"] = User.query.filter_by(is_banned=True).count()
            stats["verified"] = User.query.filter_by(is_verified=True).count()
            stats["posts"] = Post.query.count()
            stats["messages"] = Message.query.count()
            stats["reports_pending"] = Report.query.filter_by(status="pending").count()
            stats["appeals_pending"] = Appeal.query.filter_by(status="pending").count()
            stats["events_24h"] = SecurityEvent.query.filter(
                SecurityEvent.created_at >= since).count()
            stats["blocked_ips"] = IPReputation.query.filter(
                IPReputation.blocked_until.isnot(None)).count()
            stats["protected"] = AccountProtection.query.filter_by(enabled=True).count()
            stats["vault"] = KeyVaultEntry.query.filter_by(status="active").count()
            stats["db_bytes"] = db_storage_bytes()
        except Exception as exc:
            logger.warning("control stats: %s", exc)
            db.session.rollback()
        events = (SecurityEvent.query.order_by(SecurityEvent.created_at.desc())
                  .limit(12).all())
        actions = (ModerationAction.query.order_by(ModerationAction.created_at.desc())
                   .limit(10).all())
        appeals = (Appeal.query.order_by(Appeal.created_at.desc()).limit(5).all())
        return render_template("control/dashboard.html", stats=stats, events=events,
                               recent_actions=actions, recent_appeals=appeals,
                               actions=CONTROL_ACTIONS, categories=ACTION_CATEGORIES)

    @app.route("/control/users")
    @login_required
    @staff_only
    def pro_control_users():
        q = (request.args.get("q") or "").strip()
        role = (request.args.get("role") or "").strip()
        state = (request.args.get("state") or "").strip()
        query = User.query
        if q:
            like = f"%{q.lower()}%"
            query = query.filter(or_(func.lower(User.username).like(like),
                                     func.lower(User.display_name).like(like),
                                     func.lower(User.email).like(like)))
        if role == "admin":
            query = query.filter_by(is_admin=True)
        elif role == "developer":
            query = query.filter_by(is_developer=True)
        elif role == "creator":
            query = query.filter_by(is_creator=True)
        elif role == "moderator":
            query = query.filter_by(is_moderator=True)
        elif role == "bot":
            query = query.filter_by(is_bot=True)
        if state == "frozen":
            query = query.filter_by(is_frozen=True)
        elif state == "banned":
            query = query.filter_by(is_banned=True)
        elif state == "protected":
            ids = [row.user_id for row in AccountProtection.query.filter_by(enabled=True).all()]
            query = query.filter(User.id.in_(ids or [-1]))
        users = query.order_by(User.created_at.desc()).limit(60).all()
        return render_template("control/users.html", users=users, q=q, role=role,
                               state=state, actions=CONTROL_ACTIONS,
                               categories=ACTION_CATEGORIES)

    @app.route("/control/user/<int:user_id>")
    @login_required
    @staff_only
    def pro_control_user(user_id):
        user = db.session.get(User, user_id)
        if not user:
            abort(404)
        protection = protection_of(user)
        sanctions = (ModerationAction.query.filter_by(target_user_id=user.id)
                     .order_by(ModerationAction.created_at.desc()).limit(15).all())
        appeals = (Appeal.query.filter_by(user_id=user.id)
                   .order_by(Appeal.created_at.desc()).limit(10).all())
        vault = (KeyVaultEntry.query.filter_by(user_id=user.id)
                 .order_by(KeyVaultEntry.created_at.desc()).limit(10).all())
        logins = (LoginHistory.query.filter_by(user_id=user.id)
                  .order_by(LoginHistory.created_at.desc()).limit(12).all())
        reports_against = (Report.query.filter_by(reported_user_id=user.id)
                           .order_by(Report.created_at.desc()).limit(10).all())
        return render_template("control/user_detail.html", user=user,
                               protection=protection, sanctions=sanctions,
                               appeals=appeals, vault=vault, logins=logins,
                               reports_against=reports_against,
                               actions=CONTROL_ACTIONS, categories=ACTION_CATEGORIES,
                               is_protected=bool(protection and protection.enabled))

    @app.route("/control/action/<action_id>", methods=["POST"])
    @login_required
    @staff_only
    def pro_control_action(action_id):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            data = request.form.to_dict()
        target = None
        raw_target = str(data.get("user_id") or "").strip()
        if raw_target.isdigit():
            target = db.session.get(User, int(raw_target))
        ok, message = run_control_action(current_user, action_id, target, data)
        pro_event("control_action", "info" if ok else "warning",
                  f"{action_id}: {message}", commit=False)
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
        if _wants_json():
            status = 200 if ok else 400
            return jsonify({"ok": ok, "message": message,
                            "action": action_id}), status
        flash(message, "success" if ok else "error")
        return redirect(request.referrer or url_for("pro_control_dashboard"))

    @app.route("/control/user/<int:user_id>/export")
    @login_required
    @staff_only
    def pro_control_export(user_id):
        user = db.session.get(User, user_id)
        if not user:
            abort(404)
        payload = {
            "exported_at": datetime.utcnow().isoformat() + "Z",
            "user": {
                "id": user.id, "username": user.username, "email": user.email,
                "display_name": user.display_name, "bio": user.bio,
                "created_at": str(user.created_at), "is_verified": user.is_verified,
                "is_admin": user.is_admin, "is_developer": user.is_developer,
                "is_creator": bool(user.is_creator), "is_frozen": user.is_frozen,
                "is_banned": user.is_banned, "is_restricted": user.is_restricted,
            },
            "settings": {},
            "logins": [],
            "consents": [],
            "sanctions": [],
        }
        try:
            settings = user.get_settings()
            payload["settings"] = {c.name: getattr(settings, c.name)
                                   for c in settings.__table__.columns
                                   if c.name not in ("id", "user_id")}
        except Exception:
            pass
        for row in LoginHistory.query.filter_by(user_id=user.id).limit(200).all():
            payload["logins"].append({"ip": row.ip_address, "agent": row.user_agent,
                                      "success": row.success, "at": str(row.created_at)})
        for row in ConsentRecord.query.filter_by(user_id=user.id).all():
            payload["consents"].append({"kind": row.kind, "granted": row.granted,
                                        "version": row.version, "at": str(row.created_at)})
        for row in ModerationAction.query.filter_by(target_user_id=user.id).all():
            payload["sanctions"].append({"action": row.action, "reason": row.reason,
                                         "legal_basis": row.legal_basis,
                                         "at": str(row.created_at)})
        response = jsonify(payload)
        response.headers["Content-Disposition"] = (
            f'attachment; filename="kildear-{user.username}-export.json"')
        return response

    @app.route("/control/security")
    @login_required
    @staff_only
    def pro_control_security():
        events = (SecurityEvent.query.order_by(SecurityEvent.created_at.desc())
                  .limit(80).all())
        ips = (IPReputation.query.order_by(IPReputation.score.desc(),
                                           IPReputation.last_seen.desc()).limit(40).all())
        since = datetime.utcnow() - timedelta(hours=24)
        kinds = (db.session.query(SecurityEvent.kind, func.count(SecurityEvent.id))
                 .filter(SecurityEvent.created_at >= since)
                 .group_by(SecurityEvent.kind)
                 .order_by(func.count(SecurityEvent.id).desc()).limit(12).all())
        return render_template("control/security.html", events=events, ips=ips,
                               kinds=kinds, levels=THREAT_LEVELS,
                               actions=CONTROL_ACTIONS, categories=ACTION_CATEGORIES)

    @app.route("/control/appeals")
    @login_required
    @staff_only
    def pro_control_appeals():
        status = (request.args.get("status") or "pending").strip()
        query = Appeal.query
        if status in ("pending", "approved", "rejected"):
            query = query.filter_by(status=status)
        appeals = query.order_by(Appeal.created_at.desc()).limit(60).all()
        return render_template("control/appeals.html", appeals=appeals, status=status)

    @app.route("/control/appeal/<int:appeal_id>", methods=["POST"])
    @login_required
    @staff_only
    def pro_control_appeal_review(appeal_id):
        appeal = db.session.get(Appeal, appeal_id)
        if not appeal:
            abort(404)
        if appeal.status != "pending":
            flash("Апелляция уже рассмотрена.", "info")
            return redirect(url_for("pro_control_appeals"))
        decision = (request.form.get("decision") or "").strip()
        note = (request.form.get("note") or "").strip()[:2000]
        if appeal.user_id == current_user.id:
            flash("Нельзя рассматривать собственную апелляцию.", "error")
            return redirect(url_for("pro_control_appeals"))
        approve = decision == "approve"
        appeal.status = "approved" if approve else "rejected"
        appeal.decision = note or ("Апелляция удовлетворена" if approve else "Апелляция отклонена")
        appeal.reviewed_by = current_user.id
        appeal.reviewed_at = datetime.utcnow()
        target = db.session.get(User, appeal.user_id)
        if approve and target:
            try:
                if target.is_frozen:
                    sanction(current_user, target, "unfreeze", "Апелляция удовлетворена",
                             0, "DSA ст. 20", notify=True)
                if target.is_banned:
                    sanction(current_user, target, "unblock", "Апелляция удовлетворена",
                             0, "DSA ст. 20", notify=True)
                if target.is_restricted:
                    sanction(current_user, target, "unrestrict", "Апелляция удовлетворена",
                             0, "DSA ст. 20", notify=True)
            except Exception:
                db.session.rollback()
        db.session.commit()
        try:
            db.session.add(Notification(
                user_id=appeal.user_id, type="system",
                text=(f"Апелляция #{appeal.id}: "
                      f"{'удовлетворена' if approve else 'отклонена'}. {note}")[:300]))
            db.session.commit()
        except Exception:
            db.session.rollback()
        audit("appeal_review", "appeal", appeal.id, f"{appeal.status}: {note[:150]}")
        flash("Решение по апелляции сохранено.", "success")
        return redirect(url_for("pro_control_appeals"))

    @app.route("/control/vault")
    @login_required
    @staff_only
    def pro_control_vault():
        q = (request.args.get("q") or "").strip()
        query = KeyVaultEntry.query.filter_by(status="active")
        if q:
            user_ids = [u.id for u in User.query.filter(
                func.lower(User.username).like(f"%{q.lower()}%")).limit(50).all()]
            query = query.filter(KeyVaultEntry.user_id.in_(user_ids or [-1]))
        entries = query.order_by(KeyVaultEntry.created_at.desc()).limit(80).all()
        logs = (VaultAccessLog.query.order_by(VaultAccessLog.created_at.desc())
                .limit(30).all())
        summary = {
            "total": KeyVaultEntry.query.filter_by(status="active").count(),
            "escrowed": KeyVaultEntry.query.filter_by(status="active",
                                                      is_escrowed=True).count(),
        }
        return render_template("control/vault.html", entries=entries, logs=logs,
                               q=q, summary=summary,
                               escrow_fingerprint=fingerprint_of(escrow_public_pem() or ""))

    @app.route("/control/vault/<int:entry_id>/reveal", methods=["POST"])
    @login_required
    @creator_only
    def pro_control_vault_reveal(entry_id):
        entry = db.session.get(KeyVaultEntry, entry_id)
        if not entry:
            return jsonify({"ok": False, "error": "Ключ не найден"}), 404
        data = request.get_json(silent=True) or request.form
        reason = str(data.get("reason") or "").strip()
        password = str(data.get("password") or "")
        code = str(data.get("code") or "").strip()
        ip = get_client_ip()

        def _log(success: bool, note: str = ""):
            try:
                db.session.add(VaultAccessLog(
                    entry_id=entry.id, actor_id=current_user.id, action="reveal",
                    reason=(reason or note)[:300], ip=ip[:45], success=success))
                db.session.commit()
            except Exception:
                db.session.rollback()
            pro_event("vault_reveal", "critical" if success else "warning",
                      f"entry={entry.id} {note}", commit=True)

        if len(reason) < 10:
            _log(False, "reason too short")
            return jsonify({"ok": False, "error": "Укажите причину (минимум 10 символов)"}), 400
        if not current_user.check_password(password):
            _log(False, "bad password")
            return jsonify({"ok": False, "error": "Неверный пароль"}), 403
        if current_user.two_factor_enabled:
            if not code or not verify_totp(current_user.two_factor_secret, code):
                _log(False, "bad totp")
                return jsonify({"ok": False, "error": "Неверный код 2FA"}), 403
        if not entry.escrow_blob:
            _log(False, "no escrow")
            return jsonify({"ok": False,
                            "error": "Пользователь не дал согласия на восстановление ключа"}), 409
        plaintext = escrow_decrypt(entry.escrow_blob)
        if not plaintext:
            _log(False, "decrypt failed")
            return jsonify({"ok": False, "error": "Не удалось расшифровать escrow"}), 500
        _log(True, "revealed")
        audit("vault_reveal", "vault", entry.id, reason[:200])
        return jsonify({"ok": True, "private_key": plaintext,
                        "fingerprint": entry.fingerprint,
                        "warning": "Доступ зафиксирован в журнале. Не копируйте ключ без "
                                   "согласия пользователя."})

    @app.route("/control/vault/<int:entry_id>/revoke", methods=["POST"])
    @login_required
    @creator_only
    def pro_control_vault_revoke(entry_id):
        entry = db.session.get(KeyVaultEntry, entry_id)
        if not entry:
            abort(404)
        entry.status = "revoked"
        db.session.commit()
        try:
            db.session.add(VaultAccessLog(entry_id=entry.id, actor_id=current_user.id,
                                          action="revoke", reason="Отозван создателем",
                                          ip=get_client_ip()[:45], success=True))
            db.session.commit()
        except Exception:
            db.session.rollback()
        flash("Ключ отозван. Пользователю нужно создать новый.", "success")
        return redirect(url_for("pro_control_vault"))

    @app.route("/control/protection")
    @login_required
    @developer_only
    def pro_control_protection():
        rows = (AccountProtection.query.filter_by(enabled=True)
                .order_by(AccountProtection.updated_at.desc()).limit(60).all())
        candidates = (User.query.filter(User.is_bot == False)  # noqa: E712
                      .order_by(User.created_at.desc()).limit(20).all())
        return render_template("control/protection.html", rows=rows,
                               candidates=candidates,
                               actions=CONTROL_ACTIONS)

    @app.route("/control/system")
    @login_required
    @staff_only
    def pro_control_system():
        flags = FeatureFlag.query.order_by(FeatureFlag.key).all()
        broadcasts = (Broadcast.query.order_by(Broadcast.created_at.desc())
                      .limit(20).all())
        acceptance = {}
        try:
            rows = (db.session.query(LegalAcceptance.document, func.count(LegalAcceptance.id))
                    .group_by(LegalAcceptance.document).all())
            acceptance = dict(rows)
        except Exception:
            db.session.rollback()
        return render_template("control/system.html", flags=flags,
                               broadcasts=broadcasts, acceptance=acceptance,
                               actions=CONTROL_ACTIONS, categories=ACTION_CATEGORIES,
                               threat=threat_level(), levels=THREAT_LEVELS)

    @app.route("/creator")
    @login_required
    @creator_only
    def pro_creator_dashboard():
        info = {
            "python": f"{os.sys.version_info.major}.{os.sys.version_info.minor}."
                      f"{os.sys.version_info.micro}",
            "platform": os.sys.platform,
            "database": "SQLite" if (db.engine.url.drivername or "").startswith("sqlite")
                        else "PostgreSQL",
            "db_bytes": db_storage_bytes(),
            "master_fingerprint": fingerprint_of(master_key().hex()),
            "escrow_fingerprint": fingerprint_of(escrow_public_pem() or ""),
            "vault_total": KeyVaultEntry.query.filter_by(status="active").count(),
            "vault_escrowed": KeyVaultEntry.query.filter_by(status="active",
                                                            is_escrowed=True).count(),
            "protected": AccountProtection.query.filter_by(enabled=True).count(),
            "threat": threat_level(),
            "compliance": COMPLIANCE_VERSION,
        }
        staff = (User.query.filter(or_(User.is_admin == True,  # noqa: E712
                                       User.is_developer == True,  # noqa: E712
                                       User.is_creator == True)).limit(50).all())  # noqa: E712
        audit_rows = (AuditLog.query.order_by(AuditLog.created_at.desc())
                      .limit(25).all())
        key_logs = (VaultAccessLog.query.order_by(VaultAccessLog.created_at.desc())
                    .limit(15).all())
        return render_template("creator/dashboard.html", info=info, staff=staff,
                               audit_rows=audit_rows, key_logs=key_logs)

    # ── Боты: каталог, аналитика, палитра команд ─────────────────────────
    @app.route("/bots/explore")
    @login_required
    def pro_bots_explore():
        q = (request.args.get("q") or "").strip()
        query = User.query.filter(User.is_bot == True, User.bot_enabled == True)  # noqa: E712
        if q:
            like = f"%{q.lower()}%"
            query = query.filter(or_(func.lower(User.username).like(like),
                                     func.lower(User.display_name).like(like),
                                     func.lower(User.bio).like(like)))
        bots = query.order_by(User.is_verified.desc(), User.created_at.desc()).limit(48).all()
        return render_template("bots/explore.html", bots=bots, q=q)

    @app.route("/bots/<int:bot_id>/analytics")
    @login_required
    def pro_bot_analytics(bot_id):
        bot = db.session.get(User, bot_id)
        if not bot or not bot.is_bot:
            abort(404)
        if bot.bot_owner_id != current_user.id and not _is_staff(current_user):
            abort(403)
        since = datetime.utcnow() - timedelta(days=30)
        rows = (db.session.query(BotStat.command, func.count(BotStat.id))
                .filter(BotStat.bot_id == bot.id, BotStat.created_at >= since)
                .group_by(BotStat.command)
                .order_by(func.count(BotStat.id).desc()).limit(25).all())
        users = (db.session.query(func.count(func.distinct(BotStat.user_id)))
                 .filter(BotStat.bot_id == bot.id, BotStat.created_at >= since).scalar() or 0)
        total = (db.session.query(func.count(BotStat.id))
                 .filter(BotStat.bot_id == bot.id, BotStat.created_at >= since).scalar() or 0)
        return render_template("bots/analytics.html", bot=bot, rows=rows,
                               total=total, users=users, commands=bot_commands_list(bot))

    @app.route("/api/bot/commands/<username>")
    @login_required
    def pro_bot_commands_api(username):
        bot = User.query.filter(func.lower(User.username) == username.lower().lstrip("@"),
                                User.is_bot == True).first()  # noqa: E712
        if not bot:
            return jsonify({"ok": False, "error": "Бот не найден"}), 404
        return jsonify({"ok": True, "bot": bot_public(bot),
                        "commands": bot_commands_list(bot)})

    @app.route("/api/bot/command", methods=["POST"])
    @login_required
    @limiter.limit("120 per hour")
    def pro_bot_command_used():
        data = request.get_json(silent=True) or {}
        username = str(data.get("username") or "").lstrip("@")
        command = re.sub(r"[^a-zA-Z0-9_/]", "", str(data.get("command") or ""))[:60]
        bot = User.query.filter(func.lower(User.username) == username.lower(),
                                User.is_bot == True).first()  # noqa: E712
        if not bot or not command:
            return jsonify({"ok": False, "error": "Некорректный запрос"}), 400
        db.session.add(BotStat(bot_id=bot.id, user_id=current_user.id,
                               kind="command", command=command))
        db.session.commit()
        try:
            bot_deliver_update(bot, {
                "update_id": int(time.time() * 1000),
                "type": "command",
                "command": command,
                "text": command,
                "from": {"id": current_user.id, "username": current_user.username,
                         "display_name": current_user.display_name or current_user.username},
                "chat_id": bot.id,
            })
        except Exception as exc:
            logger.debug("bot_deliver_update: %s", exc)
        return jsonify({"ok": True})

    # ── Bot API 2.0 ──────────────────────────────────────────────────────
    @app.route("/api/bot/getMe")
    def pro_bot_api_get_me():
        bot = bot_auth_bot()
        if not bot:
            return jsonify({"ok": False, "error": "Неверный токен бота"}), 401
        return jsonify({"ok": True, "result": bot_public(bot)})

    @app.route("/api/bot/setMyCommands", methods=["POST"])
    def pro_bot_api_set_commands():
        bot = bot_auth_bot()
        if not bot:
            return jsonify({"ok": False, "error": "Неверный токен бота"}), 401
        data = request.get_json(silent=True) or {}
        commands = data.get("commands") or []
        if not isinstance(commands, list):
            return jsonify({"ok": False, "error": "commands должен быть списком"}), 400
        clean = []
        for item in commands[:30]:
            cmd = re.sub(r"[^a-zA-Z0-9_]", "", str(item.get("command", "")))[:30]
            if cmd:
                clean.append({"command": cmd,
                              "description": str(item.get("description", ""))[:80]})
        bot.bot_commands = json.dumps(clean, ensure_ascii=False)
        db.session.commit()
        return jsonify({"ok": True, "result": True, "commands": clean})

    @app.route("/api/bot/deleteWebhook", methods=["POST"])
    def pro_bot_api_delete_webhook():
        bot = bot_auth_bot()
        if not bot:
            return jsonify({"ok": False, "error": "Неверный токен бота"}), 401
        bot.bot_webhook_url = ""
        db.session.commit()
        return jsonify({"ok": True, "result": True})

    @app.route("/api/bot/getWebhookInfo")
    def pro_bot_api_webhook_info():
        bot = bot_auth_bot()
        if not bot:
            return jsonify({"ok": False, "error": "Неверный токен бота"}), 401
        pending = BotUpdate.query.filter_by(bot_id=bot.id, is_delivered=False).count()
        return jsonify({"ok": True, "result": {
            "url": bot.bot_webhook_url or "",
            "has_custom_certificate": False,
            "pending_update_count": pending,
            "max_connections": 40,
        }})

    @app.route("/api/bot/sendChatAction", methods=["POST"])
    def pro_bot_api_chat_action():
        bot = bot_auth_bot()
        if not bot:
            return jsonify({"ok": False, "error": "Неверный токен бота"}), 401
        data = request.get_json(silent=True) or {}
        chat_id = data.get("chat_id")
        action = str(data.get("action") or "typing")[:20]
        if not chat_id:
            return jsonify({"ok": False, "error": "Нужен chat_id"}), 400
        try:
            socketio.emit("typing", {"username": bot.username, "is_bot": True,
                                     "action": action}, room=f"user_{int(chat_id)}")
        except Exception:
            pass
        return jsonify({"ok": True, "result": True})

    @app.route("/i18n/set/<lang>")
    def pro_i18n_set(lang):
        code = (lang or "").lower()
        if code not in TRANSLATIONS:
            code = DEFAULT_LANGUAGE
        session["language"] = code
        if current_user.is_authenticated:
            try:
                settings = current_user.get_settings()
                settings.language = code
                db.session.commit()
            except Exception:
                db.session.rollback()
        target = request.args.get("next") or url_for("index")
        if not is_safe_url(target):
            target = url_for("index")
        response = redirect(target)
        response.set_cookie("kd_lang", code, max_age=365 * 24 * 3600, samesite="Lax")
        return response

    @app.route("/security")
    @login_required
    @staff_only
    def pro_security_redirect():
        return redirect(url_for("pro_control_security"))


# ──────────────────────────────────────────────────────────────────────────────
#  Маршруты подтверждения e-mail
# ──────────────────────────────────────────────────────────────────────────────

def _install_password_reset_routes() -> None:
    """Восстановление пароля: запрос ссылки и установка нового пароля."""

    def reset_page(template: str, **kwargs):
        response = make_response(render_template(template, **kwargs))
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.route("/forgot-password", methods=["GET", "POST"])
    @limiter.limit("5 per minute", methods=["POST"])
    def pro_forgot_password():
        if current_user.is_authenticated:
            return redirect(url_for("index"))
        sent = False
        if request.method == "POST":
            email = (request.form.get("email") or "").strip().lower()
            if not email or "@" not in email or len(email) > 120:
                flash("Укажите корректный e-mail.", "error")
            else:
                user = User.query.filter(
                    func.lower(User.email) == email,
                    ~User.is_bot.is_(True),
                ).first()
                if user:
                    issue_password_reset(user)
                sent = True
        dev_link = None if is_production else session.get("_dev_reset_link")
        return render_template("auth/forgot_password.html", sent=sent,
                               dev_link=dev_link)

    @app.route("/reset-password/<token>", methods=["GET", "POST"])
    @limiter.limit("10 per minute", methods=["POST"])
    def pro_reset_password(token):
        status, user, record = consume_password_reset(token)
        if status != "ok":
            return reset_page("auth/reset_invalid.html", status=status), 400
        if request.method == "POST":
            password = request.form.get("password") or ""
            confirm = request.form.get("confirm") or ""
            if not safe_validate_password(password):
                flash("Пароль должен содержать от 8 до 128 символов.", "error")
            elif password != confirm:
                flash("Пароли не совпадают.", "error")
            else:
                if apply_password_reset(user, record, password):
                    session.pop("_dev_reset_link", None)
                    flash("Пароль изменён. Войдите с новым паролем.", "success")
                    return redirect(url_for("login"))
                flash("Не удалось сохранить пароль. Запросите ссылку ещё раз.", "error")
        return reset_page("auth/reset_password.html", token=token)


def _install_email_routes() -> None:

    @app.route("/verify-email/sent")
    def pro_verify_sent():
        email = (request.args.get("email") or "").strip().lower()[:120]
        dev_link = ""
        if not is_production and not mailer.smtp_configured():
            dev_link = session.get("_dev_verify_link", "")
            if email and session.get("_dev_verify_email") != email:
                dev_link = ""
        return render_template("auth/verify_sent.html", email=email, dev_link=dev_link,
                               smtp_ready=mailer.smtp_configured(),
                               required=verification_required())

    @app.route("/verify-email/<token>")
    def pro_verify_confirm(token):
        status, user = consume_verification(token)
        if status == "ok" and user:
            session.pop("_dev_verify_link", None)
            session.pop("_dev_verify_email", None)
            if not current_user.is_authenticated:
                login_user(user, remember=True)
                session["_epoch"] = getattr(user, "session_epoch", 1) or 1
            flash("E-mail подтверждён. Добро пожаловать в Kildear!", "success")
            return redirect(url_for("index"))
        code = 200 if status == "ok" else 400
        return render_template("auth/verify_result.html", status=status,
                               email=getattr(user, "email", "") or ""), code

    @app.route("/verify-email/resend", methods=["POST"])
    @limiter.limit("6 per hour")
    def pro_verify_resend():
        email = (request.form.get("email") or "").strip().lower()[:120]
        new_email = (request.form.get("new_email") or "").strip().lower()[:120]
        password = request.form.get("password") or ""
        target = new_email or email

        user = User.query.filter(func.lower(User.email) == email).first() if email else None

        if user and new_email:
            if not password or not user.check_password(password):
                flash("Неверный пароль — смена адреса отменена.", "error")
                return redirect(url_for("pro_verify_sent", email=email))
            if not safe_validate_email(new_email):
                flash("Некорректный формат e-mail.", "error")
                return redirect(url_for("pro_verify_sent", email=email))
            taken = User.query.filter(func.lower(User.email) == new_email,
                                      User.id != user.id).first()
            if taken:
                flash("Этот e-mail уже используется другим аккаунтом.", "error")
                return redirect(url_for("pro_verify_sent", email=email))
            user.email = new_email
            user.email_verified = False
            db.session.commit()
            audit("email_change", "user", user.id, new_email)
        elif user and email_is_verified(user):
            flash("Этот адрес уже подтверждён — можно входить.", "info")
            if current_user.is_authenticated:
                return redirect(url_for("pro_settings_email"))
            return redirect(url_for("login"))

        if user and not email_is_verified(user):
            issue_verification(user, target)
        flash("Если адрес зарегистрирован, письмо отправлено. Проверьте «Входящие» "
              "и папку «Спам».", "success")
        return redirect(url_for("pro_verify_sent", email=target))

    @app.route("/settings/email", methods=["GET", "POST"])
    @login_required
    def pro_settings_email():
        if request.method == "POST":
            new_email = (request.form.get("new_email") or "").strip().lower()[:120]
            password = request.form.get("password") or ""
            if not current_user.check_password(password):
                flash("Неверный пароль.", "error")
                return redirect(url_for("pro_settings_email"))
            if not safe_validate_email(new_email):
                flash("Некорректный формат e-mail.", "error")
                return redirect(url_for("pro_settings_email"))
            if new_email == (current_user.email or "").lower():
                flash("Это уже ваш текущий адрес.", "info")
                return redirect(url_for("pro_settings_email"))
            taken = User.query.filter(func.lower(User.email) == new_email,
                                      User.id != current_user.id).first()
            if taken:
                flash("Этот e-mail уже используется.", "error")
                return redirect(url_for("pro_settings_email"))
            current_user.email = new_email
            current_user.email_verified = False
            db.session.commit()
            audit("email_change", "user", current_user.id, new_email)
            issue_verification(current_user, new_email)
            flash("Адрес изменён. Подтвердите его по ссылке из письма.", "success")
            return redirect(url_for("pro_verify_sent", email=new_email))
        return render_template("settings/email.html",
                               required=verification_required(),
                               smtp_ready=mailer.smtp_configured(),
                               mail_stats=mailer.stats(),
                               verified=email_is_verified(current_user),
                               pending=(EmailVerification.query
                                        .filter_by(user_id=current_user.id, used_at=None)
                                        .order_by(EmailVerification.created_at.desc())
                                        .first()))

    # ── SMTP: настройка из Центра управления ──────────────────────────────
    @app.route("/control/mail", methods=["GET", "POST"])
    @login_required
    @staff_only
    def pro_control_mail():
        if request.method == "POST":
            current = load_smtp_config()
            for key in SMTP_KEYS:
                if key == "MAIL_PASSWORD":
                    new_password = (request.form.get("MAIL_PASSWORD") or "").strip()
                    if new_password:
                        current["MAIL_PASSWORD"] = new_password
                    elif request.form.get("clear_password"):
                        current.pop("MAIL_PASSWORD", None)
                    continue
                if key in ("MAIL_USE_SSL", "MAIL_USE_TLS"):
                    current[key] = "1" if request.form.get(key) else "0"
                    continue
                value = (request.form.get(key) or "").strip()
                if value:
                    current[key] = value
                else:
                    current.pop(key, None)
            if not current.get("MAIL_DEFAULT_SENDER") and current.get("MAIL_USERNAME"):
                current["MAIL_DEFAULT_SENDER"] = f"Kildear <{current['MAIL_USERNAME']}>"
            save_smtp_config(current)
            apply_smtp_config()
            audit("smtp_settings", "system", None, current.get("MAIL_SERVER", ""))
            flash("Настройки почты сохранены. Отправьте тестовое письмо.", "success")
            return redirect(url_for("pro_control_mail"))
        return render_template("control/mail.html", cfg=smtp_public_config(),
                               stats=mailer.stats(),
                               overrides=bool(load_smtp_config()))

    @app.route("/control/mail/test", methods=["POST"])
    @login_required
    @staff_only
    @limiter.limit("10 per hour")
    def pro_control_mail_test():
        recipient = (request.form.get("to") or current_user.email or "").strip()
        if not recipient or "@" not in recipient:
            flash("Укажите корректный адрес для теста.", "error")
            return redirect(url_for("pro_control_mail"))
        html = ("<p>Это тестовое письмо от Kildear.</p>"
                "<p>Если вы его видите — SMTP настроен правильно, и коды "
                "подтверждения будут доходить.</p>")
        ok = mailer.send(recipient, "Kildear: проверка SMTP", html,
                         "Это тестовое письмо от Kildear. SMTP настроен правильно.",
                         meta={"kind": "smtp-test"}, sync=True)
        if ok:
            flash(f"Письмо отправлено на {recipient}. Проверьте «Входящие» и «Спам».",
                  "success")
        else:
            error = mailer.stats().get("last_error") or "неизвестная ошибка"
            flash(f"SMTP не принял письмо: {error}", "error")
        return redirect(url_for("pro_control_mail"))

    @app.route("/control/mail/reset", methods=["POST"])
    @login_required
    @staff_only
    def pro_control_mail_reset():
        set_setting(SMTP_SETTING_KEY, "")
        apply_smtp_config()
        audit("smtp_settings_reset", "system", None, "")
        flash("Настройки SMTP из базы удалены — используются значения из .env.", "info")
        return redirect(url_for("pro_control_mail"))


# <<<KILDEAR_PRO_CHUNK_7>>>

