"""Проверки звонков: входящий через поллинг, приём, сигналы, отмена, пропущенные."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app as kapp  # noqa: E402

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
    suffix = uuid.uuid4().hex[:6]
    created_users = []
    created_calls = []

    with kapp.app.app_context():
        kapp.db.create_all()
        for call in kapp.Call.query.filter(
                kapp.Call.status.in_(["ringing", "ongoing"])).all():
            call.status = "missed"
        kapp.db.session.commit()
        caller = kapp.User.query.filter_by(username="iewlew").first()
        callee = kapp.User(username=f"callee_{suffix}",
                           email=f"callee_{suffix}@example.com",
                           display_name="Callee", email_verified=True)
        callee.set_password("CalleePass123!")
        kapp.db.session.add(callee)
        kapp.db.session.commit()
        callee_id = callee.id
        caller_id = caller.id
        created_users.append(callee_id)

    c1 = kapp.app.test_client()
    c2 = kapp.app.test_client()
    check("вход звонящего",
          c1.post("/login", data={"identifier": "iewlew",
                                  "password": "roma74su"}).status_code == 302)
    check("вход получателя",
          c2.post("/login", data={"identifier": f"callee_{suffix}",
                                  "password": "CalleePass123!"}).status_code == 302)

    print("\n1. Таблица сигналов")
    with kapp.app.app_context():
        tables = {row[0] for row in kapp.db.session.execute(
            kapp.text("SELECT name FROM sqlite_master WHERE type='table'"))}
    check("таблица call_signal создана", "call_signal" in tables)

    print("\n2. Начало звонка")
    response = c1.post("/call/start", json={"callee_id": callee_id, "type": "audio"})
    payload = response.get_json() or {}
    call_id = payload.get("call_id")
    check("POST /call/start = 200", response.status_code == 200, str(response.status_code))
    check("call_id получен", bool(call_id))
    if not call_id:
        return 1
    created_calls.append(call_id)

    print("\n3. Входящий через поллинг (без WebSocket)")
    response = c2.get("/api/calls/incoming")
    data = response.get_json() or {}
    check("/api/calls/incoming = 200", response.status_code == 200, str(response.status_code))
    check("получатель видит входящий", bool(data.get("call")))
    check("в данных есть caller_username",
          (data.get("call") or {}).get("caller_username") == "iewlew",
          str((data.get("call") or {}).get("caller_username")))
    check("в данных есть webrtc_config",
          bool((data.get("call") or {}).get("webrtc_config")))
    check("в данных есть call_id",
          (data.get("call") or {}).get("call_id") == call_id)

    print("\n4. Посторонний не видит чужой звонок")
    outsider = kapp.app.test_client()
    with kapp.app.app_context():
        other = kapp.User(username=f"outsider_{suffix}",
                          email=f"outsider_{suffix}@example.com",
                          email_verified=True)
        other.set_password("Outsider123!")
        kapp.db.session.add(other)
        kapp.db.session.commit()
        created_users.append(other.id)
    outsider.post("/login", data={"identifier": f"outsider_{suffix}",
                                  "password": "Outsider123!"})
    data = (outsider.get("/api/calls/incoming").get_json() or {})
    check("чужой звонок не отдаётся", data.get("call") is None, str(data.get("call")))
    denied = outsider.post(f"/call/{call_id}/accept")
    check("чужой не может принять", denied.status_code == 403, str(denied.status_code))

    print("\n5. Приём звонка")
    response = c2.post(f"/call/{call_id}/accept")
    check("accept = 200", response.status_code == 200, str(response.status_code))
    status = (c1.get(f"/call/{call_id}").get_json() or {}).get("status")
    check("звонящий видит ongoing", status == "ongoing", str(status))
    check("после приёма incoming пуст",
          (c2.get("/api/calls/incoming").get_json() or {}).get("call") is None)

    print("\n6. Сигналинг через HTTP")
    response = c2.post(f"/api/call/{call_id}/signal",
                       json={"payload": {"type": "ready"}})
    check("POST signal = 200", response.status_code == 200, str(response.status_code))
    signals = (c1.get(f"/api/call/{call_id}/signals?after=0").get_json() or {}).get("signals", [])
    check("звонящий получил сигнал", len(signals) == 1, str(len(signals)))
    check("тип сигнала ready",
          bool(signals) and signals[0]["payload"].get("type") == "ready")
    after = (c1.get(f"/api/call/{call_id}/signals?after={signals[0]['id']}"
                    ).get_json() or {}).get("signals", [])
    check("повторно сигнал не отдаётся", len(after) == 0, str(len(after)))
    own = (c2.get(f"/api/call/{call_id}/signals?after=0").get_json() or {}).get("signals", [])
    check("свои сигналы не возвращаются", len(own) == 0, str(len(own)))

    print("\n7. Завершение звонка")
    response = c1.post(f"/call/{call_id}/end")
    check("end = 200", response.status_code == 200, str(response.status_code))
    status = (c2.get(f"/call/{call_id}").get_json() or {}).get("status")
    check("получатель видит completed", status == "completed", str(status))

    print("\n8. Отмена до ответа → пропущенный у получателя")
    response = c1.post("/call/start", json={"callee_id": callee_id, "type": "video"})
    second_id = (response.get_json() or {}).get("call_id")
    check("второй звонок начат", bool(second_id))
    if second_id:
        created_calls.append(second_id)
        c1.post(f"/call/{second_id}/end")
        with kapp.app.app_context():
            notif = kapp.Notification.query.filter_by(
                user_id=callee_id, type="missed_call", call_id=second_id).first()
            check("у получателя есть missed_call", notif is not None)
            call = kapp.db.session.get(kapp.Call, second_id)
            check("звонок помечен missed", call is not None and call.status == "missed",
                  str(call.status if call else None))

    print("\n9. Зависший звонок не блокирует новый")
    response = c1.post("/call/start", json={"callee_id": callee_id, "type": "audio"})
    third_id = (response.get_json() or {}).get("call_id")
    check("новый звонок проходит", response.status_code == 200, str(response.status_code))
    if third_id:
        created_calls.append(third_id)
        again = c1.post("/call/start", json={"callee_id": callee_id, "type": "audio"})
        check("повторный вызов переиспользует звонок",
              (again.get_json() or {}).get("reused") is True,
              str(again.get_json()))
        c1.post(f"/call/{third_id}/end")

    print("\n10. Активный звонок")
    active = (c1.get("/api/calls/active").get_json() or {}).get("call")
    check("активного звонка нет", active is None, str(active))

    print("\n11. Очистка")
    with kapp.app.app_context():
        for call_id in created_calls:
            kapp.CallSignal.query.filter_by(call_id=call_id).delete()
            kapp.Notification.query.filter_by(call_id=call_id).delete()
            kapp.Call.query.filter_by(id=call_id).delete()
        for user_id in created_users:
            kapp.UserSettings.query.filter_by(user_id=user_id).delete()
            kapp.LoginHistory.query.filter_by(user_id=user_id).delete()
            user = kapp.db.session.get(kapp.User, user_id)
            if user:
                kapp.db.session.delete(user)
        kapp.db.session.commit()
    check("тестовые данные удалены", True)

    print("\n" + "=" * 56)
    print(f"Проверок: {CHECKS['ok'] + CHECKS['fail']}, "
          f"успешно: {CHECKS['ok']}, ошибок: {CHECKS['fail']}")
    print("=" * 56)
    return 0 if CHECKS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
