"""Тест подтверждения e-mail: регистрация, письмо, ссылка, повтор, смена адреса.

Запуск:
    python tools/email_test.py
Использует отдельную БД instance/email_test.db и outbox в instance/outbox.
"""
import os
import re
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
DB_PATH = os.path.join(ROOT, "instance", "email_test.db")
os.environ["DATABASE_URL"] = "sqlite:///" + DB_PATH.replace("\\", "/")
os.environ.setdefault("SECRET_KEY", "email-test-secret-0123456789abcdef")
os.environ["MAIL_SYNC"] = "1"
os.environ["MAIL_SERVER"] = ""
os.environ["ADMIN_PASSWORD"] = "AdminPass123!"

import app as A  # noqa: E402
import kildear_pro as P  # noqa: E402
import kildear_mail as MAIL  # noqa: E402

A.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, RATELIMIT_ENABLED=False)

FAILS = []
CHECKS = 0


def check(condition, label, detail=""):
    global CHECKS
    CHECKS += 1
    if not condition:
        FAILS.append((label, detail))


def expect(client, method, path, want=(200,), label=None, **kwargs):
    global CHECKS
    CHECKS += 1
    label = label or path
    try:
        response = getattr(client, method)(path, **kwargs)
    except Exception:
        FAILS.append((label, traceback.format_exc()[-500:]))
        return None
    if response.status_code not in want:
        FAILS.append((label, f"{response.status_code}: {response.get_data(as_text=True)[:200]}"))
    return response


def token_from_last_mail():
    MAIL.flush(10)
    for message in MAIL.recent_outbox(20):
        match = re.search(r"/verify-email/([A-Za-z0-9_\-]{20,})", message["body"])
        if match:
            return match.group(1), message
    return "", {}


def main():
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    # чистим outbox, чтобы не поймать старое письмо
    outbox = os.path.join(ROOT, "instance", "outbox")
    if os.path.isdir(outbox):
        for name in os.listdir(outbox):
            try:
                os.remove(os.path.join(outbox, name))
            except OSError:
                pass

    A.init_app()

    with A.app.app_context():
        A.db.create_all()
        A.run_migrations()
        A.ensure_missing_columns()
        P.pro_init()
        creator = A.User(username="mail_admin", email="mail_admin@example.com",
                         display_name="Mail Admin", is_admin=True, is_developer=True,
                         is_creator=True, email_verified=True)
        creator.set_password("Password123")
        verified = A.User(username="mail_verified", email="verified@example.com",
                          display_name="Verified", email_verified=True)
        verified.set_password("Password123")
        unverified = A.User(username="mail_unverified", email="unverified@example.com",
                            display_name="Unverified", email_verified=False)
        unverified.set_password("Password123")
        A.db.session.add_all([creator, verified, unverified])
        A.db.session.commit()
        unverified_id = unverified.id

    check(P.verification_required() is True, "verification_required в dev без SMTP")
    check(MAIL.smtp_configured() is False, "smtp_configured = False")

    # ── Регистрация ───────────────────────────────────────────────────────
    client = A.app.test_client()
    client.get("/register")
    response = expect(client, "post", "/register", want=(302,), data={
        "username": "mail_new", "email": "new_user@example.com",
        "password": "StrongPass123!", "confirm": "StrongPass123!",
        "agree_legal": "1", "age_confirm": "1",
    })
    if response is not None:
        location = response.headers.get("Location", "")
        check("/verify-email/sent" in location, "редирект на /verify-email/sent", location)
    with A.app.app_context():
        created = A.User.query.filter_by(username="mail_new").first()
        check(created is not None, "пользователь создан")
        check(created is not None and created.email_verified is False,
              "новый пользователь не подтверждён")
        created_id = created.id if created else None
    with client.session_transaction() as sess:
        check("user_id" not in sess or not sess.get("_user_id"),
              "после регистрации нет автологина")

    token, message = token_from_last_mail()
    check(bool(token), "письмо содержит ссылку подтверждения")
    check("Подтвердите e-mail" in (message.get("subject") or ""),
          "тема письма корректна", message.get("subject"))
    check("new_user@example.com" in (message.get("to") or ""),
          "письмо адресовано регистранту", message.get("to"))

    # ── Подтверждение по ссылке ───────────────────────────────────────────
    verify_client = A.app.test_client()
    verified_response = expect(verify_client, "get", f"/verify-email/{token}", want=(302,))
    with A.app.app_context():
        user = A.db.session.get(A.User, created_id)
        check(user.email_verified is True, "e-mail подтверждён после перехода")
        check(user.email_verified_at is not None, "дата подтверждения записана")

    # повторное использование ссылки
    reuse = expect(A.app.test_client(), "get", f"/verify-email/{token}", want=(400,))
    if reuse is not None:
        check("уже использована" in reuse.get_data(as_text=True).lower()
              or "использована" in reuse.get_data(as_text=True), "повторная ссылка отклонена")

    # ── Вход без подтверждения ────────────────────────────────────────────
    login_client = A.app.test_client()
    login_response = expect(login_client, "post", "/login", want=(302,), data={
        "identifier": "unverified@example.com", "password": "Password123",
    })
    if login_response is not None:
        check("/verify-email/sent" in login_response.headers.get("Location", ""),
              "вход без подтверждения перенаправляет на проверку")

    # подтверждённый пользователь входит
    ok_client = A.app.test_client()
    ok_login = expect(ok_client, "post", "/login", want=(302,), data={
        "identifier": "verified@example.com", "password": "Password123",
    })
    if ok_login is not None:
        check("/login" not in ok_login.headers.get("Location", ""),
              "подтверждённый пользователь входит")

    # ── Повторная отправка ────────────────────────────────────────────────
    unknown = expect(A.app.test_client(), "post", "/verify-email/resend", want=(302,), data={
        "email": "nobody@example.com",
    })
    if unknown is not None:
        check("verify-email/sent" in unknown.headers.get("Location", ""),
              "неизвестный адрес не раскрывается")
    before = len(MAIL.recent_outbox(50))
    expect(A.app.test_client(), "post", "/verify-email/resend", want=(302,), data={
        "email": "unverified@example.com",
    })
    MAIL.flush(5)
    after = len(MAIL.recent_outbox(50))
    check(after > before, "повторное письмо отправлено", f"{before} -> {after}")

    # ── Смена e-mail без входа (по паролю) ────────────────────────────────
    change = expect(A.app.test_client(), "post", "/verify-email/resend", want=(302,), data={
        "email": "unverified@example.com",
        "new_email": "changed@example.com",
        "password": "Password123",
    })
    with A.app.app_context():
        user = A.db.session.get(A.User, unverified_id)
        check(user.email == "changed@example.com", "адрес изменён", user.email)
        check(user.email_verified is False, "после смены адрес не подтверждён")
    new_token, _ = token_from_last_mail()
    check(bool(new_token), "новое письмо на новый адрес")
    expect(A.app.test_client(), "get", f"/verify-email/{new_token}", want=(302,))

    # ── Настройки: смена адреса из аккаунта ───────────────────────────────
    settings_client = A.app.test_client()
    login_resp = expect(settings_client, "post", "/login", want=(302,), data={
        "identifier": "verified@example.com", "password": "Password123",
    })
    page = expect(settings_client, "get", "/settings/email")
    if page is not None:
        body = page.get_data(as_text=True)
        check("подтверждён" in body, "страница показывает статус")

    settings_change = expect(settings_client, "post", "/settings/email", want=(302,), data={
        "new_email": "verified_new@example.com", "password": "Password123",
    })
    with A.app.app_context():
        user = A.User.query.filter_by(username="mail_verified").first()
        check(user.email == "verified_new@example.com", "адрес из настроек изменён", user.email)
        check(user.email_verified is False, "адрес из настроек требует подтверждения")
    token2, _ = token_from_last_mail()
    expect(A.app.test_client(), "get", f"/verify-email/{token2}", want=(302,))

    # ── Админ подтверждает вручную ────────────────────────────────────────
    admin_client = A.app.test_client()
    expect(admin_client, "post", "/login", want=(302,), data={
        "identifier": "mail_admin@example.com", "password": "Password123",
    })
    admin_action = expect(admin_client, "post", "/control/action/user.verify_email",
                          want=(200,), json={"user_id": unverified_id, "reason": "Проверка"})
    if admin_action is not None:
        check(admin_action.get_json().get("ok") is True, "админ подтвердил e-mail",
              str(admin_action.get_json()))
    with A.app.app_context():
        user = A.db.session.get(A.User, unverified_id)
        check(user.email_verified is True, "ручное подтверждение сохранено")

    # ── Отключение требования ─────────────────────────────────────────────
    with A.app.app_context():
        flag = P.FeatureFlag.query.filter_by(key="email_verification").first()
        flag.value = "0"
        A.db.session.commit()
        P._FEATURES["ts"] = 0
        check(P.verification_required() is False, "флаг отключает требование")
        flag.value = "1"
        A.db.session.commit()
        P._FEATURES["ts"] = 0

    # ── Настройки SMTP из Центра управления ───────────────────────────────
    mail_page = expect(admin_client, "get", "/control/mail")
    if mail_page is not None:
        body = mail_page.get_data(as_text=True)
        check("Настройки отправки" in body, "страница SMTP открывается")
        check("app-pass" not in body, "пароль не отображается")
    expect(admin_client, "post", "/control/mail", want=(302,), data={
        "MAIL_SERVER": "smtp.test", "MAIL_PORT": "2525",
        "MAIL_USERNAME": "robot@test", "MAIL_PASSWORD": "app-pass",
        "MAIL_DEFAULT_SENDER": "Kildear <robot@test>",
        "MAIL_USE_SSL": "1",
    })
    with A.app.app_context():
        cfg = P.load_smtp_config()
        check(cfg.get("MAIL_PASSWORD") == "app-pass", "пароль SMTP сохранён")
        check(cfg.get("MAIL_SERVER") == "smtp.test", "сервер SMTP сохранён")
        raw = A.get_setting("smtp_config_enc", "")
        check("app-pass" not in raw, "пароль SMTP зашифрован в БД", raw[:40])
    check(MAIL.smtp_configured() is True, "SMTP считается настроенным")
    expect(admin_client, "post", "/control/mail/reset", want=(302,))
    check(MAIL.smtp_configured() is False, "сброс SMTP возвращает .env-режим")

    # ── Поиск: аватары людей ──────────────────────────────────────────────
    search_client = A.app.test_client()
    expect(search_client, "post", "/login", want=(302,), data={
        "identifier": "verified_new@example.com", "password": "Password123",
    })
    # Неверный логин не должен ронять страницу входа (500)
    expect(A.app.test_client(), "post", "/login", want=(200,), data={
        "identifier": "no_such_user@example.com", "password": "WrongPass123",
    })
    search_page = search_client.get("/search?q=mail&tab=people")
    if search_page.status_code == 200:
        body = search_page.get_data(as_text=True)
        check("/static/avatars/preset/" in body or "default_avatar" in body,
              "в поиске людей есть аватарки")
    else:
        FAILS.append(("search", f"HTTP {search_page.status_code}"))

    calls_js = A.app.test_client().get("/static/calls.js")
    if calls_js.status_code == 200:
        js = calls_js.get_data(as_text=True)
        check("getDisplayMedia" in js, "демонстрация экрана в calls.js")
        check("kdScreenBtn" in js and "kdMicBtn" in js and "kdCamBtn" in js,
              "кнопки микрофона, камеры, экрана")
        check("kdCallStage" in js, "окно звонка для обоих участников")

    print("=" * 70)
    print(f"Проверок: {CHECKS}, ошибок: {len(FAILS)}")
    for label, detail in FAILS:
        print(f"[FAIL] {label}\n       {detail}")
    print("=" * 70)
    print("Outbox:", MAIL.stats())
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
