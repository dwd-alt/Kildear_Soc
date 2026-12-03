"""Проверки быстрой палитры Ctrl+K и API /api/quick-search."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as kapp  # noqa: E402

CHECKS = {"ok": 0, "fail": 0}


def check(name: str, condition, detail: str = "") -> None:
    if condition:
        CHECKS["ok"] += 1
        print(f"  ✅ {name}")
    else:
        CHECKS["fail"] += 1
        print(f"  ❌ {name} {detail}")


def main() -> int:
    kapp.app.config["WTF_CSRF_ENABLED"] = False
    kapp.app.config["TESTING"] = True
    guest = kapp.app.test_client()

    print("1. Доступ")
    response = guest.get("/api/quick-search", query_string={"q": "iewlew"})
    check("анонимный API = 401", response.status_code == 401,
          f"status={response.status_code}")
    check("JSON auth_required",
          response.is_json and response.get_json().get("error") == "auth_required")

    page = guest.get("/legal").get_data(as_text=True)
    check("палитра на публичной странице", "qpOverlay" in page)
    check("quick.js подключён", "quick.js" in page)

    client = kapp.app.test_client()
    response = client.post("/login", data={"identifier": "iewlew", "password": "roma74su"})
    check("вход создателя", response.status_code == 302)

    page = client.get("/").get_data(as_text=True)
    check("палитра в закрытой части", "qpOverlay" in page)
    check("команда «Центр управления»", "Центр управления" in page)
    check("команда «Панель Создателя»", "Панель Создателя" in page)

    print("\n2. Валидация запроса")
    response = client.get("/api/quick-search", query_string={"q": "a"})
    check("1 символ = пусто", response.status_code == 200
          and response.get_json().get("results") == [])
    response = client.get("/api/quick-search", query_string={"q": "x" * 100})
    payload = response.get_json()
    check("длинный запрос обрезан", len(payload.get("query", "")) <= 60,
          str(len(payload.get("query", ""))))
    response = client.get("/api/quick-search", query_string={"q": "%%"})
    check("LIKE-шаблон экранирован",
          response.status_code == 200 and response.get_json().get("results") == [],
          str(response.get_json().get("results"))[:2])

    print("\n3. Поиск")
    response = client.get("/api/quick-search", query_string={"q": "iewlew"})
    payload = response.get_json()
    check("200 + ok", response.status_code == 200 and payload.get("ok") is True)
    users = [item for item in payload.get("results", []) if item.get("type") == "user"]
    check("пользователь найден", bool(users))
    if users:
        check("URL пользователя", users[0]["url"].startswith("/u/"),
              users[0]["url"])
        check("нет e-mail в результате",
              "@kildear.ru" not in users[0].get("subtitle", ""),
              users[0].get("subtitle", ""))
        check("badge Создатель", users[0].get("badge") == "Создатель",
              str(users[0].get("badge")))

    with kapp.app.app_context():
        group = kapp.Group.query.first()
        channel = kapp.Channel.query.first()
        post = kapp.Post.query.filter(kapp.Post.content != "").first()

    if group:
        data = client.get("/api/quick-search", query_string={"q": group.name}).get_json()
        types = [item["type"] for item in data.get("results", [])]
        check("группа найдена", "group" in types, str(types))
    else:
        check("группа найдена (нет данных — пропуск)", True)

    if channel:
        data = client.get("/api/quick-search", query_string={"q": channel.name}).get_json()
        types = [item["type"] for item in data.get("results", [])]
        check("канал найден", "channel" in types, str(types))
    else:
        check("канал найден (нет данных — пропуск)", True)

    if post:
        data = client.get("/api/quick-search",
                          query_string={"q": post.content[:20]}).get_json()
        types = [item["type"] for item in data.get("results", [])]
        check("пост найден", "post" in types, str(types))
    else:
        check("пост найден (нет данных — пропуск)", True)

    print("\n4. Формат результата")
    data = client.get("/api/quick-search", query_string={"q": "iewlew"}).get_json()
    if data.get("results"):
        allowed = {"type", "title", "subtitle", "url", "icon", "badge"}
        check("только безопасные поля",
              set(data["results"][0].keys()) <= allowed,
              str(set(data["results"][0].keys()) - allowed))

    print("\n" + "=" * 56)
    print(f"Проверок: {CHECKS['ok'] + CHECKS['fail']}, "
          f"успешно: {CHECKS['ok']}, ошибок: {CHECKS['fail']}")
    print("=" * 56)
    return 0 if CHECKS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
