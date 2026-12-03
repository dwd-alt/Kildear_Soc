"""РЈРґР°Р»СЏРµС‚ С‚РµСЃС‚РѕРІС‹С… РїРѕР»СЊР·РѕРІР°С‚РµР»РµР№, СЃРѕР·РґР°РЅРЅС‹С… smoke/e2e-РїСЂРѕРІРµСЂРєР°РјРё."""
import os
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "instance", "kildear.db")
PREFIXES = ("e2e_%", "dbg_user_%", "smoke_%")

con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
con.execute("PRAGMA foreign_keys=OFF")

ids = []
for pattern in PREFIXES:
    ids += [r[0] for r in con.execute("SELECT id FROM user WHERE username LIKE ?", (pattern,))]
print("test users:", ids)
if not ids:
    raise SystemExit("nothing to clean")

q = ",".join("?" * len(ids))


def run(sql, n=1):
    con.execute(sql, ids * n)


run(f"DELETE FROM message_reaction WHERE user_id IN ({q})")
run(f"DELETE FROM message_reaction WHERE message_id IN (SELECT id FROM message WHERE sender_id IN ({q}) OR receiver_id IN ({q}))", 2)
run(f"DELETE FROM message WHERE sender_id IN ({q}) OR receiver_id IN ({q})", 2)
run(f"DELETE FROM notification WHERE user_id IN ({q}) OR from_user_id IN ({q})", 2)
run(f"DELETE FROM post_likes WHERE user_id IN ({q})")
run(f"DELETE FROM comment WHERE user_id IN ({q})")
run(f"DELETE FROM post WHERE user_id IN ({q})")
run(f"DELETE FROM follows WHERE follower_id IN ({q}) OR followed_id IN ({q})", 2)
run(f"DELETE FROM blocks WHERE blocker_id IN ({q}) OR blocked_id IN ({q})", 2)
run(f"DELETE FROM group_chat_member WHERE user_id IN ({q})")
run(f"DELETE FROM group_chat_message WHERE sender_id IN ({q})")
run(f"DELETE FROM group_chat WHERE owner_id IN ({q})")
run(f"DELETE FROM group_members WHERE user_id IN ({q})")
run(f"DELETE FROM group_post WHERE user_id IN ({q})")
run(f'DELETE FROM "group" WHERE owner_id IN ({q})')
run(f"DELETE FROM channel_subs WHERE user_id IN ({q})")
run(f"DELETE FROM channel_post WHERE channel_id IN (SELECT id FROM channel WHERE owner_id IN ({q}))")
run(f"DELETE FROM channel WHERE owner_id IN ({q})")
run(f"DELETE FROM user_settings WHERE user_id IN ({q})")
run(f"DELETE FROM login_history WHERE user_id IN ({q})")
run(f"DELETE FROM report WHERE reporter_id IN ({q}) OR reported_user_id IN ({q})", 2)
run(f"DELETE FROM verification_request WHERE user_id IN ({q})")
run(f"DELETE FROM admin_application WHERE user_id IN ({q})")
run(f"DELETE FROM user_achievement WHERE user_id IN ({q})")
run(f'DELETE FROM "user" WHERE id IN ({q})')
con.commit()

print("remaining users:", con.execute("SELECT COUNT(*) FROM user").fetchone()[0])
for row in con.execute("SELECT id, username, is_admin FROM user"):
    print(" ", dict(row))

