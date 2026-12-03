"""Интеграционный тест Kildear PRO: право, безопасность, роли, ключи, боты.

Запуск:
    python tools/pro_test.py
Использует отдельную БД instance/pro_test.db и не трогает основную.
"""
import base64
import hashlib
import json
import os
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(ROOT, "instance", "pro_test.db").replace("\\", "/")
os.environ.setdefault("SECRET_KEY", "pro-test-secret-key-0123456789abcdef")
os.environ.setdefault("ADMIN_PASSWORD", "AdminPass123!")

import app as A  # noqa: E402
import kildear_pro as P  # noqa: E402

A.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, RATELIMIT_ENABLED=False)

FAILS = []
CHECKED = 0
PASSED = 0


def check(client, method, path, label=None, want=(200,), **kwargs):
    global CHECKED, PASSED
    CHECKED += 1
    label = label or path
    try:
        resp = getattr(client, method)(path, **kwargs)
    except Exception:
        tb = traceback.format_exc()
        tail = "\n".join([ln for ln in tb.strip().splitlines() if ln.strip()][-8:])
        FAILS.append((label, method.upper(), path, "EXCEPTION\n" + tail))
        return None
    if resp.status_code not in want:
        body = resp.get_data(as_text=True)[:400].replace("\n", " ")
        FAILS.append((label, method.upper(), path, f"{resp.status_code}: {body}"))
    else:
        PASSED += 1
    return resp


def login(client, username, password="Password123"):
    return client.post("/login", data={"identifier": username, "password": password},
                       follow_redirects=True)


def main():
    db_path = A.app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
    if os.path.exists(db_path):
        os.remove(db_path)
    A.init_app()

    with A.app.app_context():
        A.db.create_all()
        A.run_migrations()
        A.ensure_missing_columns()
        P.pro_init()

        users = {}
        specs = [
            ("pro_creator", dict(is_creator=True, is_admin=True, is_developer=True, is_verified=True)),
            ("pro_dev", dict(is_admin=True, is_developer=True)),
            ("pro_admin", dict(is_admin=True)),
            ("pro_user", dict()),
            ("pro_frozen", dict(is_frozen=True)),
            ("pro_bot", dict(is_bot=True)),
        ]
        for name, flags in specs:
            user = A.User(username=name, email=f"{name}@example.com",
                          display_name=name.replace("_", " ").title(), **flags)
            user.set_password("Password123")
            user.email_verified = True
            A.db.session.add(user)
            users[name] = user
        A.db.session.commit()

        for name in ("pro_user", "pro_frozen"):
            A.db.session.add(A.UserSettings(user_id=users[name].id))
        bot = users["pro_bot"]
        bot.bot_owner_id = users["pro_user"].id
        bot.bot_commands = json.dumps([
            {"command": "start", "description": "Запуск"},
            {"command": "help", "description": "Помощь"},
            {"command": "weather", "description": "Погода"},
        ], ensure_ascii=False)
        A.db.session.commit()

        # Escrow-ключ для проверки восстановления
        pem = P.escrow_public_pem()
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        public_key = serialization.load_pem_public_key(pem.encode())
        private_jwk = json.dumps({"kty": "EC", "crv": "P-256", "d": "test-private", "x": "1", "y": "2"})
        blob = base64.b64encode(public_key.encrypt(
            private_jwk.encode(),
            padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),
                         algorithm=hashes.SHA256(), label=None))).decode()
        entry = P.KeyVaultEntry(user_id=users["pro_user"].id,
                                public_key='{"kty":"EC","crv":"P-256"}',
                                encrypted_private_key='{}', escrow_blob=blob,
                                is_escrowed=True, fingerprint=P.fingerprint_of("test"))
        A.db.session.add(entry)
        A.db.session.commit()
        entry_id = entry.id
        user_id = users["pro_user"].id
        frozen_id = users["pro_frozen"].id
        admin_id = users["pro_admin"].id
        bot_id = bot.id

    # ── Публичные страницы ────────────────────────────────────────────────
    anon = A.app.test_client()
    for path in ("/legal", "/legal/terms", "/legal/privacy", "/legal/community",
                 "/legal/cookies", "/legal/dmca", "/legal/dsa", "/legal/child-safety",
                 "/legal/sanctions", "/transparency", "/challenge", "/login", "/register",
                 "/i18n/ru.json", "/i18n/ar.json", "/i18n/de.json", "/api/crypto/escrow-key",
                 "/healthz"):
        check(anon, "get", path)

    check(anon, "post", "/consent", json={"cookies": True, "analytics": False})
    check(anon, "get", "/legal/unknown", want=(404,))
    check(anon, "get", "/control", want=(302, 403))

    # WAF
    waf = anon.get("/?q=1%27%20union%20select%20password%20from%20user")
    if waf.status_code != 403:
        FAILS.append(("WAF", "GET", "/?q=union select", f"{waf.status_code}: {waf.get_data(as_text=True)[:120]}"))
    else:
        globals()['PASSED'] = globals()['PASSED'] + 1

    # PoW challenge: решаем задачу и получаем cookie
    seed = "deadbeef12345678"
    difficulty = 1
    nonce = 0
    while not hashlib.sha256(f"{seed}:{nonce:x}".encode()).hexdigest().startswith("0" * difficulty):
        nonce += 1
    check(anon, "post", "/challenge", json={"seed": seed, "nonce": format(nonce, "08x")})

    # ── Создатель ─────────────────────────────────────────────────────────
    creator = A.app.test_client()
    login(creator, "pro_creator")
    for path in ("/control", "/control/users", f"/control/user/{user_id}",
                 "/control/security", "/control/appeals", "/control/vault",
                 "/control/protection", "/control/system", "/creator",
                 "/bots/explore", f"/bots/{bot_id}/analytics",
                 f"/control/user/{user_id}/export", "/settings/keys",
                 "/settings/language", "/appeals"):
        check(creator, "get", path)
    check(creator, "get", "/i18n/set/en", want=(302,))

    # Действия
    check(creator, "post", "/control/action/user.freeze",
          json={"user_id": user_id, "reason": "Тест заморозки", "hours": 0})
    with A.app.app_context():
        assert A.db.session.get(A.User, user_id).is_frozen is True, "freeze не применился"
    check(creator, "post", "/control/action/user.unfreeze",
          json={"user_id": user_id, "reason": "Тест разморозки"})
    check(creator, "post", "/control/action/user.verify",
          json={"user_id": user_id, "reason": "Проверка"})
    check(creator, "post", "/control/action/prot.enable",
          json={"user_id": user_id, "level": "maximum", "reason": "Особая защита"})
    check(creator, "post", "/control/action/prot.ip_allow",
          json={"user_id": user_id, "text": "127.0.0.1,10.0.0.0/8"})
    check(creator, "post", "/control/action/user.notify",
          json={"user_id": user_id, "text": "Системное уведомление"})
    check(creator, "post", "/control/action/user.reset_password",
          json={"user_id": admin_id, "reason": "Тест"})
    check(creator, "post", "/control/action/role.grant_moderator",
          json={"user_id": user_id})
    check(creator, "post", "/control/action/security.threat_level",
          json={"value": "elevated"})
    check(creator, "post", "/control/action/security.threat_level",
          json={"value": "normal"})
    check(creator, "post", "/control/action/ip.block",
          json={"text": "203.0.113.9", "hours": 1, "reason": "Тест"})
    check(creator, "post", "/control/action/ip.unblock", json={"text": "203.0.113.9"})
    check(creator, "post", "/control/action/system.broadcast",
          json={"reason": "Тест", "text": "Объявление из теста"})
    check(creator, "post", "/control/action/system.flag",
          json={"text": "messenger_v2", "value": "1"})
    check(creator, "post", "/control/action/system.clear_cache", json={})
    check(creator, "post", "/control/action/system.backup", json={})

    # Восстановление ключа
    reveal = check(creator, "post", f"/control/vault/{entry_id}/reveal",
                   json={"reason": "Запрос владельца, тикет #1", "password": "Password123"})
    if reveal is not None:
        try:
            data = reveal.get_json()
            assert data.get("ok") and "test-private" in data.get("private_key", ""), data
            globals()['PASSED'] = globals()['PASSED'] + 1
        except Exception as exc:
            FAILS.append(("vault reveal", "POST", f"/control/vault/{entry_id}/reveal", str(exc)))

    # ── Разработчик ───────────────────────────────────────────────────────
    dev = A.app.test_client()
    login(dev, "pro_dev")
    check(dev, "get", "/control")
    check(dev, "get", "/control/system")
    check(dev, "post", "/control/action/role.grant_developer",
          json={"user_id": user_id}, want=(400, 403))
    check(dev, "get", "/creator", want=(403,))

    # ── Обычный пользователь ──────────────────────────────────────────────
    user_client = A.app.test_client()
    login(user_client, "pro_user")
    for path in ("/settings/keys", "/settings/language", "/appeals", "/legal",
                 f"/chat/pro_bot", "/api/bot/commands/pro_bot", "/bots/explore"):
        check(user_client, "get", path)
    check(user_client, "get", "/control", want=(403,))
    check(user_client, "post", "/api/bot/command",
          json={"username": "pro_bot", "command": "weather"})
    check(user_client, "get", "/i18n/set/ar", want=(302,))

    # ── Замороженный ──────────────────────────────────────────────────────
    frozen_client = A.app.test_client()
    login(frozen_client, "pro_frozen")
    check(frozen_client, "get", "/frozen")
    frozen_post = frozen_client.post("/post/create", data={"content": "test"})
    if frozen_post.status_code not in (302, 403):
        FAILS.append(("frozen gate", "POST", "/post/create", str(frozen_post.status_code)))
    else:
        globals()['PASSED'] = globals()['PASSED'] + 1
    check(frozen_client, "get", "/appeals")

    # ── Апелляция и решение ───────────────────────────────────────────────
    check(frozen_client, "post", "/appeals", want=(302,),
          data={"kind": "sanction", "text": "Прошу пересмотреть решение, это ошибка модерации."})
    with A.app.app_context():
        appeal = P.Appeal.query.filter_by(user_id=frozen_id).first()
        appeal_id = appeal.id if appeal else None
    if appeal_id:
        check(creator, "post", f"/control/appeal/{appeal_id}", want=(302,),
              data={"decision": "approve", "note": "Решение отменено"})
        with A.app.app_context():
            assert A.db.session.get(P.Appeal, appeal_id).status == "approved"
            assert A.db.session.get(A.User, frozen_id).is_frozen is False
            globals()['PASSED'] = globals()['PASSED'] + 1
    else:
        FAILS.append(("appeal", "POST", "/appeals", "апелляция не создана"))

    # ── Регистрация с согласиями ──────────────────────────────────────────
    reg = A.app.test_client()
    reg.get("/register")
    check(reg, "post", "/register", data={
        "username": "pro_new", "email": "pro_new@example.com",
        "password": "StrongPass123!", "confirm": "StrongPass123!",
        "agree_legal": "1", "age_confirm": "1",
    }, follow_redirects=True)
    with A.app.app_context():
        created = A.User.query.filter_by(username="pro_new").first()
        if created:
            assert P.LegalAcceptance.query.filter_by(user_id=created.id).count() >= 2
            globals()['PASSED'] = globals()['PASSED'] + 1
        else:
            FAILS.append(("register", "POST", "/register", "пользователь не создан"))

    # honeypot
    bad = A.app.test_client()
    bad.get("/register")
    check(bad, "post", "/register", want=(400,), data={
        "username": "pro_bot_user", "email": "bot@example.com",
        "password": "StrongPass123!", "confirm": "StrongPass123!",
        "agree_legal": "1", "age_confirm": "1", "website": "spam",
    })

    print("=" * 70)
    print(f"Проверок: {CHECKED}, успешно: {PASSED}, ошибок: {len(FAILS)}")
    if FAILS:
        print("-" * 70)
        for label, method, path, detail in FAILS[:25]:
            print(f"[FAIL] {label} {method} {path}\n       {detail}")
    print("=" * 70)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
