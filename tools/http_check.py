import requests

for path in ("/healthz", "/login", "/register", "/calls", "/bookmarks", "/trending",
             "/settings/security", "/api/banners/active", "/maintenance"):
    r = requests.get("http://127.0.0.1:5000" + path, allow_redirects=False, timeout=10)
    print(f"{path:24} {r.status_code} {len(r.content)}")
