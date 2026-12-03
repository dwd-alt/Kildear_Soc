"""Kildear Mail — отправка писем через SMTP с безопасным fallback в файл.

Зачем свой модуль: проект не должен тянуть Flask-Mail ради двух писем, а в
разработке SMTP обычно не настроен. Поэтому:

* если задан ``MAIL_SERVER`` — письмо уходит через SMTP (TLS/SSL, логин);
* если нет — письмо складывается в ``instance/outbox/*.eml`` и пишется в лог,
  а ссылка подтверждения показывается в интерфейсе (только вне production).

Отправка асинхронная: очередь + фоновый поток, чтобы регистрация не ждала SMTP.
Для тестов: ``MAIL_SYNC=1`` и ``flush()``.
"""

from __future__ import annotations

import logging
import os
import queue
import re
import smtplib
import ssl
import threading
import time
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_QUEUE: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=500)
_WORKER: Optional[threading.Thread] = None
_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {
    "instance_dir": None,
    "production": False,
    "last_error": "",
    "sent": 0,
    "failed": 0,
    "last_link": "",
}
_OVERRIDES: Dict[str, str] = {}


def set_overrides(values: Optional[Dict[str, Any]]) -> None:
    """Настройки SMTP из БД имеют приоритет над переменными окружения."""
    global _OVERRIDES
    clean: Dict[str, str] = {}
    for key, value in (values or {}).items():
        if key and value not in (None, ""):
            clean[str(key)] = str(value)
    _OVERRIDES = clean


def get_overrides() -> Dict[str, str]:
    return dict(_OVERRIDES)


def configure(instance_dir: str, production: bool, app_logger: Optional[logging.Logger] = None) -> None:
    _STATE["instance_dir"] = instance_dir
    _STATE["production"] = bool(production)
    if app_logger is not None:
        globals()["logger"] = app_logger


def _env(name: str, default: str = "") -> str:
    if name in _OVERRIDES and _OVERRIDES[name] != "":
        return _OVERRIDES[name].strip()
    return (os.environ.get(name) or default).strip()


def smtp_configured() -> bool:
    if not _env("MAIL_SERVER") or not _env("MAIL_DEFAULT_SENDER"):
        return False
    # Если указан логин, без пароля вход в SMTP невозможен
    if _env("MAIL_USERNAME") and not _env("MAIL_PASSWORD"):
        return False
    return True


def _sender() -> str:
    return _env("MAIL_DEFAULT_SENDER", "Kildear <no-reply@kildear.local>")


def _outbox_dir() -> str:
    base = _STATE.get("instance_dir") or os.path.join(os.getcwd(), "instance")
    path = os.path.join(base, "outbox")
    os.makedirs(path, exist_ok=True)
    return path


def _clean_header(value: str, limit: int = 300) -> str:
    value = re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()
    return value[:limit]


def _html_to_text(html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?</\1>", "", html or "")
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p>", "\n\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def build_message(to: str, subject: str, html: str, text: Optional[str] = None,
                  meta: Optional[Dict[str, Any]] = None) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = _clean_header(subject, 200)
    msg["From"] = _sender()
    msg["To"] = _clean_header(to, 120)
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain="kildear.local")
    msg["X-Kildear-Kind"] = _clean_header(str((meta or {}).get("kind", "system")), 40)
    body_text = text if text else _html_to_text(html)
    msg.set_content(body_text or " ")
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


def _write_outbox(msg: EmailMessage, meta: Optional[Dict[str, Any]]) -> str:
    stamp = datetime.utcnow().strftime("%Y%m%d-%H%M%S-%f")
    safe_to = re.sub(r"[^a-zA-Z0-9_.@-]", "_", str(msg["To"] or "unknown"))[:80]
    path = os.path.join(_outbox_dir(), f"{stamp}-{safe_to}.eml")
    with open(path, "wb") as fh:
        fh.write(msg.as_bytes())
    try:
        files = sorted(
            (os.path.join(_outbox_dir(), name) for name in os.listdir(_outbox_dir())),
            key=os.path.getmtime,
        )
        for old in files[:-200]:
            os.remove(old)
    except OSError:
        pass
    if meta and meta.get("link"):
        _STATE["last_link"] = str(meta["link"])
    return path


def _deliver(payload: Dict[str, Any]) -> bool:
    msg: EmailMessage = payload["message"]
    meta = payload.get("meta") or {}
    configured = smtp_configured()
    if configured:
        try:
            host = _env("MAIL_SERVER")
            port = int(_env("MAIL_PORT", "587") or 587)
            timeout = int(_env("MAIL_TIMEOUT", "15") or 15)
            use_ssl = _env("MAIL_USE_SSL", "0") in ("1", "true", "yes")
            use_tls = _env("MAIL_USE_TLS", "1") in ("1", "true", "yes")
            context = ssl.create_default_context()
            if use_ssl:
                server: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
            else:
                server = smtplib.SMTP(host, port, timeout=timeout)
            with server:
                server.ehlo()
                if use_tls and not use_ssl:
                    server.starttls(context=context)
                    server.ehlo()
                username = _env("MAIL_USERNAME")
                if username:
                    server.login(username, _env("MAIL_PASSWORD"))
                server.send_message(msg)
            _STATE["sent"] += 1
            _STATE["last_error"] = ""
            logger.info("mail: отправлено %s (%s)", msg["To"], msg["Subject"])
            if _env("MAIL_KEEP_COPY", "0") in ("1", "true", "yes"):
                _write_outbox(msg, meta)
            return True
        except Exception as exc:
            _STATE["failed"] += 1
            _STATE["last_error"] = str(exc)[:300]
            logger.error("mail: SMTP ошибка (%s), сохраняю в outbox", exc)
            _write_outbox(msg, meta)
            return False
    # SMTP не настроен — режим разработки
    _write_outbox(msg, meta)
    logger.warning("mail: SMTP не настроен, письмо для %s сохранено в instance/outbox", msg["To"])
    return True


def _worker_loop() -> None:
    while True:
        payload = _QUEUE.get()
        try:
            _deliver(payload)
        except Exception as exc:  # pragma: no cover
            logger.error("mail worker: %s", exc)
        finally:
            _QUEUE.task_done()


def _ensure_worker() -> None:
    global _WORKER
    if _WORKER and _WORKER.is_alive():
        return
    with _LOCK:
        if _WORKER and _WORKER.is_alive():
            return
        _WORKER = threading.Thread(target=_worker_loop, name="kildear-mail", daemon=True)
        _WORKER.start()


def send(to: str, subject: str, html: str, text: Optional[str] = None,
         meta: Optional[Dict[str, Any]] = None, sync: Optional[bool] = None) -> bool:
    """Ставит письмо в очередь. Возвращает False только при явной ошибке."""
    if not to or "@" not in to:
        return False
    msg = build_message(to, subject, html, text, meta)
    payload = {"message": msg, "meta": meta or {}}
    if sync is None:
        sync = _env("MAIL_SYNC", "0") in ("1", "true", "yes")
    if sync:
        return _deliver(payload)
    _ensure_worker()
    try:
        _QUEUE.put_nowait(payload)
        return True
    except queue.Full:
        logger.error("mail: очередь переполнена, письмо для %s отброшено", to)
        return False


def flush(timeout: float = 5.0) -> bool:
    """Ждёт, пока очередь опустеет (для тестов)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _QUEUE.unfinished_tasks == 0:
            return True
        time.sleep(0.02)
    return _QUEUE.unfinished_tasks == 0


def stats() -> Dict[str, Any]:
    return {
        "smtp_configured": smtp_configured(),
        "sent": _STATE["sent"],
        "failed": _STATE["failed"],
        "queued": _QUEUE.qsize(),
        "last_error": _STATE["last_error"],
        "outbox": _outbox_dir() if _STATE.get("instance_dir") else "",
        "server": _env("MAIL_SERVER"),
        "port": _env("MAIL_PORT", "587"),
        "username": _env("MAIL_USERNAME"),
        "sender": _sender(),
        "use_ssl": _env("MAIL_USE_SSL", "0") in ("1", "true", "yes"),
        "use_tls": _env("MAIL_USE_TLS", "1") in ("1", "true", "yes"),
        "overrides": bool(_OVERRIDES),
    }


def _part_text(part) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, "ignore")
    except (LookupError, UnicodeDecodeError):
        return payload.decode("utf-8", "ignore")


def _decode_header(value: str) -> str:
    """Разворачивает RFC 2047 (=?utf-8?b?...?=) в читаемый текст."""
    try:
        from email.header import decode_header, make_header
        return str(make_header(decode_header(str(value or ""))))
    except Exception:
        return str(value or "")


def recent_outbox(limit: int = 10) -> List[Dict[str, Any]]:
    """Последние письма из outbox (для тестов и отладки)."""
    directory = _outbox_dir()
    try:
        names = sorted(os.listdir(directory), reverse=True)[:limit]
    except OSError:
        return []
    result = []
    for name in names:
        path = os.path.join(directory, name)
        try:
            with open(path, "rb") as fh:
                raw = fh.read(300_000)
            msg = __import__("email").message_from_bytes(raw)
            body = ""
            if msg.is_multipart():
                for part in msg.walk():
                    if part.get_content_type() == "text/plain":
                        body = _part_text(part)
                        break
            else:
                body = _part_text(msg)
            result.append({
                "file": name,
                "to": _decode_header(msg["To"]),
                "subject": _decode_header(msg["Subject"]),
                "body": body,
            })
        except Exception as exc:  # pragma: no cover
            logger.debug("recent_outbox: %s (%s)", exc, name)
            continue
    return result
