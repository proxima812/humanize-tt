#!/usr/bin/env python3
"""Проверка пакета humanize-tt. Только стандартная библиотека Python 3.9+.

Запуск из корня репозитория: python3 scripts/validate.py

Проверяет:
- YAML в начале каждого skills/*/SKILL.md: name совпадает с папкой, есть
  description (блоком), license и metadata.version из трёх чисел;
- одну версию во всех SKILL.md, в первом заголовке CHANGELOG.md и в манифестах;
- одно описание в манифестах, равное первому предложению описания скилла;
- нумерацию паттернов «### N. Название» и ссылки §N, если паттерны уже есть;
- объём каждого SKILL.md в словах;
- татарский текст в SKILL.md и README.md: слова, где кириллица смешана
  с латиницей, и буквы соседних тюркских языков. Текст в `коде` не проверяется.
"""

from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN_SKILL = "humanize-tt"
# Каждое слово SKILL.md читается при каждом вызове, поэтому объём ограничен.
WORD_LIMIT = 6000
# Буквы башкирского и казахского алфавитов, которых нет в татарском.
FOREIGN_TURKIC = set("ҠҡҘҙҪҫҒғҚқҰұІі")

errors: list[str] = []


def fail(message: str) -> None:
    errors.append(message)


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        fail(f"Не удаётся прочитать {path.relative_to(ROOT)}: {error}")
        return ""


def read_json(path: Path) -> dict:
    text = read_text(path)
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        fail(f"Исправьте JSON в {path.relative_to(ROOT)}: {error}")
        return {}


def first_sentence(text: str) -> str:
    match = re.match(r"(.+?[.!?])(\s|$)", text)
    return match.group(1) if match else text


def script_of(char: str) -> str:
    name = unicodedata.name(char, "")
    if name.startswith("CYRILLIC"):
        return "cyrillic"
    if name.startswith("LATIN"):
        return "latin"
    return ""


def prose_lines(text: str) -> list[tuple[int, str]]:
    """Строки текста без блоков кода, `кода` в строке и адресов ссылок."""
    lines = []
    in_fence = False
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        line = re.sub(r"`[^`]*`", " ", line)
        line = re.sub(r"\]\([^)]*\)", "]", line)
        line = re.sub(r"https?://\S+", " ", line)
        lines.append((number, line))
    return lines


def check_tatar_text(path: Path, text: str) -> None:
    where = path.relative_to(ROOT)
    for number, line in prose_lines(text):
        for word in re.findall(r"\w+", line):
            scripts = {script_of(char) for char in word if char.isalpha()}
            if {"cyrillic", "latin"} <= scripts:
                fail(f"{where}:{number}: кириллица и латиница в одном слове: {word!r}")
        foreign = sorted({char for char in line if char in FOREIGN_TURKIC})
        if foreign:
            fail(
                f"{where}:{number}: буквы не из татарского алфавита: {' '.join(foreign)} "
                "(если они нужны как пример, возьмите их в `код`)"
            )


# Скиллы
skill_paths = sorted((ROOT / "skills").glob("*/SKILL.md"))
if not skill_paths:
    fail("Нет ни одного skills/*/SKILL.md")

versions: dict[str, str] = {}
main_description = ""
main_patterns: dict[int, str] = {}

for skill_path in skill_paths:
    where = skill_path.relative_to(ROOT)
    text = read_text(skill_path)
    front = re.match(r"\A---\n(.*?)\n---\n", text, re.DOTALL)
    if not front:
        fail(f"{where}: файл должен начинаться с YAML между строками ---")
        continue
    yaml_text = front.group(1)

    for unsupported in ("version:", "compatibility:", "allowed-tools:"):
        if re.search(rf"(?m)^{re.escape(unsupported)}", yaml_text):
            fail(f"{where}: уберите поле верхнего уровня {unsupported[:-1]}")

    name = re.search(r"(?m)^name:\s*(\S+)\s*$", yaml_text)
    folder = skill_path.parent.name
    if not name or name.group(1) != folder:
        fail(f"{where}: name должно совпадать с именем папки ({folder})")

    description = re.search(r"(?m)^description: \|\n((?:  .*\n?)+)", yaml_text)
    if not description:
        fail(f"{where}: запишите description блоком (description: |)")
    elif folder == MAIN_SKILL:
        main_description = " ".join(description.group(1).split())

    if not re.search(r"(?m)^license:\s*\S+", yaml_text):
        fail(f"{where}: укажите license")

    version = re.search(
        r'(?m)^\s+version:\s*["\']?([0-9]+\.[0-9]+\.[0-9]+)["\']?\s*$', yaml_text
    )
    if not version:
        fail(f"{where}: добавьте metadata.version из трёх чисел")
    else:
        versions[str(where)] = version.group(1)

    words = len(text.split())
    if words > WORD_LIMIT:
        fail(f"{where}: не больше {WORD_LIMIT} слов, сейчас {words}")

    headings = re.findall(r"(?m)^### ([0-9]+)\. (.+)$", text)
    numbers = [int(number) for number, _ in headings]
    repeated = sorted({number for number in numbers if numbers.count(number) > 1})
    if repeated:
        fail(f"{where}: номера паттернов повторяются: {repeated}")
    if numbers and numbers != list(range(1, len(numbers) + 1)):
        fail(f"{where}: нумеруйте паттерны с 1 подряд, без пропусков: {numbers}")
    references = sorted({int(number) for number in re.findall(r"§([0-9]+)", text)})
    missing = [number for number in references if not 1 <= number <= len(numbers)]
    if missing:
        fail(f"{where}: ссылки § ведут на несуществующие паттерны: {missing}")
    if folder == MAIN_SKILL:
        main_patterns = {int(number): title.strip() for number, title in headings}

    check_tatar_text(skill_path, text)

if not (ROOT / "skills" / MAIN_SKILL / "SKILL.md").is_file():
    fail(f"Нет основного скилла skills/{MAIN_SKILL}/SKILL.md")

# Версии
changelog = read_text(ROOT / "CHANGELOG.md")
changelog_version = re.search(r"(?m)^## ([0-9]+\.[0-9]+\.[0-9]+)", changelog)
if not changelog_version:
    fail("CHANGELOG.md: добавьте заголовок с версией вида «## 0.1.0»")
else:
    versions["CHANGELOG.md"] = changelog_version.group(1)

plugin = read_json(ROOT / ".claude-plugin" / "plugin.json")
marketplace = read_json(ROOT / ".claude-plugin" / "marketplace.json")
versions[".claude-plugin/plugin.json"] = str(plugin.get("version", ""))
for entry in marketplace.get("plugins", []):
    if "version" in entry:
        versions[f".claude-plugin/marketplace.json ({entry.get('name')})"] = str(
            entry["version"]
        )
if len(set(versions.values())) > 1:
    listed = "; ".join(f"{where}: {version or 'нет'}" for where, version in versions.items())
    fail(f"Версия должна быть одна во всех файлах: {listed}")

# Описания
if plugin.get("name") != MAIN_SKILL:
    fail(f".claude-plugin/plugin.json: name должно быть {MAIN_SKILL}")
descriptions = {str(plugin.get("description", ""))}
descriptions |= {str(entry.get("description", "")) for entry in marketplace.get("plugins", [])}
expected = first_sentence(main_description)
if descriptions != {expected}:
    fail(
        "Описание в манифестах должно совпадать с первым предложением описания "
        f"скилла: «{expected}»; сейчас {sorted(descriptions)}"
    )

# README
readme_path = ROOT / "README.md"
readme = read_text(readme_path)
check_tatar_text(readme_path, readme)
if main_patterns:
    rows = re.findall(r"(?m)^\| ([0-9]+) \| \*\*(.+?)\*\*", readme)
    readme_patterns = {int(number): title.strip() for number, title in rows}
    if sorted(readme_patterns) != sorted(main_patterns):
        fail(
            "README.md: перечислите в таблицах паттерны с 1 по "
            f"{len(main_patterns)}, каждый один раз: {sorted(readme_patterns)}"
        )
    renamed = [
        f"{number}: «{readme_patterns[number]}» вместо «{title}»"
        for number, title in main_patterns.items()
        if number in readme_patterns and readme_patterns[number] != title
    ]
    if renamed:
        fail("README.md: названия паттернов не совпадают со SKILL.md: " + "; ".join(renamed))

if errors:
    print("Найдены ошибки:", file=sys.stderr)
    for message in errors:
        print(f"- {message}", file=sys.stderr)
    sys.exit(1)

version = next(iter(versions.values()), "?")
pattern_note = (
    f"паттернов: {len(main_patterns)}" if main_patterns else "паттернов пока нет"
)
print(f"humanize-tt {version}: пакет в порядке ({pattern_note})")
