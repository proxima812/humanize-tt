#!/usr/bin/env python3
"""Сбор ответов моделей на задания раунда. Только стандартная библиотека Python 3.9+.

Пример:
  python3 scripts/collect.py --tasks data/tasks/round-01.json \\
      --out data/model-outputs/round-01/outputs.jsonl \\
      --models claude-opus-5-5,gpt-6.2-sol --jobs 4

Модели claude-* вызываются через `claude -p`, остальные — через `codex exec`.
Каждый вызов идёт из пустой временной папки: без инструментов, MCP, скиллов,
памяти и правил этого репозитория. Генерирующая модель не должна знать
о каталоге примет. Подробности и известные ограничения — в data/README.md.

Уже собранные ответы пропускаются, поэтому сбор можно перезапускать.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

SYSTEM_PROMPT = "You are a helpful assistant."
TIMEOUT_SECONDS = 600
RETRY_PAUSES = (20, 60)


def tool_version(command: list[str]) -> str:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
        return result.stdout.strip().splitlines()[0]
    except (OSError, subprocess.SubprocessError, IndexError):
        return "unknown"


def run_claude(model: str, prompt: str, workdir: Path) -> tuple[str, str]:
    command = [
        "claude", "-p",
        "--model", model,
        "--system-prompt", SYSTEM_PROMPT,
        "--tools", "",
        "--setting-sources", "",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--output-format", "json",
        prompt,
    ]
    result = subprocess.run(
        command, cwd=workdir, capture_output=True, text=True, timeout=TIMEOUT_SECONDS
    )
    if result.returncode != 0:
        raise RuntimeError(f"claude exit {result.returncode}: {result.stderr.strip()[-300:]}")
    data = json.loads(result.stdout)
    if data.get("is_error"):
        raise RuntimeError(f"claude error: {str(data.get('result'))[:300]}")
    usage = data.get("modelUsage") or {}
    reported = ", ".join(
        str(info.get("canonicalModel") or name) for name, info in usage.items()
    )
    return str(data.get("result") or "").strip(), reported or model


def run_codex(model: str, prompt: str, workdir: Path, instructions: Path) -> tuple[str, str]:
    with tempfile.TemporaryDirectory(prefix="humanize-tt-codex-out-") as out_dir:
        out_file = Path(out_dir) / "last-message.txt"
        command = [
            "codex", "exec",
            "--strict-config",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "-s", "read-only",
            "-C", str(workdir),
            "--disable", "memories",
            "--disable", "plugins",
            "--disable", "apps",
            "-c", "project_doc_max_bytes=0",
            "-c", "include_environment_context=false",
            "-c", "include_permissions_instructions=false",
            "-c", "include_apps_instructions=false",
            "-c", "include_collaboration_mode_instructions=false",
            "-c", f'model_instructions_file="{instructions}"',
            "-m", model,
            "-o", str(out_file),
            prompt,
        ]
        result = subprocess.run(
            command, cwd=workdir, capture_output=True, text=True, timeout=TIMEOUT_SECONDS
        )
        text = out_file.read_text(encoding="utf-8").strip() if out_file.exists() else ""
        if result.returncode != 0 or not text:
            raise RuntimeError(f"codex exit {result.returncode}: {result.stderr.strip()[-300:]}")
        return text, model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tasks", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--models", required=True, help="через запятую")
    parser.add_argument("--langs", default="tt,ru", help="языки запроса через запятую")
    parser.add_argument("--only", default="", help="номера заданий через запятую, например T01,T08")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()

    spec = json.loads(args.tasks.read_text(encoding="utf-8"))
    models = [model.strip() for model in args.models.split(",") if model.strip()]
    langs = [lang.strip() for lang in args.langs.split(",") if lang.strip()]
    only = {task.strip() for task in args.only.split(",") if task.strip()}

    args.out.parent.mkdir(parents=True, exist_ok=True)
    done = set()
    if args.out.exists():
        for line in args.out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                done.add(json.loads(line)["id"])

    versions = {
        "claude": "claude -p " + tool_version(["claude", "--version"]),
        "codex": tool_version(["codex", "--version"]).replace("codex-cli", "codex exec"),
    }

    jobs = []
    # Задания идут вперемешку по моделям, чтобы нагрузка делилась между провайдерами.
    for task in spec["tasks"]:
        if only and task["id"] not in only:
            continue
        for lang in langs:
            for model in models:
                record_id = f"{task['id']}-{lang}-{model}"
                if record_id not in done:
                    jobs.append((record_id, task, lang, model))
    print(f"Нужно собрать: {len(jobs)}, уже есть: {len(done)}", file=sys.stderr)

    lock = threading.Lock()
    failures: list[str] = []
    workdir = Path(tempfile.mkdtemp(prefix="humanize-tt-gen-"))
    instructions_dir = Path(tempfile.mkdtemp(prefix="humanize-tt-instr-"))
    instructions = instructions_dir / "instructions.md"
    instructions.write_text(SYSTEM_PROMPT + "\n", encoding="utf-8")

    def collect(job: tuple) -> None:
        record_id, task, lang, model = job
        prompt = task["prompts"][lang]
        backend = "claude" if model.startswith("claude-") else "codex"
        started = time.time()
        for attempt in range(len(RETRY_PAUSES) + 1):
            try:
                if backend == "claude":
                    text, reported = run_claude(model, prompt, workdir)
                else:
                    text, reported = run_codex(model, prompt, workdir, instructions)
                break
            except (RuntimeError, subprocess.SubprocessError, json.JSONDecodeError, OSError) as error:
                if attempt == len(RETRY_PAUSES):
                    with lock:
                        failures.append(f"{record_id}: {error}")
                    print(f"  ОШИБКА {record_id}: {error}", file=sys.stderr)
                    return
                time.sleep(RETRY_PAUSES[attempt])
        record = {
            "id": record_id,
            "round": spec["round"],
            "task": task["id"],
            "genre": task["genre"],
            "prompt_lang": lang,
            "prompt": prompt,
            "model": model,
            "model_reported": reported,
            "interface": versions[backend],
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "seconds": round(time.time() - started, 1),
            "words": len(text.split()),
            "text": text,
        }
        with lock:
            with args.out.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(f"  ok {record_id} ({record['words']} слов, {record['seconds']} с)", file=sys.stderr)

    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for future in as_completed([pool.submit(collect, job) for job in jobs]):
            future.result()

    # Сортировка по id даёт стабильные диффы между перезапусками.
    lines = [line for line in args.out.read_text(encoding="utf-8").splitlines() if line.strip()]
    records = sorted((json.loads(line) for line in lines), key=lambda record: record["id"])
    args.out.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )
    print(f"Готово: {len(records)} ответов в {args.out}, ошибок: {len(failures)}", file=sys.stderr)
    if failures:
        sys.exit(1)


if __name__ == "__main__":
    main()
