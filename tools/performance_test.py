"""Проверки скорости: сжатие, кэш статики, неблокирующие ресурсы."""

from __future__ import annotations

import sys
import time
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
    client = kapp.app.test_client()
    client.post("/login", data={"identifier": "iewlew", "password": "roma74su"})

    print("1. Сжатие HTML")
    page = client.get("/", headers={"Accept-Encoding": "gzip"})
    raw = client.get("/")
    check("HTML отдаётся gzip", page.headers.get("Content-Encoding") == "gzip",
          str(page.headers.get("Content-Encoding")))
    ratio = len(page.data) / max(1, len(raw.data))
    check("сжатие заметное (>30%)", ratio < 0.7, f"ratio={ratio:.2f}")
    check("есть Vary: Accept-Encoding",
          "Accept-Encoding" in (page.headers.get("Vary") or ""),
          str(page.headers.get("Vary")))

    print("\n2. Сжатие статики")
    for asset in ("/static/main.js", "/static/calls.js", "/static/pro.css"):
        response = client.get(asset, headers={"Accept-Encoding": "gzip"})
        check(f"{asset} gzip",
              response.headers.get("Content-Encoding") == "gzip",
              str(response.headers.get("Content-Encoding")))
        check(f"{asset} кэш на неделю",
              "max-age=604800" in (response.headers.get("Cache-Control") or ""),
              str(response.headers.get("Cache-Control")))

    print("\n3. bfcache для HTML")
    check("HTML не запрещает bfcache",
          "no-store" not in (page.headers.get("Cache-Control") or ""),
          str(page.headers.get("Cache-Control")))

    print("\n4. Неблокирующие внешние ресурсы")
    html = raw.get_data(as_text=True)
    check("VK SDK убран", "vkid" not in html)
    check("html5-qrcode не в base", "html5-qrcode" not in html)
    check("Bootstrap JS с defer", 'defer src="https://cdn.jsdelivr.net/npm/bootstrap' in html)
    check("шрифты не блокируют", 'media="print"' in html)
    check("socket.io грузится асинхронно", "kdsocketready" in html)
    check("есть dns-prefetch", "dns-prefetch" in html)

    print("\n5. QR-страница не сломана")
    qr = client.get("/qr/scan")
    check("/qr/scan = 200", qr.status_code == 200, str(qr.status_code))
    check("html5-qrcode на своей странице",
          "html5-qrcode" in qr.get_data(as_text=True))

    print("\n6. Скорость ответов")
    timings = {}
    for path in ("/", "/chat", "/people"):
        client.get(path)  # прогрев
        start = time.perf_counter()
        for _ in range(5):
            client.get(path)
        timings[path] = (time.perf_counter() - start) / 5 * 1000
    for path, ms in timings.items():
        check(f"{path} быстрее 150 мс", ms < 150, f"{ms:.0f} мс")

    print("\n" + "=" * 56)
    print(f"Проверок: {CHECKS['ok'] + CHECKS['fail']}, "
          f"успешно: {CHECKS['ok']}, ошибок: {CHECKS['fail']}")
    print("=" * 56)
    return 0 if CHECKS["fail"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
