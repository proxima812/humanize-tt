#!/usr/bin/env python3
"""Модели проходят задания tataro.app через профиль владельца. Только стандартная библиотека Python 3.9+.

Примеры:
  python3 scripts/tataro.py words               # карточки: повторения, потом новые слова
  python3 scripts/tataro.py course --lessons 2  # два следующих урока курса
  python3 scripts/tataro.py grammar --lessons 1 # следующий урок грамматики
  python3 scripts/tataro.py all                 # карточки, урок курса, урок грамматики
  python3 scripts/tataro.py render              # пересобрать docs/tataro/progress.md
  Флаг --dry-run: модели отвечают, но в профиль ничего не уходит.

Кто отвечает:
- Jev (TypeSafe System One) — задания с выбором: перевод слова или фразы,
  пары, выбор аффикса. Вопросы одного урока идут одним запросом, в состоянии
  лежит текст урока: модель читает его, как ученик.
- Claude и Codex по очереди — сборка предложения из кусочков, то есть порядок
  слов. Все такие задания урока идут одним вызовом, без инструментов и правил
  этого репозитория (как в scripts/collect.py).

Карточка получает «G» (знаю), если Jev верно выбрал перевод в обе стороны
с вероятностью не ниже порога, иначе «A». Урок курса и грамматики засчитывается,
если верных ответов не меньше --pass (по умолчанию 0.7); иначе он останется
на следующий раз. Ошибки курса уходят в раздел «Ошибки» приложения, как
у обычного ученика. Ответы не подделываются: засчитывается то, что ответила модель.

Ключи в git не попадают:
- токен tataro: TATARO_TOKEN или ~/.config/tataro/token
  (localStorage['tataro_mobile_token'] на tataro.app после входа через Telegram);
- ключ TypeSafe: TYPESAFE_API_KEY или ~/.config/typesafe/key.

Журнал с заданиями и уроками лежит в local/tataro/ (не в git: материалы
принадлежат tataro). В git идёт сводка docs/tataro/progress.md.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import random
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from collect import SYSTEM_PROMPT, run_claude, run_codex  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LOCAL = ROOT / "local" / "tataro"
LOG = LOCAL / "log.jsonl"
PROGRESS = ROOT / "docs" / "tataro" / "progress.md"
TATARO_API = "https://tataro.app/api"
TYPESAFE_API = "https://api.typesafe.ai/v1/systemone"
JEV_MODEL = "jev-latest"
DEFAULT_LLMS = "claude-sonnet-5-5,gpt-6.2-sol"
DISTRACTORS = 5
NO_MATCH = "нет подходящего"
AUTO_START = "<!-- auto:start -->"
AUTO_END = "<!-- auto:end -->"

# Базовые слова для ложных вариантов в карточках, пока своих карточек мало.
SEED_TT = (
    "китап су өй ана әти мәктәп бала кеше эш көн ел яхшы зур кечкенә бар юк "
    "сез алар нәрсә кем кайда кайчан шул теге һәм ләкин әйе рәхмәт ипи сөт урам "
    "шәһәр авыл кыз малай дус ат эт мәче кар яңгыр кояш ай йолдыз кызыл ак кара яшел"
).split()
SEED_RU = (
    "книга вода дом мать отец школа ребёнок человек работа день год хороший "
    "большой маленький есть нет вы они что кто где когда тот и но да спасибо "
    "хлеб молоко улица город деревня девочка мальчик друг лошадь собака кошка "
    "снег дождь солнце луна звезда красный белый чёрный зелёный"
).split()

DRY_RUN = False
LLM_CYCLE: itertools.cycle | None = None


# --- сеть и ключи ---------------------------------------------------------------

def secret(env: str, path: str) -> str:
    value = os.environ.get(env, "").strip()
    if value:
        return value
    file = Path(path).expanduser()
    if file.exists():
        return file.read_text(encoding="utf-8").strip()
    sys.exit(f"Нет ключа: задайте {env} или положите его в {path}")


def request(url: str, token: str, body: dict | None = None, retries: int = 2) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as response:
                return json.loads(response.read().decode() or "{}")
        except urllib.error.HTTPError as error:
            if error.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            detail = error.read().decode(errors="replace")[:300]
            raise RuntimeError(f"{url}: HTTP {error.code} {detail}") from None
        except urllib.error.URLError as error:
            if attempt < retries:
                time.sleep(5)
                continue
            raise RuntimeError(f"{url}: {error.reason}") from None
    raise RuntimeError(f"{url}: не удалось")


class Tataro:
    def __init__(self, token: str):
        self.token = token

    def get(self, path: str) -> dict:
        return request(TATARO_API + path, self.token)

    def post(self, path: str, body: dict) -> dict:
        if DRY_RUN:
            return {}
        result = request(TATARO_API + path, self.token, body)
        time.sleep(0.3)
        return result


# --- ученики -------------------------------------------------------------------

def jev(key: str, state, questions: dict[str, tuple[str, list[str]]]) -> dict[str, dict]:
    """Вопросы с выбором одним запросом. questions: имя -> (вопрос, варианты)."""
    body_questions = {}
    for name, (instructions, options) in questions.items():
        criteria = {option: None for option in dict.fromkeys(options)}
        criteria[NO_MATCH] = "Ни один вариант не подходит"
        body_questions[name] = {"type": "choice", "instructions": instructions, "criteria": criteria}
    answers = request(TYPESAFE_API, key, {"model": JEV_MODEL, "state": state, "questions": body_questions})
    return {
        name: {"choice": a["choice"], "probabilities": a.get("probabilities", {})}
        for name, a in answers["answers"].items()
    }


def llm_assemble(context: str, items: list[dict]) -> tuple[str, dict[str, str]]:
    """Сборка предложений из кусочков одним вызовом Claude или Codex."""
    model = next(LLM_CYCLE)
    lines = [
        "Ты проходишь урок татарского языка. Собери каждое татарское предложение из данных кусочков.",
        "Используй только данные кусочки, каждый не больше одного раза; лишние кусочки можно не брать.",
        "Ответь только JSON-объектом без пояснений: ключ — номер задания, значение — собранное предложение.",
    ]
    if context:
        lines += ["", "Текст урока:", context]
    lines += ["", "Задания:"]
    for item in items:
        lines.append(json.dumps(
            {"номер": item["key"], "перевод": item["ru"], "кусочки": item["blocks"]}, ensure_ascii=False
        ))
    prompt = "\n".join(lines)
    with tempfile.TemporaryDirectory(prefix="humanize-tt-tataro-") as tmp:
        workdir = Path(tmp)
        if model.startswith("claude"):
            text, _ = run_claude(model, prompt, workdir)
        else:
            instructions = workdir / "instructions.md"
            instructions.write_text(SYSTEM_PROMPT, encoding="utf-8")
            text, _ = run_codex(model, prompt, workdir, instructions)
    match = re.search(r"\{.*\}", text, re.S)
    try:
        answers = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        answers = {}
    return model, {str(k): str(v) for k, v in answers.items()}


def norm(text: str) -> str:
    """Так приложение сравнивает собранное предложение с ответом."""
    return re.sub(r"\s+", " ", re.sub(r"[.,!?]", "", text.lower())).strip()


# --- журнал --------------------------------------------------------------------

def read_log() -> list[dict]:
    if not LOG.exists():
        return []
    return [json.loads(line) for line in LOG.read_text(encoding="utf-8").splitlines() if line]


def write_log(entry: dict) -> None:
    entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "dry_run": DRY_RUN, **entry}
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry, ensure_ascii=False) + "\n")


def save_raw(name: str, data) -> None:
    path = LOCAL / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


# --- карточки ------------------------------------------------------------------

def pick_distractors(correct: str, avoid: set[str], session: list[str], pool: list[str]) -> list[str]:
    taken = {correct.lower()} | {a.lower() for a in avoid}
    result: list[str] = []
    for source in (random.sample(session, len(session)), random.sample(pool, len(pool))):
        for word in source:
            if len(result) >= DISTRACTORS:
                return result
            if word and word.lower() not in taken:
                taken.add(word.lower())
                result.append(word)
    return result


def words(app: Tataro, key: str, threshold: float) -> None:
    history = [e for e in read_log() if e.get("kind") == "card"]
    for mode in ("review", "new"):
        cards = app.get(f"/session?mode={mode}").get("cards") or []
        if not cards:
            print(f"[слова/{mode}] карточек нет")
            continue
        pool_tt = list(dict.fromkeys(SEED_TT + [h["tatar"] for h in history]))
        pool_ru = list(dict.fromkeys(SEED_RU + [h["russian"] for h in history]))
        for card in cards:
            tatar, russian = card["tatar"], card["russian"]
            meanings = {m for m in card.get("meanings") or [] if isinstance(m, str)}
            others = [c for c in cards if c["id"] != card["id"]]
            ru_options = [russian] + pick_distractors(russian, meanings, [c["russian"] for c in others], pool_ru)
            tt_options = [tatar] + pick_distractors(tatar, set(), [c["tatar"] for c in others], pool_tt)
            random.shuffle(ru_options)
            random.shuffle(tt_options)
            state = {"tatar_word": tatar}
            example_tt = (card.get("example") or {}).get("tt")
            if example_tt:
                state["tatar_example"] = example_tt
            # Два запроса: в одном состоянии лежал бы ответ на второй вопрос.
            tt_ru = jev(key, state, {"q": (
                "Какой вариант — русский перевод татарского слова `tatar_word`? "
                "Пример употребления: `tatar_example`.", ru_options)})["q"]
            ru_tt = jev(key, {"russian_word": russian}, {"q": (
                "Какой вариант — татарское слово с тем же значением, что у русского `russian_word`?",
                tt_options)})["q"]
            result = {
                "tt_ru": {**tt_ru, "correct": russian, "ok": tt_ru["choice"] == russian,
                          "p": tt_ru["probabilities"].get(russian, 0.0)},
                "ru_tt": {**ru_tt, "correct": tatar, "ok": ru_tt["choice"] == tatar,
                          "p": ru_tt["probabilities"].get(tatar, 0.0)},
            }
            grade = "G" if all(r["ok"] and r["p"] >= threshold for r in result.values()) else "A"
            progress = app.post("/grade", {"id": card["id"], "grade": grade}).get("progress")
            entry = {"kind": "card", "mode": mode, "id": card["id"], "tatar": tatar, "russian": russian,
                     "meanings": card.get("meanings"), "example": card.get("example"), "box": card.get("box"),
                     "is_new": card.get("isNew"), "jev": result, "grade": grade, "progress": progress}
            write_log(entry)
            history.append(entry)
            marks = " ".join(f"{n}:{'✓' if r['ok'] else '✗ ' + r['choice']}({r['p']:.2f})" for n, r in result.items())
            print(f"[слова/{mode}] {tatar} — {russian}: {marks} → {grade}")


# --- курс ----------------------------------------------------------------------

def course(app: Tataro, key: str, lessons: int, pass_rate: float) -> None:
    for _ in range(lessons):
        data = app.get("/course")
        unit = next((u for u in data["units"] if not u["locked"] and u["done"] < u["lessons"]), None)
        if unit is None:
            print("[курс] открытых уроков нет")
            return
        lesson_no = unit["done"]
        lesson = app.get(f"/course/lesson?unit={unit['idx']}&lesson={lesson_no}")
        save_raw(f"course/{unit['idx']:02d}-{lesson_no}.json", lesson)
        tasks = lesson["tasks"]

        questions: dict[str, tuple[str, list[str]]] = {}
        state: dict[str, str] = {}
        assemble: list[dict] = []
        for i, t in enumerate(tasks):
            if t["type"] in ("listen", "choice_tt_ru"):
                state[f"t{i}"] = t.get("audio") or t.get("prompt")
                questions[f"t{i}"] = (f"Какой вариант — русский перевод татарской фразы `t{i}`?", t["options"])
            elif t["type"] == "choice_ru_tt":
                state[f"t{i}"] = t["prompt"]
                questions[f"t{i}"] = (f"Какой вариант — татарский перевод русской фразы `t{i}`?", t["options"])
            elif t["type"] == "match":
                tt_side = [p[1] for p in t["pairs"]]
                for j, (ru, _) in enumerate(t["pairs"]):
                    state[f"t{i}m{j}"] = ru
                    questions[f"t{i}m{j}"] = (f"Какая татарская фраза значит то же, что русская `t{i}m{j}`?", tt_side)
            elif t["type"] == "assemble":
                assemble.append({"key": f"t{i}", "ru": t["prompt"], "blocks": t["tiles"], "answer": t["answerText"]})
        answers = jev(key, state, questions) if questions else {}
        model, built = llm_assemble("", assemble) if assemble else ("", {})

        results = []
        for i, t in enumerate(tasks):
            if t["type"] == "match":
                oks = [answers[f"t{i}m{j}"]["choice"] == p[1] for j, p in enumerate(t["pairs"])]
                results.append({"type": "match", "solver": "jev", "ok": all(oks),
                                "picked": [answers[f"t{i}m{j}"]["choice"] for j in range(len(oks))]})
            elif t["type"] == "assemble":
                got = built.get(f"t{i}", "")
                ok = norm(got) == norm(t["answerText"])
                results.append({"type": "assemble", "solver": model, "ok": ok, "prompt": t["prompt"],
                                "answer": t["answerText"], "picked": got})
                if not ok:
                    app.post("/course/mistake", {"ru": t["prompt"], "tt": t["answerText"], "unit": unit["idx"],
                                                 "solved": False})
            elif f"t{i}" in answers:
                right = t["options"][t["answer"]]
                a = answers[f"t{i}"]
                ok = a["choice"] == right
                results.append({"type": t["type"], "solver": "jev", "ok": ok, "prompt": state[f"t{i}"],
                                "answer": right, "picked": a["choice"], "p": a["probabilities"].get(right, 0.0)})
                if not ok:
                    tt, ru = (state[f"t{i}"], right) if t["type"] != "choice_ru_tt" else (right, state[f"t{i}"])
                    app.post("/course/mistake", {"ru": ru, "tt": tt, "unit": unit["idx"], "solved": False})
        rate = sum(r["ok"] for r in results) / max(len(results), 1)
        passed = rate >= pass_rate
        done = app.post("/course/complete", {"unit": unit["idx"], "lesson": lesson_no}) if passed else {}
        write_log({"kind": "course", "unit": unit["idx"], "unit_title": unit["title"], "lesson": lesson_no,
                   "results": results, "rate": rate, "passed": passed, "xp": done.get("xp")})
        print(f"[курс] {unit['title']} {lesson_no + 1}/{unit['lessons']}: {rate:.0%} "
              f"{'засчитан' if passed else 'не засчитан'}, XP {done.get('xp')}")
        for r in results:
            if not r["ok"]:
                print(f"    ✗ {r['type']} ({r['solver']}): {r.get('prompt', '')} → «{r['picked']}», "
                      f"верно «{r.get('answer', '')}»")
        if DRY_RUN or not passed:
            return


# --- грамматика ----------------------------------------------------------------

def lesson_text(lesson: dict) -> str:
    lines = [lesson.get("title", "")]
    for screen in lesson.get("screens") or []:
        if screen.get("title"):
            lines.append(screen["title"])
        for para in screen.get("paras") or []:
            lines.append(" | ".join(para.get("cells") or []))
    return "\n".join(line for line in lines if line)


def grammar(app: Tataro, key: str, lessons: int, pass_rate: float) -> None:
    for _ in range(lessons):
        data = app.get("/grammar")
        save_raw("grammar/chapters.json", data.get("chapters"))
        done = set(data.get("done") or [])
        lesson = next((L for L in data["lessons"] if L["no"] not in done), None)
        if lesson is None:
            print("[грамматика] всё пройдено")
            return
        save_raw(f"grammar/{lesson['no']:03d}.json", lesson)
        text = lesson_text(lesson)
        tasks = lesson["tasks"]
        pair_answers = [t["answer"] for t in tasks if t["type"] == "пара"]

        state: dict[str, str] = {"lesson": text}
        questions: dict[str, tuple[str, list[str]]] = {}
        order: list[dict] = []
        for i, t in enumerate(tasks):
            if t["type"] == "выбор":
                state[f"t{i}"] = t["prompt"]
                questions[f"t{i}"] = (f"Урок в `lesson`. Задание урока: `t{i}`. Какой вариант верный?", t["options"])
            elif t["type"] == "пара":
                state[f"t{i}"] = t["prompt"]
                questions[f"t{i}"] = (f"Урок в `lesson`. Какое татарское слово значит `t{i}`?", pair_answers)
            elif t["type"] == "сборка":
                stem = t["why"]
                state[f"t{i}"] = f"{t['prompt']} (основа: {stem})"
                options = [stem + b for b in t["blocks"]]
                questions[f"t{i}"] = (f"Урок в `lesson`. Какая форма татарского слова верно передаёт `t{i}`?",
                                      options)
            elif t["type"] == "порядок":
                order.append({"key": f"t{i}", "ru": t["prompt"], "blocks": t["blocks"], "answer": t["answer"]})
        answers = jev(key, state, questions) if questions else {}
        model, built = llm_assemble(text, order) if order else ("", {})

        results = []
        right = 0
        for i, t in enumerate(tasks):
            if t["type"] == "порядок":
                got = built.get(f"t{i}", "")
                ok = norm(got) == norm(t["answer"])
                results.append({"type": t["type"], "solver": model, "ok": ok, "prompt": t["prompt"],
                                "answer": t["answer"], "picked": got})
            else:
                a = answers.get(f"t{i}", {"choice": "", "probabilities": {}})
                expected = t["why"] + t["answer"] if t["type"] == "сборка" and not t["answer"].startswith(t["why"]) \
                    else t["answer"]
                ok = norm(a["choice"]) == norm(expected)
                results.append({"type": t["type"], "solver": "jev", "ok": ok, "prompt": t["prompt"],
                                "answer": expected, "picked": a["choice"],
                                "p": a["probabilities"].get(expected, 0.0)})
            right += results[-1]["ok"]
            app.post("/grammar/progress", {"lesson": lesson["no"], "screen": -1, "task": i, "right": right,
                                           "finished": False})
        rate = right / max(len(results), 1)
        passed = rate >= pass_rate
        if passed:
            app.post("/grammar/progress", {"lesson": lesson["no"], "screen": -1, "task": 0, "right": right,
                                           "finished": True})
        write_log({"kind": "grammar", "lesson": lesson["no"], "title": lesson.get("title"), "results": results,
                   "rate": rate, "passed": passed})
        print(f"[грамматика] {lesson['no']}. {lesson.get('title')}: {rate:.0%} "
              f"{'засчитан' if passed else 'не засчитан'}")
        for r in results:
            if not r["ok"]:
                print(f"    ✗ {r['type']} ({r['solver']}): {r['prompt']} → «{r['picked']}», верно «{r['answer']}»")
        if DRY_RUN or not passed:
            return


# --- сводка --------------------------------------------------------------------

def render(app: Tataro) -> None:
    stats = app.get("/stats")
    league = app.get("/league")
    course_data = app.get("/course")
    entries = [e for e in read_log() if not e.get("dry_run")]
    cards = [e for e in entries if e.get("kind") == "card"]
    lessons = [e for e in entries if e.get("kind") in ("course", "grammar")]

    me = next((r for r in league.get("rows", []) if r.get("me")), None)
    lines = [AUTO_START, "", f"Обновлено {datetime.now().strftime('%Y-%m-%d %H:%M')}.", "", "## Сводка", "",
             f"- Слова: в изучении {stats.get('total', 0)}, выучено {stats.get('learned', 0)}, "
             f"по ящикам {stats.get('byBox')}; новых в день {stats.get('newPerDay')}.",
             f"- Серия: {stats.get('streak', 0)} дн.; грамматика: уровень {stats.get('level')}, XP {stats.get('xp')}.",
             f"- Курс: XP {course_data.get('xp', 0)}, уроков пройдено "
             f"{sum(u['done'] for u in course_data.get('units', []))} из "
             f"{sum(u['lessons'] for u in course_data.get('units', []))}.",
             f"- Лига недели {league.get('week')}: "
             + (f"место {me['rank']} из {league.get('players')}, очков {me['score']}." if me else
                f"в таблице пока нет, игроков {league.get('players')}."),
             ""]

    # Точность учеников по типам заданий.
    acc: dict[tuple[str, str], list[int]] = {}
    for e in cards:
        for name, r in e["jev"].items():
            acc.setdefault(("jev", f"карточка {name}"), []).append(r["ok"])
    for e in lessons:
        for r in e["results"]:
            acc.setdefault((r["solver"], f"{e['kind']}: {r['type']}"), []).append(r["ok"])
    lines += ["## Точность моделей", "", "| Модель | Задание | Верно | Всего |", "|---|---|---|---|"]
    for (solver, kind), oks in sorted(acc.items()):
        lines.append(f"| {solver} | {kind} | {sum(oks)} | {len(oks)} |")

    lines += ["", "## Уроки", "", "| Дата | Раздел | Урок | Верно | Засчитан |", "|---|---|---|---|---|"]
    for e in lessons:
        title = f"{e['unit_title']} {e['lesson'] + 1}" if e["kind"] == "course" else f"{e['lesson']}. {e['title']}"
        lines.append(f"| {e['at'][:10]} | {'курс' if e['kind'] == 'course' else 'грамматика'} | {title} | "
                     f"{e['rate']:.0%} | {'да' if e['passed'] else 'нет'} |")

    words_seen: dict[str, dict] = {}
    for e in cards:
        w = words_seen.setdefault(e["id"], {"tatar": e["tatar"], "russian": e["russian"], "G": 0, "A": 0,
                                            "first": e["at"][:10], "errors": []})
        w[e["grade"]] += 1
        w["errors"] += [f"{n} → «{r['choice']}»" for n, r in e["jev"].items() if not r["ok"]]
    lines += ["", "## Слова", "", "| Татарский | Русский | G | A | Ошибки Jev |", "|---|---|---|---|---|"]
    for w in sorted(words_seen.values(), key=lambda w: (w["first"], w["tatar"])):
        lines.append(f"| {w['tatar']} | {w['russian']} | {w['G']} | {w['A']} | "
                     f"{'; '.join(dict.fromkeys(w['errors'])) or '—'} |")

    errors = [(e, r) for e in lessons for r in e["results"] if not r["ok"]]
    lines += ["", "## Ошибки в уроках", "",
              "Сборка предложений показывает, как модели строят татарскую фразу. Это материал для примет порядка слов.",
              "", "| Урок | Модель | Задание | Ответ модели | Верно |", "|---|---|---|---|---|"]
    for e, r in errors:
        where = f"курс {e['unit']}.{e['lesson'] + 1}" if e["kind"] == "course" else f"грамматика {e['lesson']}"
        lines.append(f"| {where} | {r['solver']} | {r.get('prompt', r['type'])} | {r.get('picked', '')} | "
                     f"{r.get('answer', '')} |")
    lines += ["", AUTO_END]
    auto = "\n".join(lines).replace("\n\n\n", "\n\n")

    if PROGRESS.exists():
        text = PROGRESS.read_text(encoding="utf-8")
        head, _, rest = text.partition(AUTO_START)
        _, _, tail = rest.partition(AUTO_END)
        text = head + auto + tail
    else:
        PROGRESS.parent.mkdir(parents=True, exist_ok=True)
        text = "# Прогресс в tataro.app\n\n" + auto + "\n"
    PROGRESS.write_text(text, encoding="utf-8")
    print(f"Сводка: {PROGRESS.relative_to(ROOT)}")


def main() -> None:
    global DRY_RUN, LLM_CYCLE
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=("words", "course", "grammar", "all", "render"))
    parser.add_argument("--lessons", type=int, default=1, help="сколько уроков пройти подряд")
    parser.add_argument("--threshold", type=float, default=0.6,
                        help="карточки: минимальная вероятность верного варианта для «G»")
    parser.add_argument("--pass", dest="pass_rate", type=float, default=0.7,
                        help="уроки: доля верных ответов, чтобы урок засчитался")
    parser.add_argument("--llms", default=DEFAULT_LLMS, help="модели для сборки предложений, по очереди")
    parser.add_argument("--dry-run", action="store_true", help="ничего не отправлять в профиль")
    args = parser.parse_args()
    DRY_RUN = args.dry_run
    LLM_CYCLE = itertools.cycle([m.strip() for m in args.llms.split(",") if m.strip()])

    app = Tataro(secret("TATARO_TOKEN", "~/.config/tataro/token"))
    if args.what != "render":
        key = secret("TYPESAFE_API_KEY", "~/.config/typesafe/key")
        if args.what in ("words", "all"):
            words(app, key, args.threshold)
        if args.what in ("course", "all"):
            course(app, key, args.lessons, args.pass_rate)
        if args.what in ("grammar", "all"):
            grammar(app, key, args.lessons, args.pass_rate)
    if not DRY_RUN:
        render(app)


if __name__ == "__main__":
    main()
