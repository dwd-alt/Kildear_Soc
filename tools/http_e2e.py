"""E2E-проверка через реальный HTTP с CSRF (сервер должен быть запущен)."""
import re
import sys
import uuid

import requests

BASE = "http://127.0.0.1:5001"
s = requests.Session()


def token_from(html: str) -> str:
    m = re.search(r'name="csrf-token" content="([^"]+)"', html)
    if not m:
        m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html)
    return m.group(1) if m else ""


def main() -> int:
    r = s.get(BASE + "/register", timeout=10)
    assert r.status_code == 200, r.status_code
    token = token_from(r.text)
    assert token, "csrf token not found"

    username = "e2e_" + uuid.uuid4().hex[:8]
    r = s.post(BASE + "/register", data={
        "csrf_token": token,
        "username": username,
        "email": f"{username}@example.com",
        "password": "Password123",
        "confirm": "Password123",
    }, allow_redirects=True, timeout=15)
    print("register:", r.status_code, "logged_in:", "Выйти" in r.text or "logout" in r.text)
    assert r.status_code == 200

    # CSRF-заголовок для AJAX
    token = token_from(r.text)
    headers = {"X-CSRFToken": token, "X-Requested-With": "XMLHttpRequest"}

    r = s.get(BASE + "/", timeout=10)
    print("feed:", r.status_code)

    r = s.post(BASE + "/post/create", data={"csrf_token": token, "content": "E2E пост <b>test</b> & ok"},
               allow_redirects=True, timeout=15)
    print("create post:", r.status_code, "moderation:", "модерац" in r.text)

    r = s.post(BASE + "/api/messages/e2e_nobody/send", json={"content": "x"}, headers=headers, timeout=10)
    print("send to missing user:", r.status_code, "(ожидаем 404)")

    r = s.get(BASE + "/group-chats", timeout=10)
    print("group chats:", r.status_code)

    r = s.post(BASE + "/create-group-chat", data={"csrf_token": token, "name": "E2E Chat"},
               allow_redirects=False, timeout=10)
    print("create chat:", r.status_code, r.headers.get("Location"))

    loc = r.headers.get("Location")
    if loc:
        r = s.get(BASE + loc, timeout=10)
        print("chat page:", r.status_code)

    # проверка CSRF: POST без токена должен быть отклонён (400)
    r = requests.post(BASE + "/post/create", data={"content": "no csrf"}, timeout=10)
    print("no-csrf post:", r.status_code, "(ожидаем 400)")

    ok = r.status_code == 400
    print("RESULT:", "OK" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
