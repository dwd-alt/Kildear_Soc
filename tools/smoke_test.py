"""Smoke-тест Kildear: поднимает приложение на тестовой БД и обходит маршруты.

Запуск:
    set PYTHONPATH=<...>\.deps
    python tools/smoke_test.py
"""
import io
import os
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(ROOT, "instance", "smoke.db").replace("\\", "/"))
os.environ.setdefault("SECRET_KEY", "smoke-test-secret-key-0123456789abcdef")

import app as A  # noqa: E402

A.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False, RATELIMIT_ENABLED=False)

FAILS = []
CHECKED = 0


def check(client, method, path, label=None, want=(200,), **kwargs):
    global CHECKED
    CHECKED += 1
    label = label or path
    try:
        resp = getattr(client, method)(path, **kwargs)
    except Exception:
        tb = traceback.format_exc()
        tail = "\n".join([ln for ln in tb.strip().splitlines() if ln.strip()][-7:])
        FAILS.append((label, method.upper(), path, "EXCEPTION\n" + tail))
        return None
    if resp.status_code not in want:
        body = resp.get_data(as_text=True)[:300].replace("\n", " ")
        FAILS.append((label, method.upper(), path, f"{resp.status_code}: {body}"))
    return resp


def login(client, username, password):
    return client.post("/login", data={"identifier": username, "password": password}, follow_redirects=True)


def main():
    db_path = A.app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
    if os.path.exists(db_path):
        os.remove(db_path)
    A.init_app()

    with A.app.app_context():
        A.db.create_all()
        A.run_migrations()

        for name in ("smoke_user", "smoke_other", "smoke_admin", "smoke_dev"):
            old = A.User.query.filter_by(username=name).first()
            if old:
                A.db.session.delete(old)
        A.db.session.commit()

        u1 = A.User(username="smoke_user", email="smoke1@example.com", display_name="Smoke One",
                    bio="<b>bio</b> & test", preset_avatar=2, email_verified=True)
        u1.set_password("Password123")
        u2 = A.User(username="smoke_other", email="smoke2@example.com", display_name="Smoke Two",
                    email_verified=True)
        u2.set_password("Password123")
        adm = A.User(username="smoke_admin", email="smoke_admin@example.com", display_name="Admin",
                     is_admin=True, is_verified=True, email_verified=True)
        adm.set_password("Password123")
        dev = A.User(username="smoke_dev", email="smoke_dev@example.com", display_name="Dev",
                     is_admin=True, is_developer=True, email_verified=True)
        dev.set_password("Password123")
        A.db.session.add_all([u1, u2, adm, dev])
        A.db.session.commit()

        post = A.Post(user_id=u2.id, content="Hello <script>alert(1)</script> & world")
        A.db.session.add(post)
        A.db.session.commit()
        post_id = post.id

        grp = A.Group(name="Smoke Group", slug="smoke-group", owner_id=u2.id)
        A.db.session.add(grp)
        A.db.session.flush()
        grp.members.append(u2)
        ch = A.Channel(name="Smoke Channel", slug="smoke-channel", owner_id=u2.id)
        A.db.session.add(ch)
        A.db.session.flush()
        ch.subscribers.append(u2)
        A.db.session.commit()
        grp_id, ch_id = grp.id, ch.id
        u1_id, u2_id = u1.id, u2.id

    # ---------- гость ----------
    guest = A.app.test_client()
    for path in ["/login", "/register", "/", "/feed", "/search", "/nonexistent-page"]:
        check(guest, "get", path, label="guest " + path, want=(200, 302, 404))

    # ---------- обычный пользователь ----------
    c = A.app.test_client()
    login(c, "smoke_user", "Password123")
    for path in [
        "/", "/video", "/search?q=smoke", "/chat", f"/chat/smoke_other", "/groups",
        f"/groups/smoke-group", "/channels", f"/channels/smoke-channel",
        "/notifications", "/achievements", "/u/smoke_user", "/u/smoke_other",
        f"/post/{post_id}", "/profile/edit", "/settings", "/settings/account",
        "/settings/notifications", "/settings/privacy", "/settings/chats",
        "/settings/folders", "/settings/advanced", "/settings/sound", "/settings/battery",
        "/settings/language", "/settings/blocked", "/settings/oauth",
        "/qr/scan", "/apply", "/verification/request", "/call/history",
        f"/user/{u1_id}/qrcode", f"/user/{u2_id}/qrcode", "/api/unread_counts",
        "/api/conversations", "/api/messages/smoke_other", "/api/user/keys",
        "/api/user/smoke_other/public_key", "/api/banners/active",
        "/api/achievements/check", "/qr/generate", "/calls", "/bookmarks", "/trending",
        "/hashtag/test", "/settings/security", "/bots", "/bots/create",
        f"/u/smoke_user/followers", f"/u/smoke_user/following",
    ]:
        check(c, "get", path, label="user " + path, want=(200, 302, 404, 403))

    # ---------- действия пользователя ----------
    check(c, "post", "/post/create", data={"content": "new post from smoke"}, want=(200, 302))
    check(c, "post", f"/post/{post_id}/like", want=(200, 302))
    check(c, "post", f"/post/{post_id}/comment", data={"content": "nice post"}, want=(200, 202))
    check(c, "post", "/follow/smoke_other", want=(200, 302))
    check(c, "post", f"/user/{u2_id}/block", want=(200, 302))
    check(c, "post", f"/user/{u2_id}/unblock", want=(200, 302))
    check(c, "post", "/api/messages/smoke_other/send", json={"content": "hello there"},
          want=(200, 201))
    check(c, "post", "/api/messages/smoke_other/read", want=(200, 302))
    check(c, "post", "/api/typing/smoke_other", want=(200, 302))
    check(c, "post", "/settings/account", json={"display_name": "Smoke One"},
          want=(200,))
    check(c, "post", "/settings/update", json={"theme": "dark"}, want=(200,))
    check(c, "get", "/groups/create", want=(200,))
    check(c, "post", "/groups/create", data={"name": "My Smoke Group", "description": "d"},
          want=(200, 302))
    check(c, "get", "/channels/create", want=(200,))
    check(c, "post", "/channels/create", data={"name": "My Smoke Channel", "description": "d"},
          want=(200, 302))
    check(c, "post", f"/report/user/{u2_id}", data={"reason": "spam", "description": "test"},
          want=(200, 302))
    check(c, "get", "/report/post/" + str(post_id), want=(200, 302))
    check(c, "get", "/share/" + str(post_id), want=(200, 302))

    # ---------- реакции, закладки, тренды ----------
    with A.app.app_context():
        last_msg = A.Message.query.filter_by(sender_id=u1_id).order_by(A.Message.id.desc()).first()
        msg_id = last_msg.id if last_msg else 0
    if msg_id:
        check(c, "post", f"/api/messages/{msg_id}/react", json={"emoji": "👍"}, want=(200,))
        check(c, "post", f"/api/messages/{msg_id}/react", json={"emoji": "👍"}, want=(200,))
    check(c, "post", f"/post/{post_id}/bookmark", want=(200,))
    check(c, "post", f"/post/{post_id}/bookmark", want=(200,))
    check(c, "get", "/bookmarks", want=(200,))
    check(c, "get", "/trending", want=(200,))
    check(c, "get", "/hashtag/test", want=(200,))
    check(c, "get", "/calls", want=(200,))
    check(c, "get", "/settings/security", want=(200,))
    check(c, "post", f"/call/start", json={"callee_id": u2_id, "type": "audio"},
          want=(200, 409))

    check(c, "post", "/logout", want=(200, 302, 405))

    # ---------- админ ----------
    a = A.app.test_client()
    login(a, "smoke_admin", "Password123")
    for path in [
        "/admin", "/admin/users", "/admin/verification-requests", "/admin/applications",
        "/admin/reports", "/admin/verification", "/admin/banned", "/admin/admins",
        "/admin/logs", "/admin/preset-avatars", "/admin/banners", "/admin/database",
        "/admin/storage", "/admin/roles", "/admin/audit", "/moderator", "/moderator/reports",
        "/moderator/pending-posts", "/moderator/spam-patterns", "/debug/uploads",
        "/curator", "/developer",
    ]:
        check(a, "get", path, label="admin " + path, want=(200, 302, 403))

    # ---------- разработчик ----------
    d = A.app.test_client()
    login(d, "smoke_dev", "Password123")
    for path in ["/developer", "/admin/roles", "/admin/audit", "/admin"]:
        check(d, "get", path, label="dev " + path, want=(200, 302))
    check(d, "post", "/admin/roles", data={"username": "smoke_other", "role": "curator"},
          want=(200, 302))

    print(f"\nПроверено запросов: {CHECKED}")
    if FAILS:
        print(f"ОШИБОК: {len(FAILS)}\n")
        for label, method, path, err in FAILS:
            print(f"--- {label} [{method} {path}]")
            print(err.strip()[:1500])
            print()
        return 1
    print("Все проверки прошли успешно.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
