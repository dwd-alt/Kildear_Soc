"""Восстанавливает UTF-8 в шаблонах, повреждённых двойной перекодировкой.

Идея: строка-«кракозябра» — это UTF-8-байты, прочитанные как cp1251.
Обратное преобразование (cp1251 -> байты -> UTF-8) вернёт исходный текст.
Строки с нормальным русским текстом такое преобразование не проходят
(байты cp1251 не являются валидным UTF-8), поэтому остаются как есть.
"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = [
    os.path.join(ROOT, "templates", "base.html"),
    os.path.join(ROOT, "templates", "profile.html"),
]


def repair_line(line: str) -> str:
    try:
        raw = line.encode("cp1251")
        repaired = raw.decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return line
    # Не трогаем строки, где после преобразования остались «кракозябры»
    if any(marker in repaired for marker in ("РЎ", "Рџ", "СЃ", "вЂ")):
        return line
    return repaired


def main() -> int:
    for path in FILES:
        text = io.open(path, encoding="utf-8").read()
        fixed = "".join(repair_line(line) for line in text.splitlines(keepends=True))
        io.open(path, "w", encoding="utf-8", newline="").write(fixed)
        samples = [ln.strip() for ln in fixed.splitlines() if "Сообщения" in ln or "Подписчики" in ln]
        print(os.path.basename(path), "->", samples[:2])
    return 0


if __name__ == "__main__":
    sys.exit(main())
