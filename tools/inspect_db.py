"""Быстрый осмотр локальной SQLite-базы Kildear."""
import os
import sqlite3
import sys

DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "instance", "kildear.db")


def main() -> None:
    if not os.path.exists(DB):
        print("DB not found:", DB)
        return
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' order by name")]
    print("tables:", len(tables))
    for t in tables:
        try:
            cnt = con.execute(f'select count(*) from "{t}"').fetchone()[0]
        except Exception as exc:  # pragma: no cover
            cnt = f"err:{exc}"
        print(f"  {t:24} {cnt}")

    print("\nusers:")
    for row in con.execute("select id, username, email, is_admin, is_banned from user limit 20"):
        print(" ", dict(row))

    print("\nposts:")
    for row in con.execute("select id, user_id, substr(content,1,60) as c, media_type from post limit 10"):
        print(" ", dict(row))

    if "message" in tables:
        print("\nmessages:", con.execute("select count(*) from message").fetchone()[0])

    if "post" in tables:
        cols = [r[1] for r in con.execute("pragma table_info(post)")]
        print("\npost columns:", cols)


if __name__ == "__main__":
    sys.exit(main())
