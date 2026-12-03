"""Статический анализ шаблонов: какие url_for/static ссылки используются и есть ли они в app.py."""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "app.py")
TPL = os.path.join(ROOT, "templates")

url_for_re = re.compile(r"url_for\(\s*[\"']([^\"']+)[\"']")


def app_endpoints() -> set:
    """Список endpoint'ов из живого приложения, с откатом на статический разбор.

    Маршруты Kildear PRO объявлены внутри kildear_pro.py, поэтому регулярка по
    app.py их не видит. Импортируем приложение (без обращения к БД) и берём
    реальную карту маршрутов.
    """
    try:
        if ROOT not in sys.path:
            sys.path.insert(0, ROOT)
        os.environ.setdefault("SECRET_KEY", "link-check-secret-key-0123456789")
        os.environ.setdefault(
            "DATABASE_URL",
            "sqlite:///" + os.path.join(ROOT, "instance", "links.db").replace("\\", "/"),
        )
        import app as A  # noqa: E402

        return {rule.endpoint for rule in A.app.url_map.iter_rules()}
    except Exception as exc:  # pragma: no cover
        print(f"(предупреждение: не удалось импортировать app: {exc}; статический режим)")
        return _static_endpoints()


def _static_endpoints() -> set:
    src = open(APP, encoding="utf-8").read().splitlines()
    names = set()
    for i, line in enumerate(src):
        m = re.match(r"\s*def\s+(\w+)\s*\(", line)
        if not m:
            continue
        window = "\n".join(src[max(0, i - 8):i])
        if "@app.route" in window or "@socketio.on" in window:
            names.add(m.group(1))
        for em in re.finditer(r"endpoint\s*=\s*[\"']([^\"']+)[\"']", window):
            names.add(em.group(1))
    return names


def template_urls() -> dict:
    used = {}
    for dirpath, _dirs, files in os.walk(TPL):
        for f in files:
            if not f.endswith(".html"):
                continue
            p = os.path.join(dirpath, f)
            text = open(p, encoding="utf-8", errors="ignore").read()
            for name in url_for_re.findall(text):
                used.setdefault(name, []).append(os.path.relpath(p, ROOT))
    return used


def main() -> int:
    endpoints = app_endpoints()
    used = template_urls()
    missing = {k: v for k, v in used.items() if k not in endpoints and k != "static"}
    print(f"endpoints: {len(endpoints)}; url_for names: {len(used)}; missing: {len(missing)}")
    for k in sorted(missing):
        files = sorted(set(missing[k]))
        print(f"  {k:30} -> {', '.join(files[:2])}{' ...' if len(files) > 2 else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
