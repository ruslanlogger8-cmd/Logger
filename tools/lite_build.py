"""Сборка урезанной версии логгера на продажу.

Из рабочего дерева делается копия, из которой убрано то, что и делает логгер
сильным: оценка «зелёности» продавца, точные фильтры тем и быстрый темп
обхода. Код в копии идёт без комментариев и докстрингов.

Запуск: python tools/lite_build.py [куда_положить]
"""
from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Что в копию не попадает вовсе
SKIP = {
    ".git", ".env", "__pycache__", "tests", "tools", "logger.zip",
    "profiles.example.json", "emoji_pack.json",
}

# Темп обхода в копии: втрое спокойнее рабочего
SLOWER = {
    'market_interval=float(os.environ.get("MARKET_INTERVAL", 5)),':
        'market_interval=float(os.environ.get("MARKET_INTERVAL", 30)),',
    'market_round_minutes=float(os.environ.get("MARKET_ROUND_MINUTES", 12)),':
        'market_round_minutes=float(os.environ.get("MARKET_ROUND_MINUTES", 30)),',
    'send_batch=int(os.environ.get("SEND_BATCH", 10)),':
        'send_batch=int(os.environ.get("SEND_BATCH", 3)),',
    'send_interval=float(os.environ.get("SEND_INTERVAL", 5)),':
        'send_interval=float(os.environ.get("SEND_INTERVAL", 30)),',
    'owner_lookup_limit=int(os.environ.get("OWNER_LOOKUP_LIMIT", 150)),':
        'owner_lookup_limit=int(os.environ.get("OWNER_LOOKUP_LIMIT", 40)),',
}

# Одна тема без отбора по продавцу вместо четырёх настроенных
LITE_PROFILES = [
    {
        "name": "Новые лоты",
        "chat_id": "-100YOUR_GROUP_ID",
        "thread_id": 0,
        "emoji": "🎁",
        "emoji_id": "",
        "only_stars": True,
    }
]

# Оценка продавца в копии не считается: очередь идёт просто по времени
BLAND_SCORE = '''
def score(owner=None, listing=None, floor_stars=None) -> int:
    return 0


def label(value: int) -> str:
    return ""


def hopeless(owner=None, listing=None) -> bool:
    return False
'''


def strip_code(text: str) -> str:
    """Тот же код без комментариев и докстрингов."""
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            continue
        body = getattr(node, "body", [])
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            body.pop(0)
            if not body:
                body.append(ast.Pass())
    return ast.unparse(ast.fix_missing_locations(tree)) + "\n"


def copy_tree(target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for item in ROOT.iterdir():
        if item.name in SKIP:
            continue
        if item.is_dir():
            shutil.copytree(
                item, target / item.name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.db"),
            )
        elif item.suffix not in {".db", ".pyc"}:
            shutil.copy2(item, target / item.name)


def weaken(target: Path) -> None:
    config = target / "config.py"
    text = config.read_text()
    for old, new in SLOWER.items():
        if old not in text:
            raise SystemExit(f"config.py изменился, не нашёл: {old}")
        text = text.replace(old, new, 1)
    config.write_text(text)

    (target / "profiles.json").write_text(
        json.dumps(LITE_PROFILES, ensure_ascii=False, indent=2) + "\n"
    )
    (target / "naive.py").write_text(BLAND_SCORE.lstrip())

    team = target / "sales" / "team.py"
    text = team.read_text()
    text = text.replace(
        'or "https://t.me/+9cYsWpZxjScxZWNi"', 'or "https://t.me/+YOUR_TEAM_INVITE"'
    ).replace('or "Mahiavskkbot"', 'or ""')
    team.write_text(text)

    for name, old, new in (
        ("profiles.json", "", ""),
        ("config.py", "DEFAULT_ADMIN = 8135785574", "DEFAULT_ADMIN = 0"),
    ):
        path = target / name
        if old:
            path.write_text(path.read_text().replace(old, new))


def clean_comments(target: Path) -> None:
    for path in sorted(target.rglob("*.py")):
        try:
            path.write_text(strip_code(path.read_text()))
        except SyntaxError as exc:
            raise SystemExit(f"{path}: {exc}")
        subprocess.run(
            [sys.executable, "-m", "py_compile", str(path)], check=True,
            capture_output=True,
        )


def main() -> None:
    where = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent / "logger-lite"
    copy_tree(where)
    weaken(where)
    clean_comments(where)
    print(f"Готово: {where}")


if __name__ == "__main__":
    main()
