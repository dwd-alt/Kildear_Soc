"""Проверки восстановления пароля: токен, срок, одноразовость, сессии."""

from __future__ import annotations

import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as kapp  # noqa: E402
import kildear_mail as mailer  # noqa: E402
import kildear_pro as pro  # noqa: E402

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

    username = "reset_" + uuid.uuid4().hex[:10]
    email = f"{username}@example.com"
    old_password = "OldPass123!"
    new_password = "NewStrongPass456!"

    with kapp.app.app_context():
        kapp.db.create_all()
        user = kapp.User(username=username, email=email,
                         display_name="Reset Test", email_verified=True)
        user.set_password(old_password)
        user.session_epoch = 1
        kapp.db.session.add(user)
        kapp.db.session.commit()
        user_id = user.id
        epoch_before = user.session_epoch
        print(f"Пользователь: {username} / {email} (id {user_id})")

    client = kapp.app.test_client()

    print("\n1. Форма запроса")
    response = client.get("/forgot-password")
    check("GET /forgot-password = 200", response.status_code == 200,
          f"status={response.status_code}")

    print("\n2. Неизвестный e-mail не раскрывает аккаунт")
    response = client.post("/forgot-password", data={"email": "nobody@example.com"})
    check("POST неизвестного = 200", response.status_code == 200,
          f"status={response.status_code}")
    check("Ответ нейтральный",
          "Если аккаунт с такой почтой существует".encode() in response.data)

    print("\n3. Запрос для существующего e-mail")
    response = client.post("/forgot-password", data={"email": email})
    check("POST существующего = 200", response.status_code == 200,
          f"status={response.status_code}")

    letter = None
    for item in mailer.recent_outbox(20):
        if email in str(item.get("to", "")) and "парол" in str(item.get("subject", "")).lower():
            letter = item
            break
    check("Письмо попало в outbox", letter is not None)
    if not letter:
        return 1

    match = re.search(r"/reset-password/([A-Za-z0-9_-]{20,})", str(letter.get("body", "")))
    check("В письме есть ссылка с токеном", match is not None)
    if not match:
        return 1
    token = match.group(1)

    print("\n4. Страница нового пароля")
    response = client.get(f"/reset-password/{token}")
    check("GET reset = 200", response.status_code == 200,
          f"status={response.status_code}")
    check("Cache-Control: no-store",
          response.headers.get("Cache-Control") == "no-store",
          str(response.headers.get("Cache-Control")))
    check("Referrer-Policy: no-referrer",
          response.headers.get("Referrer-Policy") == "no-referrer",
          str(response.headers.get("Referrer-Policy")))

    print("\n5. Валидация пароля")
    response = client.post(f"/reset-password/{token}",
                           data={"password": "short", "confirm": "short"})
    check("Короткий пароль отклонён", response.status_code == 200)
    with kapp.app.app_context():
        user = kapp.db.session.get(kapp.User, user_id)
        check("Старый пароль ещё работает", user.check_password(old_password))
        check("Сессии не сброшены", user.session_epoch == epoch_before)

    response = client.post(f"/reset-password/{token}",
                           data={"password": new_password, "confirm": "OtherPass789!"})
    check("Несовпадение паролей отклонено", response.status_code == 200)

    print("\n6. Успешная смена пароля")
    response = client.post(f"/reset-password/{token}",
                           data={"password": new_password, "confirm": new_password},
                           follow_redirects=False)
    check("Редирект на вход", response.status_code == 302
          and "/login" in response.headers.get("Location", ""),
          f"status={response.status_code} loc={response.headers.get('Location')}")

    with kapp.app.app_context():
        user = kapp.db.session.get(kapp.User, user_id)
        check("Новый пароль работает", user.check_password(new_password))
        check("Старый пароль больше не работает", not user.check_password(old_password))
        check("session_epoch увеличен", user.session_epoch == epoch_before + 1)
        check("password_changed_at заполнен", user.password_changed_at is not None)
        record = pro.PasswordReset.query.filter_by(user_id=user_id).order_by(
            pro.PasswordReset.id.desc()).first()
        check("Токен помечен использованным", record is not None and record.used_at is not None)

    print("\n7. Повторное использование токена")
    response = client.get(f"/reset-password/{token}")
    check("Повторный GET = 400", response.status_code == 400,
          f"status={response.status_code}")
    check("Сообщение «уже использована»", "использована".encode() in response.data)

    print("\n8. Неверный токен")
    response = client.get("/reset-password/" + "x" * 32)
    check("Неверный токен = 400", response.status_code == 400,
          f"status={response.status_code}")

    print("\n9. Повторный запрос и cooldown")
    before = len(mailer.recent_outbox(50))
    response = client.post("/forgot-password", data={"email": email})
    after = len(mailer.recent_outbox(50))
    check("Повторный запрос = 200", response.status_code == 200)
    check("Письмо повторно не отправлено (cooldown)", after == before,
          f"{before} -> {after}")

    print("\n10. Смена пароля уведомляет по почте")
    subjects = [str(item.get("subject", "")) for item in mailer.recent_outbox(30)]
    check("Есть письмо «Пароль Kildear изменён»",
          any("изменён" in subject for subject in subjects), str(subjects[:3]))

    with kapp.app.app_context():
        pro.PasswordReset.query.filter_by(user_id=user_id).delete()
        user = kapp.db.session.get(kapp.User, user_id)
        if user:
            kapp.db.session.delete(user)
        kapp.db.session.commit()

    print("\n" + "=" * 56)
    print(f"Проверок: {CHECKS['ok'] + CHECKS['fail']}, "
          f"успешно: {CHECKS['ok']}, ошибок: {CHECKS['fail']}")
    print("=" * 56)
    return 0 if CHECKS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
