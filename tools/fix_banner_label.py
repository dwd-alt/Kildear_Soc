import io
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = os.path.join(ROOT, "templates", "base.html")

lines = io.open(P, encoding="utf-8", newline="").read().splitlines(keepends=True)
changed = 0
for i, line in enumerate(lines):
    if "fa-bullhorn" in line:
        lines[i] = re.sub(r"(fa-bullhorn\"></i>\s*).*", r"\1Инфо-баннеры", line, count=1)
        if not lines[i].endswith("\n"):
            lines[i] += "\n"
        changed += 1
io.open(P, "w", encoding="utf-8", newline="").write("".join(lines))
print("changed", changed)
