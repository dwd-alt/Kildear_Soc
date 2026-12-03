"""Проверяет, что все Jinja-шаблоны компилируются."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("SECRET_KEY", "template-check-secret-0123456789abcdef")

import app as A  # noqa: E402

errors = 0
count = 0
for dirpath, _dirs, files in os.walk(os.path.join(ROOT, "templates")):
    for name in files:
        if not name.endswith(".html"):
            continue
        rel = os.path.relpath(os.path.join(dirpath, name), os.path.join(ROOT, "templates")).replace("\\", "/")
        count += 1
        try:
            A.app.jinja_env.get_template(rel)
        except Exception as exc:
            errors += 1
            print(f"[FAIL] {rel}: {type(exc).__name__}: {str(exc).splitlines()[0]}")
print(f"templates: {count}, errors: {errors}")
sys.exit(1 if errors else 0)
