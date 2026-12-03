"""Заменяет старый блок звонков в chat.html на обёртку глобального модуля."""
import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = os.path.join(ROOT, "templates", "chat.html")

NEW = '''// ============================================================
// CALLS (глобальный модуль static/calls.js)
// ============================================================

function startCall(type) {
  if (window.KDCalls) {
    window.KDCalls.start(partnerId, partnerUsername, type || 'audio');
  } else if (typeof toast === 'function') {
    toast('Звонки не поддерживаются этим браузером', 'error');
  }
}

'''

text = io.open(P, encoding="utf-8").read()
start = text.find('// ============================================================\n// CALL FUNCTIONS (WebRTC)')
end = text.find('// ============================================================\n// HELPER FUNCTIONS', start)
if start == -1 or end == -1:
    raise SystemExit(f"markers not found: {start} {end}")
text = text[:start] + NEW + text[end:]
io.open(P, "w", encoding="utf-8").write(text)
print("ok, size", len(text))
