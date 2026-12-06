"""Production-запуск Kildear.

Зачем: `python main.py` поднимает dev-сервер Werkzeug — он однопоточный
и медленный под нагрузкой. Для сервера используйте этот файл.

Установка:
    pip install waitress

Запуск:
    python serve.py            # 127.0.0.1:5000 (за nginx)
    HOST=0.0.0.0 PORT=5000 python serve.py

Почему waitress: чистый Python, работает на Windows и Linux без компиляции.
Flask-SocketIO в режиме threading поверх waitress работает через long-polling;
для полноценного WebSocket на Linux можно поставить eventlet/gevent —
тогда используйте `python main.py` (socketio.run сам выберет нужный режим).
"""

from __future__ import annotations

import os
import sys


def main() -> int:
    try:
        from waitress import serve
    except ImportError:
        print("Нужен waitress:  pip install waitress")
        return 2

    from app import app, init_app

    init_app()

    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    threads = int(os.environ.get("THREADS", "8"))

    print("=" * 60)
    print("  Kildear — production (waitress)")
    print(f"  http://{host}:{port}   потоков: {threads}")
    print("=" * 60)

    serve(app, host=host, port=port, threads=threads, channel_timeout=120)
    return 0


if __name__ == "__main__":
    sys.exit(main())
