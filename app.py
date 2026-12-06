"""
Kildear Social Network — Полная версия с исправленным мессенджером
Добавлены: ответ на сообщение, редактирование, удаление, пересылка, эмодзи
А также: система жалоб, модераторский интерфейс, IP-блокировка, фильтр спама,
премодерация для новых пользователей, упоминания, кнопки "Поделиться".
ДОБАВЛЕНО: СКВОЗНОЕ ШИФРОВАНИЕ СООБЩЕНИЙ (RSA+AES) С ИСПОЛЬЗОВАНИЕМ FORGE.JS
ДОБАВЛЕНО: ОТПРАВКА ФОТОГРАФИЙ В МЕССЕНДЖЕРЕ, ГРУППАХ И КАНАЛАХ С АВТОМАТИЧЕСКИМ СЖАТИЕМ
"""

import os
import re
import time
import uuid
import base64
import gzip
import logging
import platform
import json
import secrets
import string
import hashlib
import hmac
import io
import html as html_lib
import threading
from io import BytesIO
from datetime import datetime, timedelta, timezone
from collections import defaultdict
from functools import wraps
from urllib.parse import urlparse, urljoin
from typing import Optional, Dict, Any, List

import requests
from flask import (Flask, render_template, request, redirect, url_for,
                   flash, jsonify, abort, session, send_from_directory,
                   make_response, Response, send_file)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (LoginManager, UserMixin, login_user, logout_user,
                         login_required, current_user)
from flask_wtf.csrf import CSRFProtect, generate_csrf
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_socketio import SocketIO, emit, join_room, leave_room
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.datastructures import FileStorage
from sqlalchemy import or_, func, and_, text
from PIL import Image
import qrcode
from authlib.integrations.flask_client import OAuth
from markupsafe import escape


# ================================================================
# ДОБАВЛЕНЫ ФУНКЦИИ ДЛЯ СЖАТИЯ ИЗОБРАЖЕНИЙ
# ================================================================

def compress_image(image_data: bytes, max_size_mb: float = 1.0, quality: int = 75, max_dimension: int = 1920) -> bytes:
    """
    Сжимает изображение до указанного размера и разрешения

    Args:
        image_data: исходные данные изображения
        max_size_mb: максимальный размер файла в МБ (по умолчанию 1 МБ)
        quality: качество сжатия JPEG (0-100)
        max_dimension: максимальный размер стороны в пикселях

    Returns:
        bytes: сжатые данные изображения
    """
    if not image_data:
        return image_data

    try:
        img = Image.open(io.BytesIO(image_data))

        # Конвертируем в RGB если нужно
        if img.mode in ('RGBA', 'LA', 'P'):
            img = img.convert('RGB')

        # Изменяем размер если изображение слишком большое
        width, height = img.size
        if max(width, height) > max_dimension:
            ratio = max_dimension / max(width, height)
            new_width = int(width * ratio)
            new_height = int(height * ratio)
            img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)

        # Сжимаем с постепенным уменьшением качества
        output = io.BytesIO()
        current_quality = quality
        target_size = max_size_mb * 1024 * 1024

        while current_quality > 10:
            output.seek(0)
            output.truncate()
            img.save(output, format='JPEG', quality=current_quality, optimize=True, progressive=True)
            size = output.tell()
            if size <= target_size:
                break
            current_quality -= 5

        return output.getvalue()

    except Exception as e:
        logger.error(f"Error compressing image: {e}")
        return image_data


def compress_and_save_image(file, subfolder: str, max_size_mb: float = 1.0) -> Optional[str]:
    """
    Сжимает и сохраняет изображение

    Args:
        file: файл изображения
        subfolder: подпапка для сохранения
        max_size_mb: максимальный размер файла в МБ

    Returns:
        str: URL сохраненного файла или None
    """
    if not file or not file.filename:
        return None

    try:
        safe_filename = sanitize_filename(file.filename)
        if not safe_filename:
            return None

        ext = safe_filename.rsplit('.', 1)[1].lower() if '.' in safe_filename else ''
        if ext not in ALLOWED_IMAGE:
            return None

        file.seek(0)
        image_data = file.read()

        # Сжимаем изображение
        compressed_data = compress_image(image_data, max_size_mb)

        new_filename = f"{uuid.uuid4().hex}.jpg"  # Всегда сохраняем как JPEG
        try:
            upload_path = safe_path_join(app.config['UPLOAD_FOLDER'], subfolder)
        except ValueError:
            return None

        os.makedirs(upload_path, exist_ok=True)
        file_path = os.path.join(upload_path, new_filename)

        with open(file_path, 'wb') as f:
            f.write(compressed_data)

        if is_render:
            return f"/uploads/{subfolder}/{new_filename}"
        else:
            return f"/static/uploads/{subfolder}/{new_filename}"

    except Exception as e:
        logger.error(f"Error compressing and saving image: {e}")
        return None


# Настройка логирования
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)
_START_TIME = time.time()


def _load_dotenv(path: Optional[str] = None) -> None:
    """Минимальный загрузчик .env (без python-dotenv).

    Читает KEY=VALUE, игнорирует комментарии, не перезаписывает уже заданные
    переменные окружения. Нужен, чтобы MAIL_*, SECRET_KEY и OAuth-ключи
    подхватывались из .env так, как обещает README.
    """
    path = path or os.path.join(os.path.abspath(os.path.dirname(__file__)), ".env")
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                if key.startswith("export "):
                    key = key[7:].strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                if key and key not in os.environ:
                    os.environ[key] = value
        logger.info("Загружены переменные из .env")
    except OSError as exc:
        logger.warning("Не удалось прочитать .env: %s", exc)


_load_dotenv()


# ──────────────────────────────────────────────────────────────────────────────
#  App Configuration
# ──────────────────────────────────────────────────────────────────────────────
app = Flask(__name__)

# Статику браузер держит неделю — меньше запросов и мгновенные переходы.
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 604800

# Определяем окружение
is_production = os.environ.get('FLASK_ENV', '').lower() == 'production'
is_render = os.environ.get('RENDER', '').lower() in ('1', 'true', 'yes')
is_windows = platform.system() == 'Windows'

# Определяем базовую директорию
basedir = os.path.abspath(os.path.dirname(__file__))
instance_dir = os.path.join(basedir, 'instance')
os.makedirs(instance_dir, exist_ok=True)


def _load_or_create_secret_key() -> str:
    """Стабильный SECRET_KEY: из окружения либо из instance/secret_key.

    Раньше ключ генерировался заново при каждом старте, из-за чего все сессии,
    CSRF-токены и «запомнить меня» ломались после перезапуска.
    """
    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key:
        return env_key
    key_path = os.path.join(instance_dir, "secret_key")
    try:
        if os.path.exists(key_path):
            with open(key_path, "r", encoding="utf-8") as fh:
                key = fh.read().strip()
            if len(key) >= 32:
                return key
        key = secrets.token_hex(32)
        with open(key_path, "w", encoding="utf-8") as fh:
            fh.write(key)
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        logger.warning("SECRET_KEY не задан — сгенерирован и сохранён в instance/secret_key")
        return key
    except OSError as exc:  # read-only FS (например, контейнер)
        logger.warning("Не удалось сохранить SECRET_KEY (%s), использую временный ключ", exc)
        return os.environ.get("SECRET_KEY") or secrets.token_hex(32)


# Настройка базы данных: PostgreSQL при наличии DATABASE_URL, иначе локальный SQLite.
# Это позволяет запустить проект «из коробки» без установки PostgreSQL.
database_url = os.environ.get('DATABASE_URL', '').strip()
if database_url:
    if database_url.startswith('postgres://'):
        database_url = database_url.replace('postgres://', 'postgresql://', 1)
    if database_url.startswith('postgresql'):
        # Render/Heroku требуют SSL; локальный Postgres обычно нет.
        if 'sslmode=' not in database_url:
            sep = '&' if '?' in database_url else '?'
            database_url = database_url + sep + 'sslmode=require'
    SQLALCHEMY_DATABASE_URI = database_url
else:
    SQLALCHEMY_DATABASE_URI = 'sqlite:///' + os.path.join(instance_dir, 'kildear.db').replace('\\', '/')
    logger.info("DATABASE_URL не задан — используется локальный SQLite: instance/kildear.db")

# Настройки для загрузки файлов
if is_render:
    UPLOAD_FOLDER = '/tmp/uploads'
else:
    UPLOAD_FOLDER = os.path.join(basedir, 'static', 'uploads')

UPLOAD_SUBFOLDERS = ['images', 'videos', 'chat_images', 'custom_avatars', 'custom_covers', 'group_images',
                     'channel_images']

ALLOWED_IMAGE = {"png", "jpg", "jpeg", "gif", "webp"}
ALLOWED_VIDEO = {"mp4", "webm", "mov", "avi", "mkv"}
ALLOWED_AUDIO = {"mp3", "wav", "ogg", "m4a"}

# OAuth Configuration (секреты только из переменных окружения — в коде их быть не должно)
GOOGLE_CLIENT_ID = os.environ.get('GOOGLE_CLIENT_ID', '')
GOOGLE_CLIENT_SECRET = os.environ.get('GOOGLE_CLIENT_SECRET', '')
YANDEX_CLIENT_ID = os.environ.get('YANDEX_CLIENT_ID', '')
YANDEX_CLIENT_SECRET = os.environ.get('YANDEX_CLIENT_SECRET', '')
VK_CLIENT_ID = os.environ.get('VK_CLIENT_ID', '')
VK_CLIENT_SECRET = os.environ.get('VK_CLIENT_SECRET', '')

# Base URL for OAuth redirects
BASE_URL = os.environ.get('BASE_URL', 'https://kildear.ru' if is_render else 'http://localhost:5000')

# Preset avatars for users (1-10)
PRESET_AVATARS: Dict[int, str] = {
    1: '/static/avatars/preset/1av.png',
    2: '/static/avatars/preset/2av.png',
    3: '/static/avatars/preset/3av.png',
    4: '/static/avatars/preset/4av.png',
    5: '/static/avatars/preset/5av.png',
    6: '/static/avatars/preset/6av.png',
    7: '/static/avatars/preset/7av.png',
    8: '/static/avatars/preset/8av.png',
    9: '/static/avatars/preset/9av.png',
    10: '/static/avatars/preset/10av.png',
}

# Preset covers for users (1-5)
PRESET_COVERS: Dict[int, str] = {
    1: '/static/covers/preset/1cover.jpg',
    2: '/static/covers/preset/2cover.jpg',
    3: '/static/covers/preset/3cover.jpg',
    4: '/static/covers/preset/4cover.jpg',
    5: '/static/covers/preset/5cover.jpg',
}

# Preset avatars for groups
PRESET_GROUP_AVATARS: Dict[int, str] = {
    1: '/static/group_avatars/preset/1.png',
    2: '/static/group_avatars/preset/2.png',
    3: '/static/group_avatars/preset/3.png',
    4: '/static/group_avatars/preset/4.png',
    5: '/static/group_avatars/preset/5.png',
    6: '/static/group_avatars/preset/6.png',
    7: '/static/group_avatars/preset/7.png',
    8: '/static/group_avatars/preset/8.png',
}

# Preset avatars for channels
PRESET_CHANNEL_AVATARS: Dict[int, str] = {
    1: '/static/channel_avatars/preset/1.png',
    2: '/static/channel_avatars/preset/2.png',
    3: '/static/channel_avatars/preset/3.png',
    4: '/static/channel_avatars/preset/4.png',
    5: '/static/channel_avatars/preset/5.png',
    6: '/static/channel_avatars/preset/6.png',
}

app.config.update(
    SECRET_KEY=_load_or_create_secret_key(),
    SQLALCHEMY_DATABASE_URI=SQLALCHEMY_DATABASE_URI,
    SQLALCHEMY_TRACK_MODIFICATIONS=False,
    SQLALCHEMY_ENGINE_OPTIONS={
        "pool_pre_ping": True,
        "pool_recycle": 300,
    } if is_render and SQLALCHEMY_DATABASE_URI.startswith('postgresql') else {},
    MAX_CONTENT_LENGTH=int(os.environ.get("MAX_CONTENT_LENGTH", 2 * 1024 * 1024)),
    UPLOAD_FOLDER=UPLOAD_FOLDER,
    WTF_CSRF_TIME_LIMIT=3600,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=is_production,
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    REMEMBER_COOKIE_DURATION=timedelta(days=14),
    REMEMBER_COOKIE_HTTPONLY=True,
    REMEMBER_COOKIE_SECURE=is_production,
    SESSION_REFRESH_EACH_REQUEST=True,
)

# ── Режим хранения ───────────────────────────────────────────────────────────
# По умолчанию храним только текст: фото/видео/ГС/кружки отключены,
# чтобы уложиться в лимит диска (например, 1 ГБ).
STORAGE_MODE = os.environ.get("STORAGE_MODE", "messages").lower()
ALLOW_MEDIA = STORAGE_MODE == "full"
ALLOW_AVATARS = os.environ.get("ALLOW_AVATARS", "1") == "1"
DB_QUOTA_MB = int(os.environ.get("DB_QUOTA_MB", "900"))
MESSAGE_RETENTION_DAYS = int(os.environ.get("MESSAGE_RETENTION_DAYS", "0"))

# За обратным прокси (Render, nginx) нужно доверять X-Forwarded-*,
# иначе request.scheme/host и IP клиента будут неверными.
if os.environ.get('TRUST_PROXY', '1' if is_render else '0') in ('1', 'true', 'yes'):
    try:
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1)
    except Exception as exc:  # pragma: no cover
        logger.warning("ProxyFix не применён: %s", exc)

db = SQLAlchemy(app)
csrf = CSRFProtect(app)
login_mgr = LoginManager(app)
login_mgr.login_view = "login"
login_mgr.login_message = "Пожалуйста, войдите для доступа к этой странице."
login_mgr.login_message_category = "info"
login_mgr.session_protection = "strong"

# Rate limiting
limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    default_limits=["200 per minute", "2000 per hour"],
    storage_uri="memory://" if is_render else "memory://",
)

# Socket.IO
if is_render:
    async_mode = 'eventlet'
elif is_windows:
    async_mode = 'threading'
else:
    async_mode = 'eventlet'

socketio = SocketIO(
    app,
    cors_allowed_origins="*",
    async_mode=async_mode,
    logger=not is_production,
    engineio_logger=False,
    ping_timeout=60,
    ping_interval=25,
    max_http_buffer_size=int(10 * 1024 * 1024),
)

# OAuth Setup
oauth = OAuth(app)

# Google OAuth
if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
    oauth.register(
        name='google',
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
        client_kwargs={
            'scope': 'openid email profile'
        }
    )

# Yandex OAuth
if YANDEX_CLIENT_ID and YANDEX_CLIENT_SECRET:
    oauth.register(
        name='yandex',
        client_id=YANDEX_CLIENT_ID,
        client_secret=YANDEX_CLIENT_SECRET,
        access_token_url='https://oauth.yandex.ru/token',
        authorize_url='https://oauth.yandex.ru/authorize',
        api_base_url='https://login.yandex.ru/',
        client_kwargs={
            'scope': 'login:email login:avatar login:info',
        }
    )


# ──────────────────────────────────────────────────────────────────────────────
#  БЕЗОПАСНЫЕ ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ
# ──────────────────────────────────────────────────────────────────────────────

def escape_html(text: Any) -> str:
    """Нормализует пользовательский текст ПЕРЕД сохранением в БД.

    Исторически функция экранировала HTML прямо при записи. Из-за этого текст
    попадал в шаблоны уже экранированным и отображался как «&lt;b&gt;» (двойное
    экранирование). Современный подход: хранить сырой текст, а экранировать его
    на выводе — Jinja делает это автоматически, JS-шаблоны используют escapeHtml().

    Здесь остаётся только очистка управляющих символов, чтобы не ломать БД/JSON.
    """
    if text is None:
        return ""
    value = str(text)
    # Убираем управляющие символы (кроме \n, \r, \t)
    return "".join(ch for ch in value if ch >= " " or ch in "\n\r\t")


def html_escape(text: Any) -> str:
    """Явное экранирование HTML — только для мест, где вывод не проходит автоэскейп."""
    if text is None:
        return ""
    return str(escape(str(text)))


def safe_path_join(base_dir: str, *paths: str) -> str:
    """Безопасное объединение путей с защитой от path traversal"""
    cleaned_paths = []
    for path in paths:
        if not path:
            continue
        clean_path = os.path.basename(str(path))
        if clean_path in ('', '.', '..'):
            raise ValueError("Invalid path component")
        cleaned_paths.append(clean_path)

    full_path = os.path.join(base_dir, *cleaned_paths)
    real_base = os.path.realpath(base_dir)
    real_path = os.path.realpath(full_path)

    if not real_path.startswith(real_base):
        raise ValueError("Path traversal detected")

    return full_path


def safe_validate_email(email: str) -> bool:
    """Безопасная валидация email без ReDoS уязвимостей"""
    if not email or len(email) > 254:
        return False

    if '@' not in email:
        return False

    local, domain = email.rsplit('@', 1)

    if len(local) > 64 or len(domain) > 255:
        return False

    allowed = string.ascii_letters + string.digits + "._-"

    for char in local:
        if char not in allowed:
            return False

    for char in domain:
        if char not in allowed + '.':
            return False

    return '.' in domain and '..' not in domain


def safe_validate_username(username: str) -> bool:
    """Безопасная валидация username"""
    if not username or len(username) > 40 or len(username) < 3:
        return False

    allowed = string.ascii_letters + string.digits + "_"
    return all(c in allowed for c in username)


def safe_validate_password(password: str) -> bool:
    """Валидация пароля (8–128 символов)."""
    if not password or len(password) < 8 or len(password) > 128:
        return False
    return True


def is_safe_remote_image_url(url: str) -> bool:
    """Защита от SSRF при скачивании аватара OAuth: только https и публичные IP."""
    import ipaddress
    import socket
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme != 'https' or not parsed.hostname:
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def is_safe_webhook_url(url: str) -> bool:
    """Проверка URL вебхука бота (защита от SSRF).

    В development разрешаем localhost — чтобы можно было тестировать бота
    на своём компьютере. В production приватные адреса запрещены.
    """
    import ipaddress
    import socket
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    allow_private = os.environ.get(
        "ALLOW_PRIVATE_WEBHOOKS", "0" if is_production else "1") == "1"
    if allow_private:
        return True
    try:
        infos = socket.getaddrinfo(parsed.hostname, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def is_safe_url(target: str) -> bool:
    """Проверка, безопасен ли URL для перенаправления"""
    if not target:
        return False

    if target.startswith('/') and not target.startswith('//'):
        return True

    ref_url = urlparse(request.host_url)
    test_url = urlparse(urljoin(request.host_url, target))

    return test_url.scheme in ('http', 'https') and \
        ref_url.netloc == test_url.netloc


def mask_sensitive_data(data: Any, show_chars: int = 3) -> str:
    """Маскирование чувствительных данных для логов"""
    if not data:
        return "***"
    data_str = str(data)
    if len(data_str) <= show_chars * 2:
        return "*" * len(data_str)
    return data_str[:show_chars] + "****" + data_str[-show_chars:]


def sanitize_filename(filename: str) -> Optional[str]:
    """Очистка имени файла от опасных символов"""
    if not filename:
        return None
    name, ext = os.path.splitext(filename)
    safe_name = re.sub(r'[^a-zA-Z0-9_.-]', '', name)
    safe_ext = re.sub(r'[^a-zA-Z0-9.]', '', ext)
    if not safe_name:
        safe_name = str(uuid.uuid4().hex)[:16]
    result = f"{safe_name}{safe_ext}"[:255]
    return result if result else None


def get_post_lifetime_hours(follower_count: int) -> Optional[int]:
    """Получение времени жизни поста в зависимости от количества подписчиков"""
    if follower_count >= 5000:
        return 24
    elif follower_count >= 3000:
        return 18
    elif follower_count >= 2000:
        return 12
    elif follower_count >= 1000:
        return 6
    elif follower_count >= 500:
        return 3
    else:
        return None


def schedule_post_expiration(post_id: int, post_type: str = 'post', follower_count: int = 0) -> Optional[datetime]:
    """Планирование автоматического удаления поста"""
    hours = get_post_lifetime_hours(follower_count)
    if hours is None:
        return None

    expires_at = datetime.utcnow() + timedelta(hours=hours)

    if post_type == 'post':
        expiration = PostExpiration(post_id=post_id, expires_at=expires_at)
    elif post_type == 'group_post':
        expiration = GroupPostExpiration(post_id=post_id, expires_at=expires_at)
    elif post_type == 'channel_post':
        expiration = ChannelPostExpiration(post_id=post_id, expires_at=expires_at)
    else:
        return None

    db.session.add(expiration)
    db.session.commit()
    return expires_at


def cleanup_expired_posts() -> None:
    """Удаляет посты (лента, группы, каналы), у которых истёк срок жизни."""
    now = datetime.utcnow()
    for model, relation in ((PostExpiration, 'post'), (GroupPostExpiration, 'group_post'),
                            (ChannelPostExpiration, 'channel_post')):
        expired = model.query.filter(model.expires_at <= now, model.is_deleted == False).all()
        for exp in expired:
            exp.is_deleted = True
            post = db.session.get(Post if relation == 'post' else
                                  (GroupPost if relation == 'group_post' else ChannelPost), exp.post_id)
            if post:
                db.session.delete(post)
    db.session.commit()
    logger.info("Очистка истёкших постов завершена")


def save_custom_file(file: FileStorage, subfolder: str) -> Optional[str]:
    """Безопасное сохранение кастомного файла (аватар/обложка)"""
    if not file or not file.filename:
        return None
    try:
        safe_filename = sanitize_filename(file.filename)
        if not safe_filename:
            return None
        ext = safe_filename.rsplit('.', 1)[1].lower() if '.' in safe_filename else ''
        if ext not in ALLOWED_IMAGE:
            return None
        img = Image.open(file)
        if subfolder == 'custom_avatars':
            img = img.resize((200, 200), Image.Resampling.LANCZOS)
        elif subfolder == 'custom_covers':
            img = img.resize((1200, 400), Image.Resampling.LANCZOS)
        new_filename = f"{uuid.uuid4().hex}.{ext}"
        try:
            upload_path = safe_path_join(app.config['UPLOAD_FOLDER'], subfolder)
        except ValueError:
            return None
        os.makedirs(upload_path, exist_ok=True)
        file_path = os.path.join(upload_path, new_filename)
        img.save(file_path, optimize=True, quality=85)
        if is_render:
            return f"/uploads/{subfolder}/{new_filename}"
        else:
            return f"/static/uploads/{subfolder}/{new_filename}"
    except Exception as e:
        logger.error(f"Error saving custom file: {e}")
        return None


def _looks_like_video(header: bytes) -> bool:
    """Проверка сигнатуры видеофайла (защита от подмены расширения)."""
    if len(header) < 12:
        return False
    if header[4:8] == b'ftyp':          # MP4 / MOV / M4V
        return True
    if header[:4] == b'\x1aE\xdf\xa3':  # WebM / MKV
        return True
    if header[:4] == b'RIFF' and header[8:12] == b'AVI ':
        return True
    return False


def save_file(file: FileStorage, subfolder: str) -> Optional[str]:
    """Безопасное сохранение файла (медиа для постов)"""
    if not file or not file.filename:
        return None
    try:
        safe_filename = sanitize_filename(file.filename)
        if not safe_filename:
            return None
        ext = safe_filename.rsplit('.', 1)[1].lower() if '.' in safe_filename else ''
        if not ext or ext not in ALLOWED_VIDEO:
            return None
        try:
            file.seek(0)
            header = file.read(16)
            file.seek(0)
        except Exception:
            return None
        if not _looks_like_video(header):
            logger.warning("Отклонён файл с подозрительной сигнатурой: %s", safe_filename)
            return None
        new_filename = f"{uuid.uuid4().hex}.{ext}"
        try:
            upload_path = safe_path_join(app.config['UPLOAD_FOLDER'], subfolder)
        except ValueError:
            return None
        os.makedirs(upload_path, exist_ok=True)
        file_path = os.path.join(upload_path, new_filename)
        file.save(file_path)
        if is_render:
            return f"/uploads/{subfolder}/{new_filename}"
        else:
            return f"/static/uploads/{subfolder}/{new_filename}"
    except Exception as e:
        logger.error(f"Error saving file: {e}")
        return None


# ================================================================
# НАЧАЛО_ДОБАВЛЕНО_ФУНКЦИИ_ФИЛЬТРАЦИИ
# ================================================================

def is_new_user(user) -> bool:
    """Премодерация только для действительно новых: < 7 дней И < 3 постов.

    Раньше условие было «< 7 дней ИЛИ < 10 постов», из-за чего пользователь
    навсегда оставался в премодерации (посты не публиковались → счётчик не рос).
    """
    if not user:
        return False
    days_since_join = (datetime.utcnow() - user.created_at).days
    return days_since_join < 7 and user.post_count < 3


def is_spam(content: str) -> bool:
    """Проверяет текст на спам по сохранённым паттернам."""
    if not content:
        return False
    for p in SpamPattern.query.all():
        try:
            if p.is_regex:
                if re.search(p.pattern, content, re.IGNORECASE):
                    return True
            elif p.pattern.lower() in content.lower():
                return True
        except re.error as exc:
            logger.warning("Некорректный spam-паттерн %r: %s", p.pattern, exc)
    return False


def extract_mentions(text: str) -> List[str]:
    """Извлекает все упоминания @username из текста"""
    if not text:
        return []
    import re
    return re.findall(r'@([A-Za-z0-9_]{3,40})', text)


def notify_mentions(text: str, author, post_id: int = None, comment_id: int = None, type: str = 'mention'):
    """Отправляет уведомления всем упомянутым пользователям"""
    if not text:
        return
    usernames = extract_mentions(text)
    for username in usernames:
        mentioned = User.query.filter(func.lower(User.username) == username.lower()).first()
        if mentioned and mentioned.id != author.id:
            if mentioned.is_blocked(author):
                continue
            notif = Notification(
                user_id=mentioned.id,
                from_user_id=author.id,
                type=type,
                post_id=post_id,
                text=f"{author.username} упомянул вас в {'посте' if type == 'mention' else 'комментарии'}"
            )
            db.session.add(notif)
            send_notification(mentioned.id, {
                "type": type,
                "from_user": {"id": author.id, "username": author.username, "avatar": author.avatar_url},
                "post_id": post_id,
                "text": f"{author.username} упомянул вас в {'посте' if type == 'mention' else 'комментарии'}"
            })
    db.session.commit()


def check_ip_block(ip: str) -> bool:
    """Проверяет, заблокирован ли IP-адрес"""
    if not ip:
        return False
    now = datetime.utcnow()
    ban = IPBan.query.filter(IPBan.ip_address == ip, IPBan.is_active == True).first()
    if ban:
        if ban.expires_at and ban.expires_at < now:
            ban.is_active = False
            db.session.commit()
            return False
        return True
    return False


def block_ip(ip: str, reason: str = "", duration_hours: int = 24):
    """Блокирует IP-адрес на указанное время"""
    if not ip:
        return
    existing = IPBan.query.filter_by(ip_address=ip).first()
    if existing:
        existing.is_active = True
        existing.expires_at = datetime.utcnow() + timedelta(hours=duration_hours) if duration_hours > 0 else None
        existing.reason = reason
    else:
        ban = IPBan(
            ip_address=ip,
            reason=reason,
            expires_at=datetime.utcnow() + timedelta(hours=duration_hours) if duration_hours > 0 else None,
            is_active=True
        )
        db.session.add(ban)
    db.session.commit()


# ================================================================
# КОНЕЦ_ДОБАВЛЕНО_ФУНКЦИИ_ФИЛЬТРАЦИИ
# ================================================================

def ensure_upload_folders() -> None:
    """Создание всех необходимых папок для загрузок"""
    for folder in UPLOAD_SUBFOLDERS:
        folder_path = os.path.join(app.config['UPLOAD_FOLDER'], folder)
        try:
            os.makedirs(folder_path, exist_ok=True)
        except Exception as e:
            logger.error(f"Failed to create folder {folder_path}: {e}")

    preset_folders = [
        ('static', 'avatars', 'preset'),
        ('static', 'covers', 'preset'),
        ('static', 'group_avatars', 'preset'),
        ('static', 'channel_avatars', 'preset'),
    ]
    for *parts, last in preset_folders:
        folder_path = os.path.join(*parts, last)
        try:
            os.makedirs(folder_path, exist_ok=True)
        except Exception as e:
            logger.error(f"Failed to create preset folder {folder_path}: {e}")


def get_client_ip() -> str:
    """IP клиента с защитой от подделки заголовка X-Forwarded-For.

    Заголовку доверяем только если включён TRUST_PROXY (за nginx/Render),
    иначе любой мог бы подставить чужой IP и обойти блокировки.
    Результат дополнительно валидируется: только цифры, hex, точки и двоеточия.
    """
    trust_proxy = os.environ.get("TRUST_PROXY", "1" if is_render else "0") in ("1", "true", "yes")
    candidate = ""
    if trust_proxy:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            candidate = forwarded.split(",")[0].strip()
    if not candidate:
        candidate = request.remote_addr or "0.0.0.0"
    candidate = candidate[:45]
    if re.fullmatch(r"[0-9a-fA-F:.]{3,45}", candidate):
        return candidate
    return request.remote_addr or "0.0.0.0"


def track_failure(ip: str) -> None:
    """Отслеживание неудачных попыток для защиты от брутфорса"""
    now = time.time()
    fails = [t for t in _fail_log[ip] if now - t < 300]
    fails.append(now)
    _fail_log[ip] = fails
    if len(fails) >= 20:
        _blocked_ips.add(ip)


# ── Защита от подбора пароля по аккаунту ─────────────────────────────────────

_login_fails: Dict[str, List[float]] = defaultdict(list)
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SECONDS = 15 * 60


def login_is_locked(identifier: str) -> bool:
    now = time.time()
    fresh = [t for t in _login_fails[identifier.lower()] if now - t < LOGIN_LOCK_SECONDS]
    _login_fails[identifier.lower()] = fresh
    return len(fresh) >= LOGIN_MAX_FAILS


def login_register_fail(identifier: str) -> None:
    _login_fails[identifier.lower()].append(time.time())


def login_clear_fails(identifier: str) -> None:
    _login_fails.pop(identifier.lower(), None)


# ── TOTP (двухфакторная аутентификация) ──────────────────────────────────────

def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_code(secret: str, counter: int, digits: int = 6) -> str:
    padded = secret + "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return str(value % (10 ** digits)).zfill(digits)


def verify_totp(secret: str, code: str, window: int = 1) -> bool:
    if not secret or not code:
        return False
    code = re.sub(r"\s+", "", str(code))
    if not code.isdigit():
        return False
    counter = int(time.time()) // 30
    for delta in range(-window, window + 1):
        if hmac.compare_digest(_totp_code(secret, counter + delta), code):
            return True
    return False


def totp_uri(secret: str, username: str) -> str:
    from urllib.parse import quote
    label = quote(f"Kildear:{username}")
    return (f"otpauth://totp/{label}?secret={secret}&issuer=Kildear"
            f"&algorithm=SHA1&digits=6&period=30")


# ── Журнал действий ──────────────────────────────────────────────────────────

def audit(action: str, target_type: str = "", target_id: Optional[int] = None,
          details: str = "") -> None:
    """Пишет действие в журнал аудита (не ломая основной сценарий)."""
    try:
        actor_id = current_user.id if current_user.is_authenticated else None
        db.session.add(AuditLog(
            actor_id=actor_id, action=action, target_type=target_type,
            target_id=target_id, details=str(details)[:500],
            ip_address=(request.remote_addr or "")[:45],
            user_agent=(request.headers.get("User-Agent", "") or "")[:200],
        ))
        db.session.commit()
    except Exception as exc:  # pragma: no cover
        db.session.rollback()
        logger.warning("audit failed: %s", exc)


def get_setting(key: str, default: str = "") -> str:
    row = db.session.get(SiteSetting, key)
    return row.value if row else default


def set_setting(key: str, value: str) -> None:
    row = db.session.get(SiteSetting, key)
    if row:
        row.value = str(value)
    else:
        db.session.add(SiteSetting(key=key, value=str(value)))
    db.session.commit()
    _flags_cache["ts"] = 0


_flags_cache = {"ts": 0, "maintenance": False, "registration_open": True, "invite_only": False}


def site_flags() -> dict:
    now = time.time()
    if now - _flags_cache["ts"] > 30:
        try:
            _flags_cache["maintenance"] = get_setting("maintenance_mode", "0") == "1"
            _flags_cache["registration_open"] = get_setting("registration_open", "1") == "1"
            _flags_cache["invite_only"] = get_setting("invite_only", "0") == "1"
            _flags_cache["ts"] = now
        except Exception:
            db.session.rollback()
    return _flags_cache


# ── Хранилище и квоты ────────────────────────────────────────────────────────

_storage_cache = {"ts": 0, "db_bytes": 0, "uploads_bytes": 0}


def db_storage_bytes(force: bool = False) -> int:
    """Размер базы данных в байтах (SQLite — файл, PostgreSQL — pg_database_size)."""
    now = time.time()
    if not force and now - _storage_cache["ts"] < 60:
        return _storage_cache["db_bytes"]
    size = 0
    try:
        if SQLALCHEMY_DATABASE_URI.startswith("sqlite"):
            path = SQLALCHEMY_DATABASE_URI.replace("sqlite:///", "")
            if os.path.exists(path):
                size = os.path.getsize(path)
        else:
            result = db.session.execute(text("SELECT pg_database_size(current_database())"))
            size = int(result.scalar() or 0)
    except Exception:
        db.session.rollback()
    _storage_cache["db_bytes"] = size
    _storage_cache["ts"] = now
    return size


def uploads_storage_bytes() -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(app.config["UPLOAD_FOLDER"]):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    _storage_cache["uploads_bytes"] = total
    return total


def storage_over_quota() -> bool:
    return db_storage_bytes() > DB_QUOTA_MB * 1024 * 1024


def media_disabled_response():
    """Единый ответ для отключённой загрузки медиа (режим «только сообщения»)."""
    if ALLOW_MEDIA:
        return None
    message = ("Загрузка фото, видео и голосовых отключена: хранилище рассчитано "
               "только на сообщения.")
    if request.path.startswith("/api/") or request.is_json:
        return jsonify({"error": message}), 403
    flash(message, "info")
    return redirect(request.referrer or url_for("index"))


# ── Обслуживание хранилища ───────────────────────────────────────────────────

def ensure_indexes() -> None:
    """Индексы под частые запросы: ускоряют ленту, чаты и уведомления."""
    statements = [
        "CREATE INDEX IF NOT EXISTS ix_message_pair ON message (sender_id, receiver_id, created_at)",
        "CREATE INDEX IF NOT EXISTS ix_message_receiver_read ON message (receiver_id, is_read, is_deleted)",
        "CREATE INDEX IF NOT EXISTS ix_notification_user_read ON notification (user_id, is_read)",
        "CREATE INDEX IF NOT EXISTS ix_post_user_created ON post (user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS ix_post_created ON post (created_at)",
        "CREATE INDEX IF NOT EXISTS ix_comment_post ON comment (post_id, created_at)",
        "CREATE INDEX IF NOT EXISTS ix_login_user_time ON login_history (user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS ix_audit_created ON audit_log (created_at)",
        "CREATE INDEX IF NOT EXISTS ix_follows_followed ON follows (followed_id)",
        "CREATE INDEX IF NOT EXISTS ix_poll_vote_poll ON poll_vote (poll_id, user_id)",
    ]
    for statement in statements:
        try:
            db.session.execute(text(statement))
            db.session.commit()
        except Exception:
            db.session.rollback()


def cleanup_old_data() -> None:
    """Удаляет технический мусор, чтобы БД не разрасталась."""
    now = datetime.utcnow()
    try:
        # Уведомления старше 30 дней
        Notification.query.filter(Notification.created_at < now - timedelta(days=30)).delete(
            synchronize_session=False)
        # История входов старше 90 дней
        LoginHistory.query.filter(LoginHistory.created_at < now - timedelta(days=90)).delete(
            synchronize_session=False)
        # Доставленные апдейты ботов старше 7 дней
        BotUpdate.query.filter(BotUpdate.is_delivered == True,
                               BotUpdate.created_at < now - timedelta(days=7)).delete(
            synchronize_session=False)
        # Старые звонки
        Call.query.filter(Call.started_at < now - timedelta(days=90)).delete(
            synchronize_session=False)
        # Физически удаляем давно удалённые сообщения
        old_deleted = Message.query.filter(Message.is_deleted == True,
                                           Message.created_at < now - timedelta(days=30)).all()
        for msg in old_deleted:
            MessageReaction.query.filter_by(message_id=msg.id).delete()
            db.session.delete(msg)
        # Политика хранения переписки (если задана)
        if MESSAGE_RETENTION_DAYS > 0:
            cutoff = now - timedelta(days=MESSAGE_RETENTION_DAYS)
            Message.query.filter(Message.created_at < cutoff).delete(synchronize_session=False)
        db.session.commit()
        logger.info("Очистка старых данных завершена")
    except Exception as exc:
        db.session.rollback()
        logger.warning("cleanup_old_data: %s", exc)


def purge_media_storage() -> dict:
    """Удаляет все медиа: файлы, вложения сообщений, голосовые, картинки постов."""
    removed_files = 0
    keep_dirs = ("custom_avatars", "custom_covers") if ALLOW_AVATARS else ()
    try:
        upload_root = app.config["UPLOAD_FOLDER"]
        for dirpath, dirs, files in os.walk(upload_root):
            rel = os.path.relpath(dirpath, upload_root)
            if keep_dirs and rel.split(os.sep)[0] in keep_dirs:
                continue
            for name in files:
                try:
                    os.remove(os.path.join(dirpath, name))
                    removed_files += 1
                except OSError:
                    pass
        VoiceMessage.query.delete(synchronize_session=False)
        for model in (Post, GroupPost, ChannelPost):
            model.query.filter(model.media_url.isnot(None), model.media_url != "").update(
                {"media_url": "", "media_type": "text"}, synchronize_session=False)
        Message.query.filter(Message.media_url.isnot(None), Message.media_url != "").update(
            {"media_url": ""}, synchronize_session=False)
        if not ALLOW_AVATARS:
            User.query.filter(User.custom_avatar.isnot(None)).update(
                {"custom_avatar": None}, synchronize_session=False)
            User.query.filter(User.custom_cover.isnot(None)).update(
                {"custom_cover": None}, synchronize_session=False)
        db.session.commit()
        _storage_cache["ts"] = 0
        logger.info("Медиа очищено, удалено файлов: %s", removed_files)
    except Exception as exc:
        db.session.rollback()
        logger.error("purge_media_storage: %s", exc)
    return {"files": removed_files}


def clear_missing_media_refs() -> int:
    """Сбрасывает ссылки на файлы, которых уже нет на диске (битые картинки)."""
    cleared = 0
    upload_root = app.config["UPLOAD_FOLDER"]

    def missing(url: str) -> bool:
        if not url or not isinstance(url, str):
            return False
        if not url.startswith("/static/uploads/"):
            return False
        rel = url.replace("/static/uploads/", "").replace("/uploads/", "")
        return not os.path.exists(os.path.join(upload_root, rel.replace("/", os.sep)))

    try:
        for post in Post.query.filter(Post.media_url != "").all():
            if missing(post.media_url):
                post.media_url = ""
                post.media_type = "text"
                cleared += 1
        for msg in Message.query.filter(Message.media_url != "").all():
            if missing(msg.media_url):
                msg.media_url = ""
                cleared += 1
        for user in User.query.filter(
                or_(User.custom_avatar.isnot(None), User.custom_cover.isnot(None))).all():
            if user.custom_avatar and missing(user.custom_avatar):
                user.custom_avatar = None
                cleared += 1
            if user.custom_cover and missing(user.custom_cover):
                user.custom_cover = None
                cleared += 1
        db.session.commit()
        if cleared:
            logger.info("Очищено битых ссылок на медиа: %s", cleared)
    except Exception as exc:
        db.session.rollback()
        logger.warning("clear_missing_media_refs: %s", exc)
    return cleared


def vacuum_database() -> None:
    """Сжимает файл SQLite после массовых удалений."""
    if not SQLALCHEMY_DATABASE_URI.startswith("sqlite"):
        return
    try:
        db.session.commit()
        db.session.execute(text("VACUUM"))
        db.session.commit()
        _storage_cache["ts"] = 0
    except Exception as exc:
        db.session.rollback()
        logger.warning("VACUUM: %s", exc)


# ── Платформа ботов ──────────────────────────────────────────────────────────

def _hash_bot_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_bot_token() -> str:
    return "kd_" + secrets.token_urlsafe(32)


def bot_commands_list(bot) -> list:
    try:
        data = json.loads(bot.bot_commands or "[]")
        return data if isinstance(data, list) else []
    except Exception:
        return []


def bot_help_text(bot) -> str:
    """Приветствие + список команд. Базовая команда только /start.

    Остальные команды обрабатывает сервер владельца бота — здесь они лишь
    перечисляются для справки.
    """
    lines = [bot.bot_welcome or f"Привет! Я {bot.display_name or bot.username}."]
    lines.append("")
    lines.append("Базовые команды:")
    lines.append("/start — запуск бота")
    commands = [c for c in bot_commands_list(bot)
                if str(c.get("command", "")).strip().lstrip("/") != "start"]
    if commands:
        lines.append("")
        lines.append("Команды этого бота:")
        for item in commands:
            cmd = str(item.get("command", "")).strip().lstrip("/")
            desc = str(item.get("description", "")).strip()
            if cmd:
                lines.append(f"/{cmd} — {desc}")
    return "\n".join(lines)


def bot_public(bot) -> dict:
    return {
        "id": bot.id, "username": bot.username,
        "display_name": bot.display_name or bot.username,
        "bio": bot.bio or "", "avatar": bot.avatar_url,
        "is_bot": True, "is_verified": bot.is_verified,
        "owner": bot.bot_owner_id,
        "commands": bot_commands_list(bot),
        "webhook": bool(bot.bot_webhook_url),
    }


def bot_deliver_update(bot, update: dict) -> None:
    """Сохраняет апдейт и доставляет его на вебхук (если задан)."""
    payload = json.dumps(update, ensure_ascii=False)
    row = BotUpdate(bot_id=bot.id, payload=payload)
    db.session.add(row)
    db.session.commit()

    url = (bot.bot_webhook_url or "").strip()
    if not url or not url.startswith(("http://", "https://")):
        return

    def _send():
        with app.app_context():
            try:
                body = json.dumps({"update": update}, ensure_ascii=False).encode("utf-8")
                headers = {"Content-Type": "application/json",
                           "X-Kildear-Bot": bot.username}
                if bot.bot_webhook_secret:
                    signature = hmac.new(bot.bot_webhook_secret.encode(),
                                         body, hashlib.sha256).hexdigest()
                    headers["X-Kildear-Signature"] = signature
                response = requests.post(url, data=body, headers=headers, timeout=10)
                if 200 <= response.status_code < 300:
                    db.session.query(BotUpdate).filter_by(id=row.id).update({"is_delivered": True})
                    db.session.commit()
                else:
                    logger.warning("Bot webhook %s ответил %s", bot.username, response.status_code)
            except Exception as exc:
                logger.warning("Bot webhook %s ошибка: %s", bot.username, exc)

    threading.Thread(target=_send, daemon=True).start()


def bot_auth_bot():
    """Возвращает бота по заголовку Authorization: Bearer <token>."""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    token = header[7:].strip()
    if not token:
        return None
    token_hash = _hash_bot_token(token)
    return User.query.filter_by(is_bot=True, bot_token_hash=token_hash).first()


def bot_reply(bot, user, text: str) -> "Message":
    msg = Message(sender_id=bot.id, receiver_id=user.id, content=text[:4000])
    db.session.add(msg)
    db.session.commit()
    socketio.emit("new_message", {
        "id": msg.id, "sender_id": bot.id, "sender_username": bot.username,
        "sender_avatar": bot.avatar_url, "content": msg.content,
        "created_at": msg.created_at.isoformat(), "time": msg.created_at.strftime("%H:%M"),
    }, room="_".join(sorted([str(user.id), str(bot.id)])))
    return msg


def notification_link(notif) -> str:
    """Генерация ссылки для уведомления"""
    if notif.type in ['like', 'comment', 'mention']:
        if notif.post_id:
            return url_for('view_post', post_id=notif.post_id)
    elif notif.type == 'follow':
        if notif.from_user:
            return url_for('profile', username=notif.from_user.username)
    elif notif.type in ['missed_call', 'incoming_call', 'voice_message']:
        if notif.from_user:
            return url_for('chat', username=notif.from_user.username)
    return '#'


def notification_icon(notif) -> str:
    """Иконка для уведомления"""
    icons = {
        'like': '❤️', 'comment': '💬', 'follow': '👤', 'mention': '@',
        'group_post': '👥', 'channel_post': '📢', 'missed_call': '📞',
        'incoming_call': '📞', 'voice_message': '🎤', 'message': '💬',
        'chat_photo': '📷'
    }
    return icons.get(notif.type, '🔔')


def notification_text(notif) -> str:
    """Текст уведомления"""
    if notif.text:
        return notif.text
    if notif.type == 'like':
        return f"{notif.from_user.username} liked your post"
    elif notif.type == 'comment':
        return f"{notif.from_user.username} commented on your post"
    elif notif.type == 'follow':
        return f"{notif.from_user.username} started following you"
    elif notif.type == 'mention':
        return f"{notif.from_user.username} mentioned you in a post"
    elif notif.type == 'group_post':
        return f"New post in group"
    elif notif.type == 'channel_post':
        return f"New post in channel"
    elif notif.type == 'missed_call':
        return f"Missed call from {notif.from_user.username}"
    elif notif.type == 'voice_message':
        return f"Voice message from {notif.from_user.username}"
    elif notif.type == 'message':
        return f"New message from {notif.from_user.username}"
    elif notif.type == 'chat_photo':
        return f"New photo from {notif.from_user.username}"
    return "New notification"


def create_user_from_oauth(email: str, username: str, display_name: str, avatar_url: str = None):
    """Create a new user from OAuth data"""
    base_username = re.sub(r'[^a-zA-Z0-9_]', '_', username.lower())[:30]
    final_username = base_username
    counter = 1
    while User.query.filter_by(username=final_username).first():
        final_username = f"{base_username[:25]}_{counter}"
        counter += 1
    if not email:
        email = f"{final_username}@oauth.user"
    else:
        existing = User.query.filter_by(email=email).first()
        if existing:
            email = f"{final_username}_{uuid.uuid4().hex[:8]}@oauth.user"
    new_user = User(
        username=final_username,
        email=email,
        display_name=display_name[:60] if display_name else final_username,
        bio="",
        preset_avatar=1,
        is_verified=False,
        is_banned=False,
        email_verified=True,
    )
    new_user.set_password(secrets.token_urlsafe(16))
    db.session.add(new_user)
    db.session.flush()
    if avatar_url and is_safe_remote_image_url(avatar_url):
        try:
            response = requests.get(avatar_url, timeout=10, stream=True)
            if response.status_code == 200:
                content = b""
                for chunk in response.iter_content(64 * 1024):
                    content += chunk
                    if len(content) > 5 * 1024 * 1024:
                        raise ValueError("avatar too large")
                img = Image.open(BytesIO(content))
                img.verify()
                img = Image.open(BytesIO(content))
                img = img.resize((200, 200), Image.Resampling.LANCZOS)
                avatar_filename = f"oauth_{new_user.id}_{uuid.uuid4().hex}.png"
                avatar_dir = os.path.join(app.config['UPLOAD_FOLDER'], 'custom_avatars')
                os.makedirs(avatar_dir, exist_ok=True)
                img.save(os.path.join(avatar_dir, avatar_filename), "PNG")
                new_user.can_upload_custom_avatar = True
                if is_render:
                    new_user.custom_avatar = f"/uploads/custom_avatars/{avatar_filename}"
                else:
                    new_user.custom_avatar = f"/static/uploads/custom_avatars/{avatar_filename}"
        except Exception as e:
            logger.error(f"Failed to download avatar from OAuth: {e}")
    db.session.commit()
    return new_user


def generate_pkce_pair() -> tuple:
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(code_verifier.encode()).digest()
    ).decode().rstrip('=')
    return code_verifier, code_challenge


# ──────────────────────────────────────────────────────────────────────────────
#  Database Models
# ──────────────────────────────────────────────────────────────────────────────

follows = db.Table(
    "follows",
    db.Column("follower_id", db.Integer, db.ForeignKey("user.id"), primary_key=True),
    db.Column("followed_id", db.Integer, db.ForeignKey("user.id"), primary_key=True),
)

post_likes = db.Table(
    "post_likes",
    db.Column("user_id", db.Integer, db.ForeignKey("user.id"), primary_key=True),
    db.Column("post_id", db.Integer, db.ForeignKey("post.id"), primary_key=True),
)

group_members = db.Table(
    "group_members",
    db.Column("user_id", db.Integer, db.ForeignKey("user.id"), primary_key=True),
    db.Column("group_id", db.Integer, db.ForeignKey("group.id"), primary_key=True),
)

channel_subs = db.Table(
    "channel_subs",
    db.Column("user_id", db.Integer, db.ForeignKey("user.id"), primary_key=True),
    db.Column("channel_id", db.Integer, db.ForeignKey("channel.id"), primary_key=True),
)

blocks = db.Table(
    "blocks",
    db.Column("blocker_id", db.Integer, db.ForeignKey("user.id"), primary_key=True),
    db.Column("blocked_id", db.Integer, db.ForeignKey("user.id"), primary_key=True),
)


class InfoBanner(db.Model):
    __tablename__ = 'info_banner'
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    content = db.Column(db.Text, nullable=False)
    banner_type = db.Column(db.String(20), default='info')
    is_active = db.Column(db.Boolean, default=True)
    order = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    created_by = db.Column(db.Integer, db.ForeignKey("user.id"))
    expires_at = db.Column(db.DateTime, nullable=True)
    creator = db.relationship("User", foreign_keys=[created_by])


class User(UserMixin, db.Model):
    __tablename__ = 'user'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=True)
    display_name = db.Column(db.String(60), default="")
    bio = db.Column(db.String(500), default="")

    preset_avatar = db.Column(db.Integer, default=1)
    preset_cover = db.Column(db.Integer, nullable=True)

    can_upload_custom_avatar = db.Column(db.Boolean, default=False)
    can_upload_custom_cover = db.Column(db.Boolean, default=False)
    custom_avatar = db.Column(db.String(300), nullable=True)
    custom_cover = db.Column(db.String(300), nullable=True)

    website = db.Column(db.String(200), default="")
    location = db.Column(db.String(100), default="")
    accent_color = db.Column(db.String(7), default="#6c63ff")
    is_private = db.Column(db.Boolean, default=False)
    is_verified = db.Column(db.Boolean, default=False)
    is_banned = db.Column(db.Boolean, default=False)
    is_admin = db.Column(db.Boolean, default=False)
    is_moderator = db.Column(db.Boolean, default=False)
    is_curator = db.Column(db.Boolean, default=False)
    is_developer = db.Column(db.Boolean, default=False)

    # ── Kildear PRO: роли, состояния аккаунта, безопасность ───────────────
    is_creator = db.Column(db.Boolean, default=False)          # Создатель (высшая роль)
    is_frozen = db.Column(db.Boolean, default=False)            # Заморозка (только чтение)
    frozen_reason = db.Column(db.String(300), default="")
    frozen_at = db.Column(db.DateTime, nullable=True)
    frozen_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    is_restricted = db.Column(db.Boolean, default=False)        # Ограничение публикаций
    restrict_reason = db.Column(db.String(300), default="")
    is_shadow_banned = db.Column(db.Boolean, default=False)     # Скрыт из ленты
    must_change_password = db.Column(db.Boolean, default=False)
    password_changed_at = db.Column(db.DateTime, nullable=True)
    session_epoch = db.Column(db.Integer, default=1)            # Сброс всех сессий
    trust_score = db.Column(db.Integer, default=50)
    deletion_requested_at = db.Column(db.DateTime, nullable=True)
    is_deleted = db.Column(db.Boolean, default=False)
    accepted_terms_version = db.Column(db.String(20), default="")
    accepted_privacy_version = db.Column(db.String(20), default="")
    email_verified = db.Column(db.Boolean, default=False)      # подтверждён ли e-mail
    email_verified_at = db.Column(db.DateTime, nullable=True)
    registration_ip = db.Column(db.String(45), nullable=True, index=True)
    last_security_review = db.Column(db.DateTime, nullable=True)

    # ── Боты: расширенные настройки ───────────────────────────────────────
    bot_category = db.Column(db.String(40), default="other")
    bot_verified = db.Column(db.Boolean, default=False)
    bot_rate_limit = db.Column(db.Integer, default=60)
    bot_short_description = db.Column(db.String(120), default="")

    # ── Боты ──────────────────────────────────────────────────────────────
    is_bot = db.Column(db.Boolean, default=False)
    bot_owner_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    bot_token_hash = db.Column(db.String(64), nullable=True)
    bot_webhook_url = db.Column(db.String(300), default="")
    bot_webhook_secret = db.Column(db.String(64), default="")
    bot_commands = db.Column(db.Text, default="[]")
    bot_welcome = db.Column(db.Text, default="")
    bot_enabled = db.Column(db.Boolean, default=True)
    is_online = db.Column(db.Boolean, default=False)
    last_seen = db.Column(db.DateTime, default=datetime.utcnow)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    two_factor_enabled = db.Column(db.Boolean, default=False)
    two_factor_secret = db.Column(db.String(32), nullable=True)
    pinned_post_id = db.Column(db.Integer, nullable=True)

    # ================================================================
    # ДОБАВЛЕНО: ПОЛЯ ДЛЯ ШИФРОВАНИЯ
    # ================================================================
    public_key = db.Column(db.Text, nullable=True)  # публичный RSA ключ (PEM)
    encrypted_private_key = db.Column(db.Text,
                                      nullable=True)  # зашифрованный паролем приватный ключ (PEM, зашифрованный AES)

    # Relationships
    following = db.relationship(
        "User", secondary=follows,
        primaryjoin=follows.c.follower_id == id,
        secondaryjoin=follows.c.followed_id == id,
        backref=db.backref("followers", lazy="dynamic"),
        lazy="dynamic"
    )

    blocked_users = db.relationship(
        "User", secondary=blocks,
        primaryjoin=blocks.c.blocker_id == id,
        secondaryjoin=blocks.c.blocked_id == id,
        backref=db.backref("blocked_by", lazy="dynamic"),
        lazy="dynamic"
    )

    posts = db.relationship("Post", backref="author", lazy="dynamic", foreign_keys="Post.user_id")

    # Исправленные связи с Message
    sent_messages = db.relationship("Message", foreign_keys="Message.sender_id", back_populates="sender",
                                    lazy="dynamic")
    received_messages = db.relationship("Message", foreign_keys="Message.receiver_id", back_populates="receiver",
                                        lazy="dynamic")

    notifications = db.relationship("Notification", backref="recipient", lazy="dynamic",
                                    foreign_keys="Notification.user_id")
    comments = db.relationship("Comment", backref="author", lazy="dynamic")
    owned_groups = db.relationship("Group", backref="owner", lazy="dynamic")
    owned_channels = db.relationship("Channel", backref="owner", lazy="dynamic")
    login_history = db.relationship("LoginHistory", backref="user", lazy="dynamic")

    @property
    def follower_count(self) -> int:
        return self.followers.count()

    @property
    def avatar_url(self) -> str:
        if self.custom_avatar and self.can_upload_custom_avatar:
            return self.custom_avatar
        if self.preset_avatar and self.preset_avatar in PRESET_AVATARS:
            return PRESET_AVATARS[self.preset_avatar]
        return PRESET_AVATARS[1]

    @property
    def cover_url(self) -> Optional[str]:
        if self.custom_cover and self.can_upload_custom_cover:
            return self.custom_cover
        if self.preset_cover and self.preset_cover in PRESET_COVERS:
            return PRESET_COVERS[self.preset_cover]
        return None

    def set_preset_avatar(self, avatar_num: int) -> bool:
        if 1 <= avatar_num <= 10:
            self.preset_avatar = avatar_num
            return True
        return False

    def set_preset_cover(self, cover_num: Optional[int]) -> bool:
        if cover_num is None:
            self.preset_cover = None
            return True
        if 1 <= cover_num <= 5:
            self.preset_cover = cover_num
            return True
        return False

    def check_and_update_permissions(self) -> Dict[str, bool]:
        follower_count = self.follower_count
        if follower_count >= 1000 and not self.can_upload_custom_avatar:
            self.can_upload_custom_avatar = True
            db.session.commit()
            logger.info(f"User {mask_sensitive_data(self.username)} gained custom avatar permission")
        if follower_count >= 5000 and not self.can_upload_custom_cover:
            self.can_upload_custom_cover = True
            db.session.commit()
            logger.info(f"User {mask_sensitive_data(self.username)} gained custom cover permission")
        return {
            'can_upload_custom_avatar': self.can_upload_custom_avatar,
            'can_upload_custom_cover': self.can_upload_custom_cover
        }

    def get_post_lifetime_hours(self) -> Optional[int]:
        count = self.follower_count
        if count >= 5000:
            return 24
        elif count >= 3000:
            return 18
        elif count >= 2000:
            return 12
        elif count >= 1000:
            return 6
        elif count >= 500:
            return 3
        else:
            return None

    def set_password(self, pw: str) -> None:
        """Установка пароля с принудительным использованием pbkdf2:sha256"""
        if pw and safe_validate_password(pw):
            self.password_hash = generate_password_hash(pw, method='pbkdf2:sha256')

    def check_password(self, pw: str) -> bool:
        """Проверка пароля с автоматической конвертацией из scrypt"""
        if not self.password_hash:
            return False

        # Проверяем пароль
        if check_password_hash(self.password_hash, pw):
            # Если это старый scrypt хеш - конвертируем в pbkdf2
            if 'scrypt' in self.password_hash:
                self.set_password(pw)  # Пересохраняем новым методом
                db.session.commit()
            return True
        return False

    def is_following(self, user) -> bool:
        return self.following.filter(follows.c.followed_id == user.id).count() > 0

    def is_blocked(self, user) -> bool:
        return self.blocked_users.filter(blocks.c.blocked_id == user.id).count() > 0

    def block(self, user) -> bool:
        if not self.is_blocked(user):
            self.blocked_users.append(user)
            return True
        return False

    def unblock(self, user) -> bool:
        if self.is_blocked(user):
            self.blocked_users.remove(user)
            return True
        return False

    @property
    def following_count(self) -> int:
        return self.following.count()

    @property
    def post_count(self) -> int:
        return self.posts.count()

    def get_settings(self):
        if not hasattr(self, '_settings_cache'):
            settings = UserSettings.query.filter_by(user_id=self.id).first()
            if not settings:
                settings = UserSettings(user_id=self.id)
                db.session.add(settings)
                db.session.commit()
            self._settings_cache = settings
        return self._settings_cache


class UserGoogle(db.Model):
    __tablename__ = 'user_google'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    google_id = db.Column(db.String(100), nullable=False, unique=True)
    google_email = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship("User", backref=db.backref("google_connection", uselist=False))


class UserYandex(db.Model):
    __tablename__ = 'user_yandex'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    yandex_id = db.Column(db.String(100), nullable=False, unique=True)
    yandex_email = db.Column(db.String(120), nullable=True)
    yandex_login = db.Column(db.String(100), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship("User", backref=db.backref("yandex_connection", uselist=False))


class UserVK(db.Model):
    __tablename__ = 'user_vk'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    vk_id = db.Column(db.String(50), nullable=False, unique=True)
    vk_access_token = db.Column(db.String(500), nullable=True)
    vk_email = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship("User", backref=db.backref("vk_connection", uselist=False))


class VerificationRequest(db.Model):
    __tablename__ = 'verification_request'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    reason = db.Column(db.String(500), nullable=False)
    status = db.Column(db.String(20), default='pending')
    admin_comment = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    reviewed_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    user = db.relationship("User", foreign_keys=[user_id])
    reviewer = db.relationship("User", foreign_keys=[reviewed_by])


class AdminApplication(db.Model):
    __tablename__ = 'admin_application'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    position = db.Column(db.String(20), nullable=False)
    contacts = db.Column(db.String(200), nullable=False)
    about = db.Column(db.Text, nullable=False)
    experience = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), default='pending')
    admin_comment = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    reviewed_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    user = db.relationship("User", foreign_keys=[user_id])
    reviewer = db.relationship("User", foreign_keys=[reviewed_by])


class PostExpiration(db.Model):
    __tablename__ = 'post_expiration'
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("post.id"), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    is_deleted = db.Column(db.Boolean, default=False)


class GroupPostExpiration(db.Model):
    __tablename__ = 'group_post_expiration'
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("group_post.id"), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    is_deleted = db.Column(db.Boolean, default=False)


class ChannelPostExpiration(db.Model):
    __tablename__ = 'channel_post_expiration'
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("channel_post.id"), nullable=False)
    expires_at = db.Column(db.DateTime, nullable=False)
    is_deleted = db.Column(db.Boolean, default=False)


class UserSettings(db.Model):
    __tablename__ = 'user_settings'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, unique=True)
    notify_likes = db.Column(db.Boolean, default=True)
    notify_comments = db.Column(db.Boolean, default=True)
    notify_follows = db.Column(db.Boolean, default=True)
    notify_messages = db.Column(db.Boolean, default=True)
    notify_voice_messages = db.Column(db.Boolean, default=True)
    notify_calls = db.Column(db.Boolean, default=True)
    notify_group_posts = db.Column(db.Boolean, default=True)
    notify_channel_posts = db.Column(db.Boolean, default=True)
    notify_chat_photos = db.Column(db.Boolean, default=True)
    sound_enabled = db.Column(db.Boolean, default=True)
    sound_volume = db.Column(db.Integer, default=70)
    call_sound_enabled = db.Column(db.Boolean, default=True)
    notification_sound = db.Column(db.String(50), default="default")
    show_last_seen = db.Column(db.Boolean, default=True)
    show_online_status = db.Column(db.Boolean, default=True)
    allow_messages_from = db.Column(db.String(20), default="everyone")
    allow_calls_from = db.Column(db.String(20), default="everyone")
    allow_voice_messages_from = db.Column(db.String(20), default="everyone")
    show_profile_photo = db.Column(db.Boolean, default=True)
    show_bio = db.Column(db.Boolean, default=True)
    show_followers = db.Column(db.Boolean, default=True)
    show_following = db.Column(db.Boolean, default=True)
    chat_background = db.Column(db.String(200), default="")
    bubble_color_own = db.Column(db.String(7), default="#6c63ff")
    bubble_color_other = db.Column(db.String(7), default="#e4e6eb")
    enter_to_send = db.Column(db.Boolean, default=False)
    show_typing = db.Column(db.Boolean, default=True)
    show_read_receipts = db.Column(db.Boolean, default=True)
    theme = db.Column(db.String(20), default="dark")
    font_size = db.Column(db.String(10), default="medium")
    chat_font_size = db.Column(db.String(10), default="medium")
    default_scale = db.Column(db.Integer, default=100)
    animations_enabled = db.Column(db.Boolean, default=True)
    animation_speed = db.Column(db.String(10), default="normal")
    language = db.Column(db.String(10), default="ru")
    folders_data = db.Column(db.Text, default="[]")
    save_edited_messages = db.Column(db.Boolean, default=True)
    auto_delete_messages = db.Column(db.Integer, default=0)
    data_saver_mode = db.Column(db.Boolean, default=False)
    auto_play_videos = db.Column(db.Boolean, default=True)
    auto_play_gifs = db.Column(db.Boolean, default=True)
    camera_enabled = db.Column(db.Boolean, default=True)
    mic_enabled = db.Column(db.Boolean, default=True)
    battery_saver_mode = db.Column(db.Boolean, default=False)
    reduce_animations = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    user = db.relationship("User", backref=db.backref("settings", uselist=False))


class LoginHistory(db.Model):
    __tablename__ = 'login_history'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    ip_address = db.Column(db.String(45), nullable=False)
    user_agent = db.Column(db.String(200))
    location = db.Column(db.String(100))
    success = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class VoiceMessage(db.Model):
    __tablename__ = 'voice_message'
    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    receiver_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    audio_data = db.Column(db.Text, nullable=False)
    audio_mime = db.Column(db.String(50), default="audio/mpeg")
    audio_url = db.Column(db.String(300), default="")
    duration = db.Column(db.Integer, default=0)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def audio_url_data(self) -> str:
        if self.audio_data:
            return f"data:{self.audio_mime};base64,{self.audio_data}"
        return self.audio_url

    sender = db.relationship("User", foreign_keys=[sender_id], backref="sent_voice_msgs")
    receiver = db.relationship("User", foreign_keys=[receiver_id], backref="received_voice_msgs")


class Call(db.Model):
    __tablename__ = 'call'
    id = db.Column(db.Integer, primary_key=True)
    caller_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    callee_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    call_type = db.Column(db.String(10), nullable=False)
    status = db.Column(db.String(20), default='missed')
    duration = db.Column(db.Integer, default=0)
    started_at = db.Column(db.DateTime, default=datetime.utcnow)
    ended_at = db.Column(db.DateTime, nullable=True)
    caller = db.relationship("User", foreign_keys=[caller_id])
    callee = db.relationship("User", foreign_keys=[callee_id])


class CallSignal(db.Model):
    """HTTP-фолбэк сигналинга WebRTC (если WebSocket недоступен)."""
    __tablename__ = 'call_signal'
    id = db.Column(db.Integer, primary_key=True)
    call_id = db.Column(db.Integer, db.ForeignKey('call.id'), nullable=False, index=True)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    payload = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class Report(db.Model):
    __tablename__ = 'report'
    id = db.Column(db.Integer, primary_key=True)
    reporter_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    reported_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    post_id = db.Column(db.Integer, db.ForeignKey("post.id"), nullable=True)
    comment_id = db.Column(db.Integer, db.ForeignKey("comment.id"), nullable=True)
    reason = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    status = db.Column(db.String(20), default='pending')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    reviewed_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    reporter = db.relationship("User", foreign_keys=[reporter_id])
    reported_user = db.relationship("User", foreign_keys=[reported_user_id])
    reviewer = db.relationship("User", foreign_keys=[reviewed_by])


class Post(db.Model):
    __tablename__ = 'post'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    content = db.Column(db.Text, default="")
    media_url = db.Column(db.String(300), default="")
    media_type = db.Column(db.String(20), default="text")
    thumbnail = db.Column(db.String(300), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    views = db.Column(db.Integer, default=0)
    is_edited = db.Column(db.Boolean, default=False)
    repost_of_id = db.Column(db.Integer, db.ForeignKey("post.id"), nullable=True)
    repost_of = db.relationship("Post", remote_side=[id], backref=db.backref("reposts", lazy="dynamic"))
    liked_by = db.relationship("User", secondary=post_likes, backref="liked_posts", lazy="dynamic")
    comments = db.relationship("Comment", backref="post", lazy="dynamic", cascade="all,delete")
    expiration = db.relationship("PostExpiration", backref=db.backref("post_rel", uselist=False, overlaps="post"),
                                 uselist=False, cascade="all,delete", overlaps="post_rel")

    @property
    def like_count(self) -> int:
        return self.liked_by.count()

    @property
    def comment_count(self) -> int:
        return self.comments.count()

    def is_liked_by(self, user) -> bool:
        return self.liked_by.filter(post_likes.c.user_id == user.id).count() > 0


class Comment(db.Model):
    __tablename__ = 'comment'
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("post.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Message(db.Model):
    __tablename__ = 'message'

    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    receiver_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    content = db.Column(db.Text, default="")
    media_url = db.Column(db.String(300), default="")
    is_read = db.Column(db.Boolean, default=False)
    is_deleted = db.Column(db.Boolean, default=False)
    is_edited = db.Column(db.Boolean, default=False)
    edit_count = db.Column(db.Integer, default=0)
    reply_to_id = db.Column(db.Integer, db.ForeignKey("message.id"), nullable=True)
    is_pinned = db.Column(db.Boolean, default=False, index=True)
    pinned_at = db.Column(db.DateTime, nullable=True)
    location_name = db.Column(db.String(120), default="")
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # ================================================================
    # ДОБАВЛЕНО: ПОЛЯ ДЛЯ ШИФРОВАНИЯ
    # ================================================================
    encrypted_key = db.Column(db.Text, nullable=True)  # зашифрованный RSA-ключ AES (base64)
    iv = db.Column(db.String(44), nullable=True)  # вектор инициализации AES (base64)
    is_encrypted = db.Column(db.Boolean, default=False)  # флаг шифрования

    # Relationships - исправлено
    reply_to = db.relationship("Message", remote_side=[id], backref=db.backref("replies", lazy="dynamic"))

    sender = db.relationship("User", foreign_keys=[sender_id], back_populates="sent_messages")
    receiver = db.relationship("User", foreign_keys=[receiver_id], back_populates="received_messages")


class MessageReaction(db.Model):
    __tablename__ = 'message_reaction'
    id = db.Column(db.Integer, primary_key=True)
    message_id = db.Column(db.Integer, db.ForeignKey("message.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    reaction = db.Column(db.String(10), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('message_id', 'user_id', 'reaction', name='uq_message_reaction'),)
    user = db.relationship("User", foreign_keys=[user_id])


class SavedMessage(db.Model):
    """Сообщение, сохранённое пользователем в «Избранное»."""
    __tablename__ = 'saved_message'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    message_id = db.Column(db.Integer, db.ForeignKey("message.id"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('user_id', 'message_id', name='uq_saved_message'),)
    message = db.relationship("Message", backref=db.backref("saved_by", lazy="dynamic"))


class Group(db.Model):
    __tablename__ = 'group'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    slug = db.Column(db.String(120), unique=True, nullable=False)
    description = db.Column(db.Text, default="")
    preset_avatar = db.Column(db.Integer, default=1)
    cover = db.Column(db.String(300), default="")
    owner_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    is_private = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    members = db.relationship("User", secondary=group_members, backref="groups", lazy="dynamic")
    posts = db.relationship("GroupPost", backref="group", lazy="dynamic", cascade="all,delete")

    @property
    def member_count(self) -> int:
        return self.members.count()

    @property
    def avatar_url(self) -> str:
        if self.preset_avatar and self.preset_avatar in PRESET_GROUP_AVATARS:
            return PRESET_GROUP_AVATARS[self.preset_avatar]
        return PRESET_GROUP_AVATARS[1]

    def set_preset_avatar(self, avatar_num: int) -> bool:
        if avatar_num in PRESET_GROUP_AVATARS:
            self.preset_avatar = avatar_num
            return True
        return False


class GroupPost(db.Model):
    __tablename__ = 'group_post'
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey("group.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    content = db.Column(db.Text, default="")
    media_url = db.Column(db.String(300), default="")
    media_type = db.Column(db.String(20), default="text")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    author = db.relationship("User")
    expiration = db.relationship("GroupPostExpiration", backref=db.backref("post_rel", uselist=False, overlaps="post"),
                                 uselist=False, cascade="all,delete", overlaps="post_rel")


class Channel(db.Model):
    __tablename__ = 'channel'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    slug = db.Column(db.String(120), unique=True, nullable=False)
    description = db.Column(db.Text, default="")
    preset_avatar = db.Column(db.Integer, default=1)
    cover = db.Column(db.String(300), default="")
    owner_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    is_nsfw = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    subscribers = db.relationship("User", secondary=channel_subs, backref="subscribed_channels", lazy="dynamic")
    posts = db.relationship("ChannelPost", backref="channel", lazy="dynamic", cascade="all,delete")

    @property
    def sub_count(self) -> int:
        return self.subscribers.count()

    @property
    def avatar_url(self) -> str:
        if self.preset_avatar and self.preset_avatar in PRESET_CHANNEL_AVATARS:
            return PRESET_CHANNEL_AVATARS[self.preset_avatar]
        return PRESET_CHANNEL_AVATARS[1]

    def set_preset_avatar(self, avatar_num: int) -> bool:
        if avatar_num in PRESET_CHANNEL_AVATARS:
            self.preset_avatar = avatar_num
            return True
        return False


class ChannelPost(db.Model):
    __tablename__ = 'channel_post'
    id = db.Column(db.Integer, primary_key=True)
    channel_id = db.Column(db.Integer, db.ForeignKey("channel.id"), nullable=False)
    content = db.Column(db.Text, default="")
    media_url = db.Column(db.String(300), default="")
    media_type = db.Column(db.String(20), default="text")
    views = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expiration = db.relationship("ChannelPostExpiration", backref=db.backref("post_rel", uselist=False, overlaps="post"),
                                 uselist=False, cascade="all,delete", overlaps="post_rel")


class Notification(db.Model):
    __tablename__ = 'notification'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    from_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    type = db.Column(db.String(30), nullable=False)
    post_id = db.Column(db.Integer, db.ForeignKey("post.id"), nullable=True)
    call_id = db.Column(db.Integer, db.ForeignKey("call.id"), nullable=True)
    text = db.Column(db.String(300), default="")
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    from_user = db.relationship("User", foreign_keys=[from_user_id])
    call = db.relationship("Call", foreign_keys=[call_id])


class UserAchievement(db.Model):
    __tablename__ = 'user_achievement'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    achievement_type = db.Column(db.String(50), nullable=False)
    achieved_at = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship("User", backref="achievements")

    # Удобные алиасы: шаблоны обращаются к ach.type / ach.earned_at
    @property
    def type(self) -> str:
        return self.achievement_type

    @property
    def earned_at(self) -> datetime:
        return self.achieved_at


# ================================================================
# НАЧАЛО_ДОБАВЛЕНО_НОВЫЕ_МОДЕЛИ
# ================================================================

class IPBan(db.Model):
    """Блокировка IP-адресов для борьбы с мультиаккаунтами"""
    __tablename__ = 'ip_ban'
    id = db.Column(db.Integer, primary_key=True)
    ip_address = db.Column(db.String(45), nullable=False, unique=True)
    reason = db.Column(db.String(200), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=True)
    is_active = db.Column(db.Boolean, default=True)


class SpamPattern(db.Model):
    """Спам-слова и регулярные выражения для автоматической фильтрации"""
    __tablename__ = 'spam_pattern'
    id = db.Column(db.Integer, primary_key=True)
    pattern = db.Column(db.String(200), nullable=False, unique=True)
    is_regex = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class PendingPost(db.Model):
    """Посты, ожидающие премодерации (для новых пользователей)"""
    __tablename__ = 'pending_post'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    content = db.Column(db.Text, default="")
    media_url = db.Column(db.String(300), default="")
    media_type = db.Column(db.String(20), default="text")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    status = db.Column(db.String(20), default='pending')  # pending, approved, rejected
    moderated_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    moderated_at = db.Column(db.DateTime, nullable=True)
    moderation_comment = db.Column(db.String(300), default="")
    user = db.relationship('User', foreign_keys=[user_id])
    moderator = db.relationship('User', foreign_keys=[moderated_by])


class PendingComment(db.Model):
    """Комментарии, ожидающие премодерации"""
    __tablename__ = 'pending_comment'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    post_id = db.Column(db.Integer, db.ForeignKey('post.id'), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    status = db.Column(db.String(20), default='pending')
    moderated_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    moderated_at = db.Column(db.DateTime, nullable=True)
    moderation_comment = db.Column(db.String(300), default="")
    user = db.relationship('User', foreign_keys=[user_id])
    post = db.relationship('Post', foreign_keys=[post_id])
    moderator = db.relationship('User', foreign_keys=[moderated_by])


class AuditLog(db.Model):
    """Журнал действий администрации и службы безопасности."""
    __tablename__ = 'audit_log'
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    action = db.Column(db.String(60), nullable=False)
    target_type = db.Column(db.String(30), default="")
    target_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.String(500), default="")
    ip_address = db.Column(db.String(45), default="")
    user_agent = db.Column(db.String(200), default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)
    actor = db.relationship("User", foreign_keys=[actor_id])


class SiteSetting(db.Model):
    """Простые настройки сайта (режим обслуживания, регистрация и т.п.)."""
    __tablename__ = 'site_setting'
    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.Text, default="")
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Bookmark(db.Model):
    __tablename__ = 'bookmark'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    post_id = db.Column(db.Integer, db.ForeignKey("post.id"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('user_id', 'post_id', name='uq_bookmark'),)
    post = db.relationship("Post", backref=db.backref("bookmarks", lazy="dynamic"))


class PostFeedback(db.Model):
    """Обратная связь по посту: «Не интересно» и обучение ленты."""
    __tablename__ = 'post_feedback'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    post_id = db.Column(db.Integer, db.ForeignKey("post.id"), nullable=False, index=True)
    action = db.Column(db.String(20), default="not_interested")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('user_id', 'post_id', name='uq_post_feedback'),)


class FeedPreference(db.Model):
    """Выученные предпочтения ленты: автор или хэштег с весом."""
    __tablename__ = 'feed_preference'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    kind = db.Column(db.String(20), nullable=False)
    value = db.Column(db.String(120), nullable=False)
    weight = db.Column(db.Integer, default=0)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('user_id', 'kind', 'value', name='uq_feed_preference'),)


class BotUpdate(db.Model):
    """Очередь апдейтов для ботов (если вебхук не настроен)."""
    __tablename__ = 'bot_update'
    id = db.Column(db.Integer, primary_key=True)
    bot_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    payload = db.Column(db.Text, nullable=False)
    is_delivered = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, index=True)


class Poll(db.Model):
    __tablename__ = 'poll'
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("post.id"), nullable=False, unique=True, index=True)
    question = db.Column(db.String(300), nullable=False)
    is_multiple = db.Column(db.Boolean, default=False)
    ends_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    options = db.relationship("PollOption", backref="poll", lazy="dynamic",
                              cascade="all, delete-orphan")
    post = db.relationship("Post", backref=db.backref("poll", uselist=False))

    @property
    def total_votes(self) -> int:
        return PollVote.query.filter_by(poll_id=self.id).count()

    def voted_option_ids(self, user) -> list:
        if not user or not getattr(user, "is_authenticated", False):
            return []
        return [v.option_id for v in PollVote.query.filter_by(poll_id=self.id, user_id=user.id).all()]

    def is_closed(self) -> bool:
        return bool(self.ends_at and self.ends_at < datetime.utcnow())


class PollOption(db.Model):
    __tablename__ = 'poll_option'
    id = db.Column(db.Integer, primary_key=True)
    poll_id = db.Column(db.Integer, db.ForeignKey("poll.id"), nullable=False, index=True)
    text = db.Column(db.String(200), nullable=False)
    votes = db.relationship("PollVote", backref="option", lazy="dynamic",
                            cascade="all, delete-orphan")

    @property
    def votes_count(self) -> int:
        return self.votes.count()


class PollVote(db.Model):
    __tablename__ = 'poll_vote'
    id = db.Column(db.Integer, primary_key=True)
    poll_id = db.Column(db.Integer, db.ForeignKey("poll.id"), nullable=False, index=True)
    option_id = db.Column(db.Integer, db.ForeignKey("poll_option.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('option_id', 'user_id', name='uq_poll_vote'),)


class PostReaction(db.Model):
    __tablename__ = 'post_reaction'
    id = db.Column(db.Integer, primary_key=True)
    post_id = db.Column(db.Integer, db.ForeignKey("post.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    reaction = db.Column(db.String(10), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('post_id', 'user_id', name='uq_post_reaction'),)


class CommentLike(db.Model):
    __tablename__ = 'comment_like'
    id = db.Column(db.Integer, primary_key=True)
    comment_id = db.Column(db.Integer, db.ForeignKey("comment.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('comment_id', 'user_id', name='uq_comment_like'),)


# ──────────────────────────────────────────────────────────────────────────────
#  Template Filters
# ──────────────────────────────────────────────────────────────────────────────

@app.template_filter('timeago')
def timeago_filter(date):
    if not date:
        return 'recently'
    now = datetime.utcnow()
    diff = now - date
    if diff.days > 365:
        return f"{diff.days // 365}y ago"
    elif diff.days > 30:
        return f"{diff.days // 30}mo ago"
    elif diff.days > 0:
        return f"{diff.days}d ago"
    elif diff.seconds > 3600:
        return f"{diff.seconds // 3600}h ago"
    elif diff.seconds > 60:
        return f"{diff.seconds // 60}m ago"
    else:
        return "just now"


@app.template_filter('format_date')
def format_date_filter(date, format='%b %d, %Y'):
    return date.strftime(format) if date else ''


@app.template_filter('format_time')
def format_time_filter(date, format='%H:%M'):
    return date.strftime(format) if date else ''


@app.template_filter('escape_js')
def escape_js_filter(text):
    if not text:
        return ""
    return escape(str(text)).replace('\\', '\\\\').replace("'", "\\'").replace('"', '\\"')


# ──────────────────────────────────────────────────────────────────────────────
#  Auth loader
# ──────────────────────────────────────────────────────────────────────────────

@login_mgr.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# ──────────────────────────────────────────────────────────────────────────────
#  Context Processors
# ──────────────────────────────────────────────────────────────────────────────

@app.context_processor
def inject_globals():
    unread = 0
    notif_count = 0
    stats = {}
    if current_user.is_authenticated:
        unread = Message.query.filter_by(
            receiver_id=current_user.id, is_read=False, is_deleted=False).count()
        notif_count = Notification.query.filter_by(
            user_id=current_user.id, is_read=False).count()
        if current_user.is_admin or current_user.is_developer or current_user.is_curator or current_user.is_moderator:
            stats['total_reports'] = Report.query.filter_by(status='pending').count()
            stats['pending_verification'] = VerificationRequest.query.filter_by(status='pending').count()
            stats['pending_admin_apps'] = AdminApplication.query.filter_by(status='pending').count()
            stats['banned_users'] = User.query.filter_by(is_banned=True).count()
            stats['active_banners'] = InfoBanner.query.filter_by(is_active=True).count()
    return dict(
        unread_messages=unread,
        notif_count=notif_count,
        stats=stats,
        csrf_token=generate_csrf,
        notification_link=notification_link,
        notification_icon=notification_icon,
        notification_text=notification_text,
        now=datetime.utcnow(),
        is_production=is_production,
        preset_avatars=PRESET_AVATARS,
        preset_covers=PRESET_COVERS,
        preset_group_avatars=PRESET_GROUP_AVATARS,
        preset_channel_avatars=PRESET_CHANNEL_AVATARS,
        bot_commands_count=lambda bot: len(bot_commands_list(bot)),
        allow_media=ALLOW_MEDIA,
        allow_avatars=ALLOW_AVATARS,
        db_quota_mb=DB_QUOTA_MB,
        comment_likes_count=lambda comment: CommentLike.query.filter_by(comment_id=comment.id).count(),
        comment_liked=lambda comment, user: bool(
            user.is_authenticated and CommentLike.query.filter_by(
                comment_id=comment.id, user_id=user.id).first()),
    )


# ──────────────────────────────────────────────────────────────────────────────
#  DDoS Protection
# ──────────────────────────────────────────────────────────────────────────────

_req_log: Dict[str, List[float]] = defaultdict(list)
_blocked_ips: set = set()
_fail_log: Dict[str, List[float]] = defaultdict(list)


@app.before_request
def ddos_shield():
    ip = get_client_ip()
    # ================================================================
    # НАЧАЛО_ДОБАВЛЕНО_IP_BAN_CHECK
    # ================================================================
    # Проверка IP-бана
    if check_ip_block(ip):
        abort(403, description="Ваш IP-адрес заблокирован")
    # ================================================================
    # КОНЕЦ_ДОБАВЛЕНО_IP_BAN_CHECK
    # ================================================================
    if ip in _blocked_ips:
        abort(429)
    now = time.time()
    window = [t for t in _req_log[ip] if now - t < 10]
    window.append(now)
    _req_log[ip] = window
    if len(window) > 200:
        _blocked_ips.add(ip)
        app.logger.warning(f"[DDoS] Blocked IP: {mask_sensitive_data(ip)}")
        abort(429)
    if request.content_length and request.content_length > app.config["MAX_CONTENT_LENGTH"]:
        abort(413)


@app.before_request
def enforce_account_state():
    """Блокирует забаненных пользователей и поддерживает online/last_seen."""
    if not current_user.is_authenticated:
        return None
    if current_user.is_banned:
        logout_user()
        flash("Ваш аккаунт заблокирован. Обратитесь к администрации.", "error")
        return redirect(url_for("login"))
    now = datetime.utcnow()
    last_ping = session.get("_last_activity_ts")
    if not last_ping or now.timestamp() - last_ping > 60:
        current_user.last_seen = now
        current_user.is_online = True
        session["_last_activity_ts"] = now.timestamp()
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
    return None


@app.before_request
def maintenance_gate():
    """Режим обслуживания: сайт закрыт, кроме входа и панелей персонала."""
    if request.endpoint in ('static', 'healthz', 'login', 'login_2fa', 'maintenance'):
        return None
    if not site_flags().get("maintenance"):
        return None
    if current_user.is_authenticated and (current_user.is_admin or current_user.is_developer):
        return None
    return render_template("maintenance.html"), 503


@app.before_request
def storage_quota_gate():
    """Не даём заполнить диск: при превышении квоты блокируем записи."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    if request.endpoint in ("static", "login", "logout", "register", "login_2fa",
                            "healthz", "maintenance"):
        return None
    if request.path.startswith("/admin/storage"):
        return None
    if not storage_over_quota():
        return None
    message = (f"Хранилище заполнено (лимит {DB_QUOTA_MB} МБ). "
               "Новые записи временно недоступны — освободите место в админке.")
    if request.path.startswith("/api/") or request.is_json:
        return jsonify({"error": message}), 507
    flash(message, "error")
    return redirect(request.referrer or url_for("index"))


@app.before_request
def block_scanners():
    """Быстро отсекаем типовые сканеры и path traversal."""
    path = request.path.lower()
    if ".." in path or "\x00" in path:
        abort(404)
    suspicious = (
        "/.env", "/.git", "/wp-admin", "/wp-login", "/xmlrpc.php", "/phpmyadmin",
        "/vendor/", "/config.", "/backup", "/.aws", "/.ssh", "/admin.php",
        "/cgi-bin", "/shell", "/eval", "/actuator",
    )
    if path.startswith(suspicious):
        abort(404)
    return None


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    if request.path.startswith("/reset-password/"):
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
    else:
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if response.mimetype == "text/html":
        # no-cache (без no-store) — страница всегда проверяется на свежесть,
        # но браузер может держать её в bfcache: «назад» работает мгновенно.
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["Permissions-Policy"] = (
        "camera=(self), microphone=(self), geolocation=(), payment=()")
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["X-Permitted-Cross-Domain-Policies"] = "none"
    csp = [
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' https://cdn.socket.io https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com https://accounts.google.com https://oauth.vk.com https://login.yandex.ru",
        "style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com https://cdn.jsdelivr.net https://unpkg.com https://fonts.googleapis.com",
        "font-src 'self' data: https://cdnjs.cloudflare.com https://fonts.gstatic.com",
        "img-src 'self' data: blob: https:",
        "media-src 'self' blob:",
        "connect-src 'self' wss: ws: https://cdn.socket.io https://cdn.jsdelivr.net https://unpkg.com",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "frame-src https://oauth.vk.com https://accounts.google.com https://login.yandex.ru",
    ]
    response.headers["Content-Security-Policy"] = '; '.join(csp)
    return response


# ──────────────────────────────────────────────────────────────────────────────
#  Сжатие и кэширование статики (ускорение загрузки)
# ──────────────────────────────────────────────────────────────────────────────

COMPRESSIBLE_TYPES = (
    "text/html", "text/css", "text/javascript", "application/javascript",
    "application/json", "image/svg+xml", "text/plain", "application/manifest+json",
)

_STATIC_MIME = {
    ".js": "application/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json",
}


@app.before_request
def serve_precompressed_static():
    """Отдаёт заранее сжатые .gz-копии JS/CSS.

    Flask отдаёт статику потоком (direct_passthrough), поэтому обычный
    after_request её не сжимает. Здесь мы готовим .gz один раз и отдаём
    готовый файл — экономия ~70% трафика на main.js и calls.js.
    """
    path = request.path or ""
    if request.method != "GET" or not path.startswith("/static/"):
        return None
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".js", ".css", ".json", ".svg", ".webmanifest"):
        return None
    if "gzip" not in (request.headers.get("Accept-Encoding") or ""):
        return None
    rel = path[len("/static/"):]
    try:
        source = safe_path_join(app.static_folder, rel)
    except Exception:
        return None
    if not source or not os.path.isfile(source):
        return None
    gz_path = source + ".gz"
    try:
        if (not os.path.isfile(gz_path)
                or os.path.getmtime(gz_path) < os.path.getmtime(source)):
            with open(source, "rb") as src:
                payload = src.read()
            with open(gz_path, "wb") as raw:
                raw.write(gzip.compress(payload, compresslevel=6))
        response = send_file(gz_path, mimetype=_STATIC_MIME.get(ext, "application/octet-stream"),
                             conditional=True)
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Vary"] = "Accept-Encoding"
        response.headers["Cache-Control"] = "public, max-age=604800"
        return response
    except Exception:
        logger.debug("precompressed static failed for %s", rel, exc_info=True)
        return None


@app.after_request
def compress_and_cache(response):
    """gzip для текстовых ответов + длинный кэш для статики.

    Без этого HTML на 90 КБ и CSS уходили «как есть» — на мобильном
    интернете это ощутимая задержка.
    """
    try:
        # Статика: браузер не перекачивает файлы при каждом переходе
        if request.path.startswith("/static/"):
            if not response.headers.get("Cache-Control"):
                response.headers["Cache-Control"] = "public, max-age=604800"
        elif request.path in ("/sw.js", "/manifest.webmanifest"):
            response.headers["Cache-Control"] = "no-cache"

        if response.status_code != 200 or response.direct_passthrough:
            return response
        if response.headers.get("Content-Encoding"):
            return response
        if "gzip" not in (request.headers.get("Accept-Encoding") or ""):
            return response
        mimetype = (response.mimetype or "").lower()
        if not any(mimetype.startswith(item) for item in COMPRESSIBLE_TYPES):
            return response
        data = response.get_data()
        if len(data) < 800:
            return response
        compressed = gzip.compress(data, compresslevel=6)
        if len(compressed) >= len(data) * 0.95:
            return response
        response.set_data(compressed)
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Content-Length"] = str(len(compressed))
        response.headers["Vary"] = "Accept-Encoding"
        # Динамические страницы не кэшируем агрессивно
        if mimetype.startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache, must-revalidate"
    except Exception:
        logger.debug("compress_and_cache failed", exc_info=True)
    return response


# ──────────────────────────────────────────────────────────────────────────────
#  Декоратор для проверки прав администратора
# ──────────────────────────────────────────────────────────────────────────────

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or not (current_user.is_admin or current_user.is_developer):
            abort(403)
        return f(*args, **kwargs)

    return decorated_function


# ================================================================
# НАЧАЛО_ДОБАВЛЕНО_МОДЕРАТОРСКИЙ_ДЕКОРАТОР
# ================================================================

def moderator_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401)
        if not (current_user.is_moderator or current_user.is_curator
                or current_user.is_admin or current_user.is_developer):
            abort(403)
        return f(*args, **kwargs)

    return decorated_function


def staff_required(f):
    """Администратор или разработчик."""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            abort(401)
        if not (current_user.is_admin or current_user.is_developer):
            abort(403)
        return f(*args, **kwargs)

    return decorated_function


def developer_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_developer:
            abort(403)
        return f(*args, **kwargs)

    return decorated_function


# ================================================================
# КОНЕЦ_ДОБАВЛЕНО_МОДЕРАТОРСКИЙ_ДЕКОРАТОР
# ================================================================


# ──────────────────────────────────────────────────────────────────────────────
#  Google OAuth Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/login/google")
def login_google():
    if not GOOGLE_CLIENT_ID or not GOOGLE_CLIENT_SECRET:
        flash("Google авторизация временно недоступна", "error")
        return redirect(url_for("login"))
    redirect_uri = url_for("google_callback", _external=True)
    return oauth.google.authorize_redirect(redirect_uri)


@app.route("/login/google/callback")
def google_callback():
    try:
        token = oauth.google.authorize_access_token()
        user_info = oauth.google.parse_id_token(token)
        google_id = user_info.get('sub')
        email = user_info.get('email', '')
        name = user_info.get('name', '')
        avatar = user_info.get('picture', '')
        if not google_id:
            flash("Не удалось получить данные от Google", "error")
            return redirect(url_for("login"))
        existing_google = UserGoogle.query.filter_by(google_id=google_id).first()
        if existing_google:
            user = existing_google.user
            if user.is_banned:
                flash("Пользователь заблокирован", "error")
                return redirect(url_for("login"))
            login_user(user, remember=True)
            flash(f"Добро пожаловать, {escape_html(user.display_name or user.username)}!", "success")
            return redirect(url_for("index"))
        existing_user = None
        if email:
            existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            google_conn = UserGoogle(user_id=existing_user.id, google_id=google_id, google_email=email)
            db.session.add(google_conn)
            db.session.commit()
            login_user(existing_user, remember=True)
            flash(f"Аккаунт Google привязан к {escape_html(existing_user.username)}!", "success")
            return redirect(url_for("index"))
        username = re.sub(r'[^a-zA-Z0-9_]', '_', name.lower())[:30] if name else f"google_{google_id[:8]}"
        new_user = create_user_from_oauth(email, username, name, avatar)
        db.session.commit()
        google_conn = UserGoogle(user_id=new_user.id, google_id=google_id, google_email=email)
        db.session.add(google_conn)
        db.session.commit()
        login_user(new_user, remember=True)
        flash("Успешная регистрация через Google!", "success")
        return redirect(url_for("index"))
    except Exception as e:
        logger.error(f"Google OAuth error: {e}")
        flash("Ошибка при авторизации через Google", "error")
        return redirect(url_for("login"))


# ──────────────────────────────────────────────────────────────────────────────
#  Yandex OAuth Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/login/yandex")
def login_yandex():
    if not YANDEX_CLIENT_ID or not YANDEX_CLIENT_SECRET:
        flash("Яндекс авторизация временно недоступна", "error")
        return redirect(url_for("login"))
    redirect_uri = f"{BASE_URL}/login/yandex/callback"
    return oauth.yandex.authorize_redirect(redirect_uri)


@app.route("/login/yandex/callback")
def yandex_callback():
    try:
        token = oauth.yandex.authorize_access_token()
        resp = oauth.yandex.get('info')
        user_info = resp.json()
        yandex_id = str(user_info.get('id', ''))
        email = user_info.get('default_email', '')
        login = user_info.get('login', '')
        name = user_info.get('real_name', '') or user_info.get('display_name', '') or login
        avatar_url = user_info.get('avatar_url', '')
        if not yandex_id:
            flash("Не удалось получить данные от Яндекса", "error")
            return redirect(url_for("login"))
        existing_yandex = UserYandex.query.filter_by(yandex_id=yandex_id).first()
        if existing_yandex:
            user = existing_yandex.user
            if user.is_banned:
                flash("Пользователь заблокирован", "error")
                return redirect(url_for("login"))
            login_user(user, remember=True)
            flash(f"Добро пожаловать, {escape_html(user.display_name or user.username)}!", "success")
            return redirect(url_for("index"))
        existing_user = None
        if email:
            existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            yandex_conn = UserYandex(user_id=existing_user.id, yandex_id=yandex_id, yandex_email=email,
                                     yandex_login=login)
            db.session.add(yandex_conn)
            db.session.commit()
            login_user(existing_user, remember=True)
            flash(f"Аккаунт Яндекса привязан к {escape_html(existing_user.username)}!", "success")
            return redirect(url_for("index"))
        username = re.sub(r'[^a-zA-Z0-9_]', '_', login)[:30] if login else f"yandex_{yandex_id[:8]}"
        new_user = create_user_from_oauth(email, username, name, avatar_url)
        yandex_conn = UserYandex(user_id=new_user.id, yandex_id=yandex_id, yandex_email=email, yandex_login=login)
        db.session.add(yandex_conn)
        db.session.commit()
        login_user(new_user, remember=True)
        flash("Успешная регистрация через Яндекс!", "success")
        return redirect(url_for("index"))
    except Exception as e:
        logger.error(f"Yandex OAuth error: {e}")
        flash("Ошибка при авторизации через Яндекс", "error")
        return redirect(url_for("login"))


# ──────────────────────────────────────────────────────────────────────────────
#  VK OAuth Routes
# ──────────────────────────────────────────────────────────────────────────────

VK_REDIRECT_URI = f"{BASE_URL}/login/vk/callback"


@app.route("/login/vk")
def login_vk():
    from urllib.parse import quote
    code_verifier, code_challenge = generate_pkce_pair()
    session['vk_code_verifier'] = code_verifier
    session['vk_oauth_state'] = secrets.token_urlsafe(32)
    auth_url = (f"https://id.vk.ru/authorize?response_type=code&client_id={VK_CLIENT_ID}&"
                f"redirect_uri={quote(VK_REDIRECT_URI)}&scope=email&state={session['vk_oauth_state']}&"
                f"code_challenge={code_challenge}&code_challenge_method=S256&lang_id=0")
    return redirect(auth_url)


@app.route("/login/vk/callback")
def login_vk_callback():
    code = request.args.get("code")
    error = request.args.get("error")
    error_description = request.args.get("error_description")
    state = request.args.get("state")
    device_id = request.args.get("device_id")
    expected_state = session.pop('vk_oauth_state', None)
    code_verifier = session.pop('vk_code_verifier', None)
    if not expected_state or state != expected_state:
        flash("Ошибка безопасности при авторизации", "error")
        return redirect(url_for("login"))
    if error:
        flash(f"Ошибка авторизации ВК: {error_description or error}", "error")
        return redirect(url_for("login"))
    if not code:
        flash("Не получен код авторизации", "error")
        return redirect(url_for("login"))
    if not code_verifier:
        flash("Ошибка: отсутствует code_verifier", "error")
        return redirect(url_for("login"))
    try:
        token_url = "https://id.vk.ru/oauth2/auth"
        params = {"grant_type": "authorization_code", "client_id": VK_CLIENT_ID,
                  "client_secret": VK_CLIENT_SECRET, "code": code, "code_verifier": code_verifier,
                  "redirect_uri": VK_REDIRECT_URI}
        if device_id:
            params["device_id"] = device_id
        response = requests.post(token_url, data=params)
        token_data = response.json()
        if "error" in token_data:
            flash(f"Ошибка получения токена: {token_data.get('error_description', token_data.get('error'))}", "error")
            return redirect(url_for("login"))
        access_token = token_data.get("access_token")
        vk_user_id = str(token_data.get("user_id", ""))
        email = token_data.get("email", "")
        if not vk_user_id:
            flash("Не удалось получить ID пользователя VK", "error")
            return redirect(url_for("login"))
        user_info_url = "https://id.vk.ru/oauth2/user_info"
        user_info_params = {"access_token": access_token, "client_id": VK_CLIENT_ID}
        user_response = requests.get(user_info_url, params=user_info_params)
        user_data = user_response.json()
        first_name = ""
        last_name = ""
        vk_avatar = ""
        if "user" in user_data:
            vk_user = user_data["user"]
            first_name = vk_user.get("first_name", "")
            last_name = vk_user.get("last_name", "")
            vk_avatar = vk_user.get("avatar", "")
        display_name = f"{first_name} {last_name}".strip() or f"user_{vk_user_id}"
        existing_vk = UserVK.query.filter_by(vk_id=vk_user_id).first()
        if existing_vk:
            user = existing_vk.user
            if user.is_banned:
                flash("Пользователь заблокирован", "error")
                return redirect(url_for("login"))
            login_user(user, remember=True)
            flash(f"Добро пожаловать, {escape_html(user.display_name or user.username)}!", "success")
            return redirect(url_for("index"))
        existing_user = None
        if email:
            existing_user = User.query.filter_by(email=email).first()
        if existing_user:
            vk_conn = UserVK(user_id=existing_user.id, vk_id=vk_user_id, vk_access_token=access_token, vk_email=email)
            db.session.add(vk_conn)
            db.session.commit()
            login_user(existing_user, remember=True)
            flash(f"Аккаунт ВКонтакте привязан к {escape_html(existing_user.username)}!", "success")
            return redirect(url_for("index"))
        username = re.sub(r'[^a-zA-Z0-9_]', '_', display_name.lower().replace(" ", "_"))[:30]
        new_user = create_user_from_oauth(email, username, display_name, vk_avatar)
        vk_conn = UserVK(user_id=new_user.id, vk_id=vk_user_id, vk_access_token=access_token, vk_email=email)
        db.session.add(vk_conn)
        db.session.commit()
        login_user(new_user, remember=True)
        flash("Успешная регистрация через ВКонтакте!", "success")
        return redirect(url_for("index"))
    except Exception as e:
        logger.error(f"VK callback error: {e}")
        db.session.rollback()
        flash("Произошла ошибка при авторизации", "error")
        return redirect(url_for("login"))


# ──────────────────────────────────────────────────────────────────────────────
#  OAuth Settings Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/settings/oauth")
@login_required
def settings_oauth():
    google_conn = UserGoogle.query.filter_by(user_id=current_user.id).first()
    yandex_conn = UserYandex.query.filter_by(user_id=current_user.id).first()
    vk_conn = UserVK.query.filter_by(user_id=current_user.id).first()
    return render_template("settings/oauth.html", google_conn=google_conn, yandex_conn=yandex_conn, vk_conn=vk_conn)


@app.route("/settings/google/disconnect", methods=["POST"])
@login_required
def disconnect_google():
    google_conn = UserGoogle.query.filter_by(user_id=current_user.id).first()
    if google_conn:
        db.session.delete(google_conn)
        db.session.commit()
        flash("Аккаунт Google отключен", "success")
    return redirect(url_for("settings_oauth"))


@app.route("/settings/yandex/disconnect", methods=["POST"])
@login_required
def disconnect_yandex():
    yandex_conn = UserYandex.query.filter_by(user_id=current_user.id).first()
    if yandex_conn:
        db.session.delete(yandex_conn)
        db.session.commit()
        flash("Аккаунт Яндекса отключен", "success")
    return redirect(url_for("settings_oauth"))


@app.route("/settings/vk/disconnect", methods=["POST"])
@login_required
def disconnect_vk():
    vk_conn = UserVK.query.filter_by(user_id=current_user.id).first()
    if vk_conn:
        db.session.delete(vk_conn)
        db.session.commit()
        flash("Аккаунт VK отключен", "success")
    return redirect(url_for("settings_oauth"))


# ──────────────────────────────────────────────────────────────────────────────
#  QR Code Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/qr/scan", methods=["GET"])
@login_required
def scan_qr_page():
    return render_template("scan_qr.html")


@app.route("/qr/search", methods=["POST"])
@login_required
def search_by_qr():
    data = request.get_json(silent=True) or {}
    if not data:
        return jsonify({"error": "No data provided"}), 400
    qr_data = data.get("qr_data", "").strip()
    if len(qr_data) > 200:
        return jsonify({"error": "QR data too long"}), 400
    username = None
    if re.match(r'^[a-zA-Z0-9_]{3,40}$', qr_data):
        username = qr_data
    elif qr_data.startswith("kildear://user/"):
        username = qr_data.replace("kildear://user/", "")[:40]
    elif '/u/' in qr_data:
        parts = qr_data.split('/u/')
        if len(parts) > 1:
            username = parts[1].split('/')[0].split('?')[0][:40]
    elif '/profile/' in qr_data:
        parts = qr_data.split('/profile/')
        if len(parts) > 1:
            username = parts[1].split('/')[0].split('?')[0][:40]
    if not username or not safe_validate_username(username):
        return jsonify({"error": "Invalid QR code format"}), 400
    user = User.query.filter(func.lower(User.username) == username.lower()).first()
    if not user:
        return jsonify({"error": "User not found"}), 404
    if current_user.is_blocked(user):
        return jsonify({"error": "You have blocked this user"}), 403
    if user.is_banned:
        return jsonify({"error": "This user is banned"}), 403
    return jsonify({
        "success": True,
        "user": {
            "id": user.id,
            "username": user.username,
            "display_name": escape_html(user.display_name or user.username),
            "avatar": user.avatar_url,
            "bio": escape_html(user.bio),
            "is_following": current_user.is_following(user),
            "follower_count": user.follower_count,
            "following_count": user.following_count,
            "post_count": user.post_count,
            "is_verified": user.is_verified
        }
    })


@app.route("/user/<int:user_id>/qrcode")
@login_required
def generate_user_qrcode(user_id):
    user = User.query.get_or_404(user_id)
    if current_user.is_blocked(user):
        return jsonify({"error": "Cannot view blocked user's QR code"}), 403
    if user.is_banned:
        return jsonify({"error": "User is banned"}), 403
    base_url = f"{request.scheme}://{request.host}"
    profile_url = f"{base_url}/u/{user.username}"
    qr_data = f"kildear://user/{user.username}\n{profile_url}"
    try:
        qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=10, border=4)
        qr.add_data(qr_data)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buffered = BytesIO()
        img.save(buffered, format="PNG")
        img_base64 = base64.b64encode(buffered.getvalue()).decode()
        return jsonify({
            "success": True,
            "qr_code": f"data:image/png;base64,{img_base64}",
            "data": qr_data,
            "username": user.username,
            "display_name": escape_html(user.display_name or user.username),
            "profile_url": profile_url
        })
    except Exception as e:
        logger.error(f"QR generation error: {e}")
        return jsonify({"success": False, "error": "Failed to generate QR code"}), 500


@app.route("/qr/generate", methods=["GET", "POST"])
@login_required
def generate_my_qrcode():
    """QR-код текущего пользователя (используется в настройках и профиле)."""
    return _build_qr_response(current_user)


def _build_qr_response(user):
    base_url = f"{request.scheme}://{request.host}"
    profile_url = f"{base_url}/u/{user.username}"
    qr_data = f"kildear://user/{user.username}\n{profile_url}"
    try:
        qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_L, box_size=10, border=4)
        qr.add_data(qr_data)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buffered = BytesIO()
        img.save(buffered, format="PNG")
        img_base64 = base64.b64encode(buffered.getvalue()).decode()
        return jsonify({
            "success": True,
            "qr_code": f"data:image/png;base64,{img_base64}",
            "data": qr_data,
            "username": user.username,
            "display_name": user.display_name or user.username,
            "profile_url": profile_url,
        })
    except Exception as e:
        logger.error(f"QR generation error: {e}")
        return jsonify({"success": False, "error": "Failed to generate QR code"}), 500

# ──────────────────────────────────────────────────────────────────────────────
#  Info Banner Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/admin/banners")
@login_required
@admin_required
def admin_banners():
    banners = InfoBanner.query.order_by(InfoBanner.order).all()
    return render_template("admin/banners.html", banners=banners)


@app.route("/admin/banners/create", methods=["POST"])
@login_required
@admin_required
def create_banner():
    try:
        title = escape_html(request.form.get("title", "").strip())
        content = escape_html(request.form.get("content", "").strip())[:5000]
        banner_type = request.form.get("banner_type", "info")
        order = int(request.form.get("order", 0))
        expires_days = request.form.get("expires_days", type=int)
        if not title or not content:
            flash("Заполните заголовок и содержание", "error")
            return redirect(url_for("admin_banners"))
        expires_at = None
        if expires_days and expires_days > 0:
            expires_at = datetime.utcnow() + timedelta(days=expires_days)
        existing = InfoBanner.query.filter_by(order=order).first()
        if existing:
            banners_to_update = InfoBanner.query.filter(InfoBanner.order >= order).all()
            for banner in banners_to_update:
                banner.order += 1
            db.session.commit()
        banner = InfoBanner(title=title, content=content, banner_type=banner_type, is_active=True,
                            order=order, created_by=current_user.id, expires_at=expires_at)
        db.session.add(banner)
        db.session.commit()
        flash(f"Баннер '{title}' создан", "success")
    except Exception as e:
        logger.error(f"Error creating banner: {e}")
        flash("Ошибка при создании баннера", "error")
    return redirect(url_for("admin_banners"))


@app.route("/admin/banners/<int:banner_id>/toggle", methods=["POST"])
@login_required
@admin_required
def toggle_banner(banner_id):
    banner = InfoBanner.query.get_or_404(banner_id)
    banner.is_active = not banner.is_active
    db.session.commit()
    status = "активен" if banner.is_active else "неактивен"
    flash(f"Баннер '{banner.title}' теперь {status}", "success")
    return redirect(url_for("admin_banners"))


@app.route("/admin/banners/<int:banner_id>/delete", methods=["POST"])
@login_required
@admin_required
def delete_banner(banner_id):
    banner = InfoBanner.query.get_or_404(banner_id)
    title = banner.title
    db.session.delete(banner)
    db.session.commit()
    flash(f"Баннер '{title}' удален", "success")
    return redirect(url_for("admin_banners"))


@app.route("/admin/banners/<int:banner_id>/edit", methods=["POST"])
@login_required
@admin_required
def edit_banner(banner_id):
    banner = InfoBanner.query.get_or_404(banner_id)
    try:
        banner.title = escape_html(request.form.get("title", "").strip())
        banner.content = escape_html(request.form.get("content", "").strip())
        banner.banner_type = request.form.get("banner_type", "info")
        expires_days = request.form.get("expires_days", type=int)
        if expires_days and expires_days > 0:
            banner.expires_at = datetime.utcnow() + timedelta(days=expires_days)
        else:
            banner.expires_at = None
        db.session.commit()
        flash(f"Баннер '{banner.title}' обновлен", "success")
    except Exception as e:
        logger.error(f"Error editing banner: {e}")
        flash("Ошибка при обновлении баннера", "error")
    return redirect(url_for("admin_banners"))


@app.route("/admin/banners/<int:banner_id>/data")
@login_required
@admin_required
def get_banner_data(banner_id):
    banner = InfoBanner.query.get_or_404(banner_id)
    return jsonify({"title": banner.title, "content": banner.content, "banner_type": banner.banner_type})


@app.route("/api/banners/active")
def get_active_banners():
    now = datetime.utcnow()
    banners = InfoBanner.query.filter(
        InfoBanner.is_active == True,
        or_(InfoBanner.expires_at.is_(None), InfoBanner.expires_at > now)
    ).order_by(InfoBanner.order).all()
    return jsonify(
        [{"id": b.id, "title": b.title, "content": b.content, "banner_type": b.banner_type, "order": b.order} for b in
         banners])


# ──────────────────────────────────────────────────────────────────────────────
#  API Routes for Notifications
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/api/unread_counts")
@login_required
def unread_counts():
    notif_count = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
    msg_count = Message.query.filter_by(receiver_id=current_user.id, is_read=False, is_deleted=False).count()
    voice_count = VoiceMessage.query.filter_by(receiver_id=current_user.id, is_read=False).count()
    return jsonify({"notifications": notif_count, "messages": msg_count, "voice_messages": voice_count})


@app.route("/api/mark_notification_read/<int:notif_id>", methods=["POST"])
@login_required
def mark_notification_read(notif_id):
    notif = Notification.query.filter_by(id=notif_id, user_id=current_user.id).first()
    if notif:
        notif.is_read = True
        db.session.commit()
        return jsonify({"success": True})
    return jsonify({"error": "Notification not found"}), 404


@app.route("/api/mark_all_notifications_read", methods=["POST"])
@login_required
def mark_all_notifications_read():
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update({"is_read": True})
    db.session.commit()
    return jsonify({"success": True})


# ──────────────────────────────────────────────────────────────────────────────
#  Verification Request Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/verification/request", methods=["GET", "POST"])
@login_required
def request_verification():
    if current_user.is_verified:
        flash("Вы уже верифицированы!", "info")
        return redirect(url_for("profile", username=current_user.username))
    existing_request = VerificationRequest.query.filter_by(user_id=current_user.id, status='pending').first()
    if existing_request:
        flash("У вас уже есть активная заявка на верификацию", "warning")
        return redirect(url_for("profile", username=current_user.username))
    if request.method == "POST":
        reason = escape_html(request.form.get("reason", "").strip())
        if not reason or len(reason) < 10:
            flash("Пожалуйста, опишите причину получения верификации (минимум 10 символов)", "error")
            return render_template("verification_request.html")
        if len(reason) > 500:
            flash("Текст не должен превышать 500 символов", "error")
            return render_template("verification_request.html")
        verification_request = VerificationRequest(user_id=current_user.id, reason=reason)
        db.session.add(verification_request)
        db.session.commit()
        flash("Заявка на верификацию отправлена! Администраторы рассмотрят её в ближайшее время.", "success")
        return redirect(url_for("profile", username=current_user.username))
    return render_template("verification_request.html")


# ──────────────────────────────────────────────────────────────────────────────
#  Admin Application Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/apply", methods=["GET", "POST"])
@login_required
def apply_admin():
    if current_user.is_admin or current_user.is_moderator:
        flash("Вы уже являетесь администратором или модератором", "info")
        return redirect(url_for("index"))
    existing_application = AdminApplication.query.filter_by(user_id=current_user.id, status='pending').first()
    if existing_application:
        flash("У вас уже есть активная заявка", "warning")
        return redirect(url_for("index"))
    if request.method == "POST":
        position = request.form.get("position")
        contacts = escape_html(request.form.get("contacts", "").strip())
        about = escape_html(request.form.get("about", "").strip())
        experience = escape_html(request.form.get("experience", "").strip())
        if position not in ['admin', 'moderator']:
            flash("Выберите должность", "error")
            return render_template("apply_admin.html")
        if not contacts:
            flash("Укажите контакты для связи", "error")
            return render_template("apply_admin.html")
        if not about or len(about) < 50:
            flash("Опишите себя и причины (минимум 50 символов)", "error")
            return render_template("apply_admin.html")
        application = AdminApplication(user_id=current_user.id, position=position, contacts=contacts,
                                       about=about, experience=experience if experience else None)
        db.session.add(application)
        db.session.commit()
        flash("Заявка отправлена! Администраторы рассмотрят её и свяжутся с вами.", "success")
        return redirect(url_for("index"))
    return render_template("apply_admin.html")


# ──────────────────────────────────────────────────────────────────────────────
#  Custom Avatar/Cover Upload Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/profile/upload-avatar", methods=["POST"])
@login_required
def upload_custom_avatar():
    if not ALLOW_AVATARS:
        return jsonify({"error": "Загрузка аватарок отключена (экономия хранилища)"}), 403
    if not current_user.can_upload_custom_avatar:
        return jsonify(
            {"error": "У вас недостаточно подписчиков для загрузки своей аватарки. Нужно 1000 подписчиков."}), 403
    if 'avatar' not in request.files:
        return jsonify({"error": "Файл не выбран"}), 400
    file = request.files['avatar']
    if file.filename == '':
        return jsonify({"error": "Файл не выбран"}), 400
    avatar_url = save_custom_file(file, "custom_avatars")
    if not avatar_url:
        return jsonify({"error": "Неверный формат файла. Поддерживаются: PNG, JPG, JPEG, GIF, WEBP"}), 400
    if current_user.custom_avatar and current_user.custom_avatar.startswith('/static/uploads/custom_avatars/'):
        try:
            old_path = safe_path_join(app.config['UPLOAD_FOLDER'], 'custom_avatars',
                                      os.path.basename(current_user.custom_avatar.split('/')[-1]))
            if os.path.exists(old_path):
                os.remove(old_path)
        except:
            pass
    current_user.custom_avatar = avatar_url
    db.session.commit()
    flash("Аватарка успешно обновлена!", "success")
    return redirect(url_for("profile", username=current_user.username))


@app.route("/profile/upload-cover", methods=["POST"])
@login_required
def upload_custom_cover():
    if not ALLOW_AVATARS:
        return jsonify({"error": "Загрузка обложек отключена (экономия хранилища)"}), 403
    if not current_user.can_upload_custom_cover:
        return jsonify(
            {"error": "У вас недостаточно подписчиков для загрузки своей обложки. Нужно 5000 подписчиков."}), 403
    if 'cover' not in request.files:
        return jsonify({"error": "Файл не выбран"}), 400
    file = request.files['cover']
    if file.filename == '':
        return jsonify({"error": "Файл не выбран"}), 400
    cover_url = save_custom_file(file, "custom_covers")
    if not cover_url:
        return jsonify({"error": "Неверный формат файла. Поддерживаются: PNG, JPG, JPEG, GIF, WEBP"}), 400
    if current_user.custom_cover and current_user.custom_cover.startswith('/static/uploads/custom_covers/'):
        try:
            old_path = safe_path_join(app.config['UPLOAD_FOLDER'], 'custom_covers',
                                      os.path.basename(current_user.custom_cover.split('/')[-1]))
            if os.path.exists(old_path):
                os.remove(old_path)
        except:
            pass
    current_user.custom_cover = cover_url
    db.session.commit()
    flash("Обложка успешно обновлена!", "success")
    return redirect(url_for("profile", username=current_user.username))


@app.route("/profile/remove-custom-avatar", methods=["POST"])
@login_required
def remove_custom_avatar():
    if current_user.custom_avatar:
        current_user.custom_avatar = None
        db.session.commit()
        flash("Кастомная аватарка удалена", "success")
    return redirect(url_for("profile", username=current_user.username))


@app.route("/profile/remove-custom-cover", methods=["POST"])
@login_required
def remove_custom_cover():
    if current_user.custom_cover:
        current_user.custom_cover = None
        db.session.commit()
        flash("Кастомная обложка удалена", "success")
    return redirect(url_for("profile", username=current_user.username))


# ──────────────────────────────────────────────────────────────────────────────
#  Admin Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/admin/restore-backup", methods=["POST"])
@login_required
@admin_required
def admin_restore_backup():
    try:
        if 'backup_file' not in request.files:
            flash("Файл не выбран", "error")
            return redirect(url_for("admin_database"))
        file = request.files['backup_file']
        if file.filename == '':
            flash("Файл не выбран", "error")
            return redirect(url_for("admin_database"))
        if not file.filename.endswith('.db'):
            flash("Поддерживаются только файлы .db", "error")
            return redirect(url_for("admin_database"))
        db_path = os.path.join(basedir, 'instance', 'kildear.db')
        if os.path.exists(db_path):
            import shutil
            backup_name = f"auto_backup_before_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
            backup_path = os.path.join(basedir, 'instance', backup_name)
            shutil.copy2(db_path, backup_path)
            flash(f"Создана автоматическая резервная копия: {backup_name}", "info")
        file.save(db_path)
        flash("База данных восстановлена! Перезагрузите страницу.", "success")
    except Exception as e:
        logger.error(f"Restore error: {e}")
        flash("Ошибка при восстановлении", "error")
    return redirect(url_for("admin_database"))


@app.route("/admin/restore-backup/<filename>", methods=["POST"])
@login_required
@admin_required
def admin_restore_backup_file(filename):
    try:
        safe_filename = os.path.basename(filename)
        backup_path = os.path.join(basedir, 'instance', safe_filename)
        if not os.path.exists(backup_path):
            flash("Файл резервной копии не найден", "error")
            return redirect(url_for("admin_database"))
        db_path = os.path.join(basedir, 'instance', 'kildear.db')
        if os.path.exists(db_path):
            import shutil
            auto_backup = f"auto_backup_before_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
            auto_backup_path = os.path.join(basedir, 'instance', auto_backup)
            shutil.copy2(db_path, auto_backup_path)
            flash(f"Создана автоматическая резервная копия: {auto_backup}", "info")
        import shutil
        shutil.copy2(backup_path, db_path)
        flash(f"База данных восстановлена из {safe_filename}!", "success")
    except Exception as e:
        logger.error(f"Restore from file error: {e}")
        flash("Ошибка при восстановлении", "error")
    return redirect(url_for("admin_database"))


@app.route("/admin/download-backup/<filename>")
@login_required
@admin_required
def admin_download_backup(filename):
    try:
        safe_filename = os.path.basename(filename)
        backup_path = os.path.join(basedir, 'instance', safe_filename)
        if not os.path.exists(backup_path):
            flash("Файл не найден", "error")
            return redirect(url_for("admin_database"))
        return send_file(backup_path, as_attachment=True, download_name=safe_filename)
    except Exception as e:
        logger.error(f"Download error: {e}")
        flash("Ошибка при скачивании", "error")
        return redirect(url_for("admin_database"))


@app.route("/admin/delete-backup/<filename>", methods=["POST"])
@login_required
@admin_required
def admin_delete_backup(filename):
    try:
        safe_filename = os.path.basename(filename)
        backup_path = os.path.join(basedir, 'instance', safe_filename)
        if os.path.exists(backup_path):
            os.remove(backup_path)
            flash(f"Файл {safe_filename} удален", "success")
        else:
            flash("Файл не найден", "error")
    except Exception as e:
        logger.error(f"Delete error: {e}")
        flash("Ошибка при удалении", "error")
    return redirect(url_for("admin_database"))


@app.route("/admin/export-json")
@login_required
@admin_required
def admin_export_json():
    try:
        users = []
        for user in User.query.all():
            users.append({
                "id": user.id, "username": user.username, "email": user.email,
                "display_name": user.display_name, "bio": user.bio,
                "created_at": user.created_at.isoformat(), "is_verified": user.is_verified,
                "follower_count": user.follower_count
            })
        posts = []
        for post in Post.query.all():
            posts.append({
                "id": post.id, "user_id": post.user_id, "content": post.content,
                "created_at": post.created_at.isoformat(), "likes": post.like_count, "comments": post.comment_count
            })
        data = {"exported_at": datetime.utcnow().isoformat(), "users": users, "posts": posts,
                "total_users": len(users), "total_posts": len(posts)}
        response = jsonify(data)
        response.headers[
            'Content-Disposition'] = f'attachment; filename=kildear_export_{datetime.now().strftime("%Y%m%d_%H%M%S")}.json'
        return response
    except Exception as e:
        logger.error(f"Export error: {e}")
        flash("Ошибка при экспорте", "error")
        return redirect(url_for("admin_database"))


@app.route("/admin/make-admin", methods=["POST"])
@login_required
@admin_required
def admin_make_admin():
    try:
        username = request.form.get("username", "").strip()
        role = request.form.get("role", "admin")
        user = User.query.filter(func.lower(User.username) == username.lower()).first()
        if not user:
            flash(f"Пользователь {username} не найден", "error")
            return redirect(url_for("admin_admins"))
        if user.id == current_user.id:
            flash("Нельзя изменить свои права", "error")
            return redirect(url_for("admin_admins"))
        if role == "admin":
            user.is_admin = True
            user.is_moderator = False
            flash(f"Пользователь {user.username} назначен администратором", "success")
        elif role == "moderator":
            user.is_moderator = True
            user.is_admin = False
            flash(f"Пользователь {user.username} назначен модератором", "success")
        db.session.commit()
    except Exception as e:
        logger.error(f"Error making admin: {e}")
        flash("Ошибка при назначении", "error")
    return redirect(url_for("admin_admins"))


@app.route("/admin")
@login_required
@admin_required
def admin_dashboard():
    stats = {
        "total_users": User.query.count(),
        "total_posts": Post.query.count(),
        "total_comments": Comment.query.count(),
        "total_reports": Report.query.filter_by(status='pending').count(),
        "new_users_today": User.query.filter(
            User.created_at >= datetime.combine(datetime.utcnow().date(), datetime.min.time())).count(),
        "banned_users": User.query.filter_by(is_banned=True).count(),
        "pending_verification": VerificationRequest.query.filter_by(status='pending').count(),
        "pending_admin_apps": AdminApplication.query.filter_by(status='pending').count(),
        "active_banners": InfoBanner.query.filter_by(is_active=True).count(),
    }
    recent_users = User.query.order_by(User.created_at.desc()).limit(10).all()
    pending_reports = Report.query.filter_by(status='pending').order_by(Report.created_at.desc()).limit(20).all()
    recent_logins = LoginHistory.query.order_by(LoginHistory.created_at.desc()).limit(20).all()
    recent_verifications = VerificationRequest.query.order_by(VerificationRequest.created_at.desc()).limit(10).all()
    recent_applications = AdminApplication.query.order_by(AdminApplication.created_at.desc()).limit(10).all()
    db_info = {'type': 'sqlite' if SQLALCHEMY_DATABASE_URI.startswith('sqlite') else 'postgresql',
               'size_mb': 0, 'modified': None}
    if SQLALCHEMY_DATABASE_URI.startswith('sqlite'):
        db_path = SQLALCHEMY_DATABASE_URI.replace('sqlite:///', '')
        if os.path.exists(db_path):
            stat = os.stat(db_path)
            db_info['size_mb'] = round(stat.st_size / (1024 * 1024), 2)
            db_info['modified'] = datetime.fromtimestamp(stat.st_mtime)
    return render_template("admin/dashboard.html", stats=stats, recent_users=recent_users,
                           pending_reports=pending_reports, recent_logins=recent_logins,
                           recent_verifications=recent_verifications, recent_applications=recent_applications,
                           db_info=db_info, backups=_list_backups())


@app.route("/admin/users")
@login_required
@admin_required
def admin_users():
    page = request.args.get("page", 1, type=int)
    search = request.args.get("search", "")
    query = User.query
    if search:
        search_safe = f"%{escape_html(search)}%"
        query = query.filter(
            or_(User.username.ilike(search_safe), User.email.ilike(search_safe), User.display_name.ilike(search_safe)))
    users = query.order_by(User.created_at.desc()).paginate(page=page, per_page=20, error_out=False)
    return render_template("admin/users.html", users=users, search=search)


@app.route("/admin/user/<int:user_id>/toggle-ban", methods=["POST"])
@login_required
@admin_required
def admin_toggle_ban(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash("Нельзя забанить самого себя", "error")
        return redirect(url_for("admin_users"))
    user.is_banned = not user.is_banned
    db.session.commit()
    audit("user_ban" if user.is_banned else "user_unban", "user", user.id, user.username)
    status = "забанен" if user.is_banned else "разбанен"
    flash(f"Пользователь {user.username} {status}", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/user/<int:user_id>/toggle-admin", methods=["POST"])
@login_required
@admin_required
def admin_toggle_admin(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash("Нельзя изменить свои права администратора", "error")
        return redirect(url_for("admin_users"))
    user.is_admin = not user.is_admin
    db.session.commit()
    status = "назначен администратором" if user.is_admin else "лишен прав администратора"
    flash(f"Пользователь {user.username} {status}", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/user/<int:user_id>/toggle-moderator", methods=["POST"])
@login_required
@admin_required
def admin_toggle_moderator(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash("Нельзя изменить свои права", "error")
        return redirect(url_for("admin_users"))
    user.is_moderator = not user.is_moderator
    db.session.commit()
    status = "назначен модератором" if user.is_moderator else "лишен прав модератора"
    flash(f"Пользователь {user.username} {status}", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/user/<int:user_id>/toggle-verify", methods=["POST"])
@login_required
@admin_required
def admin_toggle_verify(user_id):
    user = User.query.get_or_404(user_id)
    user.is_verified = not user.is_verified
    db.session.commit()
    status = "верифицирован" if user.is_verified else "снята верификация"
    flash(f"Пользователь {user.username} {status}", "success")
    return redirect(request.referrer or url_for("admin_users"))


@app.route("/admin/user/<int:user_id>/delete", methods=["POST"])
@login_required
@admin_required
def admin_delete_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        flash("Нельзя удалить самого себя", "error")
        return redirect(url_for("admin_users"))
    username = user.username
    db.session.delete(user)
    db.session.commit()
    audit("user_delete", "user", user_id, username)
    flash(f"Пользователь {username} полностью удален", "success")
    return redirect(url_for("admin_users"))


@app.route("/admin/verification-requests")
@login_required
@admin_required
def admin_verification_requests():
    status = request.args.get("status", "pending")
    query = VerificationRequest.query
    if status != "all":
        query = query.filter_by(status=status)
    requests = query.order_by(VerificationRequest.created_at.desc()).all()
    return render_template("admin/verification_requests.html", requests=requests, current_status=status)


@app.route("/admin/verification-request/<int:request_id>/review", methods=["POST"])
@login_required
@admin_required
def admin_review_verification(request_id):
    verification_request = VerificationRequest.query.get_or_404(request_id)
    action = request.form.get("action")
    comment = escape_html(request.form.get("comment", ""))
    if action == "approve":
        verification_request.status = "approved"
        user = verification_request.user
        user.is_verified = True
        flash(f"Пользователь {user.username} верифицирован", "success")
        notif = Notification(user_id=user.id, from_user_id=current_user.id, type="verification",
                             text=f"Ваша заявка на верификацию одобрена! Поздравляем!")
        db.session.add(notif)
    elif action == "reject":
        verification_request.status = "rejected"
        flash(f"Заявка отклонена", "warning")
        notif = Notification(user_id=verification_request.user.id, from_user_id=current_user.id, type="verification",
                             text=f"Ваша заявка на верификацию отклонена. Причина: {comment if comment else 'Не соответствует критериям'}")
        db.session.add(notif)
    verification_request.admin_comment = comment
    verification_request.reviewed_at = datetime.utcnow()
    verification_request.reviewed_by = current_user.id
    db.session.commit()
    return redirect(url_for("admin_verification_requests"))


@app.route("/admin/applications")
@login_required
@admin_required
def admin_applications():
    status = request.args.get("status", "pending")
    query = AdminApplication.query
    if status != "all":
        query = query.filter_by(status=status)
    applications = query.order_by(AdminApplication.created_at.desc()).all()
    return render_template("admin/applications.html", applications=applications, current_status=status)


@app.route("/admin/application/<int:app_id>/review", methods=["POST"])
@login_required
@admin_required
def admin_review_application(app_id):
    application = AdminApplication.query.get_or_404(app_id)
    action = request.form.get("action")
    comment = escape_html(request.form.get("comment", ""))
    if action == "approve":
        application.status = "approved"
        user = application.user
        if application.position == "admin":
            user.is_admin = True
        elif application.position == "moderator":
            user.is_moderator = True
        flash(f"Заявка одобрена. Пользователь {user.username} назначен {application.position}ом", "success")
        notif = Notification(user_id=user.id, from_user_id=current_user.id, type="admin_approved",
                             text=f"Ваша заявка на должность {application.position} одобрена! Поздравляем!")
        db.session.add(notif)
    elif action == "reject":
        application.status = "rejected"
        flash(f"Заявка отклонена", "warning")
        notif = Notification(user_id=application.user.id, from_user_id=current_user.id, type="admin_rejected",
                             text=f"Ваша заявка на должность {application.position} отклонена. Причина: {comment if comment else 'Не соответствует требованиям'}")
        db.session.add(notif)
    application.admin_comment = comment
    application.reviewed_at = datetime.utcnow()
    application.reviewed_by = current_user.id
    db.session.commit()
    return redirect(url_for("admin_applications"))


@app.route("/admin/reports")
@login_required
@admin_required
def admin_reports():
    status = request.args.get("status", "pending")
    query = Report.query
    if status != "all":
        query = query.filter_by(status=status)
    reports = query.order_by(Report.created_at.desc()).all()
    return render_template("admin/reports.html", reports=reports, current_status=status)


@app.route("/admin/report/<int:report_id>/review", methods=["POST"])
@login_required
@admin_required
def admin_review_report(report_id):
    report = Report.query.get_or_404(report_id)
    action = request.form.get("action")
    if action == "dismiss":
        report.status = "dismissed"
        flash("Жалоба отклонена", "success")
    elif action == "approve":
        report.status = "reviewed"
        if report.reported_user_id:
            user = User.query.get(report.reported_user_id)
            if user:
                user.is_banned = True
                flash(f"Пользователь {user.username} забанен", "success")
    report.reviewed_at = datetime.utcnow()
    report.reviewed_by = current_user.id
    db.session.commit()
    return redirect(url_for("admin_reports"))


@app.route("/admin/verification")
@login_required
@admin_required
def admin_verification():
    page = request.args.get("page", 1, type=int)
    users = User.query.filter_by(is_verified=False, is_banned=False).order_by(User.created_at.desc()).paginate(
        page=page, per_page=20)
    return render_template("admin/verification.html", users=users)


@app.route("/admin/banned")
@login_required
@admin_required
def admin_banned():
    page = request.args.get("page", 1, type=int)
    users = User.query.filter_by(is_banned=True).order_by(User.last_seen.desc()).paginate(page=page, per_page=20)
    return render_template("admin/banned.html", users=users)


@app.route("/admin/admins")
@login_required
@admin_required
def admin_admins():
    admins = User.query.filter_by(is_admin=True).order_by(User.created_at).all()
    return render_template("admin/admins.html", admins=admins)


@app.route("/admin/roles", methods=["GET", "POST"])
@login_required
@staff_required
def admin_roles():
    """Управление ролями: администратор, куратор, модератор, разработчик."""
    roles = {
        "user": {"is_admin": False, "is_curator": False, "is_moderator": False, "is_developer": False},
        "moderator": {"is_admin": False, "is_curator": False, "is_moderator": True, "is_developer": False},
        "curator": {"is_admin": False, "is_curator": True, "is_moderator": True, "is_developer": False},
        "admin": {"is_admin": True, "is_curator": False, "is_moderator": False, "is_developer": False},
        "developer": {"is_admin": True, "is_curator": False, "is_moderator": False, "is_developer": True},
    }
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        role = request.form.get("role", "user")
        user = User.query.filter(func.lower(User.username) == username.lower()).first()
        if not user:
            flash(f"Пользователь {username} не найден", "error")
        elif user.id == current_user.id and role != "developer":
            flash("Нельзя понизить собственную роль", "error")
        elif role not in roles:
            flash("Неизвестная роль", "error")
        else:
            for key, value in roles[role].items():
                setattr(user, key, value)
            db.session.commit()
            audit("role_change", "user", user.id, f"{user.username} -> {role}")
            flash(f"Роль @{user.username} изменена: {role}", "success")
        return redirect(url_for("admin_roles"))

    staff = (User.query.filter(or_(User.is_admin == True, User.is_developer == True,
                                   User.is_curator == True, User.is_moderator == True))
             .order_by(User.username).all())
    return render_template("admin/roles.html", staff=staff, roles=list(roles.keys()))


@app.route("/admin/audit")
@login_required
@staff_required
def admin_audit():
    action = request.args.get("action", "")
    page = request.args.get("page", 1, type=int)
    query = AuditLog.query
    if action:
        query = query.filter_by(action=action)
    logs = query.order_by(AuditLog.created_at.desc()).paginate(page=page, per_page=50, error_out=False)
    actions = [row[0] for row in db.session.query(AuditLog.action).distinct().all()]
    return render_template("admin/audit.html", logs=logs, actions=sorted(actions),
                           current_action=action)


@app.route("/admin/storage", methods=["GET", "POST"])
@login_required
@staff_required
def admin_storage():
    """Панель хранилища: размеры, квоты, очистка медиа и сжатие БД."""
    if request.method == "POST":
        action = request.form.get("action")
        if action == "purge_media":
            result = purge_media_storage()
            clear_missing_media_refs()
            vacuum_database()
            audit("storage_purge_media", "system", None, f"files={result['files']}")
            flash(f"Медиа удалено: файлов {result['files']}", "success")
        elif action == "vacuum":
            vacuum_database()
            audit("storage_vacuum", "system")
            flash("База данных сжата (VACUUM)", "success")
        elif action == "cleanup":
            cleanup_old_data()
            vacuum_database()
            audit("storage_cleanup", "system")
            flash("Старые данные удалены", "success")
        _storage_cache["ts"] = 0
        return redirect(url_for("admin_storage"))

    db_bytes = db_storage_bytes(force=True)
    uploads_bytes = uploads_storage_bytes()
    info = {
        "db_bytes": db_bytes,
        "db_mb": round(db_bytes / (1024 * 1024), 2),
        "uploads_mb": round(uploads_bytes / (1024 * 1024), 2),
        "quota_mb": DB_QUOTA_MB,
        "percent": min(100, round(db_bytes * 100 / (DB_QUOTA_MB * 1024 * 1024), 1)),
        "mode": "Полный (медиа разрешено)" if ALLOW_MEDIA else "Только сообщения",
        "avatars": ALLOW_AVATARS,
        "retention": MESSAGE_RETENTION_DAYS,
        "counts": {
            "users": User.query.count(),
            "posts": Post.query.count(),
            "messages": Message.query.count(),
            "comments": Comment.query.count(),
            "notifications": Notification.query.count(),
            "voice": VoiceMessage.query.count(),
            "media_posts": Post.query.filter(Post.media_url != "").count(),
            "media_messages": Message.query.filter(Message.media_url != "").count(),
            "audit": AuditLog.query.count(),
        },
    }
    return render_template("admin/storage.html", info=info)


@app.route("/admin/logs")
@login_required
@admin_required
def admin_logs():
    page = request.args.get("page", 1, type=int)
    logs = LoginHistory.query.order_by(LoginHistory.created_at.desc()).paginate(page=page, per_page=50)
    return render_template("admin/logs.html", logs=logs)


@app.route("/admin/preset-avatars")
@login_required
@admin_required
def admin_preset_avatars():
    return render_template("admin/preset_avatars.html", group_avatars=PRESET_GROUP_AVATARS,
                           channel_avatars=PRESET_CHANNEL_AVATARS)


# ================================================================
# НАЧАЛО_ДОБАВЛЕНО_МОДЕРАТОРСКИЙ_ИНТЕРФЕЙС
# ================================================================

@app.route("/moderator")
@login_required
@moderator_required
def moderator_dashboard():
    """Панель модератора: сводка по жалобам и спорным постам"""
    pending_reports = Report.query.filter_by(status='pending').count()
    pending_posts = PendingPost.query.filter_by(status='pending').count()
    pending_comments = PendingComment.query.filter_by(status='pending').count()
    total_reports = Report.query.count()
    recent_reports = Report.query.order_by(Report.created_at.desc()).limit(20).all()
    pending_posts_list = PendingPost.query.filter_by(status='pending').order_by(PendingPost.created_at.asc()).limit(
        20).all()
    return render_template(
        "moderator/dashboard.html",
        pending_reports=pending_reports,
        pending_posts=pending_posts,
        pending_comments=pending_comments,
        total_reports=total_reports,
        recent_reports=recent_reports,
        pending_posts_list=pending_posts_list
    )


@app.route("/moderator/reports")
@login_required
@moderator_required
def moderator_reports():
    status = request.args.get('status', 'pending')
    query = Report.query
    if status != 'all':
        query = query.filter_by(status=status)
    reports = query.order_by(Report.created_at.desc()).paginate(per_page=20, error_out=False)
    return render_template("moderator/reports.html", reports=reports, current_status=status)


@app.route("/moderator/report/<int:report_id>", methods=["GET", "POST"])
@login_required
@moderator_required
def moderator_report_detail(report_id):
    report = Report.query.get_or_404(report_id)
    if request.method == "POST":
        action = request.form.get("action")
        comment = escape_html(request.form.get("comment", "").strip())
        if action == "approve":
            report.status = "reviewed"
            if report.reported_user_id:
                user = User.query.get(report.reported_user_id)
                if user:
                    user.is_banned = True
                    # Блокируем IP нарушителя
                    ip_history = LoginHistory.query.filter_by(user_id=user.id).order_by(
                        LoginHistory.created_at.desc()).first()
                    if ip_history:
                        block_ip(ip_history.ip_address, reason=f"Бан за жалобу #{report.id}", duration_hours=72)
            elif report.post_id:
                post = Post.query.get(report.post_id)
                if post:
                    db.session.delete(post)
            elif report.comment_id:
                comment_obj = Comment.query.get(report.comment_id)
                if comment_obj:
                    db.session.delete(comment_obj)
            flash("Жалоба принята, контент удалён/пользователь забанен", "success")
        elif action == "dismiss":
            report.status = "dismissed"
            flash("Жалоба отклонена", "info")
        elif action == "warn":
            report.status = "reviewed"
            if report.reported_user_id:
                user = User.query.get(report.reported_user_id)
                if user:
                    notif = Notification(
                        user_id=user.id,
                        from_user_id=current_user.id,
                        type="warning",
                        text=f"Модератор вынес предупреждение: {comment or 'Нарушение правил'}"
                    )
                    db.session.add(notif)
                    db.session.commit()
            flash("Предупреждение отправлено", "success")
        report.reviewed_at = datetime.utcnow()
        report.reviewed_by = current_user.id
        db.session.commit()
        return redirect(url_for("moderator_reports"))
    return render_template("moderator/report_detail.html", report=report)


@app.route("/moderator/pending-posts")
@login_required
@moderator_required
def moderator_pending_posts():
    posts = PendingPost.query.filter_by(status='pending').order_by(PendingPost.created_at.asc()).paginate(per_page=20,
                                                                                                          error_out=False)
    return render_template("moderator/pending_posts.html", posts=posts)


@app.route("/moderator/pending-post/<int:post_id>", methods=["POST"])
@login_required
@moderator_required
def moderator_review_pending_post(post_id):
    pending = PendingPost.query.get_or_404(post_id)
    action = request.form.get("action")
    comment = escape_html(request.form.get("comment", "").strip())
    if action == "approve":
        post = Post(
            user_id=pending.user_id,
            content=pending.content,
            media_url=pending.media_url,
            media_type=pending.media_type
        )
        db.session.add(post)
        pending.status = "approved"
        flash("Пост опубликован", "success")
        notif = Notification(
            user_id=pending.user_id,
            from_user_id=current_user.id,
            type="moderation",
            text=f"Ваш пост прошёл модерацию и опубликован"
        )
        db.session.add(notif)
        db.session.commit()
    elif action == "reject":
        pending.status = "rejected"
        pending.moderation_comment = comment
        flash("Пост отклонён", "warning")
        notif = Notification(
            user_id=pending.user_id,
            from_user_id=current_user.id,
            type="moderation",
            text=f"Ваш пост отклонён модератором: {comment if comment else 'Нарушение правил'}"
        )
        db.session.add(notif)
        db.session.commit()
    pending.moderated_at = datetime.utcnow()
    pending.moderated_by = current_user.id
    db.session.commit()
    return redirect(url_for("moderator_pending_posts"))


@app.route("/moderator/spam-patterns", methods=["GET", "POST"])
@login_required
@moderator_required
def moderator_spam_patterns():
    if request.method == "POST":
        pattern = escape_html(request.form.get("pattern", "").strip())
        is_regex = bool(request.form.get("is_regex"))
        if pattern and is_regex:
            try:
                re.compile(pattern)
            except re.error:
                flash("Некорректное регулярное выражение", "error")
                return redirect(url_for("moderator_spam_patterns"))
        if pattern:
            existing = SpamPattern.query.filter_by(pattern=pattern).first()
            if not existing:
                sp = SpamPattern(pattern=pattern, is_regex=is_regex)
                db.session.add(sp)
                db.session.commit()
                flash("Паттерн добавлен", "success")
            else:
                flash("Такой паттерн уже существует", "warning")
        return redirect(url_for("moderator_spam_patterns"))
    patterns = SpamPattern.query.order_by(SpamPattern.created_at.desc()).all()
    return render_template("moderator/spam_patterns.html", patterns=patterns)


@app.route("/moderator/spam-pattern/<int:pattern_id>/delete", methods=["POST"])
@login_required
@moderator_required
def moderator_delete_spam_pattern(pattern_id):
    pattern = SpamPattern.query.get_or_404(pattern_id)
    db.session.delete(pattern)
    db.session.commit()
    flash("Паттерн удалён", "success")
    return redirect(url_for("moderator_spam_patterns"))


@app.route("/curator")
@login_required
@moderator_required
def curator_dashboard():
    """Панель куратора: очередь контента, верификация, жалобы."""
    stats = {
        "pending_posts": PendingPost.query.filter_by(status='pending').count(),
        "pending_comments": PendingComment.query.filter_by(status='pending').count(),
        "pending_reports": Report.query.filter_by(status='pending').count(),
        "pending_verification": VerificationRequest.query.filter_by(status='pending').count(),
        "groups": Group.query.count(),
        "channels": Channel.query.count(),
    }
    posts = (PendingPost.query.filter_by(status='pending')
             .order_by(PendingPost.created_at.asc()).limit(15).all())
    reports = (Report.query.filter_by(status='pending')
               .order_by(Report.created_at.desc()).limit(10).all())
    verifications = (VerificationRequest.query.filter_by(status='pending')
                     .order_by(VerificationRequest.created_at.asc()).limit(10).all())
    return render_template("curator/dashboard.html", stats=stats, posts=posts,
                           reports=reports, verifications=verifications)


@app.route("/developer", methods=["GET", "POST"])
@login_required
@developer_required
def developer_dashboard():
    """Панель разработчика: состояние системы, флаги, журнал, обслуживание."""
    if request.method == "POST":
        action = request.form.get("action")
        if action == "flags":
            set_setting("maintenance_mode", "1" if request.form.get("maintenance_mode") else "0")
            set_setting("registration_open", "1" if request.form.get("registration_open") else "0")
            set_setting("invite_only", "1" if request.form.get("invite_only") else "0")
            audit("flags_update", "site", None,
                  f"maintenance={get_setting('maintenance_mode')} "
                  f"registration={get_setting('registration_open')}")
            flash("Флаги обновлены", "success")
        elif action == "clear_cache":
            _req_log.clear()
            _blocked_ips.clear()
            _login_fails.clear()
            audit("cache_clear", "system")
            flash("Кэши и блокировки сброшены", "success")
        return redirect(url_for("developer_dashboard"))

    import platform as platform_mod
    import sys as sys_mod
    from importlib.metadata import version as _pkg_version
    try:
        flask_version = _pkg_version("Flask")
    except Exception:
        flask_version = "unknown"
    db_uri = SQLALCHEMY_DATABASE_URI
    if "@" in db_uri:
        db_uri = db_uri.split("@")[0].split("//")[0] + "//***@" + db_uri.split("@")[-1]
    info = {
        "python": sys_mod.version.split()[0],
        "platform": platform_mod.platform(),
        "flask": flask_version,
        "db": db_uri,
        "debug": app.debug,
        "production": is_production,
        "users": User.query.count(),
        "posts": Post.query.count(),
        "messages": Message.query.count(),
        "calls": Call.query.count(),
        "uptime": time.strftime("%H:%M:%S", time.gmtime(time.time() - _START_TIME)),
    }
    flags = {
        "maintenance_mode": get_setting("maintenance_mode", "0") == "1",
        "registration_open": get_setting("registration_open", "1") == "1",
        "invite_only": get_setting("invite_only", "0") == "1",
    }
    logs = AuditLog.query.order_by(AuditLog.created_at.desc()).limit(30).all()
    return render_template("developer/dashboard.html", info=info, flags=flags, logs=logs)


# ================================================================
# КОНЕЦ_ДОБАВЛЕНО_МОДЕРАТОРСКИЙ_ИНТЕРФЕЙС
# ================================================================


# ──────────────────────────────────────────────────────────────────────────────
#  Settings Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/settings")
@login_required
def settings_index():
    settings = current_user.get_settings()
    return render_template("settings/index.html", settings=settings)


@app.route("/settings/account", methods=["GET", "POST"])
@login_required
def settings_account():
    settings = current_user.get_settings()
    if request.method == "POST":
        try:
            data = request.get_json(silent=True) or {}
            if 'display_name' in data:
                current_user.display_name = escape_html(data['display_name'][:60])
            if 'bio' in data:
                current_user.bio = escape_html(data['bio'][:500])
            if 'location' in data:
                current_user.location = escape_html(data['location'][:100])
            if 'website' in data:
                current_user.website = escape_html(data['website'][:200])
            if 'email' in data and safe_validate_email(data['email']):
                new_email = data['email'].strip().lower()
                if new_email != current_user.email:
                    taken = User.query.filter(func.lower(User.email) == new_email,
                                              User.id != current_user.id).first()
                    if taken:
                        return jsonify({"success": False, "error": "Этот email уже занят"}), 400
                    current_user.email = new_email
            if 'accent_color' in data and data['accent_color']:
                if re.match(r'^#[0-9a-fA-F]{6}$', data['accent_color']):
                    current_user.accent_color = data['accent_color'][:7]
            if 'is_private' in data:
                current_user.is_private = bool(data['is_private'])
            if 'preset_avatar' in data:
                avatar_num = int(data['preset_avatar'])
                if 1 <= avatar_num <= 10:
                    current_user.set_preset_avatar(avatar_num)
            if 'preset_cover' in data:
                cover_num = data['preset_cover']
                if cover_num and cover_num != '':
                    current_user.set_preset_cover(int(cover_num))
                else:
                    current_user.set_preset_cover(None)
            if 'theme' in data:
                settings.theme = data['theme']
            if 'current_password' in data and data['current_password']:
                if current_user.check_password(data['current_password']):
                    if 'new_password' in data and len(data['new_password']) >= 8:
                        if data['new_password'] == data.get('confirm_password'):
                            current_user.set_password(data['new_password'])
                        else:
                            return jsonify({"success": False, "error": "Passwords don't match"}), 400
                    else:
                        return jsonify({"success": False, "error": "Password must be at least 8 characters"}), 400
                else:
                    return jsonify({"success": False, "error": "Current password is incorrect"}), 400
            db.session.commit()
            return jsonify({"success": True, "message": "Account settings updated"})
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating account settings: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
    return render_template("settings/account.html", settings=settings)


@app.route("/settings/security", methods=["GET", "POST"])
@login_required
def settings_security():
    secret = session.get('totp_secret')
    if request.method == "POST":
        action = request.form.get("action")
        if action == "generate":
            secret = generate_totp_secret()
            session['totp_secret'] = secret
            flash("Отсканируйте QR-код и подтвердите кодом из приложения", "info")
            return redirect(url_for("settings_security"))
        if action == "enable":
            code = request.form.get("code", "").strip()
            if secret and verify_totp(secret, code):
                current_user.two_factor_secret = secret
                current_user.two_factor_enabled = True
                db.session.commit()
                session.pop('totp_secret', None)
                audit("2fa_enabled", "user", current_user.id)
                flash("Двухфакторная аутентификация включена", "success")
            else:
                flash("Неверный код, попробуйте снова", "error")
            return redirect(url_for("settings_security"))
        if action == "disable":
            password = request.form.get("password", "")
            if current_user.check_password(password):
                current_user.two_factor_enabled = False
                current_user.two_factor_secret = None
                db.session.commit()
                audit("2fa_disabled", "user", current_user.id)
                flash("Двухфакторная аутентификация отключена", "info")
            else:
                flash("Неверный пароль", "error")
            return redirect(url_for("settings_security"))

    qr_code = None
    if secret and not current_user.two_factor_enabled:
        qr_code = _qr_data_uri(totp_uri(secret, current_user.username))
    logins = (LoginHistory.query.filter_by(user_id=current_user.id)
              .order_by(LoginHistory.created_at.desc()).limit(10).all())
    return render_template("settings/security.html", secret=secret, qr_code=qr_code, logins=logins)


def _qr_data_uri(text: str) -> Optional[str]:
    """PNG data-URI с QR-кодом для произвольного текста."""
    try:
        qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M,
                           box_size=8, border=2)
        qr.add_data(text)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buf = BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception as exc:
        logger.error("QR data uri error: %s", exc)
        return None


@app.route("/settings/notifications", methods=["GET", "POST"])
@login_required
def settings_notifications():
    settings = current_user.get_settings()
    if request.method == "POST":
        try:
            data = request.get_json(silent=True) or {}
            for key in ['notify_likes', 'notify_comments', 'notify_follows', 'notify_messages',
                        'notify_voice_messages', 'notify_calls', 'notify_group_posts', 'notify_channel_posts',
                        'notify_chat_photos', 'sound_enabled', 'call_sound_enabled']:
                if key in data:
                    setattr(settings, key, bool(data[key]))
            if 'notification_sound' in data:
                settings.notification_sound = data['notification_sound']
            if 'sound_volume' in data:
                settings.sound_volume = int(data['sound_volume'])
            db.session.commit()
            return jsonify({"success": True, "message": "Notification settings updated"})
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating notification settings: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
    return render_template("settings/notifications.html", settings=settings)


@app.route("/settings/privacy", methods=["GET", "POST"])
@login_required
def settings_privacy():
    settings = current_user.get_settings()
    if request.method == "POST":
        try:
            data = request.get_json(silent=True) or {}
            if 'show_last_seen' in data:
                settings.show_last_seen = bool(data['show_last_seen'])
            if 'show_online_status' in data:
                settings.show_online_status = bool(data['show_online_status'])
            if 'allow_messages_from' in data:
                settings.allow_messages_from = data['allow_messages_from']
            if 'allow_calls_from' in data:
                settings.allow_calls_from = data['allow_calls_from']
            if 'allow_voice_messages_from' in data:
                settings.allow_voice_messages_from = data['allow_voice_messages_from']
            if 'show_profile_photo' in data:
                settings.show_profile_photo = bool(data['show_profile_photo'])
            if 'show_bio' in data:
                settings.show_bio = bool(data['show_bio'])
            if 'show_followers' in data:
                settings.show_followers = bool(data['show_followers'])
            if 'show_following' in data:
                settings.show_following = bool(data['show_following'])
            if 'data_saver_mode' in data:
                settings.data_saver_mode = bool(data['data_saver_mode'])
            db.session.commit()
            return jsonify({"success": True, "message": "Privacy settings updated"})
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating privacy settings: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
    return render_template("settings/privacy.html", settings=settings)


@app.route("/admin/backup-database", methods=["POST"])
@login_required
@admin_required
def admin_backup_database():
    try:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        if SQLALCHEMY_DATABASE_URI.startswith('sqlite'):
            import shutil
            db_path = SQLALCHEMY_DATABASE_URI.replace('sqlite:///', '')
            backup_path = os.path.join(instance_dir, f'backup_{stamp}.db')
            if not os.path.exists(db_path):
                flash("Файл базы данных не найден", "error")
                return redirect(url_for("admin_database"))
            shutil.copy2(db_path, backup_path)
            flash(f"Резервная копия создана: {os.path.basename(backup_path)}", "success")
        else:
            # PostgreSQL: используем pg_dump, если он установлен
            import shutil
            import subprocess
            pg_dump = shutil.which('pg_dump')
            if not pg_dump:
                flash("pg_dump не найден — резервное копирование PostgreSQL недоступно", "warning")
                return redirect(url_for("admin_database"))
            backup_path = os.path.join(instance_dir, f'backup_{stamp}.sql')
            env = dict(os.environ)
            with open(backup_path, 'wb') as fh:
                proc = subprocess.run([pg_dump, database_url], stdout=fh, stderr=subprocess.PIPE,
                                      env=env, timeout=300)
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.decode('utf-8', 'ignore')[:300])
            flash(f"Резервная копия PostgreSQL создана: {os.path.basename(backup_path)}", "success")
    except Exception as e:
        logger.error(f"Backup error: {e}", exc_info=True)
        flash("Ошибка при создании резервной копии", "error")
    return redirect(url_for("admin_database"))


@app.route("/settings/chats", methods=["GET", "POST"])
@login_required
def settings_chats():
    settings = current_user.get_settings()
    if request.method == "POST":
        try:
            data = request.get_json(silent=True) or {}
            if 'enter_to_send' in data:
                settings.enter_to_send = bool(data['enter_to_send'])
            if 'show_typing' in data:
                settings.show_typing = bool(data['show_typing'])
            if 'show_read_receipts' in data:
                settings.show_read_receipts = bool(data['show_read_receipts'])
            if 'bubble_color_own' in data:
                settings.bubble_color_own = data['bubble_color_own'][:7]
            if 'bubble_color_other' in data:
                settings.bubble_color_other = data['bubble_color_other'][:7]
            if 'chat_background' in data:
                settings.chat_background = data['chat_background'][:200]
            db.session.commit()
            return jsonify({"success": True, "message": "Chat settings updated"})
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating chat settings: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
    return render_template("settings/chats.html", settings=settings)


@app.route("/settings/folders", methods=["GET", "POST"])
@login_required
def settings_folders():
    settings = current_user.get_settings()
    if request.method == "POST":
        try:
            data = request.get_json(silent=True) or {}
            if 'folders_data' in data:
                settings.folders_data = json.dumps(data['folders_data'])
            db.session.commit()
            return jsonify({"success": True, "message": "Folders updated"})
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating folders: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
    folders = json.loads(settings.folders_data) if settings.folders_data else []
    return render_template("settings/folders.html", settings=settings, folders=folders)


@app.route("/settings/advanced", methods=["GET", "POST"])
@login_required
def settings_advanced():
    settings = current_user.get_settings()
    if request.method == "POST":
        try:
            data = request.get_json(silent=True) or {}
            if 'save_edited_messages' in data:
                settings.save_edited_messages = bool(data['save_edited_messages'])
            if 'auto_delete_messages' in data:
                settings.auto_delete_messages = int(data['auto_delete_messages'])
            if 'data_saver_mode' in data:
                settings.data_saver_mode = bool(data['data_saver_mode'])
                session['data_saver_mode'] = settings.data_saver_mode
            if 'auto_play_videos' in data:
                settings.auto_play_videos = bool(data['auto_play_videos'])
            if 'auto_play_gifs' in data:
                settings.auto_play_gifs = bool(data['auto_play_gifs'])
            db.session.commit()
            return jsonify({"success": True, "message": "Advanced settings updated"})
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating advanced settings: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
    return render_template("settings/advanced.html", settings=settings)


@app.route("/settings/sound", methods=["GET", "POST"])
@login_required
def settings_sound():
    settings = current_user.get_settings()
    if request.method == "POST":
        try:
            data = request.get_json(silent=True) or {}
            if 'camera_enabled' in data:
                settings.camera_enabled = bool(data['camera_enabled'])
            if 'mic_enabled' in data:
                settings.mic_enabled = bool(data['mic_enabled'])
            db.session.commit()
            return jsonify({"success": True, "message": "Sound settings updated"})
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating sound settings: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
    return render_template("settings/sound.html", settings=settings)


@app.route("/settings/battery", methods=["GET", "POST"])
@login_required
def settings_battery():
    settings = current_user.get_settings()
    if request.method == "POST":
        try:
            data = request.get_json(silent=True) or {}
            if 'battery_saver_mode' in data:
                settings.battery_saver_mode = bool(data['battery_saver_mode'])
                session['battery_saver_mode'] = settings.battery_saver_mode
            if 'reduce_animations' in data:
                settings.reduce_animations = bool(data['reduce_animations'])
            if 'animations_enabled' in data:
                settings.animations_enabled = bool(data['animations_enabled'])
            if 'animation_speed' in data:
                settings.animation_speed = data['animation_speed']
            db.session.commit()
            return jsonify({"success": True, "message": "Battery settings updated"})
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating battery settings: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
    return render_template("settings/battery.html", settings=settings)


@app.route("/settings/language", methods=["GET", "POST"])
@login_required
def settings_language():
    settings = current_user.get_settings()
    if request.method == "POST":
        try:
            data = request.get_json(silent=True) or {}
            if 'language' in data:
                settings.language = data['language']
                session['language'] = settings.language
            if 'default_scale' in data:
                settings.default_scale = int(data['default_scale'])
                session['default_scale'] = settings.default_scale
            if 'font_size' in data:
                settings.font_size = data['font_size']
            if 'chat_font_size' in data:
                settings.chat_font_size = data['chat_font_size']
            db.session.commit()
            return jsonify({"success": True, "message": "Language settings updated"})
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating language settings: {e}")
            return jsonify({"success": False, "error": str(e)}), 500
    return render_template("settings/language.html", settings=settings)


@app.route("/settings/update", methods=["POST"])
@login_required
def update_settings():
    # Белый список полей: защита от mass-assignment (нельзя переписать user_id и т.п.)
    bool_keys = {
        'notify_likes', 'notify_comments', 'notify_follows', 'notify_messages',
        'notify_voice_messages', 'notify_calls', 'notify_group_posts', 'notify_channel_posts',
        'notify_chat_photos', 'sound_enabled', 'call_sound_enabled', 'show_last_seen',
        'show_online_status', 'show_profile_photo', 'show_bio', 'enter_to_send', 'show_typing',
        'show_read_receipts', 'animations_enabled', 'save_edited_messages', 'data_saver_mode',
        'auto_play_videos', 'auto_play_gifs', 'camera_enabled', 'mic_enabled',
        'battery_saver_mode', 'reduce_animations', 'show_followers', 'show_following',
    }
    int_keys = {'default_scale', 'sound_volume', 'auto_delete_messages'}
    str_keys = {'theme', 'font_size', 'chat_font_size', 'language', 'animation_speed',
                'notification_sound', 'allow_messages_from', 'allow_calls_from',
                'allow_voice_messages_from', 'chat_background', 'bubble_color_own',
                'bubble_color_other'}
    allowed = bool_keys | int_keys | str_keys | {'folders_data'}
    try:
        data = request.get_json(silent=True) or {}
        settings = current_user.get_settings()
        for key, value in data.items():
            if key not in allowed:
                continue
            if key in int_keys:
                try:
                    value = int(value) if value else 0
                except (TypeError, ValueError):
                    continue
            elif key in bool_keys:
                value = bool(value)
            elif key == 'folders_data':
                value = json.dumps(value) if not isinstance(value, str) else value
            else:
                value = str(value)[:200]
            setattr(settings, key, value)
        settings.updated_at = datetime.utcnow()
        db.session.commit()
        if 'default_scale' in data:
            session['default_scale'] = data['default_scale']
        if 'language' in data:
            session['language'] = data['language']
        return jsonify({"success": True, "message": "Settings updated"})
    except Exception as e:
        db.session.rollback()
        logger.error(f"Error updating settings: {e}")
        return jsonify({"success": False, "error": "Не удалось сохранить настройки"}), 500


@app.route("/settings/blocked")
@login_required
def settings_blocked():
    blocked_users = current_user.blocked_users.all()
    return render_template("settings/blocked.html", blocked_users=blocked_users)


@app.route("/settings/unblock/<int:user_id>", methods=["POST"])
@login_required
def settings_unblock(user_id):
    user = User.query.get_or_404(user_id)
    if current_user.unblock(user):
        db.session.commit()
        flash(f"Unblocked @{user.username}", "success")
    return redirect(url_for("settings_blocked"))


@app.route("/settings/export_data")
@login_required
def settings_export_data():
    try:
        user_data = {
            "user": {"username": current_user.username, "email": current_user.email,
                     "display_name": current_user.display_name, "bio": current_user.bio,
                     "location": current_user.location, "website": current_user.website,
                     "created_at": current_user.created_at.isoformat(), "is_verified": current_user.is_verified},
            "stats": {"followers": current_user.follower_count, "following": current_user.following_count,
                      "posts": current_user.post_count, "likes": sum(post.like_count for post in current_user.posts)},
            "posts": [{"content": post.content, "created_at": post.created_at.isoformat(),
                       "likes": post.like_count, "comments": post.comment_count}
                      for post in current_user.posts.limit(100).all()],
            "exported_at": datetime.utcnow().isoformat()
        }
        response = jsonify(user_data)
        response.headers['Content-Disposition'] = f'attachment; filename=kildear_data_{current_user.username}.json'
        return response
    except Exception as e:
        logger.error(f"Error exporting data: {e}")
        flash("Error exporting data", "error")
        return redirect(url_for("settings_advanced"))


# ──────────────────────────────────────────────────────────────────────────────
#  Voice Message Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/voice/send", methods=["POST"])
@login_required
@limiter.limit("30 per hour")
def send_voice_message():
    blocked = media_disabled_response()
    if blocked:
        return blocked
    try:
        receiver_id = request.form.get("receiver_id", type=int)
        audio_file = request.files.get("audio")
        if not audio_file or not audio_file.filename:
            return jsonify({"error": "No audio file provided"}), 400
        receiver = User.query.get_or_404(receiver_id)
        if current_user.is_blocked(receiver):
            return jsonify({"error": "Cannot send message to blocked user"}), 403
        safe_filename = sanitize_filename(audio_file.filename)
        if not safe_filename:
            return jsonify({"error": "Invalid filename"}), 400
        ext = safe_filename.rsplit('.', 1)[1].lower() if '.' in safe_filename else ''
        if ext not in ALLOWED_AUDIO:
            return jsonify({"error": "Audio format not supported"}), 400
        audio_file.seek(0)
        audio_data = audio_file.read()
        if len(audio_data) > 10 * 1024 * 1024:
            return jsonify({"error": "Audio file too large"}), 400
        base64_data = base64.b64encode(audio_data).decode('utf-8')
        duration = request.form.get("duration", 0, type=int)
        voice_msg = VoiceMessage(sender_id=current_user.id, receiver_id=receiver.id,
                                 audio_data=base64_data, audio_mime=f"audio/{ext}", duration=duration)
        db.session.add(voice_msg)
        db.session.commit()
        notif = Notification(user_id=receiver.id, from_user_id=current_user.id,
                             type="voice_message", text=f"Voice message from {current_user.username}")
        db.session.add(notif)
        db.session.commit()
        room = "_".join(sorted([str(current_user.id), str(receiver.id)]))
        socketio.emit("new_voice_message", {
            "id": voice_msg.id, "sender_id": current_user.id, "sender_username": current_user.username,
            "sender_avatar": current_user.avatar_url, "audio_url": voice_msg.audio_url_data,
            "duration": voice_msg.duration, "created_at": voice_msg.created_at.strftime("%H:%M")
        }, room=room)
        send_notification(receiver.id, {
            "type": "voice_message", "from_user": {"id": current_user.id, "username": current_user.username,
                                                   "avatar": current_user.avatar_url},
            "text": f"Voice message from {current_user.username}"
        })
        return jsonify({"success": True, "id": voice_msg.id})
    except Exception as e:
        logger.error(f"Error sending voice message: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/voice/<int:message_id>")
@login_required
def get_voice_message(message_id):
    msg = VoiceMessage.query.get_or_404(message_id)
    if msg.sender_id != current_user.id and msg.receiver_id != current_user.id:
        abort(403)
    return jsonify({"id": msg.id, "sender_id": msg.sender_id, "audio_url": msg.audio_url_data,
                    "duration": msg.duration, "created_at": msg.created_at.isoformat(), "is_read": msg.is_read})


@app.route("/voice/mark-read/<int:message_id>", methods=["POST"])
@login_required
def mark_voice_read(message_id):
    msg = VoiceMessage.query.get_or_404(message_id)
    if msg.receiver_id == current_user.id:
        msg.is_read = True
        db.session.commit()
        return jsonify({"success": True})
    return jsonify({"error": "Not authorized"}), 403


@app.route("/voice/delete/<int:message_id>", methods=["POST"])
@login_required
def delete_voice_message(message_id):
    msg = VoiceMessage.query.get_or_404(message_id)
    if msg.sender_id != current_user.id:
        return jsonify({"error": "Not authorized"}), 403
    db.session.delete(msg)
    db.session.commit()
    return jsonify({"success": True})


# ──────────────────────────────────────────────────────────────────────────────
#  Call Routes (WebRTC signaling)
# ──────────────────────────────────────────────────────────────────────────────

def _webrtc_config() -> dict:
    """ICE-серверы: STUN всегда, TURN — если задан в окружении."""
    servers = [
        {'urls': 'stun:stun.l.google.com:19302'},
        {'urls': 'stun:stun1.l.google.com:19302'},
    ]
    turn_url = os.environ.get('TURN_URL', '').strip()
    if turn_url:
        servers.append({
            'urls': turn_url,
            'username': os.environ.get('TURN_USERNAME', ''),
            'credential': os.environ.get('TURN_PASSWORD', ''),
        })
    return {'iceServers': servers}


def _active_call_for(user_id: int):
    return Call.query.filter(
        Call.status.in_(['ringing', 'ongoing']),
        or_(Call.caller_id == user_id, Call.callee_id == user_id)
    ).first()


@app.route("/call/start", methods=["POST"])
@login_required
@limiter.limit("30 per hour")
def start_call():
    try:
        data = request.get_json(silent=True) or {}
        callee_id = data.get('callee_id')
        call_type = data.get('type', 'audio')
        if call_type not in ('audio', 'video'):
            call_type = 'audio'
        callee = User.query.get_or_404(callee_id)
        if callee.id == current_user.id:
            return jsonify({"error": "Cannot call yourself"}), 400
        if current_user.is_blocked(callee):
            return jsonify({"error": "Cannot call blocked user"}), 403

        # Зависшие «звонящие» звонки не должны блокировать новые попытки
        stale_limit = datetime.utcnow() - timedelta(seconds=65)
        for stuck in Call.query.filter(
                Call.status == 'ringing',
                Call.started_at <= stale_limit).all():
            stuck.status = 'missed'
            stuck.ended_at = datetime.utcnow()
        db.session.commit()

        active = _active_call_for(current_user.id) or _active_call_for(callee.id)
        if active:
            # Если это тот же самый звонок, который ещё звонит — переиспользуем
            if (active.status == 'ringing'
                    and active.caller_id == current_user.id
                    and active.callee_id == callee.id):
                return jsonify({"success": True, "call_id": active.id,
                                "webrtc_config": _webrtc_config(), "reused": True})
            return jsonify({"error": "User is already in a call"}), 409

        call = Call(caller_id=current_user.id, callee_id=callee.id,
                    call_type=call_type, status='ringing')
        db.session.add(call)
        db.session.commit()

        config = _webrtc_config()
        socketio.emit("incoming_call", {
            "call_id": call.id, "caller_id": current_user.id,
            "caller_username": current_user.username,
            "caller_display_name": current_user.display_name or current_user.username,
            "caller_avatar": current_user.avatar_url,
            "type": call_type, "webrtc_config": config,
        }, room=f"user_{callee.id}")
        return jsonify({"success": True, "call_id": call.id, "webrtc_config": config})
    except Exception as e:
        logger.exception("Error starting call: %s", e)
        return jsonify({"error": "Не удалось начать звонок"}), 500


@app.route("/call/<int:call_id>", methods=["GET"])
@login_required
def get_call(call_id):
    call = Call.query.get_or_404(call_id)
    if current_user.id not in (call.caller_id, call.callee_id):
        return jsonify({"error": "Not authorized"}), 403
    other_id = call.callee_id if current_user.id == call.caller_id else call.caller_id
    other = db.session.get(User, other_id)
    return jsonify({
        "id": call.id, "status": call.status, "type": call.call_type,
        "role": "caller" if current_user.id == call.caller_id else "callee",
        "peer": {"id": other.id, "username": other.username,
                 "display_name": other.display_name or other.username,
                 "avatar": other.avatar_url},
        "webrtc_config": _webrtc_config(),
    })


@app.route("/call/<int:call_id>/accept", methods=["POST"])
@login_required
def accept_call(call_id):
    call = Call.query.get_or_404(call_id)
    if call.callee_id != current_user.id:
        return jsonify({"error": "Not authorized"}), 403
    if call.status != 'ringing':
        return jsonify({"error": "Звонок уже завершён"}), 409
    call.status = 'ongoing'
    call.started_at = datetime.utcnow()
    db.session.commit()
    socketio.emit("call_accepted", {
        "call_id": call.id, "accepted_by": current_user.id, "type": call.call_type,
    }, room=f"user_{call.caller_id}")
    return jsonify({"success": True, "type": call.call_type})


@app.route("/call/<int:call_id>/reject", methods=["POST"])
@login_required
def reject_call(call_id):
    call = Call.query.get_or_404(call_id)
    if call.callee_id != current_user.id:
        return jsonify({"error": "Not authorized"}), 403
    call.status = 'rejected'
    call.ended_at = datetime.utcnow()
    db.session.commit()
    socketio.emit("call_rejected", {"call_id": call.id, "rejected_by": current_user.id},
                  room=f"user_{call.caller_id}")
    return jsonify({"success": True})


@app.route("/call/<int:call_id>/end", methods=["POST"])
@login_required
def end_call(call_id):
    call = Call.query.get_or_404(call_id)
    if current_user.id not in (call.caller_id, call.callee_id):
        return jsonify({"error": "Not authorized"}), 403
    was_ongoing = call.status == 'ongoing'
    was_ringing = call.status == 'ringing'
    call.status = 'completed' if was_ongoing else ('missed' if was_ringing else call.status)
    call.ended_at = datetime.utcnow()
    if was_ongoing and call.started_at:
        call.duration = max(0, int((call.ended_at - call.started_at).total_seconds()))
    other_id = call.callee_id if current_user.id == call.caller_id else call.caller_id
    # Звонящий отменил звонок до ответа — получателю нужно уведомление
    # «пропущенный», иначе он вообще не узнает, что ему звонили.
    if was_ringing and current_user.id == call.caller_id:
        try:
            db.session.add(Notification(
                user_id=other_id, from_user_id=current_user.id,
                type='missed_call', call_id=call.id,
                text='Пропущенный звонок'))
        except Exception:
            logger.warning("missed_call notification failed", exc_info=True)
    db.session.commit()
    socketio.emit("call_ended", {
        "call_id": call.id, "ended_by": current_user.id, "duration": call.duration,
    }, room=f"user_{other_id}")
    return jsonify({"success": True, "duration": call.duration})


@app.route("/api/call/<int:call_id>/signal", methods=["POST"])
@login_required
def api_call_signal_post(call_id):
    """Приём WebRTC-сигнала по HTTP (фолбэк, если сокеты не работают)."""
    call = db.session.get(Call, call_id)
    if not call or current_user.id not in (call.caller_id, call.callee_id):
        return jsonify({"error": "Not authorized"}), 403
    data = request.get_json(silent=True) or {}
    payload = data.get("payload")
    if not payload:
        return jsonify({"error": "payload required"}), 400
    try:
        raw = json.dumps(payload)[:20000]
    except Exception:
        return jsonify({"error": "bad payload"}), 400
    signal = CallSignal(call_id=call.id, sender_id=current_user.id, payload=raw)
    db.session.add(signal)
    db.session.commit()
    target_id = call.callee_id if current_user.id == call.caller_id else call.caller_id
    # Если у собеседника есть сокет — доставим мгновенно
    socketio.emit("call_signal", {
        "call_id": call.id, "from": current_user.id, "payload": payload,
    }, room=f"user_{target_id}")
    return jsonify({"ok": True, "id": signal.id})


@app.route("/api/call/<int:call_id>/signals")
@login_required
def api_call_signal_list(call_id):
    """Выдача сигналов собеседника после указанного id (поллинг-фолбэк)."""
    call = db.session.get(Call, call_id)
    if not call or current_user.id not in (call.caller_id, call.callee_id):
        return jsonify({"error": "Not authorized"}), 403
    try:
        after = int(request.args.get("after") or 0)
    except (TypeError, ValueError):
        after = 0
    rows = (CallSignal.query
            .filter(CallSignal.call_id == call.id,
                    CallSignal.sender_id != current_user.id,
                    CallSignal.id > after)
            .order_by(CallSignal.id.asc()).limit(100).all())
    items = []
    for row in rows:
        try:
            payload = json.loads(row.payload)
        except Exception:
            continue
        items.append({"id": row.id, "payload": payload})
    return jsonify({"signals": items})


@app.route("/api/calls/incoming")
@login_required
def api_incoming_call():
    """Поллинг-фолбэк для входящих звонков.

    Если WebSocket недоступен (CDN заблокирован, прокси без upgrade),
    клиент опрашивает этот эндпоинт и всё равно показывает окно звонка.
    """
    call = (Call.query
            .filter(Call.callee_id == current_user.id, Call.status == 'ringing')
            .order_by(Call.id.desc()).first())
    if not call:
        return jsonify({"call": None})
    caller = db.session.get(User, call.caller_id)
    if not caller:
        return jsonify({"call": None})
    return jsonify({"call": {
        "call_id": call.id,
        "caller_id": caller.id,
        "caller_username": caller.username,
        "caller_display_name": caller.display_name or caller.username,
        "caller_avatar": caller.avatar_url,
        "type": call.call_type,
        "webrtc_config": _webrtc_config(),
        "created_at": call.started_at.isoformat() if call.started_at else None,
    }})


@app.route("/api/calls/active")
@login_required
def api_active_call():
    """Текущий активный звонок пользователя (для поллинга статуса)."""
    call = _active_call_for(current_user.id)
    if not call:
        return jsonify({"call": None})
    other_id = call.callee_id if current_user.id == call.caller_id else call.caller_id
    other = db.session.get(User, other_id)
    return jsonify({"call": {
        "call_id": call.id,
        "status": call.status,
        "type": call.call_type,
        "role": "caller" if current_user.id == call.caller_id else "callee",
        "peer": {
            "id": other.id,
            "username": other.username,
            "display_name": other.display_name or other.username,
            "avatar": other.avatar_url,
        } if other else None,
        "webrtc_config": _webrtc_config(),
    }})


@app.route("/calls")
@login_required
def calls_page():
    calls = (Call.query.filter(or_(Call.caller_id == current_user.id, Call.callee_id == current_user.id))
             .order_by(Call.started_at.desc()).limit(100).all())
    items = []
    for call in calls:
        other = db.session.get(User, call.callee_id if current_user.id == call.caller_id else call.caller_id)
        if not other:
            continue
        items.append({"call": call, "other": other,
                      "outgoing": call.caller_id == current_user.id})
    return render_template("calls.html", items=items)


@app.route("/call/history")
@login_required
def call_history():
    calls = Call.query.filter(or_(Call.caller_id == current_user.id, Call.callee_id == current_user.id)
                              ).order_by(Call.started_at.desc()).limit(50).all()
    call_list = []
    for call in calls:
        other = db.session.get(User, call.caller_id if call.callee_id == current_user.id else call.callee_id)
        if not other:
            continue
        call_list.append({
            "id": call.id, "other_user": {"id": other.id, "username": other.username,
                                          "display_name": other.display_name, "avatar": other.avatar_url},
            "type": call.call_type, "status": call.status, "duration": call.duration,
            "started_at": call.started_at.isoformat(), "is_outgoing": call.caller_id == current_user.id,
        })
    return jsonify({"calls": call_list})


# ================================================================
# ДОБАВЛЕНЫ ЭНДПОИНТЫ ДЛЯ ОТПРАВКИ ФОТО В ЧАТЕ
# ================================================================

@app.route("/api/messages/<username>/send_photo", methods=["POST"])
@login_required
@limiter.limit("60 per minute")
def api_send_photo_message(username):
    """
    Отправка фото в личном чате с автоматическим сжатием
    """
    blocked = media_disabled_response()
    if blocked:
        return blocked
    if not safe_validate_username(username):
        return jsonify({"error": "Invalid username"}), 400

    partner = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()

    if current_user.is_blocked(partner):
        return jsonify({"error": "Cannot send message to blocked user"}), 403

    if 'photo' not in request.files:
        return jsonify({"error": "No photo file provided"}), 400

    photo = request.files['photo']
    if photo.filename == '':
        return jsonify({"error": "No file selected"}), 400

    # Проверяем тип файла
    ext = photo.filename.rsplit('.', 1)[1].lower() if '.' in photo.filename else ''
    if ext not in ALLOWED_IMAGE:
        return jsonify({"error": "Unsupported image format"}), 400

    # Сжимаем и сохраняем фото
    photo_url = compress_and_save_image(photo, "chat_images", max_size_mb=0.5)
    if not photo_url:
        return jsonify({"error": "Failed to process image"}), 500

    # Получаем текст сообщения, если есть
    content = request.form.get("content", "").strip()
    reply_to_id = request.form.get("reply_to_id", None)
    if reply_to_id:
        try:
            reply_to_id = int(reply_to_id)
        except ValueError:
            reply_to_id = None

    # Сохраняем сообщение с фото
    msg = Message(
        sender_id=current_user.id,
        receiver_id=partner.id,
        content=content or "📷 Photo",
        media_url=photo_url,
        reply_to_id=reply_to_id
    )
    db.session.add(msg)
    db.session.commit()

    # Уведомление
    notif = Notification(
        user_id=partner.id,
        from_user_id=current_user.id,
        type="message",
        text=f"{current_user.username} sent you a photo"
    )
    db.session.add(notif)
    db.session.commit()

    # Отправка через WebSocket
    room = "_".join(sorted([str(current_user.id), str(partner.id)]))
    socketio.emit("new_message", {
        "id": msg.id,
        "sender_id": current_user.id,
        "sender_username": current_user.username,
        "sender_avatar": current_user.avatar_url,
        "content": msg.content,
        "media_url": msg.media_url,
        "reply_to_id": msg.reply_to_id,
        "created_at": msg.created_at.isoformat(),
        "time": msg.created_at.strftime("%H:%M")
    }, room=room)

    return jsonify({
        "success": True,
        "message": {
            "id": msg.id,
            "sender_id": msg.sender_id,
            "sender_username": current_user.username,
            "sender_avatar": current_user.avatar_url,
            "content": msg.content,
            "media_url": msg.media_url,
            "created_at": msg.created_at.isoformat(),
            "time": msg.created_at.strftime("%H:%M"),
            "reply_to_id": msg.reply_to_id
        }
    })


# ──────────────────────────────────────────────────────────────────────────────
#  CHAT API ROUTES
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/api/conversations")
@login_required
def api_get_conversations():
    sent_to = db.session.query(Message.receiver_id).filter_by(sender_id=current_user.id).distinct()
    recv_from = db.session.query(Message.sender_id).filter_by(receiver_id=current_user.id).distinct()
    uid_set = {r[0] for r in sent_to} | {r[0] for r in recv_from}
    blocked_ids = [b.id for b in current_user.blocked_users]
    uid_set = uid_set - set(blocked_ids)
    partners = User.query.filter(User.id.in_(uid_set)).all()
    conversations = []
    for p in partners:
        last = Message.query.filter(
            or_(and_(Message.sender_id == current_user.id, Message.receiver_id == p.id),
                and_(Message.sender_id == p.id, Message.receiver_id == current_user.id)),
            Message.is_deleted == False
        ).order_by(Message.created_at.desc()).first()
        unread = Message.query.filter_by(sender_id=p.id, receiver_id=current_user.id, is_read=False,
                                         is_deleted=False).count()
        # Проверяем, шифруется ли чат (есть ли у собеседника публичный ключ)
        encryption_enabled = bool(p.public_key)
        conversations.append({
            "id": p.id, "username": p.username, "display_name": p.display_name or p.username,
            "avatar": p.avatar_url, "is_online": p.is_online, "is_verified": p.is_verified,
            "last_message": {
                "content": last.content[:50] if last and last.content else (
                    "📷 Photo" if last and last.media_url else None),
                "time": last.created_at.strftime("%H:%M") if last else None,
                "is_own": last.sender_id == current_user.id if last else None
            } if last else None,
            "unread_count": unread,
            "encryption_enabled": encryption_enabled,
            "_sort_ts": last.created_at.timestamp() if last else 0,
        })
    conversations.sort(key=lambda x: x.get("_sort_ts", 0), reverse=True)
    for conv in conversations:
        conv.pop("_sort_ts", None)
    return jsonify({"conversations": conversations})


@app.route("/api/messages/<username>")
@login_required
def api_get_messages(username):
    if not safe_validate_username(username):
        return jsonify({"error": "Invalid username"}), 400
    partner = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    after_id = request.args.get('after_id', type=int, default=0) or 0
    before_id = request.args.get('before_id', type=int, default=0) or 0
    limit = request.args.get('limit', type=int, default=50) or 50
    limit = max(1, min(limit, 200))
    if current_user.is_blocked(partner):
        return jsonify({"error": "Blocked user"}), 403
    query = Message.query.filter(
        or_(and_(Message.sender_id == current_user.id, Message.receiver_id == partner.id),
            and_(Message.sender_id == partner.id, Message.receiver_id == current_user.id)),
        Message.is_deleted == False
    )
    if after_id > 0:
        # Новые сообщения после указанного id (для polling)
        messages = (query.filter(Message.id > after_id)
                    .order_by(Message.id.asc()).limit(limit).all())
    else:
        # Последние N сообщений (раньше возвращались самые старые из 100)
        if before_id > 0:
            query = query.filter(Message.id < before_id)
        messages = (query.order_by(Message.id.desc()).limit(limit).all())[::-1]
    message_ids = [m.id for m in messages]
    saved_ids = {row.message_id for row in SavedMessage.query.filter(
        SavedMessage.user_id == current_user.id,
        SavedMessage.message_id.in_(message_ids),
    ).all()} if message_ids else set()
    return jsonify({
        "messages": [{
            "id": m.id, "sender_id": m.sender_id, "sender_username": m.sender.username,
            "sender_avatar": m.sender.avatar_url,
            "content": m.content,
            "media_url": m.media_url,
            "is_read": m.is_read, "is_edited": m.is_edited, "edit_count": m.edit_count,
            "is_pinned": bool(m.is_pinned),
            "is_saved": m.id in saved_ids,
            "location_name": m.location_name or "",
            "latitude": m.latitude,
            "longitude": m.longitude,
            "reply_to_id": m.reply_to_id,
            "reply_to": {
                "id": m.reply_to.id,
                "content": m.reply_to.content if m.reply_to.is_encrypted else m.reply_to.content[:100],
                "sender_username": m.reply_to.sender.username,
                "sender_id": m.reply_to.sender_id,
                "is_encrypted": m.reply_to.is_encrypted,
                "encrypted_key": m.reply_to.encrypted_key,
                "iv": m.reply_to.iv,
            } if m.reply_to else None,
            "created_at": m.created_at.isoformat(), "time": m.created_at.strftime("%H:%M"),
            "is_encrypted": m.is_encrypted,
            "encrypted_key": m.encrypted_key,
            "iv": m.iv,
            "reactions": _message_reactions(m.id, current_user.id),
        } for m in messages]
    })


@app.route("/api/messages/search")
@login_required
def api_search_messages():
    """Поиск по незашифрованным сообщениям пользователя."""
    q = request.args.get("q", "").strip()[:100]
    if len(q) < 2:
        return jsonify({"messages": []})
    pattern = f"%{q}%"
    rows = (Message.query.filter(
        or_(Message.sender_id == current_user.id, Message.receiver_id == current_user.id),
        Message.is_deleted == False,
        Message.is_encrypted == False,
        Message.content.ilike(pattern),
    ).order_by(Message.created_at.desc()).limit(50).all())
    result = []
    for m in rows:
        other = m.receiver if m.sender_id == current_user.id else m.sender
        result.append({
            "id": m.id, "content": m.content, "created_at": m.created_at.isoformat(),
            "with": {"id": other.id, "username": other.username,
                     "display_name": other.display_name or other.username,
                     "avatar": other.avatar_url},
            "is_own": m.sender_id == current_user.id,
        })
    return jsonify({"messages": result})


@app.route("/api/messages/<username>/send", methods=["POST"])
@login_required
@limiter.limit("120 per minute")
def api_send_message(username):
    if not safe_validate_username(username):
        return jsonify({"error": "Invalid username"}), 400
    partner = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    if current_user.is_blocked(partner):
        return jsonify({"error": "Cannot send message to blocked user"}), 403
    data = request.get_json(silent=True) or {}
    if not data:
        return jsonify({"error": "No data"}), 400
    content = escape_html(data.get("content", "").strip())[:4000]
    reply_to_id = data.get("reply_to_id", None)
    is_encrypted = data.get("is_encrypted", False)
    encrypted_key = data.get("encrypted_key", None)
    iv = data.get("iv", None)
    location_name = escape_html((data.get("location_name") or "").strip())[:120]
    latitude = data.get("latitude")
    longitude = data.get("longitude")
    try:
        latitude = float(latitude) if latitude is not None else None
        longitude = float(longitude) if longitude is not None else None
        if latitude is None or longitude is None or not (-90 <= latitude <= 90) or not (-180 <= longitude <= 180):
            latitude = longitude = None
    except (TypeError, ValueError):
        latitude = longitude = None

    if is_encrypted and encrypted_key and iv:
        msg = Message(
            sender_id=current_user.id,
            receiver_id=partner.id,
            content=content,
            is_encrypted=True,
            encrypted_key=encrypted_key,
            iv=iv,
            reply_to_id=reply_to_id,
            location_name=location_name,
            latitude=latitude,
            longitude=longitude,
        )
    else:
        if not content and not location_name:
            return jsonify({"error": "Message cannot be empty"}), 400
        msg = Message(
            sender_id=current_user.id,
            receiver_id=partner.id,
            content=content,
            reply_to_id=reply_to_id,
            location_name=location_name,
            latitude=latitude,
            longitude=longitude,
        )
    db.session.add(msg)
    db.session.commit()

    notif = Notification(user_id=partner.id, from_user_id=current_user.id, type="message",
                         text=f"{current_user.username} sent you a message")
    db.session.add(notif)
    db.session.commit()

    room = "_".join(sorted([str(current_user.id), str(partner.id)]))
    socketio.emit("new_message", {
        "id": msg.id,
        "sender_id": current_user.id,
        "sender_username": current_user.username,
        "sender_avatar": current_user.avatar_url,
        "content": msg.content,
        "reply_to_id": msg.reply_to_id,
        "is_encrypted": msg.is_encrypted,
        "encrypted_key": msg.encrypted_key,
        "iv": msg.iv,
        "location_name": msg.location_name,
        "latitude": msg.latitude,
        "longitude": msg.longitude,
        "is_pinned": bool(msg.is_pinned),
        "created_at": msg.created_at.isoformat(),
        "time": msg.created_at.strftime("%H:%M")
    }, room=room)

    # ── Бот: доставляем апдейт и отвечаем на служебные команды ─────────────
    if partner.is_bot:
        if not partner.bot_enabled:
            bot_reply(partner, current_user, "Бот временно отключён владельцем.")
        else:
            bot_deliver_update(partner, {
                "update_id": msg.id,
                "message": {
                    "message_id": msg.id,
                    "date": int(msg.created_at.timestamp()),
                    "from": {"id": current_user.id, "username": current_user.username,
                             "display_name": current_user.display_name or current_user.username},
                    "chat": {"id": current_user.id, "type": "private"},
                    "text": content,
                },
            })
            lowered = content.strip().lower()
            if lowered in ("/start", "/старт", "start"):
                bot_reply(partner, current_user, bot_help_text(partner))
            elif not (partner.bot_webhook_url or "").strip():
                already_replied = Message.query.filter_by(
                    sender_id=partner.id, receiver_id=current_user.id).count() > 0
                if not already_replied and partner.bot_welcome:
                    bot_reply(partner, current_user, partner.bot_welcome)

    return jsonify({
        "success": True,
        "message": {
            "id": msg.id,
            "sender_id": msg.sender_id,
            "sender_username": current_user.username,
            "sender_avatar": current_user.avatar_url,
            "content": msg.content,
            "created_at": msg.created_at.isoformat(),
            "time": msg.created_at.strftime("%H:%M"),
            "reply_to_id": msg.reply_to_id,
            "is_encrypted": msg.is_encrypted,
            "encrypted_key": msg.encrypted_key,
            "iv": msg.iv,
        }
    })


@app.route("/api/messages/<int:message_id>/react", methods=["POST"])
@login_required
def api_react_message(message_id):
    msg = Message.query.get_or_404(message_id)
    if current_user.id not in (msg.sender_id, msg.receiver_id):
        return jsonify({"error": "Not authorized"}), 403
    data = request.get_json(silent=True) or {}
    emoji = (data.get("emoji") or "").strip()[:8]
    if not emoji:
        return jsonify({"error": "Emoji required"}), 400
    existing = MessageReaction.query.filter_by(message_id=msg.id, user_id=current_user.id,
                                               reaction=emoji).first()
    if existing:
        db.session.delete(existing)
        user_reacted = False
    else:
        db.session.add(MessageReaction(message_id=msg.id, user_id=current_user.id, reaction=emoji))
        user_reacted = True
    db.session.commit()
    reactions = _message_reactions(msg.id, current_user.id)
    room = "_".join(sorted([str(msg.sender_id), str(msg.receiver_id)]))
    socketio.emit("message_reaction", {"message_id": msg.id, "reactions": reactions}, room=room)
    return jsonify({"success": True, "reactions": reactions, "user_reacted": user_reacted})


def _message_reactions(message_id: int, user_id: int) -> dict:
    """Собирает реакции сообщения в формате {emoji: {count, user_reacted}}."""
    rows = MessageReaction.query.filter_by(message_id=message_id).all()
    result = {}
    for row in rows:
        item = result.setdefault(row.reaction, {"count": 0, "user_reacted": False})
        item["count"] += 1
        if row.user_id == user_id:
            item["user_reacted"] = True
    return result


@app.route("/api/messages/<int:message_id>/edit", methods=["POST"])
@login_required
def api_edit_message(message_id):
    msg = Message.query.get_or_404(message_id)
    if msg.sender_id != current_user.id:
        return jsonify({"error": "Cannot edit other's messages"}), 403
    data = request.get_json(silent=True) or {}
    new_content = escape_html(data.get("content", "").strip())
    if not new_content:
        return jsonify({"error": "Content cannot be empty"}), 400
    msg.content = new_content
    msg.is_edited = True
    msg.edit_count += 1
    msg.updated_at = datetime.utcnow()
    db.session.commit()
    room = "_".join(sorted([str(msg.sender_id), str(msg.receiver_id)]))
    socketio.emit("message_edited", {
        "message_id": msg.id, "new_content": msg.content, "edit_count": msg.edit_count
    }, room=room)
    return jsonify({"success": True, "content": msg.content, "edit_count": msg.edit_count})


@app.route("/api/messages/<int:message_id>/delete", methods=["POST"])
@login_required
def api_delete_message(message_id):
    msg = Message.query.get_or_404(message_id)
    if msg.sender_id != current_user.id:
        return jsonify({"error": "Cannot delete other's messages"}), 403
    msg.is_deleted = True
    db.session.commit()
    room = "_".join(sorted([str(msg.sender_id), str(msg.receiver_id)]))
    socketio.emit("message_deleted", {"message_id": msg.id}, room=room)
    return jsonify({"success": True})


@app.route("/api/messages/<int:message_id>/forward", methods=["POST"])
@login_required
def api_forward_message(message_id):
    original_msg = Message.query.get_or_404(message_id)
    if current_user.id not in (original_msg.sender_id, original_msg.receiver_id):
        return jsonify({"error": "Not authorized"}), 403
    if original_msg.is_deleted:
        return jsonify({"error": "Message not found"}), 404
    data = request.get_json(silent=True) or {}
    target_username = data.get("target_username")
    if not target_username:
        return jsonify({"error": "Target username required"}), 400
    target = User.query.filter(func.lower(User.username) == target_username.lower()).first()
    if not target:
        return jsonify({"error": "User not found"}), 404
    if current_user.is_blocked(target):
        return jsonify({"error": "Cannot forward to blocked user"}), 403
    forwarded_content = f"📨 Forwarded from @{original_msg.sender.username}: {original_msg.content}"
    new_msg = Message(sender_id=current_user.id, receiver_id=target.id, content=forwarded_content[:500])
    if original_msg.media_url:
        new_msg.media_url = original_msg.media_url
    db.session.add(new_msg)
    db.session.commit()
    room = "_".join(sorted([str(current_user.id), str(target.id)]))
    socketio.emit("new_message", {
        "id": new_msg.id, "sender_id": current_user.id, "sender_username": current_user.username,
        "sender_avatar": current_user.avatar_url, "content": new_msg.content, "media_url": new_msg.media_url,
        "created_at": new_msg.created_at.isoformat(), "time": new_msg.created_at.strftime("%H:%M")
    }, room=room)
    return jsonify({"success": True, "message_id": new_msg.id})


@app.route("/api/messages/<int:message_id>/pin", methods=["POST"])
@login_required
def api_pin_message(message_id):
    msg = Message.query.get_or_404(message_id)
    if current_user.id not in (msg.sender_id, msg.receiver_id):
        return jsonify({"error": "Not authorized"}), 403
    msg.is_pinned = not bool(msg.is_pinned)
    msg.pinned_at = datetime.utcnow() if msg.is_pinned else None
    db.session.commit()
    room = "_".join(sorted([str(msg.sender_id), str(msg.receiver_id)]))
    socketio.emit("message_pinned", {
        "message_id": msg.id, "is_pinned": bool(msg.is_pinned),
    }, room=room)
    return jsonify({"success": True, "is_pinned": bool(msg.is_pinned)})


@app.route("/api/messages/<int:message_id>/save", methods=["POST"])
@login_required
def api_save_message(message_id):
    msg = Message.query.get_or_404(message_id)
    if current_user.id not in (msg.sender_id, msg.receiver_id):
        return jsonify({"error": "Not authorized"}), 403
    existing = SavedMessage.query.filter_by(user_id=current_user.id, message_id=msg.id).first()
    if existing:
        db.session.delete(existing)
        saved = False
    else:
        db.session.add(SavedMessage(user_id=current_user.id, message_id=msg.id))
        saved = True
    db.session.commit()
    return jsonify({"success": True, "saved": saved})


@app.route("/api/messages/<username>/pinned")
@login_required
def api_pinned_messages(username):
    if not safe_validate_username(username):
        return jsonify({"error": "Invalid username"}), 400
    partner = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    rows = Message.query.filter(
        or_(and_(Message.sender_id == current_user.id, Message.receiver_id == partner.id),
            and_(Message.sender_id == partner.id, Message.receiver_id == current_user.id)),
        Message.is_deleted == False,
        Message.is_pinned == True,
    ).order_by(Message.pinned_at.desc()).all()
    return jsonify({"messages": [{
        "id": m.id,
        "content": "🔒 Зашифрованное сообщение" if m.is_encrypted else m.content,
        "sender_username": m.sender.username,
        "created_at": m.created_at.isoformat(),
    } for m in rows]})


@app.route("/saved")
@login_required
def saved_messages_page():
    rows = (SavedMessage.query.filter_by(user_id=current_user.id)
            .order_by(SavedMessage.created_at.desc()).limit(200).all())
    messages = []
    for row in rows:
        message = row.message
        if not message or message.is_deleted:
            continue
        other = message.receiver if message.sender_id == current_user.id else message.sender
        messages.append({
            "id": message.id,
            "content": "🔒 Зашифрованное сообщение" if message.is_encrypted else message.content,
            "media_url": message.media_url,
            "location_name": message.location_name,
            "created_at": message.created_at,
            "is_own": message.sender_id == current_user.id,
            "other": other,
        })
    return render_template("saved_messages.html", messages=messages)


@app.route("/api/messages/<username>/read", methods=["POST"])
@login_required
def api_mark_read(username):
    if not safe_validate_username(username):
        return jsonify({"error": "Invalid username"}), 400
    partner = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    updated = Message.query.filter_by(sender_id=partner.id, receiver_id=current_user.id, is_read=False
                                      ).update({"is_read": True})
    db.session.commit()
    if updated > 0:
        room = "_".join(sorted([str(current_user.id), str(partner.id)]))
        socketio.emit("messages_read", {"reader_id": current_user.id}, room=room)
    return jsonify({"success": True})


@app.route("/api/typing/<username>", methods=["POST"])
@login_required
def api_typing_indicator(username):
    if not safe_validate_username(username):
        return jsonify({"error": "Invalid username"}), 400
    partner = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    room = "_".join(sorted([str(current_user.id), str(partner.id)]))
    socketio.emit("typing", {"user_id": current_user.id, "username": current_user.username}, room=room)
    return jsonify({"success": True})


# ================================================================
# ДОБАВЛЕНЫ ЭНДПОИНТЫ ДЛЯ УПРАВЛЕНИЯ КЛЮЧАМИ ШИФРОВАНИЯ
# ================================================================

@app.route("/api/user/keys", methods=["GET", "POST"])
@login_required
def user_keys():
    """Получение или сохранение ключей шифрования текущего пользователя."""
    if request.method == "GET":
        return jsonify({
            "public_key": current_user.public_key,
            "encrypted_private_key": current_user.encrypted_private_key
        })
    else:
        data = request.get_json(silent=True) or {}
        public_key = data.get("public_key")
        encrypted_private_key = data.get("encrypted_private_key")
        if not public_key or not encrypted_private_key:
            return jsonify({"error": "Missing public_key or encrypted_private_key"}), 400
        current_user.public_key = public_key
        current_user.encrypted_private_key = encrypted_private_key
        db.session.commit()
        return jsonify({"success": True})


@app.route("/api/user/<username>/public_key")
@login_required
def get_public_key(username):
    """Возвращает публичный ключ другого пользователя."""
    user = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    if current_user.is_blocked(user):
        return jsonify({"error": "Blocked user"}), 403
    return jsonify({"public_key": user.public_key})


# ================================================================
# ДОБАВЛЕНЫ ЭНДПОИНТЫ ДЛЯ ОТПРАВКИ ФОТО В ГРУППАХ
# ================================================================

@app.route("/groups/<slug>/send_photo", methods=["POST"])
@login_required
@limiter.limit("30 per hour")
def group_send_photo(slug):
    """
    Отправка фото в группе с автоматическим сжатием
    """
    blocked = media_disabled_response()
    if blocked:
        return blocked
    g = Group.query.filter_by(slug=slug).first_or_404()
    if not g.members.filter(User.id == current_user.id).count():
        return jsonify({"error": "You are not a member of this group"}), 403

    if 'photo' not in request.files:
        return jsonify({"error": "No photo file provided"}), 400

    photo = request.files['photo']
    if photo.filename == '':
        return jsonify({"error": "No file selected"}), 400

    ext = photo.filename.rsplit('.', 1)[1].lower() if '.' in photo.filename else ''
    if ext not in ALLOWED_IMAGE:
        return jsonify({"error": "Unsupported image format"}), 400

    # Сжимаем и сохраняем фото
    photo_url = compress_and_save_image(photo, "group_images", max_size_mb=0.5)
    if not photo_url:
        return jsonify({"error": "Failed to process image"}), 500

    content = request.form.get("content", "").strip()

    # Сохраняем пост в группе
    p = GroupPost(
        group_id=g.id,
        user_id=current_user.id,
        content=content or "📷 Photo",
        media_url=photo_url,
        media_type="image"
    )
    db.session.add(p)
    db.session.commit()

    author_data = {"id": current_user.id, "username": current_user.username,
                   "display_name": current_user.display_name, "avatar": current_user.avatar_url}
    post_data = {"id": p.id, "content": p.content, "media_url": p.media_url,
                 "media_type": p.media_type, "created_at": p.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                 "author": author_data}

    group_room = f"group_{g.id}"
    socketio.emit("new_group_post", {"group_id": g.id, "group_slug": g.slug,
                                     "group_name": g.name, "post": post_data}, room=group_room)

    for member in g.members:
        if member.id != current_user.id:
            notif = Notification(user_id=member.id, from_user_id=current_user.id, type="group_post",
                                 text=f"New photo in {g.name}")
            db.session.add(notif)
            send_notification(member.id, {"type": "group_post", "from_user": author_data,
                                          "group": {"id": g.id, "name": g.name, "slug": g.slug},
                                          "post": post_data, "text": f"New photo in {g.name}"})
    db.session.commit()

    return jsonify({"success": True, "post": post_data})


# ================================================================
# ДОБАВЛЕНЫ ЭНДПОИНТЫ ДЛЯ ОТПРАВКИ ФОТО В КАНАЛАХ
# ================================================================

@app.route("/channels/<slug>/send_photo", methods=["POST"])
@login_required
@limiter.limit("20 per hour")
def channel_send_photo(slug):
    """
    Отправка фото в канале с автоматическим сжатием
    """
    blocked = media_disabled_response()
    if blocked:
        return blocked
    c = Channel.query.filter_by(slug=slug).first_or_404()
    if c.owner_id != current_user.id and not current_user.is_admin:
        return jsonify({"error": "You are not the owner of this channel"}), 403

    if 'photo' not in request.files:
        return jsonify({"error": "No photo file provided"}), 400

    photo = request.files['photo']
    if photo.filename == '':
        return jsonify({"error": "No file selected"}), 400

    ext = photo.filename.rsplit('.', 1)[1].lower() if '.' in photo.filename else ''
    if ext not in ALLOWED_IMAGE:
        return jsonify({"error": "Unsupported image format"}), 400

    # Сжимаем и сохраняем фото
    photo_url = compress_and_save_image(photo, "channel_images", max_size_mb=0.5)
    if not photo_url:
        return jsonify({"error": "Failed to process image"}), 500

    content = request.form.get("content", "").strip()

    # Сохраняем пост в канале
    p = ChannelPost(
        channel_id=c.id,
        content=content or "📷 Photo",
        media_url=photo_url,
        media_type="image"
    )
    db.session.add(p)
    db.session.commit()

    post_data = {"id": p.id, "content": p.content, "media_url": p.media_url,
                 "media_type": p.media_type, "created_at": p.created_at.strftime("%Y-%m-%d %H:%M:%S")}

    channel_room = f"channel_{c.id}"
    socketio.emit("new_channel_post", {"channel_id": c.id, "channel_slug": c.slug,
                                       "channel_name": c.name, "post": post_data}, room=channel_room)

    for subscriber in c.subscribers:
        if subscriber.id != current_user.id:
            notif = Notification(user_id=subscriber.id, from_user_id=current_user.id, type="channel_post",
                                 text=f"New photo in {c.name}")
            db.session.add(notif)
            send_notification(subscriber.id, {"type": "channel_post",
                                              "from_user": {"id": current_user.id, "username": current_user.username},
                                              "channel": {"id": c.id, "name": c.name, "slug": c.slug},
                                              "post": post_data, "text": f"New photo in {c.name}"})
    db.session.commit()

    return jsonify({"success": True, "post": post_data})


# ──────────────────────────────────────────────────────────────────────────────
#  Report Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/report/user/<int:user_id>", methods=["GET", "POST"])
@login_required
def report_user(user_id):
    reported_user = User.query.get_or_404(user_id)
    if reported_user.id == current_user.id:
        flash("Нельзя пожаловаться на самого себя", "error")
        return redirect(url_for("profile", username=reported_user.username))
    if request.method == "POST":
        reason = request.form.get("reason")
        description = escape_html(request.form.get("description", ""))
        if not reason:
            flash("Укажите причину жалобы", "error")
            return redirect(url_for("report_user", user_id=user_id))
        report = Report(reporter_id=current_user.id, reported_user_id=reported_user.id,
                        reason=reason, description=description, status='pending')
        db.session.add(report)
        db.session.commit()
        flash(f"Жалоба на пользователя {reported_user.username} отправлена", "success")
        return redirect(url_for("profile", username=reported_user.username))
    reasons = [("spam", "Спам"), ("harassment", "Домогательство"), ("hate_speech", "Разжигание ненависти"),
               ("violence", "Насилие"), ("scam", "Мошенничество"), ("fake_account", "Фейковый аккаунт"),
               ("other", "Другое")]
    return render_template("report_user.html", user=reported_user, reasons=reasons)


@app.route("/report/post/<int:post_id>", methods=["GET", "POST"])
@login_required
def report_post(post_id):
    post = Post.query.get_or_404(post_id)
    if post.user_id == current_user.id:
        flash("Нельзя пожаловаться на свой пост", "error")
        return redirect(url_for("view_post", post_id=post_id))
    if request.method == "POST":
        reason = request.form.get("reason")
        description = escape_html(request.form.get("description", ""))
        if not reason:
            flash("Укажите причину жалобы", "error")
            return redirect(url_for("report_post", post_id=post_id))
        report = Report(reporter_id=current_user.id, reported_user_id=post.user_id,
                        post_id=post.id, reason=reason, description=description, status='pending')
        db.session.add(report)
        db.session.commit()
        flash(f"Жалоба на пост отправлена", "success")
        return redirect(url_for("view_post", post_id=post_id))
    reasons = [("spam", "Спам"), ("harassment", "Домогательство"), ("hate_speech", "Разжигание ненависти"),
               ("violence", "Насилие"), ("nsfw", "Неприемлемый контент"), ("copyright", "Нарушение авторских прав"),
               ("other", "Другое")]
    return render_template("report_post.html", post=post, reasons=reasons)


@app.route("/report/comment/<int:comment_id>", methods=["GET", "POST"])
@login_required
def report_comment(comment_id):
    comment = Comment.query.get_or_404(comment_id)
    if comment.user_id == current_user.id:
        flash("Нельзя пожаловаться на свой комментарий", "error")
        return redirect(url_for("view_post", post_id=comment.post_id))
    if request.method == "POST":
        reason = request.form.get("reason")
        description = escape_html(request.form.get("description", ""))
        if not reason:
            flash("Укажите причину жалобы", "error")
            return redirect(url_for("report_comment", comment_id=comment_id))
        report = Report(reporter_id=current_user.id, reported_user_id=comment.user_id,
                        comment_id=comment.id, reason=reason, description=description, status='pending')
        db.session.add(report)
        db.session.commit()
        flash(f"Жалоба на комментарий отправлена", "success")
        return redirect(url_for("view_post", post_id=comment.post_id))
    return render_template("report_comment.html", comment=comment)


# ──────────────────────────────────────────────────────────────────────────────
#  Auth Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour")
def register():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if not site_flags().get("registration_open", True):
        flash("Регистрация временно закрыта администрацией.", "info")
        return redirect(url_for("login"))
    if request.method == "POST":
        try:
            username = request.form.get("username", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            confirm = request.form.get("confirm", "")
            public_key = request.form.get("public_key", "").strip()
            encrypted_private_key = request.form.get("encrypted_private_key", "").strip()

            if not username or not email or not password:
                flash("Все поля обязательны для заполнения", "error")
                return render_template("register.html")
            if not safe_validate_username(username):
                flash("Имя пользователя должно быть 3-40 символов и содержать только буквы, цифры и подчеркивания",
                      "error")
                return render_template("register.html")
            if not safe_validate_email(email):
                flash("Неверный формат email", "error")
                return render_template("register.html")
            if not safe_validate_password(password):
                flash("Пароль должен быть не менее 8 символов", "error")
                return render_template("register.html")
            if password != confirm:
                flash("Пароли не совпадают", "error")
                return render_template("register.html")

            if check_ip_block(get_client_ip()):
                flash("Ваш IP-адрес заблокирован, регистрация невозможна.", "error")
                return render_template("register.html")

            registration_ip = get_client_ip()
            one_ip_enabled = True
            try:
                import kildear_pro as _pro
                one_ip_enabled = _pro.feature_on("one_account_per_ip", True)
            except Exception:
                one_ip_enabled = True
            if one_ip_enabled and (is_production or registration_ip not in ("127.0.0.1", "::1", "localhost")):
                existing_ip = User.query.filter_by(registration_ip=registration_ip).first()
                if existing_ip:
                    flash("На этот IP уже зарегистрирован аккаунт. Один IP — один аккаунт. "
                          "Если это ошибка, напишите в поддержку.", "error")
                    audit("register_ip_denied", "user", existing_ip.id, registration_ip)
                    return render_template("register.html")

            existing_user = User.query.filter((User.username == username) | (User.email == email)).first()
            if existing_user:
                if existing_user.username == username:
                    flash("Пользователь с таким именем уже существует", "error")
                else:
                    flash("Пользователь с таким email уже существует", "error")
                return render_template("register.html")
            user = User(username=username, email=email, display_name=username, preset_avatar=1,
                        bio="", accent_color="#6c63ff", is_private=False, is_verified=False, is_banned=False)
            user.registration_ip = registration_ip
            user.set_password(password)
            if public_key and encrypted_private_key:
                user.public_key = public_key
                user.encrypted_private_key = encrypted_private_key
            db.session.add(user)
            db.session.commit()
            audit("register", "user", user.id, user.username)
            if pro_verification_required():
                pro_issue_verification(user, ip=get_client_ip())
                pro_event("register_pending_email", "info", user.email,
                          user_id=user.id, commit=False)
                db.session.commit()
                flash("Аккаунт создан! Мы отправили письмо со ссылкой на "
                      f"{user.email}. Подтвердите адрес, чтобы войти.", "success")
                return redirect(url_for("pro_verify_sent", email=user.email))
            user.email_verified = True
            user.email_verified_at = datetime.utcnow()
            db.session.commit()
            login_user(user, remember=True)
            flash(f"Добро пожаловать в Kildear, {username}! 🎉", "success")
            return redirect(url_for("index"))
        except Exception as e:
            db.session.rollback()
            logger.error(f"Ошибка при регистрации: {str(e)}")
            flash("Произошла ошибка при регистрации. Пожалуйста, попробуйте позже.", "error")
            return render_template("register.html")
    return render_template("register.html")


def _finish_login(user, remember: bool, ip: str, user_agent: str) -> None:
    login_user(user, remember=remember)
    session.permanent = remember
    user.is_online = True
    user.last_seen = datetime.utcnow()
    user.check_and_update_permissions()
    login_clear_fails(user.username)
    login_clear_fails(user.email or "")
    try:
        db.session.add(LoginHistory(
            user_id=user.id,
            ip_address=mask_sensitive_data(ip, 2) if is_production else ip,
            user_agent=mask_sensitive_data(user_agent, 10)[:200],
            success=True,
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()


@app.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "POST":
        identifier = request.form.get("identifier", "").strip()
        password = request.form.get("password", "")
        remember = bool(request.form.get("remember"))
        ip = get_client_ip()
        user_agent = request.headers.get('User-Agent', '')

        if identifier and login_is_locked(identifier):
            flash("Слишком много неудачных попыток. Попробуйте через 15 минут.", "error")
            audit("login_locked", "user", None, identifier)
            return render_template("login.html"), 429

        user = User.query.filter(or_(func.lower(User.username) == identifier.lower(),
                                     func.lower(User.email) == identifier.lower())).first()
        login_success = False
        if user and not user.is_bot and user.check_password(password) and not user.is_banned:
            if not pro_email_verified(user):
                audit("login_unverified_email", "user", user.id, user.email)
                flash("Подтвердите e-mail, чтобы войти. Проверьте почту или "
                      "отправьте письмо повторно.", "warning")
                return redirect(url_for("pro_verify_sent", email=user.email))
            if user.two_factor_enabled and user.two_factor_secret:
                session['pending_2fa'] = {"uid": user.id, "remember": remember, "ts": time.time()}
                flash("Введите код из приложения-аутентификатора", "info")
                return redirect(url_for("login_2fa"))
            _finish_login(user, remember, ip, user_agent)
            login_success = True
            flash(f"С возвращением, {user.username}! 👋", "success")
        else:
            track_failure(ip)
            if identifier:
                login_register_fail(identifier)
            flash("Неверные учетные данные.", "error")
        try:
            login_history = LoginHistory(
                user_id=user.id if user else None,
                ip_address=mask_sensitive_data(ip, 2) if is_production else ip,
                user_agent=mask_sensitive_data(user_agent, 10)[:200],
                location=None, success=login_success
            )
            db.session.add(login_history)
            db.session.commit()
        except Exception as e:
            logger.error(f"Failed to save login history: {e}")
            db.session.rollback()
        if login_success:
            next_page = request.args.get("next")
            if next_page and is_safe_url(next_page):
                return redirect(next_page)
            return redirect(url_for("index"))
    return render_template("login.html")


@app.route("/login/2fa", methods=["GET", "POST"])
def login_2fa():
    """Второй фактор: TOTP-код из приложения-аутентификатора."""
    pending = session.get('pending_2fa')
    if not pending or time.time() - pending.get('ts', 0) > 300:
        session.pop('pending_2fa', None)
        flash("Сессия подтверждения истекла, войдите снова", "error")
        return redirect(url_for("login"))
    if request.method == "POST":
        code = request.form.get("code", "").strip()
        user = db.session.get(User, pending['uid'])
        if user and verify_totp(user.two_factor_secret, code):
            remember = pending.get('remember', False)
            session.pop('pending_2fa', None)
            _finish_login(user, remember, get_client_ip(), request.headers.get('User-Agent', ''))
            audit("login_2fa", "user", user.id)
            flash(f"С возвращением, {user.username}! 👋", "success")
            return redirect(url_for("index"))
        login_register_fail(user.username if user else "")
        flash("Неверный код. Попробуйте ещё раз.", "error")
    return render_template("login_2fa.html")


@app.route("/logout")
@login_required
def logout():
    current_user.is_online = False
    current_user.last_seen = datetime.utcnow()
    db.session.commit()
    logout_user()
    flash("Вы вышли из системы.", "info")
    return redirect(url_for("login"))


# ──────────────────────────────────────────────────────────────────────────────
#  Feed / Home
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/healthz")
def healthz():
    """Проверка живости для хостинга/мониторинга."""
    try:
        db.session.execute(text("SELECT 1"))
        return jsonify({"status": "ok", "db": "ok"})
    except Exception as exc:
        logger.error("Healthcheck failed: %s", exc)
        return jsonify({"status": "error", "db": "unavailable"}), 503


@app.route("/maintenance")
def maintenance():
    return render_template("maintenance.html"), 503


def _suggest_people(user, limit: int = 8):
    """«Люди, которых вы можете знать»: общие подписки, город, активность."""
    followed = {item.id for item in user.following}
    blocked = {item.id for item in user.blocked_users}
    excluded = followed | blocked | {user.id}
    candidates = (User.query
                  .filter(~User.id.in_(excluded),
                          User.is_banned == False, User.is_deleted == False,
                          User.is_bot == False)
                  .order_by(User.last_seen.desc().nullslast())
                  .limit(80).all())
    scored = []
    for candidate in candidates:
        mutual = 0
        if followed:
            try:
                mutual = candidate.followers.filter(User.id.in_(followed)).count()
            except Exception:
                mutual = 0
        score = mutual * 12
        if user.location and candidate.location and user.location.strip().lower() == candidate.location.strip().lower():
            score += 4
        if candidate.is_verified:
            score += 1
        if candidate.last_seen and (datetime.utcnow() - candidate.last_seen).days <= 7:
            score += 2
        if candidate.follower_count >= 10:
            score += 1
        scored.append((score, mutual, candidate))
    scored.sort(key=lambda item: (-item[0], -item[2].follower_count, item[2].id))
    return [candidate for _score, _mutual, candidate in scored[:limit]]


@app.route("/people")
@login_required
def people_page():
    people = _suggest_people(current_user, limit=24)
    return render_template("people.html", people=people)


@app.route("/") 
@login_required
def index():
    page = request.args.get("page", 1, type=int)
    followed_ids = [u.id for u in current_user.following.all()] + [current_user.id]
    blocked_ids = [b.id for b in current_user.blocked_users]
    banned_ids = [row[0] for row in db.session.query(User.id).filter_by(is_banned=True).all()]
    excluded = blocked_ids + banned_ids

    hidden_post_ids = {row.post_id for row in PostFeedback.query.filter_by(
        user_id=current_user.id, action="not_interested").all()}
    hidden_authors = {int(row.value) for row in FeedPreference.query.filter(
        FeedPreference.user_id == current_user.id,
        FeedPreference.kind == "author",
        FeedPreference.weight >= 3,
    ).all() if str(row.value).isdigit()}
    hidden_tags = [row.value for row in FeedPreference.query.filter(
        FeedPreference.user_id == current_user.id,
        FeedPreference.kind == "hashtag",
        FeedPreference.weight >= 2,
    ).order_by(FeedPreference.weight.desc()).limit(8).all()]

    query = (Post.query.filter(Post.user_id.in_(followed_ids))
             .filter(Post.user_id.notin_(excluded + list(hidden_authors))))
    if hidden_post_ids:
        query = query.filter(Post.id.notin_(list(hidden_post_ids)))
    for tag in hidden_tags:
        query = query.filter(~Post.content.ilike(f"%#{tag}%"))
    posts = query.order_by(Post.created_at.desc()).paginate(page=page, per_page=15, error_out=False)

    suggestions = _suggest_people(current_user, limit=5)
    permissions = current_user.check_and_update_permissions()
    post_ids = set()
    for item in posts.items:
        post_ids.add(item.id)
        if item.repost_of_id:
            post_ids.add(item.repost_of_id)
    reactions = {pid: _post_reactions(pid, current_user.id) for pid in post_ids}
    return render_template("index.html", posts=posts, suggestions=suggestions,
                           permissions=permissions, reactions=reactions)


# ──────────────────────────────────────────────────────────────────────────────
#  Posts
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/post/create", methods=["POST"])
@login_required
@limiter.limit("30 per hour")
def create_post():
    content = escape_html(request.form.get("content", "").strip())[:5000]
    media_file = (request.files.get("media") or request.files.get("image")
                  or request.files.get("video"))
    media_url = ""
    media_type = "text"
    if media_file and media_file.filename and not ALLOW_MEDIA:
        flash("Загрузка фото и видео отключена: хранилище только для сообщений", "info")
        return redirect(request.referrer or url_for("index"))
    if media_file and media_file.filename:
        try:
            safe_filename = sanitize_filename(media_file.filename)
            if not safe_filename:
                flash("Недопустимое имя файла", "error")
                return redirect(url_for("index"))
            ext = safe_filename.rsplit(".", 1)[-1].lower() if '.' in safe_filename else ''
            if ext in ALLOWED_VIDEO:
                media_url = save_file(media_file, "videos") or ""
                media_type = "video"
            elif ext in ALLOWED_IMAGE:
                # Для постов тоже используем сжатие
                media_url = compress_and_save_image(media_file, "images", max_size_mb=0.5) or ""
                media_type = "image" if media_url else "text"
            else:
                flash(f"Неподдерживаемый тип файла", "error")
                return redirect(url_for("index"))
        except Exception as e:
            logger.error(f"Ошибка при сохранении файла: {e}")
            flash("Ошибка при загрузке файла", "error")
            return redirect(url_for("index"))
    poll_question = escape_html(request.form.get("poll_question", "").strip())[:300]
    poll_options_raw = request.form.get("poll_options", "")
    poll_options = [escape_html(line.strip())[:200]
                    for line in poll_options_raw.splitlines() if line.strip()][:10]
    has_poll = bool(poll_question and len(poll_options) >= 2)

    if not content and not media_url and not has_poll:
        flash("Пост не может быть пустым.", "error")
        return redirect(url_for("index"))

    if content and is_spam(content):
        flash("Ваш пост содержит спам и не был опубликован.", "error")
        return redirect(url_for("index"))

    if is_new_user(current_user):
        pending = PendingPost(
            user_id=current_user.id,
            content=content,
            media_url=media_url or "",
            media_type=media_type
        )
        db.session.add(pending)
        db.session.commit()
        flash("Ваш пост отправлен на модерацию и будет опубликован после проверки.", "info")
        return redirect(url_for("index"))

    post = Post(user_id=current_user.id, content=content, media_url=media_url or "", media_type=media_type)
    db.session.add(post)
    db.session.commit()

    if has_poll:
        poll = Poll(post_id=post.id, question=poll_question,
                    is_multiple=bool(request.form.get("poll_multiple")))
        db.session.add(poll)
        db.session.flush()
        for option_text in poll_options:
            db.session.add(PollOption(poll_id=poll.id, text=option_text))
        db.session.commit()

    if content:
        notify_mentions(content, current_user, post_id=post.id, type='mention')

    follower_count = current_user.follower_count
    hours = get_post_lifetime_hours(follower_count)
    if hours:
        schedule_post_expiration(post.id, 'post', follower_count)
        flash(f"Пост опубликован! Он будет автоматически удалён через {hours} часов.", "info")
    else:
        flash("Пост опубликован!", "success")
    return redirect(url_for("index"))


@app.route("/post/<int:post_id>")
@login_required
def view_post(post_id):
    post = Post.query.get_or_404(post_id)
    if post.author.id in [b.id for b in current_user.blocked_users]:
        abort(403)
    post.views += 1
    db.session.commit()
    comments = post.comments.order_by(Comment.created_at.asc()).all()
    return render_template("post_detail.html", post=post, comments=comments,
                           reactions=_post_reactions(post.id, current_user.id))


@app.route("/post/<int:post_id>/like", methods=["POST"])
@login_required
def like_post(post_id):
    post = Post.query.get_or_404(post_id)
    if post.author.id in [b.id for b in current_user.blocked_users]:
        return jsonify({"error": "Cannot interact with blocked user"}), 403
    if post.is_liked_by(current_user):
        post.liked_by.remove(current_user)
        liked = False
    else:
        post.liked_by.append(current_user)
        liked = True
        if post.user_id != current_user.id:
            n = Notification(user_id=post.user_id, from_user_id=current_user.id, type="like",
                             post_id=post.id, text=f"{current_user.username} liked your post.")
            db.session.add(n)
            send_notification(post.user_id, {
                "type": "like", "from_user": {"id": current_user.id, "username": current_user.username,
                                              "avatar": current_user.avatar_url},
                "post_id": post.id, "text": f"{current_user.username} liked your post"
            })
    db.session.commit()
    return jsonify({"liked": liked, "count": post.like_count})


@app.route("/post/<int:post_id>/comment", methods=["POST"])
@login_required
@limiter.limit("60 per hour")
def add_comment(post_id):
    post = Post.query.get_or_404(post_id)
    if post.author.id in [b.id for b in current_user.blocked_users]:
        return jsonify({"error": "Cannot interact with blocked user"}), 403
    content = escape_html(request.form.get("content", "").strip())[:2000]
    if not content:
        return jsonify({"error": "Comment cannot be empty."}), 400

    if content and is_spam(content):
        return jsonify({"error": "Комментарий содержит спам"}), 400

    if is_new_user(current_user):
        pending = PendingComment(
            user_id=current_user.id,
            post_id=post.id,
            content=content
        )
        db.session.add(pending)
        db.session.commit()
        return jsonify({"message": "Комментарий отправлен на модерацию"}), 202

    c = Comment(post_id=post.id, user_id=current_user.id, content=content)
    db.session.add(c)

    if content:
        notify_mentions(content, current_user, post_id=post.id, type='mention')

    if post.user_id != current_user.id:
        n = Notification(user_id=post.user_id, from_user_id=current_user.id, type="comment",
                         post_id=post.id, text=f"{current_user.username} commented on your post.")
        db.session.add(n)
        send_notification(post.user_id, {
            "type": "comment", "from_user": {"id": current_user.id, "username": current_user.username,
                                             "avatar": current_user.avatar_url},
            "post_id": post.id, "comment": content[:50], "text": f"{current_user.username} commented on your post"
        })
    db.session.commit()
    return jsonify({"id": c.id, "username": current_user.username, "avatar": current_user.avatar_url,
                    "content": c.content, "created_at": c.created_at.strftime("%b %d, %Y")})


@app.route("/comment/<int:comment_id>/delete", methods=["POST"])
@login_required
def delete_comment(comment_id):
    comment = Comment.query.get_or_404(comment_id)
    if comment.user_id != current_user.id and comment.post.user_id != current_user.id and not current_user.is_admin:
        return jsonify({"error": "Not authorized"}), 403
    post_id = comment.post_id
    db.session.delete(comment)
    db.session.commit()
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        return jsonify({"success": True})
    flash("Комментарий удалён", "info")
    return redirect(url_for("view_post", post_id=post_id))


@app.route("/post/<int:post_id>/edit", methods=["POST"])
@login_required
def edit_post(post_id):
    post = Post.query.get_or_404(post_id)
    if post.user_id != current_user.id and not (current_user.is_admin or current_user.is_curator):
        abort(403)
    content = escape_html(request.form.get("content", "").strip())[:5000]
    if not content and not post.media_url:
        flash("Пост не может быть пустым", "error")
        return redirect(url_for("view_post", post_id=post.id))
    post.content = content
    post.is_edited = True
    db.session.commit()
    audit("post_edit", "post", post.id)
    flash("Пост обновлён", "success")
    return redirect(url_for("view_post", post_id=post.id))


@app.route("/post/<int:post_id>/bookmark", methods=["POST"])
@login_required
def bookmark_post(post_id):
    post = Post.query.get_or_404(post_id)
    existing = Bookmark.query.filter_by(user_id=current_user.id, post_id=post.id).first()
    if existing:
        db.session.delete(existing)
        db.session.commit()
        return jsonify({"bookmarked": False})
    db.session.add(Bookmark(user_id=current_user.id, post_id=post.id))
    db.session.commit()
    return jsonify({"bookmarked": True})


@app.route("/post/<int:post_id>/not-interested", methods=["POST"])
@login_required
def not_interested_post(post_id):
    """«Не интересно» + обучение ленты по автору и хэштегам."""
    post = Post.query.get_or_404(post_id)
    shown = post.repost_of if post.repost_of else post
    existing = PostFeedback.query.filter_by(user_id=current_user.id, post_id=post.id).first()
    if not existing:
        db.session.add(PostFeedback(user_id=current_user.id, post_id=post.id,
                                    action="not_interested"))

    def bump(kind: str, value: str, amount: int = 1) -> None:
        if not value:
            return
        row = FeedPreference.query.filter_by(user_id=current_user.id,
                                             kind=kind, value=value[:120]).first()
        if row:
            row.weight = (row.weight or 0) + amount
        else:
            db.session.add(FeedPreference(user_id=current_user.id, kind=kind,
                                          value=value[:120], weight=amount))

    bump("author", str(shown.user_id), 2)
    for tag in re.findall(r"#([A-Za-zА-Яа-яЁё0-9_]{2,40})", shown.content or ""):
        bump("hashtag", tag.lower(), 1)
    db.session.commit()
    return jsonify({"success": True})


@app.route("/bookmarks")
@login_required
def bookmarks_page():
    rows = (Bookmark.query.filter_by(user_id=current_user.id)
            .order_by(Bookmark.created_at.desc()).limit(100).all())
    posts = [row.post for row in rows if row.post]
    return render_template("bookmarks.html", posts=posts)


@app.route("/trending")
@login_required
def trending_page():
    """Простые тренды: частота хэштегов в постах за 7 дней."""
    since = datetime.utcnow() - timedelta(days=7)
    posts = Post.query.filter(Post.created_at >= since).limit(2000).all()
    counts = defaultdict(int)
    for post in posts:
        for tag in re.findall(r"#([A-Za-zА-Яа-яЁё0-9_]{2,40})", post.content or ""):
            counts[tag.lower()] += 1
    tags = sorted(counts.items(), key=lambda item: item[1], reverse=True)[:30]
    return render_template("trending.html", tags=tags)


@app.route("/hashtag/<tag>")
@login_required
def hashtag_page(tag):
    tag = re.sub(r"[^A-Za-zА-Яа-яЁё0-9_]", "", tag)[:40]
    if not tag:
        abort(404)
    pattern = f"%#{tag}%"
    posts = (Post.query.filter(Post.content.ilike(pattern))
             .order_by(Post.created_at.desc()).limit(50).all())
    messages = (Message.query.filter(
        or_(Message.sender_id == current_user.id, Message.receiver_id == current_user.id),
        Message.is_deleted == False,
        Message.is_encrypted == False,
        Message.content.ilike(pattern),
    ).order_by(Message.created_at.desc()).limit(50).all())
    return render_template("hashtag.html", tag=tag, posts=posts, messages=messages)


@app.route("/post/<int:post_id>/repost", methods=["POST"])
@login_required
def repost_post(post_id):
    original = Post.query.get_or_404(post_id)
    if original.repost_of_id:
        original = original.repost_of
    if original.user_id == current_user.id:
        flash("Нельзя репостить свой пост", "info")
        return redirect(request.referrer or url_for("index"))
    quote = escape_html(request.form.get("content", "").strip())[:1000]
    repost = Post(user_id=current_user.id, content=quote, repost_of_id=original.id)
    db.session.add(repost)
    db.session.commit()
    if original.user_id != current_user.id:
        db.session.add(Notification(
            user_id=original.user_id, from_user_id=current_user.id, type="repost",
            post_id=original.id, text=f"{current_user.username} сделал(а) репост вашего поста"))
        db.session.commit()
    audit("repost", "post", original.id)
    flash("Репост опубликован", "success")
    return redirect(request.referrer or url_for("index"))


@app.route("/post/<int:post_id>/pin", methods=["POST"])
@login_required
def pin_post(post_id):
    post = Post.query.get_or_404(post_id)
    if post.user_id != current_user.id:
        abort(403)
    if current_user.pinned_post_id == post.id:
        current_user.pinned_post_id = None
        flash("Пост откреплён", "info")
    else:
        current_user.pinned_post_id = post.id
        flash("Пост закреплён в профиле", "success")
    db.session.commit()
    return redirect(url_for("profile", username=current_user.username))


@app.route("/poll/<int:poll_id>/vote", methods=["POST"])
@login_required
def vote_poll(poll_id):
    poll = Poll.query.get_or_404(poll_id)
    if poll.is_closed():
        return jsonify({"error": "Опрос завершён"}), 400
    data = request.get_json(silent=True) or {}
    option_id = data.get("option_id")
    option = PollOption.query.filter_by(id=option_id, poll_id=poll.id).first()
    if not option:
        return jsonify({"error": "Вариант не найден"}), 404
    existing = PollVote.query.filter_by(poll_id=poll.id, user_id=current_user.id).all()
    already = any(v.option_id == option.id for v in existing)
    if poll.is_multiple:
        if already:
            PollVote.query.filter_by(poll_id=poll.id, user_id=current_user.id,
                                     option_id=option.id).delete()
        else:
            db.session.add(PollVote(poll_id=poll.id, option_id=option.id, user_id=current_user.id))
    else:
        for vote in existing:
            db.session.delete(vote)
        if not already:
            db.session.add(PollVote(poll_id=poll.id, option_id=option.id, user_id=current_user.id))
    db.session.commit()
    return jsonify({"success": True, "results": _poll_results(poll, current_user)})


def _poll_results(poll, user) -> dict:
    voted = set(poll.voted_option_ids(user))
    return {
        "total": poll.total_votes,
        "closed": poll.is_closed(),
        "options": [{
            "id": opt.id, "text": opt.text, "votes": opt.votes_count,
            "percent": round(opt.votes_count * 100 / poll.total_votes) if poll.total_votes else 0,
            "voted": opt.id in voted,
        } for opt in poll.options.order_by(PollOption.id).all()],
    }


@app.route("/post/<int:post_id>/react", methods=["POST"])
@login_required
def react_post(post_id):
    post = Post.query.get_or_404(post_id)
    data = request.get_json(silent=True) or {}
    emoji = (data.get("emoji") or "").strip()[:8]
    allowed = {"👍", "❤️", "🔥", "😂", "😮", "😢", "🎉", "👏", "💯", "🤔", "😡", "🥰"}
    if emoji not in allowed:
        return jsonify({"error": "Недопустимая реакция"}), 400
    existing = PostReaction.query.filter_by(post_id=post.id, user_id=current_user.id).first()
    if existing and existing.reaction == emoji:
        db.session.delete(existing)
    elif existing:
        existing.reaction = emoji
    else:
        db.session.add(PostReaction(post_id=post.id, user_id=current_user.id, reaction=emoji))
    db.session.commit()
    return jsonify({"success": True, "reactions": _post_reactions(post.id, current_user.id)})


def _post_reactions(post_id: int, user_id: int) -> list:
    rows = PostReaction.query.filter_by(post_id=post_id).all()
    counts = {}
    mine = None
    for row in rows:
        counts[row.reaction] = counts.get(row.reaction, 0) + 1
        if row.user_id == user_id:
            mine = row.reaction
    return [{"emoji": emoji, "count": count, "mine": emoji == mine}
            for emoji, count in sorted(counts.items(), key=lambda item: -item[1])]


@app.route("/comment/<int:comment_id>/like", methods=["POST"])
@login_required
def like_comment(comment_id):
    comment = Comment.query.get_or_404(comment_id)
    existing = CommentLike.query.filter_by(comment_id=comment.id, user_id=current_user.id).first()
    if existing:
        db.session.delete(existing)
        liked = False
    else:
        db.session.add(CommentLike(comment_id=comment.id, user_id=current_user.id))
        liked = True
    db.session.commit()
    return jsonify({"success": True, "liked": liked,
                    "count": CommentLike.query.filter_by(comment_id=comment.id).count()})


@app.route("/post/<int:post_id>/delete", methods=["POST"])
@login_required
def delete_post(post_id):
    post = Post.query.get_or_404(post_id)
    if post.user_id != current_user.id:
        abort(403)
    db.session.delete(post)
    db.session.commit()
    flash("Post deleted.", "info")
    return redirect(url_for("index"))


# ──────────────────────────────────────────────────────────────────────────────
#  Profile
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/u/<username>")
@login_required
def profile(username):
    if not safe_validate_username(username):
        abort(404)
    user = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    is_blocked = current_user.is_blocked(user) if user.id != current_user.id else False
    page = request.args.get("page", 1, type=int)
    tab = request.args.get("tab", "posts")
    is_own = user.id == current_user.id
    is_following = current_user.is_following(user) if not is_own else False
    # Приватный профиль: посты видят только подписчики и владелец
    is_private_locked = user.is_private and not is_own and not is_following and not current_user.is_admin
    if is_blocked or is_private_locked:
        posts = Post.query.filter(db.false()).paginate(page=1, per_page=12, error_out=False)
        videos = []
    else:
        posts = user.posts.order_by(Post.created_at.desc()).paginate(page=page, per_page=12, error_out=False)
        videos = user.posts.filter_by(media_type="video").order_by(Post.created_at.desc()).limit(12).all()
    permissions = user.check_and_update_permissions() if is_own else None
    pinned = None
    if user.pinned_post_id and not is_private_locked and not is_blocked:
        pinned = db.session.get(Post, user.pinned_post_id)
    return render_template("profile.html", user=user, posts=posts, videos=videos,
                           is_own=is_own, is_following=is_following, is_blocked=is_blocked,
                           is_private_locked=is_private_locked, pinned=pinned,
                           tab=tab, permissions=permissions)


@app.route("/u/<username>/followers")
@login_required
def followers_page(username):
    return _connections_page(username, "followers")


@app.route("/u/<username>/following")
@login_required
def following_page(username):
    return _connections_page(username, "following")


def _connections_page(username, kind):
    if not safe_validate_username(username):
        abort(404)
    user = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    is_own = user.id == current_user.id
    is_following = current_user.is_following(user) if not is_own else False
    is_blocked = current_user.is_blocked(user) if not is_own else False
    private_locked = user.is_private and not is_own and not is_following and not current_user.is_admin
    settings = user.get_settings()
    hidden = (not settings.show_followers) if kind == "followers" else (not settings.show_following)
    hidden = hidden and not is_own

    q = request.args.get("q", "").strip()[:60]
    people = []
    if not private_locked and not hidden and not is_blocked:
        source = user.followers if kind == "followers" else user.following
        query = source
        if q:
            query = query.filter(or_(User.username.ilike(f"%{q}%"), User.display_name.ilike(f"%{q}%")))
        people = query.order_by(User.username).limit(200).all()

    return render_template("connections.html", user=user, kind=kind, people=people,
                           is_own=is_own, private_locked=private_locked, hidden=hidden,
                           is_blocked=is_blocked, q=q)


@app.route("/profile/edit", methods=["GET", "POST"])
@login_required
def edit_profile():
    if request.method == "POST":
        try:
            current_user.display_name = escape_html(request.form.get("display_name", "")[:60])
            current_user.bio = escape_html(request.form.get("bio", "")[:500])
            current_user.website = escape_html(request.form.get("website", "")[:200])
            current_user.location = escape_html(request.form.get("location", "")[:100])
            current_user.is_private = bool(request.form.get("is_private"))
            accent_color = request.form.get("accent_color")
            if not accent_color:
                accent_color = request.form.get("accent_color_custom", "#6c63ff")
            if re.match(r'^#[0-9a-fA-F]{6}$', accent_color):
                current_user.accent_color = accent_color[:7]
            preset_avatar = request.form.get("preset_avatar")
            if preset_avatar:
                try:
                    avatar_num = int(preset_avatar)
                    if 1 <= avatar_num <= 10:
                        current_user.set_preset_avatar(avatar_num)
                        flash(f"Avatar {avatar_num} selected!", "success")
                except (ValueError, TypeError):
                    pass
            preset_cover = request.form.get("preset_cover")
            if preset_cover:
                try:
                    cover_num = int(preset_cover)
                    if 1 <= cover_num <= 5:
                        current_user.set_preset_cover(cover_num)
                        flash(f"Cover {cover_num} selected!", "success")
                except (ValueError, TypeError):
                    pass
            elif request.form.get("remove_cover") == "1":
                current_user.set_preset_cover(None)
                flash("Cover removed", "info")
            current_password = request.form.get("current_password")
            new_password = request.form.get("new_password")
            if current_password and new_password:
                if current_user.check_password(current_password):
                    if safe_validate_password(new_password):
                        current_user.set_password(new_password)
                        flash("Password changed successfully!", "success")
                    else:
                        flash("New password must be at least 8 characters", "error")
                else:
                    flash("Current password is incorrect", "error")
            db.session.commit()
            flash("Profile updated successfully!", "success")
        except Exception as e:
            db.session.rollback()
            logger.error(f"Error updating profile: {e}")
            flash(f"Error updating profile", "error")
        return redirect(url_for("profile", username=current_user.username))
    permissions = current_user.check_and_update_permissions()
    return render_template("edit_profile.html", permissions=permissions)


@app.route("/follow/<username>", methods=["POST"])
@login_required
def follow(username):
    if not safe_validate_username(username):
        return jsonify({"error": "Invalid username"}), 400
    user = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    if user.id == current_user.id:
        return jsonify({"error": "Cannot follow yourself."}), 400
    if current_user.is_blocked(user):
        return jsonify({"error": "Cannot follow blocked user"}), 400
    if current_user.is_following(user):
        current_user.following.remove(user)
        following = False
    else:
        current_user.following.append(user)
        following = True
        n = Notification(user_id=user.id, from_user_id=current_user.id, type="follow",
                         text=f"{current_user.username} started following you.")
        db.session.add(n)
        send_notification(user.id, {
            "type": "follow", "from_user": {"id": current_user.id, "username": current_user.username,
                                            "avatar": current_user.avatar_url},
            "text": f"{current_user.username} started following you"
        })
    db.session.commit()
    user.check_and_update_permissions()
    return jsonify({"following": following, "followers": user.follower_count})


# ──────────────────────────────────────────────────────────────────────────────
#  Block/Unblock Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/user/<int:user_id>/block", methods=["POST"])
@login_required
def block_user(user_id):
    user = User.query.get_or_404(user_id)
    if user.id == current_user.id:
        return jsonify({"error": "Cannot block yourself"}), 400
    if current_user.block(user):
        if current_user.is_following(user):
            current_user.following.remove(user)
        if user.is_following(current_user):
            user.following.remove(current_user)
        db.session.commit()
        return jsonify({"success": True, "blocked": True})
    return jsonify({"error": "User already blocked"}), 400


@app.route("/user/<int:user_id>/unblock", methods=["POST"])
@login_required
def unblock_user(user_id):
    user = User.query.get_or_404(user_id)
    if current_user.unblock(user):
        db.session.commit()
        return jsonify({"success": True, "blocked": False})
    return jsonify({"error": "User not blocked"}), 400


# ──────────────────────────────────────────────────────────────────────────────
#  Video Feed
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/video")
@login_required
def video_feed():
    page = request.args.get("page", 1, type=int)
    blocked_ids = [b.id for b in current_user.blocked_users]
    videos = (Post.query.filter_by(media_type="video")
              .filter(Post.user_id.notin_(blocked_ids))
              .order_by(Post.created_at.desc())
              .paginate(page=page, per_page=10, error_out=False))
    return render_template("video.html", videos=videos)


# ──────────────────────────────────────────────────────────────────────────────
#  Search
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/search")
@login_required
@limiter.limit("60 per minute")
def search():
    q = request.args.get("q", "").strip()
    tab = request.args.get("tab", "people")
    if q.startswith('@'):
        q = q[1:]
    users = []
    posts = []
    groups = []
    channels = []
    blocked_ids = [b.id for b in current_user.blocked_users]
    if q and len(q) <= 100:
        pattern = f"%{escape_html(q)}%"
        users = User.query.filter(or_(User.username.ilike(pattern), User.display_name.ilike(pattern))
                                  ).filter(User.id != current_user.id).filter(User.id.notin_(blocked_ids)).limit(
            20).all()
        posts = Post.query.filter(Post.content.ilike(pattern)).filter(Post.user_id.notin_(blocked_ids)).limit(20).all()
        groups = Group.query.filter(or_(Group.name.ilike(pattern), Group.description.ilike(pattern))).limit(10).all()
        channels = Channel.query.filter(or_(Channel.name.ilike(pattern), Channel.description.ilike(pattern))).limit(
            10).all()
    if request.args.get("ajax") == "1" or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({"users": [{"id": u.id, "username": u.username, "display_name": u.display_name or u.username,
                                   "avatar": u.avatar_url, "is_online": u.is_online} for u in users]})
    return render_template("search.html", q=q, tab=tab, users=users, posts=posts, groups=groups, channels=channels)


# ──────────────────────────────────────────────────────────────────────────────
#  Chat Routes (основные)
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/chat")
@login_required
def chat_list():
    return render_template("chat_list.html")


@app.route("/chat/<username>")
@login_required
def chat(username):
    if not safe_validate_username(username):
        abort(404)
    partner = User.query.filter(func.lower(User.username) == username.lower()).first_or_404()
    is_blocked = current_user.is_blocked(partner)
    if not is_blocked:
        Message.query.filter_by(sender_id=partner.id, receiver_id=current_user.id, is_read=False
                                ).update({"is_read": True})
        db.session.commit()
    return render_template("chat.html", partner=partner, is_blocked=is_blocked)


# ──────────────────────────────────────────────────────────────────────────────
#  Groups
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/groups")
@login_required
def groups():
    my_groups = current_user.groups
    explore = Group.query.filter(~Group.members.any(User.id == current_user.id)).order_by(
        Group.created_at.desc()).limit(20).all()
    return render_template("groups.html", my_groups=my_groups, explore=explore, groups=explore)


@app.route("/groups/create", methods=["GET", "POST"])
@login_required
@limiter.limit("10 per hour")
def create_group():
    if request.method == "POST":
        name = escape_html(request.form.get("name", "").strip()[:100])
        desc = escape_html(request.form.get("description", "").strip()[:500])
        priv = bool(request.form.get("is_private"))
        preset_avatar = request.form.get("preset_avatar", type=int) or 1
        if preset_avatar not in PRESET_GROUP_AVATARS:
            preset_avatar = 1
        base_slug = re.sub(r"[^a-z0-9-]", "", name.lower().replace(" ", "-"))
        slug = base_slug[:50] + f"-{uuid.uuid4().hex[:6]}"
        g = Group(name=name, slug=slug, description=desc, owner_id=current_user.id,
                  is_private=priv, preset_avatar=preset_avatar)
        db.session.add(g)
        db.session.flush()
        g.members.append(current_user)
        db.session.commit()
        flash(f"Группа '{name}' создана!", "success")
        return redirect(url_for("group_detail", slug=g.slug))
    return render_template("create_group.html", preset_avatars=PRESET_GROUP_AVATARS)


@app.route("/groups/<slug>")
@login_required
def group_detail(slug):
    g = Group.query.filter_by(slug=slug).first_or_404()
    is_member = g.members.filter(User.id == current_user.id).count() > 0
    posts = g.posts.order_by(GroupPost.created_at.desc()).limit(30).all()
    is_owner = g.owner_id == current_user.id
    return render_template("group_detail.html", group=g, is_member=is_member, posts=posts,
                           is_owner=is_owner, preset_avatars=PRESET_GROUP_AVATARS)


@app.route("/groups/<slug>/edit", methods=["GET", "POST"])
@login_required
def edit_group(slug):
    g = Group.query.filter_by(slug=slug).first_or_404()
    if g.owner_id != current_user.id and not current_user.is_admin:
        abort(403)
    if request.method == "POST":
        try:
            g.name = escape_html(request.form.get("name", "").strip()[:100])
            g.description = escape_html(request.form.get("description", "").strip()[:500])
            g.is_private = bool(request.form.get("is_private"))
            preset_avatar = request.form.get("preset_avatar", type=int)
            if preset_avatar and preset_avatar in PRESET_GROUP_AVATARS:
                g.set_preset_avatar(preset_avatar)
            db.session.commit()
            flash("Группа обновлена", "success")
            return redirect(url_for("group_detail", slug=g.slug))
        except Exception as e:
            logger.error(f"Error editing group: {e}")
            flash("Ошибка при обновлении группы", "error")
    return render_template("edit_group.html", group=g, preset_avatars=PRESET_GROUP_AVATARS)


@app.route("/groups/<slug>/join", methods=["POST"])
@login_required
def join_group(slug):
    g = Group.query.filter_by(slug=slug).first_or_404()
    if not g.members.filter(User.id == current_user.id).count():
        g.members.append(current_user)
        db.session.commit()
        flash(f"Вы присоединились к группе '{g.name}'", "success")
    else:
        flash("Вы уже участник этой группы", "info")
    return redirect(url_for("group_detail", slug=slug))


@app.route("/groups/<slug>/leave", methods=["POST"])
@login_required
def leave_group(slug):
    g = Group.query.filter_by(slug=slug).first_or_404()
    if g.owner_id == current_user.id:
        flash("Владелец не может покинуть группу", "error")
    elif g.members.filter(User.id == current_user.id).count():
        g.members.remove(current_user)
        db.session.commit()
        flash(f"Вы покинули группу '{g.name}'", "info")
    return redirect(url_for("group_detail", slug=slug))


def _list_backups():
    """Список резервных копий в instance/ (для админ-панели)."""
    backups = []
    try:
        for name in os.listdir(instance_dir):
            if not name.lower().endswith(('.db', '.sql')):
                continue
            if name == 'kildear.db':
                continue
            path = os.path.join(instance_dir, name)
            if not os.path.isfile(path):
                continue
            stat = os.stat(path)
            backups.append({
                "filename": name,
                "size_mb": round(stat.st_size / (1024 * 1024), 2),
                "type": 'postgres' if name.endswith('.sql') else 'sqlite',
                "created": datetime.fromtimestamp(stat.st_mtime),
            })
    except OSError as exc:
        logger.warning("Не удалось прочитать список бэкапов: %s", exc)
    backups.sort(key=lambda b: b["created"], reverse=True)
    return backups


@app.route("/admin/database")
@login_required
@admin_required
def admin_database():
    inspector = db.inspect(db.engine)
    tables = inspector.get_table_names()
    db_info = {"type": "sqlite", "size_mb": 0, "modified": None}
    if SQLALCHEMY_DATABASE_URI.startswith('sqlite'):
        db_path = SQLALCHEMY_DATABASE_URI.replace('sqlite:///', '')
        if os.path.exists(db_path):
            stat = os.stat(db_path)
            db_info = {"type": "sqlite", "size_mb": round(stat.st_size / (1024 * 1024), 2),
                       "modified": datetime.fromtimestamp(stat.st_mtime)}
    else:
        db_info["type"] = "postgresql"
        try:
            result = db.session.execute(text("SELECT pg_database_size(current_database())"))
            size = result.scalar()
            if size:
                db_info["size_mb"] = round(size / (1024 * 1024), 2)
            db_info["modified"] = datetime.utcnow()
        except Exception:
            db.session.rollback()
    return render_template("admin/database.html", tables=tables, db_info=db_info,
                           backups=_list_backups())


@app.route("/admin/upload-backup", methods=["POST"])
@login_required
@admin_required
def admin_upload_backup():
    """Загрузка .db-файла и восстановление SQLite-базы из него."""
    file = request.files.get('backup_file')
    if not file or not file.filename:
        flash("Файл не выбран", "error")
        return redirect(url_for('admin_database'))
    if not file.filename.lower().endswith('.db'):
        flash("Поддерживаются только файлы .db", "error")
        return redirect(url_for('admin_database'))
    if SQLALCHEMY_DATABASE_URI.startswith('sqlite'):
        db_path = SQLALCHEMY_DATABASE_URI.replace('sqlite:///', '')
        try:
            if os.path.exists(db_path):
                import shutil
                backup_name = f"auto_backup_before_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
                shutil.copy2(db_path, os.path.join(instance_dir, backup_name))
            db.session.remove()
            db.engine.dispose()
            file.save(db_path)
            flash("База данных восстановлена. Перезагрузите страницу.", "success")
        except Exception as exc:
            logger.error("Ошибка восстановления БД: %s", exc)
            flash("Не удалось восстановить базу данных", "error")
    else:
        flash("Для PostgreSQL восстановление из .db-файла недоступно", "warning")
    return redirect(url_for('admin_database'))


@app.route("/groups/<slug>/post", methods=["POST"])
@login_required
@limiter.limit("30 per hour")
def group_post(slug):
    g = Group.query.filter_by(slug=slug).first_or_404()
    if not g.members.filter(User.id == current_user.id).count():
        abort(403)
    content = escape_html(request.form.get("content", "").strip())[:5000]
    media_file = (request.files.get("media") or request.files.get("image")
                  or request.files.get("video"))
    media_url = ""
    media_type = "text"
    if media_file and media_file.filename and not ALLOW_MEDIA:
        flash("Загрузка фото и видео отключена: хранилище только для сообщений", "info")
        return redirect(request.referrer or url_for("index"))
    if media_file and media_file.filename:
        safe_filename = sanitize_filename(media_file.filename)
        if safe_filename:
            ext = safe_filename.rsplit(".", 1)[-1].lower()
            if ext in ALLOWED_VIDEO:
                media_url = save_file(media_file, "videos") or ""
                media_type = "video"
            elif ext in ALLOWED_IMAGE:
                media_url = compress_and_save_image(media_file, "group_images", max_size_mb=0.5) or ""
                media_type = "image" if media_url else "text"
    if not content and not media_url:
        flash("Пост не может быть пустым", "error")
        return redirect(url_for("group_detail", slug=slug))
    if content and is_spam(content):
        flash("Пост похож на спам и не был опубликован", "error")
        return redirect(url_for("group_detail", slug=slug))
    p = GroupPost(group_id=g.id, user_id=current_user.id, content=content, media_url=media_url or "",
                  media_type=media_type)
    db.session.add(p)
    db.session.commit()
    author_data = {"id": current_user.id, "username": current_user.username,
                   "display_name": current_user.display_name, "avatar": current_user.avatar_url}
    post_data = {"id": p.id, "content": p.content, "media_url": p.media_url,
                 "media_type": p.media_type, "created_at": p.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                 "author": author_data}
    group_room = f"group_{g.id}"
    socketio.emit("new_group_post", {"group_id": g.id, "group_slug": g.slug,
                                     "group_name": g.name, "post": post_data}, room=group_room)
    for member in g.members:
        if member.id != current_user.id:
            notif = Notification(user_id=member.id, from_user_id=current_user.id, type="group_post",
                                 text=f"New post in {g.name}")
            db.session.add(notif)
            send_notification(member.id, {"type": "group_post", "from_user": author_data,
                                          "group": {"id": g.id, "name": g.name, "slug": g.slug},
                                          "post": post_data, "text": f"New post in {g.name}"})
    db.session.commit()
    flash("Пост опубликован в группе!", "success")
    return redirect(url_for("group_detail", slug=slug))


# ──────────────────────────────────────────────────────────────────────────────
#  Channels
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/channels")
@login_required
def channels():
    my_channels = current_user.subscribed_channels
    explore = Channel.query.filter(~Channel.subscribers.any(User.id == current_user.id)).order_by(
        Channel.created_at.desc()).limit(20).all()
    return render_template("channels.html", my_channels=my_channels, explore=explore,
                           channels=explore, subscribed=my_channels)


@app.route("/channels/create", methods=["GET", "POST"])
@login_required
@limiter.limit("5 per hour")
def create_channel():
    if request.method == "POST":
        name = escape_html(request.form.get("name", "").strip()[:100])
        desc = escape_html(request.form.get("description", "").strip()[:500])
        preset_avatar = request.form.get("preset_avatar", type=int) or 1
        if preset_avatar not in PRESET_CHANNEL_AVATARS:
            preset_avatar = 1
        base_slug = re.sub(r"[^a-z0-9-]", "", name.lower().replace(" ", "-"))
        slug = base_slug[:50] + f"-{uuid.uuid4().hex[:6]}"
        c = Channel(name=name, slug=slug, description=desc, owner_id=current_user.id, preset_avatar=preset_avatar)
        db.session.add(c)
        db.session.flush()
        c.subscribers.append(current_user)
        db.session.commit()
        flash(f"Канал '{name}' создан!", "success")
        return redirect(url_for("channel_detail", slug=c.slug))
    return render_template("create_channel.html", preset_avatars=PRESET_CHANNEL_AVATARS)


@app.route("/channels/<slug>")
@login_required
def channel_detail(slug):
    c = Channel.query.filter_by(slug=slug).first_or_404()
    is_sub = c.subscribers.filter(User.id == current_user.id).count() > 0
    posts = c.posts.order_by(ChannelPost.created_at.desc()).limit(30).all()
    is_own = c.owner_id == current_user.id
    return render_template("channel_detail.html", channel=c, is_subscribed=is_sub, posts=posts,
                           is_own=is_own, preset_avatars=PRESET_CHANNEL_AVATARS)


@app.route("/channels/<slug>/edit", methods=["GET", "POST"])
@login_required
def edit_channel(slug):
    c = Channel.query.filter_by(slug=slug).first_or_404()
    if c.owner_id != current_user.id and not current_user.is_admin:
        abort(403)
    if request.method == "POST":
        try:
            c.name = escape_html(request.form.get("name", "").strip()[:100])
            c.description = escape_html(request.form.get("description", "").strip()[:500])
            c.is_nsfw = bool(request.form.get("is_nsfw"))
            preset_avatar = request.form.get("preset_avatar", type=int)
            if preset_avatar and preset_avatar in PRESET_CHANNEL_AVATARS:
                c.set_preset_avatar(preset_avatar)
            db.session.commit()
            flash("Канал обновлен", "success")
            return redirect(url_for("channel_detail", slug=c.slug))
        except Exception as e:
            logger.error(f"Error editing channel: {e}")
            flash("Ошибка при обновлении канала", "error")
    return render_template("edit_channel.html", channel=c, preset_avatars=PRESET_CHANNEL_AVATARS)


@app.route("/channels/<slug>/subscribe", methods=["POST"])
@login_required
def subscribe_channel(slug):
    c = Channel.query.filter_by(slug=slug).first_or_404()
    if c.subscribers.filter(User.id == current_user.id).count():
        c.subscribers.remove(current_user)
        subscribed = False
        flash(f"Вы отписались от канала '{c.name}'", "info")
    else:
        c.subscribers.append(current_user)
        subscribed = True
        flash(f"Вы подписались на канал '{c.name}'", "success")
    db.session.commit()
    return jsonify({"subscribed": subscribed, "count": c.sub_count})


@app.route("/channels/<slug>/publish", methods=["POST"])
@login_required
@limiter.limit("20 per hour")
def channel_publish(slug):
    c = Channel.query.filter_by(slug=slug).first_or_404()
    if c.owner_id != current_user.id:
        abort(403)
    content = escape_html(request.form.get("content", "").strip())[:5000]
    media_file = (request.files.get("media") or request.files.get("image")
                  or request.files.get("video"))
    media_url = ""
    media_type = "text"
    if media_file and media_file.filename and not ALLOW_MEDIA:
        flash("Загрузка фото и видео отключена: хранилище только для сообщений", "info")
        return redirect(request.referrer or url_for("index"))
    if media_file and media_file.filename:
        safe_filename = sanitize_filename(media_file.filename)
        if safe_filename:
            ext = safe_filename.rsplit(".", 1)[-1].lower()
            if ext in ALLOWED_VIDEO:
                media_url = save_file(media_file, "videos") or ""
                media_type = "video"
            elif ext in ALLOWED_IMAGE:
                media_url = compress_and_save_image(media_file, "channel_images", max_size_mb=0.5) or ""
                media_type = "image" if media_url else "text"
    if not content and not media_url:
        flash("Пост не может быть пустым", "error")
        return redirect(url_for("channel_detail", slug=slug))
    if content and is_spam(content):
        flash("Пост похож на спам и не был опубликован", "error")
        return redirect(url_for("channel_detail", slug=slug))
    p = ChannelPost(channel_id=c.id, content=content, media_url=media_url or "", media_type=media_type)
    db.session.add(p)
    db.session.commit()
    post_data = {"id": p.id, "content": p.content, "media_url": p.media_url,
                 "media_type": p.media_type, "created_at": p.created_at.strftime("%Y-%m-%d %H:%M:%S")}
    channel_room = f"channel_{c.id}"
    socketio.emit("new_channel_post", {"channel_id": c.id, "channel_slug": c.slug,
                                       "channel_name": c.name, "post": post_data}, room=channel_room)
    for subscriber in c.subscribers:
        if subscriber.id != current_user.id:
            notif = Notification(user_id=subscriber.id, from_user_id=current_user.id, type="channel_post",
                                 text=f"New post in {c.name}")
            db.session.add(notif)
            send_notification(subscriber.id, {"type": "channel_post",
                                              "from_user": {"id": current_user.id, "username": current_user.username},
                                              "channel": {"id": c.id, "name": c.name, "slug": c.slug},
                                              "post": post_data, "text": f"New post in {c.name}"})
    db.session.commit()
    flash("Пост опубликован в канале!", "success")
    return redirect(url_for("channel_detail", slug=slug))


# ──────────────────────────────────────────────────────────────────────────────
#  Боты: панель, создание, API
# ──────────────────────────────────────────────────────────────────────────────

BOT_COMMAND_PRESETS = [
    {"command": "start", "description": "Запуск бота"},
]


@app.route("/bots")
@login_required
def bots_page():
    bots = User.query.filter_by(is_bot=True, bot_owner_id=current_user.id).order_by(User.created_at.desc()).all()
    return render_template("bots.html", bots=bots)


@app.route("/bots/create", methods=["GET", "POST"])
@login_required
@limiter.limit("20 per hour")
def bots_create():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        name = escape_html((data.get("name") or "").strip())[:60]
        description = escape_html((data.get("description") or "").strip())[:500]
        welcome = escape_html((data.get("welcome") or "").strip())[:1000]
        commands = data.get("commands") or []
        webhook_url = (data.get("webhook_url") or "").strip()
        webhook_secret = (data.get("webhook_secret") or "").strip()
        preset_avatar = data.get("preset_avatar") or 1

        if len(name) < 2:
            return jsonify({"error": "Название бота слишком короткое"}), 400
        if webhook_url and not is_safe_webhook_url(webhook_url):
            return jsonify({"error": "Вебхук должен начинаться с http:// или https://"}), 400

        # Юзернейм выбирает владелец; /start — единственная базовая команда
        raw_username = (data.get("username") or "").strip().lstrip("@").lower()
        if not raw_username:
            raw_username = re.sub(r"[^a-z0-9_]", "", name.lower().replace(" ", "_"))
        if not re.fullmatch(r"[a-z0-9_]{3,30}", raw_username):
            return jsonify({"error": "Юзернейм: 3–30 символов, латиница, цифры и _"}), 400
        if User.query.filter(func.lower(User.username) == raw_username).first():
            return jsonify({"error": "Этот юзернейм уже занят"}), 409
        username = raw_username

        base_commands = [{"command": "start", "description": "Запуск бота"}]
        for item in (commands or [])[:20]:
            try:
                cmd = re.sub(r"[^a-zA-Z0-9_]", "", str(item.get("command", "")))[:30]
                if not cmd or cmd == "start":
                    continue
                base_commands.append({"command": cmd,
                                      "description": str(item.get("description", ""))[:80]})
            except Exception:
                continue

        token = generate_bot_token()
        bot = User(username=username, email=f"{username}@bots.kildear.local",
                   display_name=name, bio=description, is_bot=True,
                   bot_owner_id=current_user.id, bot_token_hash=_hash_bot_token(token),
                   bot_webhook_url=webhook_url[:300], bot_webhook_secret=webhook_secret[:64],
                   bot_commands=json.dumps(base_commands[:20], ensure_ascii=False),
                   bot_welcome=welcome, bot_enabled=True,
                   preset_avatar=int(preset_avatar) if str(preset_avatar).isdigit() else 1)
        bot.set_password(secrets.token_urlsafe(24))
        db.session.add(bot)
        db.session.commit()
        audit("bot_create", "bot", bot.id, bot.username)
        return jsonify({"success": True, "token": token, "bot": bot_public(bot),
                        "url": url_for("bot_manage", bot_id=bot.id)})

    return render_template("bot_create.html", presets=BOT_COMMAND_PRESETS)


@app.route("/bots/<int:bot_id>")
@login_required
def bot_manage(bot_id):
    bot = User.query.get_or_404(bot_id)
    if not bot.is_bot:
        abort(404)
    if bot.bot_owner_id != current_user.id and not current_user.is_admin:
        abort(403)
    updates = (BotUpdate.query.filter_by(bot_id=bot.id)
               .order_by(BotUpdate.created_at.desc()).limit(20).all())
    return render_template("bot_manage.html", bot=bot, commands=bot_commands_list(bot),
                           presets=BOT_COMMAND_PRESETS, updates=updates)


@app.route("/bots/<int:bot_id>/edit", methods=["POST"])
@login_required
def bot_edit(bot_id):
    bot = User.query.get_or_404(bot_id)
    if not bot.is_bot:
        abort(404)
    if bot.bot_owner_id != current_user.id and not current_user.is_admin:
        abort(403)

    is_json = request.is_json
    data = request.get_json(silent=True) if is_json else request.form
    bot.display_name = escape_html((data.get("name") or bot.display_name)[:60])
    bot.bio = escape_html((data.get("description") or bot.bio or "")[:500])
    bot.bot_welcome = escape_html((data.get("welcome") or bot.bot_welcome or "")[:1000])
    webhook_url = (data.get("webhook_url") or "").strip()
    if webhook_url and not is_safe_webhook_url(webhook_url):
        if is_json:
            return jsonify({"error": "Некорректный URL вебхука"}), 400
        flash("Некорректный URL вебхука", "error")
        return redirect(url_for("bot_manage", bot_id=bot.id))
    bot.bot_webhook_url = webhook_url[:300]
    if data.get("webhook_secret") is not None:
        bot.bot_webhook_secret = (data.get("webhook_secret") or "")[:64]
    if data.get("commands") is not None:
        commands = data.get("commands")
        if isinstance(commands, str):
            try:
                commands = json.loads(commands)
            except Exception:
                commands = []
        bot.bot_commands = json.dumps(commands[:20], ensure_ascii=False)
    if data.get("enabled") is not None:
        bot.bot_enabled = bool(data.get("enabled"))
    preset_avatar = data.get("preset_avatar")
    if preset_avatar and str(preset_avatar).isdigit() and 1 <= int(preset_avatar) <= 10:
        bot.set_preset_avatar(int(preset_avatar))
    db.session.commit()
    audit("bot_edit", "bot", bot.id, bot.username)

    if is_json:
        return jsonify({"success": True, "bot": bot_public(bot)})
    flash("Настройки бота сохранены", "success")
    return redirect(url_for("bot_manage", bot_id=bot.id))


@app.route("/bots/<int:bot_id>/token", methods=["POST"])
@login_required
def bot_rotate_token(bot_id):
    bot = User.query.get_or_404(bot_id)
    if not bot.is_bot or (bot.bot_owner_id != current_user.id and not current_user.is_admin):
        abort(403)
    token = generate_bot_token()
    bot.bot_token_hash = _hash_bot_token(token)
    db.session.commit()
    audit("bot_token_rotate", "bot", bot.id, bot.username)
    return jsonify({"success": True, "token": token})


@app.route("/bots/<int:bot_id>/delete", methods=["POST"])
@login_required
def bot_delete(bot_id):
    bot = User.query.get_or_404(bot_id)
    if not bot.is_bot or (bot.bot_owner_id != current_user.id and not current_user.is_admin):
        abort(403)
    username = bot.username
    Message.query.filter(or_(Message.sender_id == bot.id, Message.receiver_id == bot.id)).delete()
    BotUpdate.query.filter_by(bot_id=bot.id).delete()
    db.session.delete(bot)
    db.session.commit()
    audit("bot_delete", "bot", bot_id, username)
    flash(f"Бот @{username} удалён", "info")
    return redirect(url_for("bots_page"))


# ── Bot API ──────────────────────────────────────────────────────────────────

def _bot_api_error(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


@app.route("/api/bot/me")
def bot_api_me():
    bot = bot_auth_bot()
    if not bot:
        return _bot_api_error("Неверный токен бота", 401)
    return jsonify({"ok": True, "bot": bot_public(bot), "enabled": bool(bot.bot_enabled)})


@app.route("/api/bot/sendMessage", methods=["POST"])
def bot_api_send_message():
    bot = bot_auth_bot()
    if not bot:
        return _bot_api_error("Неверный токен бота", 401)
    if not bot.bot_enabled:
        return _bot_api_error("Бот отключён", 403)
    data = request.get_json(silent=True) or {}
    text = escape_html((data.get("text") or "").strip())[:4000]
    target = data.get("chat_id") or data.get("username")
    if not text or not target:
        return _bot_api_error("Нужны chat_id (или username) и text")
    if isinstance(target, str) and not str(target).isdigit():
        user = User.query.filter(func.lower(User.username) == str(target).lower().lstrip("@")).first()
    else:
        user = db.session.get(User, int(target))
    if not user or user.is_bot:
        return _bot_api_error("Получатель не найден", 404)
    if user.id != bot.bot_owner_id:
        talked = Message.query.filter_by(sender_id=user.id, receiver_id=bot.id).first()
        if not talked:
            return _bot_api_error("Пользователь ещё не писал боту", 403)
    msg = bot_reply(bot, user, text)
    return jsonify({"ok": True, "message_id": msg.id})


@app.route("/api/bot/setWebhook", methods=["POST"])
def bot_api_set_webhook():
    bot = bot_auth_bot()
    if not bot:
        return _bot_api_error("Неверный токен бота", 401)
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if url and not is_safe_webhook_url(url):
        return _bot_api_error("URL должен начинаться с http:// или https://")
    bot.bot_webhook_url = url[:300]
    if data.get("secret") is not None:
        bot.bot_webhook_secret = str(data.get("secret"))[:64]
    db.session.commit()
    return jsonify({"ok": True, "webhook": bot.bot_webhook_url})


@app.route("/api/bot/setCommands", methods=["POST"])
def bot_api_set_commands():
    bot = bot_auth_bot()
    if not bot:
        return _bot_api_error("Неверный токен бота", 401)
    data = request.get_json(silent=True) or {}
    commands = data.get("commands") or []
    if not isinstance(commands, list):
        return _bot_api_error("commands должен быть списком")
    bot.bot_commands = json.dumps(commands[:20], ensure_ascii=False)
    db.session.commit()
    return jsonify({"ok": True, "commands": commands[:20]})


@app.route("/api/bot/getUpdates")
def bot_api_get_updates():
    bot = bot_auth_bot()
    if not bot:
        return _bot_api_error("Неверный токен бота", 401)
    rows = (BotUpdate.query.filter_by(bot_id=bot.id, is_delivered=False)
            .order_by(BotUpdate.id.asc()).limit(100).all())
    updates = []
    for row in rows:
        try:
            updates.append({"update_id": row.id, "update": json.loads(row.payload)})
        except Exception:
            continue
        row.is_delivered = True
    db.session.commit()
    return jsonify({"ok": True, "updates": updates})


@app.route("/api/bots/<username>")
@login_required
def api_bot_public(username):
    bot = User.query.filter(func.lower(User.username) == username.lower(), User.is_bot == True).first()
    if not bot:
        abort(404)
    return jsonify(bot_public(bot))


# ──────────────────────────────────────────────────────────────────────────────
#  Notifications
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/notifications")
@login_required
def notifications():
    notifs = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc()).limit(
        50).all()
    Notification.query.filter_by(user_id=current_user.id, is_read=False).update({"is_read": True})
    db.session.commit()
    return render_template("notifications.html", notifs=notifs)


# ──────────────────────────────────────────────────────────────────────────────
#  Debug endpoint (only for admin)
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/debug/uploads")
@login_required
def debug_uploads():
    if not current_user.is_admin:
        abort(403)
    upload_folder = app.config['UPLOAD_FOLDER']
    result = {"upload_folder": upload_folder, "exists": os.path.exists(upload_folder), "is_render": is_render,
              "subfolders": {}}
    if os.path.exists(upload_folder):
        for subfolder in UPLOAD_SUBFOLDERS:
            path = os.path.join(upload_folder, subfolder)
            if os.path.exists(path):
                try:
                    files = os.listdir(path)[-20:]
                    result['subfolders'][subfolder] = {"path": path, "exists": True,
                                                       "writable": os.access(path, os.W_OK),
                                                       "file_count": len(os.listdir(path)), "recent_files": files}
                except Exception as e:
                    result['subfolders'][subfolder] = {"path": path, "exists": True, "error": str(e)}
            else:
                result['subfolders'][subfolder] = {"path": path, "exists": False}
    result['preset_stats'] = {
        'users_with_preset_avatar': User.query.filter(User.preset_avatar.isnot(None)).count(),
        'users_with_preset_cover': User.query.filter(User.preset_cover.isnot(None)).count(),
        'groups_with_preset_avatar': Group.query.filter(Group.preset_avatar.isnot(None)).count(),
        'channels_with_preset_avatar': Channel.query.filter(Channel.preset_avatar.isnot(None)).count()
    }
    return jsonify(result)


# ================================================================
# НАЧАЛО_ДОБАВЛЕНО_ШАРИНГ
# ================================================================

@app.route("/share/<int:post_id>")
@login_required
def share_post(post_id):
    post = Post.query.get_or_404(post_id)
    base_url = f"{request.scheme}://{request.host}"
    post_url = url_for('view_post', post_id=post.id, _external=True)
    text = f"Посмотрите пост от @{post.author.username}: {post.content[:100]}"
    share_links = {
        "telegram": f"https://t.me/share/url?url={post_url}&text={text}",
        "vkontakte": f"https://vk.com/share.php?url={post_url}&title={text}",
        "facebook": f"https://www.facebook.com/sharer/sharer.php?u={post_url}&quote={text}",
        "twitter": f"https://twitter.com/intent/tweet?url={post_url}&text={text}",
        "whatsapp": f"https://api.whatsapp.com/send?text={text}%20{post_url}",
        "reddit": f"https://www.reddit.com/submit?url={post_url}&title={text}"
    }
    return jsonify(share_links)


# ================================================================
# КОНЕЦ_ДОБАВЛЕНО_ШАРИНГ
# ================================================================


# ──────────────────────────────────────────────────────────────────────────────
#  Achievements Routes
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/achievements")
@login_required
def achievements():
    progress, new_types = evaluate_achievements(current_user)
    earned = (UserAchievement.query.filter_by(user_id=current_user.id)
              .order_by(UserAchievement.achieved_at.desc()).all())
    return render_template("achievements.html", achievements=earned, progress=progress,
                           new_achievements=new_types)


@app.route("/api/achievements/check")
@login_required
def achievements_check():
    _progress, new_types = evaluate_achievements(current_user)
    return jsonify({"new_achievements": new_types, "success": True})


def evaluate_achievements(user):
    """Считает прогресс и выдаёт новые достижения. Возвращает (progress, new_types)."""
    follower_count = user.follower_count
    post_count = user.post_count
    likes_received = sum(p.like_count for p in user.posts.limit(500).all())
    calls_count = Call.query.filter(
        or_(Call.caller_id == user.id, Call.callee_id == user.id),
        Call.status == 'completed'
    ).count()
    voice_count = VoiceMessage.query.filter_by(sender_id=user.id).count()
    leader_current = 0
    for group in Group.query.filter_by(owner_id=user.id).all():
        if group.member_count >= 500:
            leader_current = 1
            break

    progress = {
        "popular": {"current": follower_count, "required": 1000},
        "writer": {"current": post_count, "required": 100},
        "favorite": {"current": likes_received, "required": 1000},
        "leader": {"current": leader_current, "required": 1},
        "talker": {"current": calls_count, "required": 100},
        "voice": {"current": voice_count, "required": 50},
    }

    earned_types = {a.achievement_type for a in
                    UserAchievement.query.filter_by(user_id=user.id).all()}
    new_types = [name for name, p in progress.items()
                 if p["current"] >= p["required"] and name not in earned_types]
    if new_types:
        for name in new_types:
            db.session.add(UserAchievement(user_id=user.id, achievement_type=name))
        db.session.commit()
    return progress, new_types


# ──────────────────────────────────────────────────────────────────────────────
#  WebSocket Helper Functions
# ──────────────────────────────────────────────────────────────────────────────

def send_notification(user_id, notification_data):
    user_room = f"user_{user_id}"
    socketio.emit("new_notification", notification_data, room=user_room)


def send_group_update(group_id, update_data):
    group_room = f"group_{group_id}"
    socketio.emit("group_update", update_data, room=group_room)


def send_channel_update(channel_id, update_data):
    channel_room = f"channel_{channel_id}"
    socketio.emit("channel_update", update_data, room=channel_room)


# ──────────────────────────────────────────────────────────────────────────────
#  Socket.IO Events
# ──────────────────────────────────────────────────────────────────────────────

@socketio.on("connect")
def handle_connect():
    if current_user.is_authenticated:
        logger.info(f"User {mask_sensitive_data(str(current_user.id))} connected")
        user_room = f"user_{current_user.id}"
        join_room(user_room)


@socketio.on("disconnect")
def handle_disconnect():
    if current_user.is_authenticated:
        logger.info(f"User {mask_sensitive_data(str(current_user.id))} disconnected")
        current_user.is_online = False
        current_user.last_seen = datetime.utcnow()
        db.session.commit()


@socketio.on("join_chat")
def on_join(data):
    room = data.get("room")
    if not room or not current_user.is_authenticated:
        return
    # Разрешаем только свои комнаты: user_<id> и пары <id1>_<id2> с участием пользователя
    uid = str(current_user.id)
    allowed = room == f"user_{uid}" or (room.count("_") == 1 and uid in room.split("_"))
    if not allowed:
        logger.warning("Socket join_chat denied: user=%s room=%s", uid, room)
        return
    join_room(room)
    emit("status", {"msg": "joined"}, room=room)


@socketio.on("leave_chat")
def on_leave(data):
    room = data.get("room")
    if room:
        leave_room(room)


@socketio.on("typing")
def on_typing(data):
    room = data.get("room")
    user = data.get("user")
    if room and user:
        emit("typing", {"user": user}, room=room, include_self=False)


@socketio.on("join_group_room")
def on_join_group(data):
    group_id = data.get("group_id")
    if group_id and current_user.is_authenticated:
        group = Group.query.get(group_id)
        if group and group.members.filter(User.id == current_user.id).count() > 0:
            room = f"group_{group_id}"
            join_room(room)


@socketio.on("leave_group_room")
def on_leave_group(data):
    group_id = data.get("group_id")
    if group_id:
        room = f"group_{group_id}"
        leave_room(room)


@socketio.on("join_channel_room")
def on_join_channel(data):
    channel_id = data.get("channel_id")
    if channel_id and current_user.is_authenticated:
        channel = Channel.query.get(channel_id)
        if channel and channel.subscribers.filter(User.id == current_user.id).count() > 0:
            room = f"channel_{channel_id}"
            join_room(room)


@socketio.on("leave_channel_room")
def on_leave_channel(data):
    channel_id = data.get("channel_id")
    if channel_id:
        room = f"channel_{channel_id}"
        leave_room(room)


@socketio.on("join_user_room")
def on_join_user():
    if current_user.is_authenticated:
        user_room = f"user_{current_user.id}"
        join_room(user_room)


# ──────────────────────────────────────────────────────────────────────────────
#  WebRTC Signaling
# ──────────────────────────────────────────────────────────────────────────────

@socketio.on("webrtc_offer")
def on_webrtc_offer(data):
    room = data.get("room")
    if room:
        emit("webrtc_offer", {"offer": data.get("offer"), "from": current_user.id}, room=room, include_self=False)


@socketio.on("webrtc_answer")
def on_webrtc_answer(data):
    room = data.get("room")
    if room:
        emit("webrtc_answer", {"answer": data.get("answer"), "from": current_user.id}, room=room, include_self=False)


@socketio.on("webrtc_ice_candidate")
def on_webrtc_ice_candidate(data):
    room = data.get("room")
    if room and current_user.is_authenticated:
        emit("webrtc_ice_candidate", {"candidate": data.get("candidate"), "from": current_user.id}, room=room,
             include_self=False)


@socketio.on("call_signal")
def on_call_signal(data):
    """Пересылка SDP/ICE между участниками звонка (работает с любой страницы)."""
    if not current_user.is_authenticated:
        return
    try:
        call_id = int(data.get("call_id"))
    except (TypeError, ValueError):
        return
    call = db.session.get(Call, call_id)
    if not call or current_user.id not in (call.caller_id, call.callee_id):
        return
    target_id = call.callee_id if current_user.id == call.caller_id else call.caller_id
    socketio.emit("call_signal", {
        "call_id": call.id,
        "from": current_user.id,
        "payload": data.get("payload"),
    }, room=f"user_{target_id}")


def cleanup_stale_calls():
    """Помечает зависшие звонки (ringing > 45 c) как пропущенные."""
    threshold = datetime.utcnow() - timedelta(seconds=45)
    stale = Call.query.filter(Call.status == 'ringing', Call.started_at <= threshold).all()
    for call in stale:
        call.status = 'missed'
        call.ended_at = datetime.utcnow()
        existing = Notification.query.filter_by(
            user_id=call.callee_id, type='missed_call', call_id=call.id).first()
        if not existing:
            db.session.add(Notification(
                user_id=call.callee_id, from_user_id=call.caller_id, type='missed_call',
                call_id=call.id, text='Пропущенный звонок'))
    if stale:
        db.session.commit()
        logger.info("Помечено пропущенных звонков: %s", len(stale))


# ──────────────────────────────────────────────────────────────────────────────
#  Background Tasks
# ──────────────────────────────────────────────────────────────────────────────

def start_background_tasks():
    import threading

    def cleanup_task():
        while True:
            time.sleep(600)
            with app.app_context():
                try:
                    cleanup_expired_posts()
                    cleanup_stale_calls()
                    cleanup_old_data()
                except Exception as exc:  # pragma: no cover
                    db.session.rollback()
                    logger.warning("Фоновая очистка: %s", exc)

    thread = threading.Thread(target=cleanup_task, daemon=True)
    thread.start()
    logger.info("Background cleanup task started")


# ──────────────────────────────────────────────────────────────────────────────
#  Error Handlers
# ──────────────────────────────────────────────────────────────────────────────

@app.errorhandler(400)
def bad_request(e):
    description = getattr(e, 'description', None) or "Некорректный запрос."
    if 'csrf' in str(description).lower():
        description = ("Сессия устарела или форма отправлена без CSRF-токена. "
                       "Обновите страницу и попробуйте снова.")
    return render_template("error.html", code=400, msg=description), 400


@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, msg="Page not found."), 404


@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, msg="Access forbidden."), 403


@app.errorhandler(429)
def too_many(e):
    return render_template("error.html", code=429, msg="Too many requests. Please slow down."), 429


@app.errorhandler(413)
def too_large(e):
    return render_template("error.html", code=413, msg="File too large. Maximum upload size is 100 MB."), 413


@app.errorhandler(500)
def server_error(e):
    logger.exception("Server error: %s", e)
    try:
        db.session.rollback()
    except Exception:
        pass
    return render_template("error.html", code=500, msg="Internal server error."), 500


# ──────────────────────────────────────────────────────────────────────────────
#  Static / Uploads
# ──────────────────────────────────────────────────────────────────────────────

@app.route("/static/uploads/<path:filename>")
def uploaded_file(filename):
    """Отдача загруженных файлов (включая подпапки avatars/, chat_images/ и т.д.)."""
    try:
        file_path = safe_path_join(app.config["UPLOAD_FOLDER"], *filename.split('/'))
    except ValueError:
        abort(404)
    if not os.path.exists(file_path):
        abort(404)
    return send_from_directory(os.path.dirname(file_path), os.path.basename(file_path))


@app.route("/uploads/<path:subfolder>/<path:filename>")
def serve_upload(subfolder, filename):
    if subfolder not in UPLOAD_SUBFOLDERS:
        abort(404)
    safe_filename = os.path.basename(filename)
    safe_subfolder = os.path.basename(subfolder)
    if safe_subfolder not in UPLOAD_SUBFOLDERS:
        abort(404)
    try:
        file_path = safe_path_join(app.config['UPLOAD_FOLDER'], safe_subfolder, safe_filename)
    except ValueError:
        abort(404)
    if not os.path.exists(file_path):
        abort(404)
    return send_from_directory(os.path.join(app.config['UPLOAD_FOLDER'], safe_subfolder), safe_filename)


# ──────────────────────────────────────────────────────────────────────────────
#  Create Admin User & Initialization
# ──────────────────────────────────────────────────────────────────────────────

def create_admin_user():
    """Создаёт администратора при первом запуске.

    Пароль берётся из ADMIN_PASSWORD. Если переменная не задана, генерируется
    случайный пароль и сохраняется в instance/admin_password.txt (права 600),
    чтобы его не приходилось искать в логах.
    """
    try:
        admin = User.query.filter_by(username='admin').first()
        if admin:
            logger.info("Администратор уже существует")
            return
        admin_password = os.environ.get('ADMIN_PASSWORD', '').strip()
        generated = False
        if not admin_password:
            admin_password = secrets.token_urlsafe(12)
            generated = True
        admin = User(username='admin', email='admin@kildear.com', display_name='Administrator',
                     is_admin=True, is_verified=True, preset_avatar=1, email_verified=True)
        admin.set_password(admin_password)
        db.session.add(admin)
        db.session.commit()
        if generated:
            creds_path = os.path.join(instance_dir, 'admin_password.txt')
            try:
                with open(creds_path, 'w', encoding='utf-8') as fh:
                    fh.write(f"username: admin\npassword: {admin_password}\n")
                try:
                    os.chmod(creds_path, 0o600)
                except OSError:
                    pass
                logger.warning("Создан администратор admin. Пароль сохранён в %s", creds_path)
            except OSError:
                logger.warning("Создан администратор admin, пароль: %s (смените его!)", admin_password)
        else:
            logger.info("Создан администратор admin с паролем из ADMIN_PASSWORD")
    except Exception as e:
        logger.error(f"Ошибка при создании администратора: {e}")
        db.session.rollback()


@app.route('/create-new-admin')
def create_new_admin():
    """Отключено: раньше по фиксированному секрету создавался админ с известным паролем."""
    abort(404)


def unescape_legacy_content():
    """Одноразово раскодирует текст, сохранённый старыми версиями через escape_html.

    Раньше HTML-сущности писались в БД, из-за чего в интерфейсе было видно
    «&lt;» вместо «<». Новые записи хранятся как есть, старые — чиним здесь.
    """
    marker = os.path.join(instance_dir, '.content_unescaped')
    if os.path.exists(marker):
        return
    targets = {
        'post': ['content'],
        'comment': ['content'],
        'message': ['content'],
        'group_post': ['content'],
        'channel_post': ['content'],
        'user': ['display_name', 'bio', 'website', 'location'],
        'group': ['name', 'description'],
        'channel': ['name', 'description'],
        'notification': ['text'],
        'report': ['description'],
        'info_banner': ['title', 'content'],
        'admin_application': ['contacts', 'about', 'experience'],
        'verification_request': ['reason'],
        'spam_pattern': ['pattern'],
    }
    replacements = [
        ('&amp;', '&'), ('&lt;', '<'), ('&gt;', '>'),
        ('&quot;', '"'), ('&#39;', "'"), ('&#x27;', "'"),
    ]
    try:
        inspector = db.inspect(db.engine)
        existing = set(inspector.get_table_names())
        for table, columns in targets.items():
            if table not in existing:
                continue
            for column in columns:
                expr = f'"{column}"' if table == 'user' else column
                # Два прохода — на случай двойного экранирования (&amp;lt;)
                for _round in range(2):
                    for old, new in replacements:
                        db.session.execute(
                            text(f'UPDATE "{table}" SET {expr} = REPLACE({expr}, :old, :new)'),
                            {"old": old, "new": new},
                        )
        db.session.commit()
        with open(marker, 'w', encoding='utf-8') as fh:
            fh.write(datetime.utcnow().isoformat())
    except Exception as exc:
        db.session.rollback()
        logger.warning("Не удалось раскодировать старый текст: %s", exc)


def run_migrations():
    try:
        inspector = db.inspect(db.engine)
        tables = inspector.get_table_names()

        if 'message' in tables:
            columns = [col['name'] for col in inspector.get_columns('message')]
            if 'is_edited' not in columns:
                if is_render:
                    db.session.execute(text('ALTER TABLE message ADD COLUMN is_edited BOOLEAN DEFAULT FALSE'))
                    db.session.execute(text('ALTER TABLE message ADD COLUMN edit_count INTEGER DEFAULT 0'))
                    db.session.execute(text('ALTER TABLE message ADD COLUMN updated_at TIMESTAMP'))
                else:
                    db.session.execute(text('ALTER TABLE message ADD COLUMN is_edited BOOLEAN DEFAULT 0'))
                    db.session.execute(text('ALTER TABLE message ADD COLUMN edit_count INTEGER DEFAULT 0'))
                    db.session.execute(text('ALTER TABLE message ADD COLUMN updated_at TIMESTAMP'))
                logger.info("➕ Добавлены колонки is_edited, edit_count, updated_at в message")

        if 'ip_ban' in tables:
            columns = [col['name'] for col in inspector.get_columns('ip_ban')]
            if 'is_active' not in columns:
                db.session.execute(text('ALTER TABLE ip_ban ADD COLUMN is_active BOOLEAN DEFAULT 1'))
                logger.info("➕ Добавлена колонка is_active в ip_ban")

        if 'message' in tables:
            columns = [col['name'] for col in inspector.get_columns('message')]
            if 'encrypted_key' not in columns:
                if is_render:
                    db.session.execute(text('ALTER TABLE message ADD COLUMN encrypted_key TEXT'))
                    db.session.execute(text('ALTER TABLE message ADD COLUMN iv VARCHAR(44)'))
                    db.session.execute(text('ALTER TABLE message ADD COLUMN is_encrypted BOOLEAN DEFAULT FALSE'))
                else:
                    db.session.execute(text('ALTER TABLE message ADD COLUMN encrypted_key TEXT'))
                    db.session.execute(text('ALTER TABLE message ADD COLUMN iv VARCHAR(44)'))
                    db.session.execute(text('ALTER TABLE message ADD COLUMN is_encrypted BOOLEAN DEFAULT 0'))
                logger.info("➕ Добавлены колонки encrypted_key, iv, is_encrypted в message")

        if 'user' in tables:
            columns = [col['name'] for col in inspector.get_columns('user')]
            if 'public_key' not in columns:
                if is_render:
                    db.session.execute(text('ALTER TABLE "user" ADD COLUMN public_key TEXT'))
                    db.session.execute(text('ALTER TABLE "user" ADD COLUMN encrypted_private_key TEXT'))
                else:
                    db.session.execute(text('ALTER TABLE user ADD COLUMN public_key TEXT'))
                    db.session.execute(text('ALTER TABLE user ADD COLUMN encrypted_private_key TEXT'))
                logger.info("➕ Добавлены колонки public_key, encrypted_private_key в user")
            # Роли куратора и разработчика
            for column in ('is_curator', 'is_developer'):
                if column not in columns:
                    default = 'FALSE' if is_render else '0'
                    db.session.execute(text(f'ALTER TABLE user ADD COLUMN {column} BOOLEAN DEFAULT {default}'))
                    logger.info("➕ Добавлена колонка %s в user", column)

        if 'post' in tables:
            columns = [col['name'] for col in inspector.get_columns('post')]
            if 'is_edited' not in columns:
                default = 'FALSE' if is_render else '0'
                db.session.execute(text(f'ALTER TABLE post ADD COLUMN is_edited BOOLEAN DEFAULT {default}'))
                logger.info("➕ Добавлена колонка is_edited в post")

        db.session.commit()
        logger.info("🎉 Миграция базы данных завершена успешно!")
        ensure_missing_columns()
    except Exception as e:
        logger.error(f"❌ Ошибка при миграции: {e}")
        db.session.rollback()


def ensure_missing_columns():
    """Добавляет колонки, которых не хватает в существующей БД (эволюция моделей)."""
    from sqlalchemy import inspect as sa_inspect
    inspector = sa_inspect(db.engine)
    existing_tables = set(inspector.get_table_names())
    dialect = db.engine.dialect
    added = 0
    for table in db.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        have = {col['name'] for col in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in have or column.primary_key:
                continue
            try:
                col_type = column.type.compile(dialect=dialect)
                db.session.execute(text(
                    f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {col_type}'))
                db.session.commit()
                added += 1
                logger.info("➕ Добавлена колонка %s.%s", table.name, column.name)
            except Exception as exc:
                db.session.rollback()
                logger.warning("Не удалось добавить %s.%s: %s", table.name, column.name, exc)
    if added:
        logger.info("Добавлено колонок: %s", added)


def init_app():
    with app.app_context():
        try:
            db.create_all()
            logger.info("✅ Базовые таблицы созданы")
            run_migrations()
            ensure_indexes()
            try:
                kildear_pro.pro_init()
            except Exception as pro_exc:  # pragma: no cover
                logger.warning("Kildear PRO init: %s", pro_exc)
            clear_missing_media_refs()
            unescape_legacy_content()
            ensure_upload_folders()
            test_file = os.path.join(app.config['UPLOAD_FOLDER'], 'test.txt')
            try:
                with open(test_file, 'w') as f:
                    f.write('test')
                os.remove(test_file)
                logger.info("✅ Временная папка доступна для записи")
            except Exception as e:
                logger.warning(f"⚠️ Временная папка может быть недоступна: {e}")

            if SpamPattern.query.count() == 0:
                default_patterns = [
                    "купить подписчиков", "накрутка", "бесплатный даром", "заработок в интернете",
                    "ссылка на мошеннический сайт", "viagra", "казино", "бинарные опционы"
                ]
                for p in default_patterns:
                    db.session.add(SpamPattern(pattern=p, is_regex=False))
                db.session.commit()
                logger.info("✅ Добавлены базовые спам-паттерны")

            create_admin_user()
            start_background_tasks()
            logger.info("🎉 Инициализация приложения завершена!")
        except Exception as e:
            logger.error(f"❌ Ошибка при инициализации: {e}")


# ============================================================
# Служебные эндпоинты разбана удалены из веб-доступа.
# Разбан/выдача прав выполняется только через CLI: flask unban
# ============================================================


@app.cli.command("unban")
def unban_command():
    """Flask CLI команда: flask unban"""
    import click
    username = click.prompt("Введите username для разбана", type=str)

    with app.app_context():
        user = User.query.filter_by(username=username).first()
        if user:
            user.is_banned = False
            user.is_admin = True
            db.session.commit()
            click.echo(f"✅ Пользователь {username} разбанен!")
        else:
            click.echo(f"❌ Пользователь {username} не найден!")


@app.cli.command("set-admin-password")
def set_admin_password_command():
    """Flask CLI: flask set-admin-password — сбросить пароль администратора."""
    import click
    username = click.prompt("Логин администратора", default="admin", type=str)
    password = click.prompt("Новый пароль (мин. 8 символов)", hide_input=True, confirmation_prompt=True)
    if not safe_validate_password(password):
        raise click.ClickException("Пароль слишком короткий")
    with app.app_context():
        user = User.query.filter_by(username=username).first()
        if not user:
            raise click.ClickException(f"Пользователь {username} не найден")
        user.set_password(password)
        user.is_admin = True
        user.is_banned = False
        db.session.commit()
    click.echo(f"Пароль пользователя {username} обновлён.")


# ──────────────────────────────────────────────────────────────────────────────
#  Kildear PRO: CLI-команды для владельца сервера
# ──────────────────────────────────────────────────────────────────────────────

@app.cli.command("make-creator")
def make_creator_command():
    """Назначает аккаунт Создателем (высшая роль, доступ к хранилищу ключей)."""
    import click
    username = click.prompt("Логин пользователя", type=str)
    with app.app_context():
        user = User.query.filter_by(username=username).first()
        if not user:
            raise click.ClickException(f"Пользователь {username} не найден")
        user.is_creator = True
        user.is_admin = True
        user.is_developer = True
        user.is_banned = False
        user.is_frozen = False
        user.is_deleted = False
        db.session.commit()
    click.echo(f"✅ {username} теперь Создатель (creator). Войдите заново.")
    click.echo("   Совет: включите 2FA — доступ к ключам требует подтверждения.")


@app.cli.command("freeze")
def freeze_command():
    """Заморозка аккаунта из консоли: flask freeze"""
    import click
    username = click.prompt("Логин пользователя", type=str)
    reason = click.prompt("Причина", type=str, default="Нарушение правил")
    with app.app_context():
        user = User.query.filter_by(username=username).first()
        if not user:
            raise click.ClickException(f"Пользователь {username} не найден")
        user.is_frozen = True
        user.frozen_reason = reason[:300]
        user.frozen_at = datetime.utcnow()
        db.session.commit()
    click.echo(f"🧊 {username} заморожен. Апелляция: /appeals")


@app.cli.command("mail-test")
def mail_test_command():
    """Проверка SMTP: flask mail-test you@example.com"""
    import click
    import kildear_mail as mailer
    recipient = click.prompt("Кому отправить тестовое письмо", type=str)
    with app.app_context():
        if not mailer.smtp_configured():
            click.echo("⚠️  SMTP не настроен (MAIL_SERVER пуст).")
            click.echo("   Письмо будет сохранено в instance/outbox.")
        ok = mailer.send(
            recipient,
            "Kildear: проверка почты",
            "<p>Если вы видите это письмо — SMTP настроен правильно.</p>",
            "Если вы видите это письмо — SMTP настроен правильно.",
            sync=True,
        )
    if ok:
        click.echo("✅ Письмо отправлено (или сохранено в outbox).")
    else:
        click.echo("❌ Не удалось отправить письмо. Проверьте MAIL_* в .env")
        raise SystemExit(1)


# ──────────────────────────────────────────────────────────────────────────────
#  Kildear PRO: подключаем расширение (безопасность, право, создатель, боты)
# ──────────────────────────────────────────────────────────────────────────────

import kildear_pro  # noqa: E402

kildear_pro.install(globals())


# ──────────────────────────────────────────────────────────────────────────────
#  Main Entry Point
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    init_app()
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "0") in ("1", "true", "yes") and not is_production
    db_kind = "SQLite" if SQLALCHEMY_DATABASE_URI.startswith("sqlite") else "PostgreSQL"
    print("=" * 68)
    print("  Kildear Social Network")
    print("=" * 68)
    print(f"  URL:        http://127.0.0.1:{port}")
    print(f"  База:       {db_kind}")
    print(f"  Режим:      {'production' if is_production else 'development'}")
    print(f"  Debug:      {'вкл' if debug else 'выкл'}")
    print(f"  Админ:      admin (пароль — ADMIN_PASSWORD или instance/admin_password.txt)")
    print("=" * 68)
    print("  Остановка: Ctrl+C")
    print("=" * 68 + "\n")
    socketio.run(app, host="0.0.0.0", port=port, debug=debug, use_reloader=debug,
                 allow_unsafe_werkzeug=True)

