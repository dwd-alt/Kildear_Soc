"""Проверка TOTP и входа с 2FA."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(ROOT, "instance", "totp_test.db").replace("\\", "/"))
os.environ.setdefault("SECRET_KEY", "totp-test-secret-0123456789abcdef")

import app as A  # noqa: E402

A.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
p = A.app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
if os.path.exists(p):
    os.remove(p)
A.init_app()

secret = A.generate_totp_secret()
print("secret:", secret)
code = A._totp_code(secret, int(A.time.time()) // 30)
print("code:", code, "verify:", A.verify_totp(secret, code))
print("bad code:", A.verify_totp(secret, "000000" if code != "000000" else "111111"))

with A.app.app_context():
    u = A.User(username="totp_user", email="totp@example.com", display_name="TOTP")
    u.set_password("Password123")
    u.two_factor_enabled = True
    u.two_factor_secret = secret
    A.db.session.add(u)
    A.db.session.commit()

c = A.app.test_client()
r = c.post("/login", data={"identifier": "totp_user", "password": "Password123"})
print("login step1:", r.status_code, r.headers.get("Location"))
r = c.post("/login/2fa", data={"code": code})
print("login step2:", r.status_code, r.headers.get("Location"))
r = c.get("/")
print("feed after 2fa:", r.status_code)
