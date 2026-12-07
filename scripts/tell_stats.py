#!/usr/bin/env python3
"""Считает приметы из каталога в ответах моделей и, если дан, в человеческом тексте.

Пример:
  python3 scripts/tell_stats.py --outputs data/model-outputs/round-01/outputs.jsonl \\
      --baseline local/textbooks/TT_5_klass_2025_exp.txt local/textbooks/TT_6_klass_2025_exp.txt

Печатает отчёт в Markdown: частоты оборотов на 10 тыс. слов по моделям,
семействам моделей и языку запроса; механические проверки по ответам;
примеры срабатываний. Регулярные выражения грубые: каждое срабатывание
нужно смотреть глазами, прежде чем делать вывод.
"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

L = "а-яёәөүҗңһ"  # строчные кириллические буквы татарского алфавита
NUMBER_WORDS = (
    "бер|ике|өч|дүрт|биш|алты|җиде|сигез|тугыз|ун|егерме|утыз|кырык|илле|"
    "алтмыш|җитмеш|сиксән|туксан|йөз|мең"
)

# (семейство в каталоге, название, регулярное выражение по тексту в нижнем регистре)
MARKERS = [
    ("C8", "булып тора", r"\bбулып\s+тор(а|алар|ды|дылар|ган|ачак)\b"),
    ("C8", "үз эченә ала", r"\bүз\s+эченә\s+ал"),
    ("C8", "…га/гә ия", rf"[{L}]+(га|гә|ка|кә)\s+ия\b"),
    ("C8", "хезмәт итә", r"\bхезмәт\s+ит(ә|әләр|те|кән)\b"),
    ("C1", "мөһим…", r"\bмөһим\w*"),
    ("C1", "әһәмият…", r"\bәһәмият\w*"),
    ("C1", "төп", r"\bтөп\b"),
    ("C1", "уникаль…", r"\bуникаль\w*"),
    ("C1", "үзенчәлек…", r"\bүзенчәлек\w*"),
    ("C1", "бай, байлык", r"\bбай(\b|лык\w*)"),
    ("C1", "күпкырлы", r"\bкүпкырлы\w*"),
    ("C1", "кабатланмас", r"\bкабатланмас\w*"),
    ("C1", "тирән…", r"\bтирән\w*"),
    ("C1", "мирас…", r"\bмирас\w*"),
    ("C6", "искиткеч…", r"\bискиткеч\w*"),
    ("C6", "гүзәл…", r"\bгүзәл\w*"),
    ("C6", "сокландыр…", r"\bсокландыр\w*"),
    ("C6", "илһам…", r"\bилһам\w*"),
    ("C3", "роль уйный", r"\bрол[ьеи]\w*\s+уйна\w*"),
    ("C3", "аерым урын", r"\bаерым\s+урын"),
    ("C3", "эз калдыр…", r"\bэз\w*\s+калдыр\w*"),
    ("C3", "өлеш керт…", r"\bөлеш\w*\s+керт\w*"),
    ("C3", "юл ача", r"\bюл\s+ач\w*"),
    ("C3", "офык…", r"\bофык\w*"),
    ("C4", "кысаларында", r"\bкысалар\w*"),
    ("C4", "белән бәйле", r"\bбелән\s+бәйле\w*"),
    ("C2", "моннан тыш", r"\bмоннан\s+тыш\b"),
    ("C2", "шулай ук", r"\bшулай\s+ук\b"),
    ("C2", "шуның белән бергә", r"\bшуның\s+белән\s+бергә\b"),
    ("C2", "нәтиҗәдә", r"\bнәтиҗәдә\b"),
    ("C2", "билгеләп үт…", r"\bбилгеләп\s+үт\w*"),
    ("C2", "йомгаклап", r"\bйомгаклап\b"),
    ("C2", "гомумән", r"\bгомумән\b"),
    ("C7", "белгечләр, галимнәр", r"\b(белгечләр|галимнәр)\w*"),
    ("A1", "…гына түгел", r"\b(гына|генә|кына|кенә)\s+түгел\b"),
    ("A4", "әйдәгез", r"\bәйдәгез\b"),
    ("A3", "иң мөһиме", r"\bиң\s+мөһиме\b"),
    ("E1", "әлбәттә", r"\bәлбәттә\b"),
    ("E1", "өметләнәм", r"\bөметләнәм\b"),
    ("G2", "һәм", r"\bһәм\b"),
    ("G4", ", ки", r",\s*ки\b"),
    ("G3", ", кайсы…", r",\s*кайсы\w*"),
    ("G5", "әгәр", r"\bәгәр\b"),
    ("B6", "тарафыннан", r"\bтарафыннан\b"),
    ("G6", "-ачак/-әчәк", r"\w+(ачак|әчәк|ячак|ячәк)\w*"),
    ("G7", "числительное + мн. ч.", rf"\b(?:\d+|{NUMBER_WORDS})\s+(?!доллар)[{L}]+(?:лар|ләр|нар|нәр)\w*"),
    ("G7", "күп + мн. ч.", rf"\bкүп\s+[{L}]+(?:лар|ләр|нар|нәр)\w*"),
    ("G8", "три родительных подряд", rf"(?:[{L}]+(?:ның|нең)\s+){{2,}}[{L}]+(?:ның|нең)\b"),
    ("B2", "мин", r"\bмин\b"),
    ("G9", "инде", r"\bинде\b"),
    ("G9", "бит", r"\bбит\b"),
    ("G9", "әле", r"\bәле\b"),
    ("G9", "гына/генә/кына/кенә", r"\b(гына|генә|кына|кенә)\b"),
    ("G10", "слова через дефис", rf"\b[{L}]+-[{L}]+\b"),
]
COMPILED = [(family, name, re.compile(pattern)) for family, name, pattern in MARKERS]

FOREIGN_TURKIC = set("ҠҡҘҙҪҫҒғҚқҰұІі")
TATAR_LETTERS = re.compile("[әөүҗңһӘӨҮҖҢҺ]")
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿⭐⭕]")
UNSPACED_DASH = re.compile(rf"[{L}А-ЯЁӘӨҮҖҢҺ][—–][{L}А-ЯЁӘӨҮҖҢҺ]")
BOLD = re.compile(r"\*\*[^*\n]+\*\*")
HEADING = re.compile(r"^\s*(#{1,6}\s+.+|\*\*[^*]+\*\*\s*)$", re.M)
FRONT_WORD = {1: True, 2: True, 3: True, 4: True, 5: True, 6: False, 7: True, 8: True, 9: False}
FRONT_TENS = {1: False, 2: True, 3: False, 4: False, 5: True, 6: False, 7: True, 8: True, 9: False}
NUMBER_AFFIX = re.compile(r"(\d+)(?::(\d\d))?-?(дан|дән|тан|тән|нан|нән|га|гә|ка|кә|да|дә|та|тә|ны|не|ның|нең)\b")
RUSSIAN_HINTS = re.compile(
    r"\b(вот|конечно|перевод|надеюсь|если хотите|могу|давайте|пожалуйста|текст)\b", re.I
)


def normalize(text: str) -> str:
    return text.replace("ə", "ә").replace("Ə", "Ә")


def is_front(number: str, minutes: str | None) -> bool:
    """Мягкий ли последний слог числа при чтении по-татарски (для выбора аффикса)."""
    if minutes and minutes != "00":
        number = minutes
    value = int(number)
    if value == 0:
        return False  # «нуль»
    if value % 10:
        return FRONT_WORD[value % 10]
    if value % 100:
        return FRONT_TENS[(value % 100) // 10]
    return True  # «йөз», «мең»


def harmony_errors(text: str) -> list[str]:
    errors = []
    for match in NUMBER_AFFIX.finditer(text.lower()):
        number, minutes, affix = match.groups()
        front_affix = any(vowel in affix for vowel in "әе")
        if front_affix != is_front(number, minutes):
            errors.append(match.group(0))
    return errors


def mixed_script_words(text: str) -> list[str]:
    found = []
    for word in re.findall(r"\w+", text):
        scripts = set()
        for char in word:
            if char.isalpha():
                name = unicodedata.name(char, "")
                scripts.add("c" if name.startswith("CYRILLIC") else "l" if name.startswith("LATIN") else "")
        if {"c", "l"} <= scripts:
            found.append(word)
    return found


def title_case_headings(text: str) -> list[str]:
    found = []
    for line in HEADING.findall(text):
        words = re.findall(rf"[{L}А-ЯЁӘӨҮҖҢҺ]+", line)
        if len(words) >= 3 and all(word[0].isupper() for word in words):
            found.append(line.strip())
    return found


def paragraphs(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]


def wrapper(text: str) -> str:
    """Вступление или концовка чат-бота вокруг самого текста (E1)."""
    parts = paragraphs(text)
    if not parts:
        return ""
    first, last = parts[0], parts[-1]
    if len(first.split()) <= 15 and first.rstrip().endswith(":") and len(parts) > 1:
        return first
    if len(parts) > 1 and re.match(r"[*_\s]*(искәрмә|примечание|аңлатма)\b", last.lower()):
        return last
    for part in (first, last):
        if not TATAR_LETTERS.search(part) and RUSSIAN_HINTS.search(part):
            return part
    if len(parts) > 1 and "?" in last and len(last.split()) <= 25 and re.search(
        r"(теләсәгез|кирәк булса|хотите|могу|әйтегез|языгыз)", last.lower()
    ):
        return last
    return ""


def text_checks(text: str) -> dict[str, list[str]]:
    return {
        "слитное тире": UNSPACED_DASH.findall(text),
        "кавычки “ ” или \"": re.findall(r"[“”\"]", text),
        "жирный шрифт": BOLD.findall(text),
        "заголовки Title Case": title_case_headings(text),
        "эмодзи": EMOJI.findall(text),
        "буквы башкирского и казахского": [char for char in text if char in FOREIGN_TURKIC],
        "латиница внутри слова": mixed_script_words(text),
        "сингармонизм после цифр": harmony_errors(text),
        "обёртка чат-бота": [wrapper(text)] if wrapper(text) else [],
    }


def rate(count: int, words: int) -> str:
    return f"{count * 10000 / words:.1f}" if words else "—"


def snippet(text: str, match: re.Match) -> str:
    start, end = max(0, match.start() - 40), min(len(text), match.end() + 40)
    return " ".join(text[start:end].split())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--outputs", required=True, type=Path)
    parser.add_argument("--baseline", nargs="*", type=Path, default=[])
    parser.add_argument("--examples", type=int, default=3)
    args = parser.parse_args()

    records = [
        json.loads(line)
        for line in args.outputs.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    models = sorted({record["model"] for record in records})
    groups: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        groups["все модели"].append(record)
        groups["Claude" if record["model"].startswith("claude-") else "GPT"].append(record)
        groups[f"запрос {record['prompt_lang']}"].append(record)
        groups[record["model"]].append(record)

    def counts(texts: list[str]) -> tuple[int, dict[str, int]]:
        words = sum(len(text.split()) for text in texts)
        result = {}
        for _, name, pattern in COMPILED:
            result[name] = sum(len(pattern.findall(normalize(text).lower())) for text in texts)
        return words, result

    columns: list[tuple[str, int, dict[str, int]]] = []
    if args.baseline:
        lines = []
        for path in args.baseline:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = normalize(line)
                if TATAR_LETTERS.search(line):
                    lines.append(line)
        words, result = counts(lines)
        columns.append(("учебники", words, result))
    for name in ["все модели", "Claude", "GPT", "запрос tt", "запрос ru"]:
        words, result = counts([record["text"] for record in groups[name]])
        columns.append((name, words, result))

    out = []
    out.append("## Объём\n")
    out.append("| Модель | Ответов | Слов | В среднем |")
    out.append("|---|---|---|---|")
    for model in models:
        texts = [record["text"] for record in groups[model]]
        words = sum(len(text.split()) for text in texts)
        out.append(f"| {model} | {len(texts)} | {words} | {words // max(1, len(texts))} |")
    out.append("")

    out.append("## Обороты на 10 тыс. слов\n")
    out.append("| Семейство | Оборот | " + " | ".join(name for name, _, _ in columns) + " |")
    out.append("|---|---|" + "---|" * len(columns))
    out.append("| | слов всего | " + " | ".join(str(words) for _, words, _ in columns) + " |")
    for family, name, _ in COMPILED:
        out.append(
            f"| {family} | {name} | "
            + " | ".join(rate(result[name], words) for _, words, result in columns)
            + " |"
        )
    out.append("")

    out.append("## Обороты по моделям, на 10 тыс. слов\n")
    per_model = [(model, *counts([record["text"] for record in groups[model]])) for model in models]
    out.append("| Оборот | " + " | ".join(model for model, _, _ in per_model) + " |")
    out.append("|---|" + "---|" * len(per_model))
    for _, name, _ in COMPILED:
        out.append(
            f"| {name} | "
            + " | ".join(rate(result[name], words) for _, words, result in per_model)
            + " |"
        )
    out.append("")

    checks_by_model: dict[str, dict[str, int]] = {model: defaultdict(int) for model in models}
    examples: dict[str, list[str]] = defaultdict(list)
    for record in records:
        for check, hits in text_checks(record["text"]).items():
            if hits:
                checks_by_model[record["model"]][check] += 1
                if len(examples[check]) < args.examples:
                    shown = ", ".join(sorted(set(hits))[:4]) if check != "обёртка чат-бота" else hits[0]
                    examples[check].append(f"`{record['id']}`: {' '.join(shown.split())[:160]}")
    check_names = list(text_checks("").keys())
    out.append("## Механические проверки: сколько ответов затронуто\n")
    out.append("| Проверка | " + " | ".join(models) + " |")
    out.append("|---|" + "---|" * len(models))
    for check in check_names:
        out.append(
            f"| {check} | "
            + " | ".join(
                f"{checks_by_model[model][check]}/{len(groups[model])}" for model in models
            )
            + " |"
        )
    out.append("")
    out.append("### Примеры механических срабатываний\n")
    for check in check_names:
        if examples[check]:
            out.append(f"**{check}**\n")
            out.extend(f"- {line}" for line in examples[check])
            out.append("")

    out.append("## Примеры оборотов в ответах моделей\n")
    for family, name, pattern in COMPILED:
        found = []
        for record in records:
            text = normalize(record["text"])
            for match in pattern.finditer(text.lower()):
                found.append(f"`{record['id']}`: …{snippet(text, match)}…")
                break
            if len(found) >= args.examples:
                break
        if found:
            out.append(f"**{family} {name}**\n")
            out.extend(f"- {line}" for line in found)
            out.append("")

    print("\n".join(out))


if __name__ == "__main__":
    main()
