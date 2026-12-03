"""Заменяет блок звонков в app.py на улучшенную реализацию."""
import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "app.py")

NEW = '''# ──────────────────────────────────────────────────────────────────────────────
#  Call Routes (WebRTC signaling)
# ──────────────────────────────────────────────────────────────────────────────

def _webrtc_config() -> dict:
    """ICE-серверы: STUN всегда, TURN — если задан в окружении."""
    servers = [
        {'urls': 'stun:stun.l.google.com:19302'},
        {'urls': 'stun:stun1.l.google.com:19302'},
    ]
    turn_url = os.environ.get('TURN_URL', '').strip()
    if turn_url:
        servers.append({
            'urls': turn_url,
            'username': os.environ.get('TURN_USERNAME', ''),
            'credential': os.environ.get('TURN_PASSWORD', ''),
        })
    return {'iceServers': servers}


def _active_call_for(user_id: int):
    return Call.query.filter(
        Call.status.in_(['ringing', 'ongoing']),
        or_(Call.caller_id == user_id, Call.callee_id == user_id)
    ).first()


@app.route("/call/start", methods=["POST"])
@login_required
@limiter.limit("30 per hour")
def start_call():
    try:
        data = request.get_json(silent=True) or {}
        callee_id = data.get('callee_id')
        call_type = data.get('type', 'audio')
        if call_type not in ('audio', 'video'):
            call_type = 'audio'
        callee = User.query.get_or_404(callee_id)
        if callee.id == current_user.id:
            return jsonify({"error": "Cannot call yourself"}), 400
        if current_user.is_blocked(callee):
            return jsonify({"error": "Cannot call blocked user"}), 403
        if not callee.is_online:
            return jsonify({"error": "Пользователь не в сети"}), 409
        if _active_call_for(current_user.id) or _active_call_for(callee.id):
            return jsonify({"error": "User is already in a call"}), 409

        call = Call(caller_id=current_user.id, callee_id=callee.id,
                    call_type=call_type, status='ringing')
        db.session.add(call)
        db.session.commit()

        config = _webrtc_config()
        socketio.emit("incoming_call", {
            "call_id": call.id, "caller_id": current_user.id,
            "caller_username": current_user.username,
            "caller_display_name": current_user.display_name or current_user.username,
            "caller_avatar": current_user.avatar_url,
            "type": call_type, "webrtc_config": config,
        }, room=f"user_{callee.id}")
        return jsonify({"success": True, "call_id": call.id, "webrtc_config": config})
    except Exception as e:
        logger.exception("Error starting call: %s", e)
        return jsonify({"error": "Не удалось начать звонок"}), 500


@app.route("/call/<int:call_id>", methods=["GET"])
@login_required
def get_call(call_id):
    call = Call.query.get_or_404(call_id)
    if current_user.id not in (call.caller_id, call.callee_id):
        return jsonify({"error": "Not authorized"}), 403
    other_id = call.callee_id if current_user.id == call.caller_id else call.caller_id
    other = db.session.get(User, other_id)
    return jsonify({
        "id": call.id, "status": call.status, "type": call.call_type,
        "role": "caller" if current_user.id == call.caller_id else "callee",
        "peer": {"id": other.id, "username": other.username,
                 "display_name": other.display_name or other.username,
                 "avatar": other.avatar_url},
        "webrtc_config": _webrtc_config(),
    })


@app.route("/call/<int:call_id>/accept", methods=["POST"])
@login_required
def accept_call(call_id):
    call = Call.query.get_or_404(call_id)
    if call.callee_id != current_user.id:
        return jsonify({"error": "Not authorized"}), 403
    if call.status != 'ringing':
        return jsonify({"error": "Звонок уже завершён"}), 409
    call.status = 'ongoing'
    call.started_at = datetime.utcnow()
    db.session.commit()
    socketio.emit("call_accepted", {
        "call_id": call.id, "accepted_by": current_user.id, "type": call.call_type,
    }, room=f"user_{call.caller_id}")
    return jsonify({"success": True, "type": call.call_type})


@app.route("/call/<int:call_id>/reject", methods=["POST"])
@login_required
def reject_call(call_id):
    call = Call.query.get_or_404(call_id)
    if call.callee_id != current_user.id:
        return jsonify({"error": "Not authorized"}), 403
    call.status = 'rejected'
    call.ended_at = datetime.utcnow()
    db.session.commit()
    socketio.emit("call_rejected", {"call_id": call.id, "rejected_by": current_user.id},
                  room=f"user_{call.caller_id}")
    return jsonify({"success": True})


@app.route("/call/<int:call_id>/end", methods=["POST"])
@login_required
def end_call(call_id):
    call = Call.query.get_or_404(call_id)
    if current_user.id not in (call.caller_id, call.callee_id):
        return jsonify({"error": "Not authorized"}), 403
    was_ongoing = call.status == 'ongoing'
    call.status = 'completed' if was_ongoing else ('missed' if call.status == 'ringing' else call.status)
    call.ended_at = datetime.utcnow()
    if call.started_at:
        call.duration = max(0, int((call.ended_at - call.started_at).total_seconds()))
    db.session.commit()
    other_id = call.callee_id if current_user.id == call.caller_id else call.caller_id
    socketio.emit("call_ended", {
        "call_id": call.id, "ended_by": current_user.id, "duration": call.duration,
    }, room=f"user_{other_id}")
    return jsonify({"success": True, "duration": call.duration})


@app.route("/calls")
@login_required
def calls_page():
    calls = (Call.query.filter(or_(Call.caller_id == current_user.id, Call.callee_id == current_user.id))
             .order_by(Call.started_at.desc()).limit(100).all())
    items = []
    for call in calls:
        other = db.session.get(User, call.callee_id if current_user.id == call.caller_id else call.caller_id)
        if not other:
            continue
        items.append({"call": call, "other": other,
                      "outgoing": call.caller_id == current_user.id})
    return render_template("calls.html", items=items)


@app.route("/call/history")
@login_required
def call_history():
    calls = Call.query.filter(or_(Call.caller_id == current_user.id, Call.callee_id == current_user.id)
                              ).order_by(Call.started_at.desc()).limit(50).all()
    call_list = []
    for call in calls:
        other = db.session.get(User, call.caller_id if call.callee_id == current_user.id else call.callee_id)
        if not other:
            continue
        call_list.append({
            "id": call.id, "other_user": {"id": other.id, "username": other.username,
                                          "display_name": other.display_name, "avatar": other.avatar_url},
            "type": call.call_type, "status": call.status, "duration": call.duration,
            "started_at": call.started_at.isoformat(), "is_outgoing": call.caller_id == current_user.id,
        })
    return jsonify({"calls": call_list})


'''

start = text = io.open(APP, encoding="utf-8").read()
i = start.find('# ──────────────────────────────────────────────────────────────────────────────\n#  Call Routes')
j = start.find('# ================================================================\n# ДОБАВЛЕНЫ ЭНДПОИНТЫ ДЛЯ ОТПРАВКИ ФОТО В ЧАТЕ')
if i == -1 or j == -1:
    raise SystemExit(f"markers not found {i} {j}")
text = start[:i] + NEW + text[j:]
io.open(APP, "w", encoding="utf-8").write(text)
print("replaced, size", len(text))
