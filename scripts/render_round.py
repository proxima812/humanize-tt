#!/usr/bin/env python3
"""Раскладывает ответы раунда по заданиям в Markdown для чтения и вычитки.

Пример:
  python3 scripts/render_round.py --tasks data/tasks/round-01.json \\
      --outputs data/model-outputs/round-01/outputs.jsonl \\
      --dir data/model-outputs/round-01/by-task

Файлы в --dir перезаписываются: правьте outputs.jsonl, а не их.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

LANG_NAMES = {"tt": "запрос на татарском", "ru": "запрос на русском"}


def quote(text: str) -> str:
    return "\n".join(f"> {line}" if line.strip() else ">" for line in text.splitlines())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tasks", required=True, type=Path)
    parser.add_argument("--outputs", required=True, type=Path)
    parser.add_argument("--dir", required=True, type=Path)
    args = parser.parse_args()

    spec = json.loads(args.tasks.read_text(encoding="utf-8"))
    records = [
        json.loads(line)
        for line in args.outputs.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    models = sorted({record["model"] for record in records})
    args.dir.mkdir(parents=True, exist_ok=True)

    index = [
        f"# {spec['round']}: ответы по заданиям",
        "",
        "Файлы созданы скриптом `scripts/render_round.py` из `../outputs.jsonl`. Ответы моделей приведены без изменений и не вычитаны.",
        "",
        "| Задание | Жанр | Ответов |",
        "|---|---|---|",
    ]
    for task in spec["tasks"]:
        task_records = [record for record in records if record["task"] == task["id"]]
        index.append(
            f"| [{task['id']}]({task['id']}.md) | {task['genre_ru']} | {len(task_records)} |"
        )
        lines = [f"# {task['id']}: {task['genre_ru']}", ""]
        if task.get("fictional_facts"):
            lines += ["Факты в задании вымышлены.", ""]
        for lang in ("tt", "ru"):
            lines += [f"**Задание ({LANG_NAMES[lang]}):**", "", quote(task["prompts"][lang]), ""]
        for model in models:
            for lang in ("tt", "ru"):
                found = [
                    record for record in task_records
                    if record["model"] == model and record["prompt_lang"] == lang
                ]
                lines.append(f"## {model}, {LANG_NAMES[lang]}")
                lines.append("")
                if found:
                    record = found[0]
                    lines.append(f"{record['words']} слов · {record['interface']} · {record['generated_at']}")
                    lines.append("")
                    lines.append(quote(record["text"]))
                else:
                    lines.append("Ответа нет.")
                lines.append("")
        (args.dir / f"{task['id']}.md").write_text("\n".join(lines), encoding="utf-8")
    (args.dir / "README.md").write_text("\n".join(index) + "\n", encoding="utf-8")
    print(f"Готово: {len(spec['tasks'])} файлов в {args.dir}")


if __name__ == "__main__":
    main()
