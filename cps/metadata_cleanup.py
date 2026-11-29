"""Journalled source-label renaming without changing ebook bytes. GPL-3.0."""
import json
import os
from pathlib import Path
import re
from . import cli_param, config
from .douban_policy import clean_source_label


def _safe(root, path):
    value = (root / path).resolve()
    if root not in value.parents:
        raise ValueError("Rename path escapes library")
    return value


def _clean(value):
    result = clean_source_label(value)
    result = re.sub(r"(?:\s*\(z[-_ ]+li(?:b(?:r(?:a(?:r(?:y)?)?)?)?)?|\s+z[-_ ]+libr(?:a(?:r(?:y)?)?)?)\s*$", "", result, flags=re.I)
    return result.strip() or value


def prepare_cleanup(book):
    root = Path(config.get_book_path()).resolve()
    old = {"title": book.title, "path": book.path, "files": {str(f.id): f.name for f in book.data}}
    new = {"title": clean_source_label(book.title) or book.title, "path": book.path, "files": dict(old["files"])}
    directory = Path(book.path)
    suffix = " ({})".format(book.id)
    if directory.name.endswith(suffix):
        body = _clean(directory.name[:-len(suffix)])
        if new["title"] != old["title"]:
            body = re.sub(r"\s*\(z[-_ ]?\s*$", "", body, flags=re.I)
        cleaned = body + suffix
        new["path"] = (directory.parent / cleaned).as_posix()
    for item in book.data:
        parts = item.name.rsplit(" - ", 1)
        parts[0] = _clean(parts[0])
        new["files"][str(item.id)] = " - ".join(parts)
    if old == new:
        return None
    moves = []
    if old["path"] != new["path"]:
        moves.append([str(_safe(root, old["path"])), str(_safe(root, new["path"]))])
    for item in book.data:
        target = new["files"][str(item.id)]
        if target != item.name:
            ext = "." + item.format.lower()
            moves.append([str(_safe(root, new["path"] + "/" + item.name + ext)),
                          str(_safe(root, new["path"] + "/" + target + ext))])
    journal = Path(cli_param.settings_path).parent / "metadata-renames"
    journal.mkdir(exist_ok=True)
    return {"book_id": book.id, "uuid": book.uuid, "old": old, "new": new,
            "moves": moves, "completed": [], "status": "prepared",
            "journal": str(journal / (book.uuid + ".json"))}


def save_journal(plan):
    target = Path(plan["journal"])
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)


def execute_cleanup(book, plan):
    if plan is None:
        return []
    save_journal(plan)
    for old, new in plan["moves"]:
        if not Path(old).exists() or Path(new).exists():
            raise ValueError("Rename source missing or target exists")
        # Persist intent before the atomic filesystem rename, to survive interruption.
        plan["completed"].append([old, new])
        save_journal(plan)
        os.rename(old, new)
    book.title = plan["new"]["title"]
    book.path = plan["new"]["path"]
    for item in book.data:
        item.name = plan["new"]["files"][str(item.id)]
    return ["清理 z-lib 标记"]


def finish_cleanup(plan):
    if plan:
        plan["status"] = "committed"
        save_journal(plan)


def rollback_cleanup(plan):
    if plan:
        for old, new in reversed(plan["completed"]):
            if Path(new).exists() and not Path(old).exists():
                os.rename(new, old)
        plan["status"] = "rolled_back"
        save_journal(plan)


def recover_cleanup(calibre):
    folder = Path(cli_param.settings_path).parent / "metadata-renames"
    if not folder.exists():
        return
    for target in folder.glob("*.json"):
        plan = json.loads(target.read_text(encoding="utf-8"))
        if plan["status"] != "prepared":
            continue
        book = calibre.get_book(plan["book_id"])
        if book is None or book.uuid != plan["uuid"]:
            raise ValueError("Interrupted rename requires review: " + target.name)
        current = {"title": book.title, "path": book.path, "files": {str(f.id): f.name for f in book.data}}
        if current == plan["new"]:
            finish_cleanup(plan)
        elif current == plan["old"]:
            rollback_cleanup(plan)
        else:
            raise ValueError("Rename journal conflicts with library: " + target.name)
