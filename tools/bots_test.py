"""Тест платформы ботов и страниц подписчиков."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(ROOT, "instance", "bots_test.db").replace("\\", "/"))
os.environ.setdefault("SECRET_KEY", "bots-test-secret-0123456789abcdef")

import app as A  # noqa: E402

A.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
p = A.app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
if os.path.exists(p):
    os.remove(p)
A.init_app()

with A.app.app_context():
    for name in ("alice", "bob"):
        u = A.User(username=name, email=f"{name}@example.com", display_name=name.title())
        u.set_password("Password123")
        A.db.session.add(u)
    A.db.session.commit()

alice = A.app.test_client()
alice.post("/login", data={"identifier": "alice", "password": "Password123"})

# Создание бота
r = alice.post("/bots/create", json={
    "name": "Shop Bot",
    "description": "Помогает выбрать кроссовки",
    "welcome": "Привет! Я Shop Bot.",
    "commands": [{"command": "start", "description": "Начать"}, {"command": "price", "description": "Цены"}],
    "webhook_url": "",
})
data = r.get_json() or {}
print("create bot:", r.status_code, data.get("success"), data.get("bot", {}).get("username"))
token = data.get("token", "")
bot_id = data.get("bot", {}).get("id")
username = data.get("bot", {}).get("username")

# Bot API me
r = alice.get("/api/bot/me", headers={"Authorization": "Bearer " + token})
print("bot me:", r.status_code, (r.get_json() or {}).get("ok"))

# Bob пишет боту /start
bob = A.app.test_client()
bob.post("/login", data={"identifier": "bob", "password": "Password123"})
r = bob.post(f"/api/messages/{username}/send", json={"content": "/start"})
print("bob -> bot:", r.status_code)

with A.app.app_context():
    bot = A.db.session.get(A.User, bot_id)
    replies = A.Message.query.filter_by(sender_id=bot.id).all()
    updates = A.BotUpdate.query.filter_by(bot_id=bot.id).count()
    print("bot replies:", len(replies), "updates:", updates)
    print("reply text:", replies[0].content[:60] if replies else "—")

# Бот отвечает через API
r = alice.post("/api/bot/sendMessage",
               headers={"Authorization": "Bearer " + token},
               json={"username": "bob", "text": "Спасибо за заказ!"})
print("bot api send:", r.status_code, (r.get_json() or {}).get("ok"))

# getUpdates
r = alice.get("/api/bot/getUpdates", headers={"Authorization": "Bearer " + token})
print("updates api:", r.status_code, len((r.get_json() or {}).get("updates", [])))

# Подписчики/подписки
alice.post("/follow/bob")
r = alice.get("/u/alice/following")
print("following page:", r.status_code)
r = bob.get("/u/alice/following")
print("following page (other):", r.status_code)

# Скрытие подписок
bob.post("/settings/privacy", json={"show_following": False})
with A.app.app_context():
    bs = A.User.query.filter_by(username="bob").first().get_settings()
    print("bob show_following:", bs.show_following)
r = alice.get("/u/bob/following")
print("hidden following page:", r.status_code, "скрыл" in r.get_data(as_text=True))
r = alice.get("/u/bob/followers")
print("visible followers page:", r.status_code, "скрыл" not in r.get_data(as_text=True))

# Редактирование бота
r = alice.post(f"/bots/{bot_id}/edit", json={"name": "Shop Bot 2", "enabled": True})
print("bot edit:", r.status_code, (r.get_json() or {}).get("success"))

# Чужие боты недоступны
r = bob.get(f"/bots/{bot_id}")
print("foreign bot manage:", r.status_code, "(ожидаем 403)")
