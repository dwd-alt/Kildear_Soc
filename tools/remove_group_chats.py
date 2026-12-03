"""Удаляет функциональность групповых бесед из app.py."""
import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "app.py")

text = io.open(APP, encoding="utf-8").read()


def cut(start_marker, end_marker, replacement=""):
    start = text.find(start_marker)
    if start == -1:
        raise SystemExit(f"start marker not found: {start_marker[:60]}")
    end = text.find(end_marker, start)
    if end == -1:
        raise SystemExit(f"end marker not found: {end_marker[:60]}")
    return text[:start] + replacement + text[end:]


# 1. Модели бесед
text = cut('class GroupChat(db.Model):', 'class Group(db.Model):', '')

# 2. Маршруты бесед
text = cut('#  Group chats (групповые беседы)', '#  Video Feed')

# 3. Socket-обработчики бесед
text = cut('@socketio.on("join_group_chat")', '@socketio.on("join_user_room")')

io.open(APP, "w", encoding="utf-8").write(text)
print("ok, size", len(text))
