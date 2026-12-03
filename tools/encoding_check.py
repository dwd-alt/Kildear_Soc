"""Проверяет, что профиль рендерится с корректной кириллицей."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("SECRET_KEY", "enc-check-secret-0123456789abcdef")

import app as A  # noqa: E402

A.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
A.init_app()

with A.app.app_context():
    user = A.User.query.filter_by(username="enc_check").first()
    if not user:
        user = A.User(username="enc_check", email="enc_check@example.com", display_name="Enc Check")
        user.set_password("Password123")
        A.db.session.add(user)
        A.db.session.commit()
    uid = user.id

c = A.app.test_client()
c.post("/login", data={"identifier": "enc_check", "password": "Password123"})
html = c.get(f"/u/enc_check").get_data(as_text=True)
for word in ("Посты", "Подписчики", "Редактировать", "Сообщения"):
    print(word, "->", word in html)
print("mojibake:", "Рџ" in html or "РЎ" in html)

with A.app.app_context():
    u = A.db.session.get(A.User, uid)
    A.db.session.delete(u)
    A.db.session.commit()
