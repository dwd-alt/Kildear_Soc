"""Тест репостов, опросов, реакций, лайков комментариев и закрепления."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(ROOT, "instance", "social_test.db").replace("\\", "/"))
os.environ.setdefault("SECRET_KEY", "social-test-secret-0123456789abcdef")

import app as A  # noqa: E402

A.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
p = A.app.config["SQLALCHEMY_DATABASE_URI"].replace("sqlite:///", "")
if os.path.exists(p):
    os.remove(p)
A.init_app()

with A.app.app_context():
    for name in ("alice", "bob"):
        u = A.User(username=name, email=f"{name}@example.com", display_name=name.title())
        u.set_password("Password123")
        u.created_at = A.datetime.utcnow() - A.timedelta(days=30)
        A.db.session.add(u)
    A.db.session.commit()

c = A.app.test_client()
c.post("/login", data={"identifier": "alice", "password": "Password123"})

# Пост с опросом
r = c.post("/post/create", data={
    "content": "Какой язык учить?",
    "poll_question": "Какой язык?",
    "poll_options": "Python\nRust\nGo",
}, follow_redirects=True)
print("post+poll:", r.status_code)

with A.app.app_context():
    post = A.Post.query.filter_by(content="Какой язык учить?").first()
    poll = A.Poll.query.filter_by(post_id=post.id).first()
    print("poll:", bool(poll), "options:", poll.options.count() if poll else 0)
    post_id, poll_id = post.id, poll.id if poll else 0
    opt = poll.options.first()

r = c.post(f"/poll/{poll_id}/vote", json={"option_id": opt.id})
print("vote:", r.status_code, r.get_json().get("results", {}).get("total"))

# Репост от bob
b = A.app.test_client()
b.post("/login", data={"identifier": "bob", "password": "Password123"})
r = b.post(f"/post/{post_id}/repost", data={"content": "Согласен"}, follow_redirects=True)
print("repost:", r.status_code)
with A.app.app_context():
    repost = A.Post.query.filter_by(repost_of_id=post_id).first()
    print("repost created:", bool(repost))

# Реакция
r = c.post(f"/post/{post_id}/react", json={"emoji": "🔥"})
print("react:", r.status_code, len((r.get_json() or {}).get("reactions", [])))
r = c.post(f"/post/{post_id}/react", json={"emoji": "🔥"})
print("unreact:", r.status_code, len((r.get_json() or {}).get("reactions", [])))

# Комментарий и лайк
r = c.post(f"/post/{post_id}/comment", data={"content": "Python!"})
with A.app.app_context():
    comment = A.Comment.query.filter_by(post_id=post_id).order_by(A.Comment.id.desc()).first()
    comment_id = comment.id
r = b.post(f"/comment/{comment_id}/like")
print("comment like:", r.status_code, r.get_json())

# Закрепление
r = c.post(f"/post/{post_id}/pin", follow_redirects=True)
print("pin:", r.status_code, "Закреплённый пост" in r.get_data(as_text=True))

# Страница поста с опросом и реакциями
r = c.get(f"/post/{post_id}")
print("post page:", r.status_code, "poll-" in r.get_data(as_text=True))

