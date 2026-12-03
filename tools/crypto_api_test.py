"""Проверка серверной части шифрования и QR через test client."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(ROOT, "instance", "crypto_test.db").replace("\\", "/"))
os.environ.setdefault("SECRET_KEY", "crypto-test-secret-0123456789abcdef")

import app as A  # noqa: E402

A.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
path = A.app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
if os.path.exists(path):
    os.remove(path)
A.init_app()

with A.app.app_context():
    for name, email in (("alice", "alice@example.com"), ("bob", "bob@example.com")):
        u = A.User(username=name, email=email, display_name=name.title())
        u.set_password("Password123")
        A.db.session.add(u)
    A.db.session.commit()

alice = A.app.test_client()
alice.post("/login", data={"identifier": "alice", "password": "Password123"})

# QR (POST — так его вызывает фронтенд)
for method in ("get", "post"):
    r = getattr(alice, method)("/qr/generate")
    data = r.get_json() or {}
    print(f"QR {method.upper()}:", r.status_code, data.get("success"))

# Ключи
pub = json.dumps({"kty": "EC", "crv": "P-256", "x": "test", "y": "test"})
r = alice.post("/api/user/keys", json={"public_key": pub, "encrypted_private_key": '{"v":1}'})
print("keys save:", r.status_code, r.get_json())

# Отправляем "зашифрованное" сообщение бобу
r = alice.post("/api/messages/bob/send", json={
    "content": "YmFzZTY0Y2lwaGVydGV4dA==",
    "is_encrypted": True,
    "encrypted_key": json.dumps({"spk": {"kty": "EC"}, "iv": "abcd"}),
    "iv": "abcd",
})
print("encrypted send:", r.status_code, r.get_json().get("message", {}).get("is_encrypted"))

r = alice.get("/api/messages/bob")
msg = r.get_json()["messages"][-1]
print("stored fields:", msg["is_encrypted"], bool(msg["encrypted_key"]), msg["iv"])

# Публичный ключ виден другому пользователю
bob = A.app.test_client()
bob.post("/login", data={"identifier": "bob", "password": "Password123"})
r = bob.get("/api/user/alice/public_key")
print("bob sees alice key:", r.status_code, bool(r.get_json().get("public_key")))
