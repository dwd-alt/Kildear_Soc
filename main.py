"""Точка входа для запуска из PyCharm (Run 'main').

Можно запускать и `python app.py` — результат тот же.
"""
import os

from app import app, init_app, socketio

if __name__ == "__main__":
    init_app()
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "0") in ("1", "true", "yes")
    socketio.run(app, host="127.0.0.1", port=port, debug=debug, use_reloader=False,
                 allow_unsafe_werkzeug=True)
