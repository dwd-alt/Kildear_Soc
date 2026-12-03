"""Тест режима «только сообщения» и обслуживания хранилища."""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(ROOT, "instance", "storage_test.db").replace("\\", "/"))
os.environ.setdefault("SECRET_KEY", "storage-test-secret-0123456789abcdef")

import app as A  # noqa: E402

A.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
p = A.app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
if os.path.exists(p):
    os.remove(p)
A.init_app()

print("storage mode:", A.STORAGE_MODE, "allow media:", A.ALLOW_MEDIA)

with A.app.app_context():
    u = A.User(username="stuser", email="st@example.com", display_name="ST")
    u.set_password("Password123")
    u.created_at = A.datetime.utcnow() - A.timedelta(days=30)
    A.db.session.add(u)
    A.db.session.commit()

c = A.app.test_client()
c.post("/login", data={"identifier": "stuser", "password": "Password123"})

# Попытка загрузить фото в пост (должна быть отклонена, пост без медиа)
r = c.post("/post/create", data={
    "content": "пост с фото",
    "image": (io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"0" * 64), "test.png"),
}, content_type="multipart/form-data", follow_redirects=True)
print("post with image:", r.status_code, "storage warning:", "отключена" in r.get_data(as_text=True))

with A.app.app_context():
    post = A.Post.query.filter_by(content="пост с фото").first()
    print("post created:", bool(post), "media_url:", repr(post.media_url if post else None))

# Голосовое сообщение — 403
r = c.post("/voice/send", data={
    "receiver_id": 1,
    "audio": (io.BytesIO(b"ID3" + b"0" * 100), "voice.mp3"),
}, content_type="multipart/form-data")
print("voice send:", r.status_code, "(ожидаем 302/403)")

# Имитируем медиа в БД и чистим
with A.app.app_context():
    pst = A.Post.query.filter_by(content="пост с фото").first()
    if pst:
        pst.media_url = "/static/uploads/images/fake.jpg"
        pst.media_type = "image"
    msg = A.Message(sender_id=1, receiver_id=1, content="media", media_url="/static/uploads/chat_images/x.jpg")
    A.db.session.add(msg)
    voice = A.VoiceMessage(sender_id=1, receiver_id=1, audio_data="AAAA", duration=3)
    A.db.session.add(voice)
    A.db.session.commit()

# Админ-клиент
with A.app.app_context():
    admin = A.User(username="stadmin", email="stadmin@example.com", is_admin=True)
    admin.set_password("Password123")
    A.db.session.add(admin)
    A.db.session.commit()

a = A.app.test_client()
a.post("/login", data={"identifier": "stadmin", "password": "Password123"})
r = a.get("/admin/storage")
print("storage page:", r.status_code, "Хранилище" in r.get_data(as_text=True))

r = a.post("/admin/storage", data={"action": "purge_media"}, follow_redirects=True)
print("purge:", r.status_code)
with A.app.app_context():
    print("voice left:", A.VoiceMessage.query.count())
    print("media posts:", A.Post.query.filter(A.Post.media_url != "").count())
    print("media messages:", A.Message.query.filter(A.Message.media_url != "").count())

r = a.post("/admin/storage", data={"action": "vacuum"}, follow_redirects=True)
print("vacuum:", r.status_code)

print("db size MB:", round(A.db_storage_bytes(force=True) / (1024 * 1024), 2))

