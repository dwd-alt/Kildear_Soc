"""Проверки новых функций мессенджера и ленты."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as kapp  # noqa: E402
import kildear_i18n as i18n  # noqa: E402

CHECKS = {"ok": 0, "fail": 0}


def check(name, condition, detail=""):
    if condition:
        CHECKS["ok"] += 1
        print(f"  ✅ {name}")
    else:
        CHECKS["fail"] += 1
        print(f"  ❌ {name} {detail}")


def main():
    kapp.app.config["WTF_CSRF_ENABLED"] = False
    kapp.app.config["TESTING"] = True
    client = kapp.app.test_client()
    check("вход создателя", client.post("/login", data={
        "identifier": "iewlew", "password": "roma74su"}).status_code == 302)

    with kapp.app.app_context():
        creator = kapp.User.query.filter_by(username="iewlew").first()
        partner = kapp.User.query.filter(
            kapp.User.id != creator.id, kapp.User.is_bot == False).first()
    check("есть собеседник", partner is not None)

    print("\n1. Страницы")
    check("/people = 200", client.get("/people").status_code == 200)
    check("/saved = 200", client.get("/saved").status_code == 200)
    check("13 языков", len(i18n.LANGUAGES) == 13, str(len(i18n.LANGUAGES)))
    check("языки СНГ + en/zh", {"ru", "kk", "uz", "hy", "en", "zh"} <= set(
        lang["code"] for lang in i18n.LANGUAGES))

    print("\n2. Сообщение с геометкой и хэштегом")
    tag = "kd" + uuid.uuid4().hex[:8]
    payload = {
        "content": f"Проверка #{tag}",
        "location_name": "Барнаул",
        "latitude": 53.35,
        "longitude": 83.78,
    }
    response = client.post(f"/api/messages/{partner.username}/send", json=payload)
    data = response.get_json() or {}
    message_id = (data.get("message") or {}).get("id")
    check("отправка = 200", response.status_code == 200 and message_id, str(data)[:120])
    if not message_id:
        return 1

    print("\n3. Избранное и закреп")
    saved = client.post(f"/api/messages/{message_id}/save").get_json()
    pinned = client.post(f"/api/messages/{message_id}/pin").get_json()
    check("сохранение", saved and saved.get("saved") is True, str(saved))
    check("закрепление", pinned and pinned.get("is_pinned") is True, str(pinned))
    messages = client.get(f"/api/messages/{partner.username}?limit=10").get_json()["messages"]
    item = next((m for m in messages if m["id"] == message_id), None)
    check("API отдаёт is_saved", bool(item and item.get("is_saved")))
    check("API отдаёт is_pinned", bool(item and item.get("is_pinned")))
    check("API отдаёт геометку", bool(item and item.get("location_name") == "Барнаул"))
    pinned_data = client.get(f"/api/messages/{partner.username}/pinned").get_json()
    check("закреплённые в API", any(m["id"] == message_id for m in pinned_data.get("messages", [])))
    check("избранное на странице", f"#{tag}" in client.get("/saved").get_data(as_text=True))
    check("хэштег в сообщениях", "В ваших сообщениях" in client.get(f"/hashtag/{tag}").get_data(as_text=True))

    print("\n4. «Не интересно»")
    with kapp.app.app_context():
        post = kapp.Post(user_id=partner.id, content=f"Не интересный пост #{tag}")
        kapp.db.session.add(post)
        kapp.db.session.commit()
        post_id = post.id
    response = client.post(f"/post/{post_id}/not-interested")
    check("not-interested = 200", response.status_code == 200, str(response.status_code))
    with kapp.app.app_context():
        check("обратная связь записана", kapp.PostFeedback.query.filter_by(
            user_id=creator.id, post_id=post_id).count() == 1)
        check("вес автора выучен", kapp.FeedPreference.query.filter_by(
            user_id=creator.id, kind="author", value=str(partner.id)).count() == 1)

    print("\n5. Очистка")
    with kapp.app.app_context():
        kapp.SavedMessage.query.filter_by(message_id=message_id).delete()
        kapp.MessageReaction.query.filter_by(message_id=message_id).delete()
        message = kapp.db.session.get(kapp.Message, message_id)
        if message:
            kapp.db.session.delete(message)
        kapp.PostFeedback.query.filter_by(post_id=post_id).delete()
        kapp.FeedPreference.query.filter_by(user_id=creator.id).delete()
        post = kapp.db.session.get(kapp.Post, post_id)
        if post:
            kapp.db.session.delete(post)
        kapp.db.session.commit()

    print("\n" + "=" * 56)
    print(f"Проверок: {CHECKS['ok'] + CHECKS['fail']}, "
          f"успешно: {CHECKS['ok']}, ошибок: {CHECKS['fail']}")
    print("=" * 56)
    return 0 if CHECKS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
