"""Opt-in, once-per-day startup enrichment. State stays in the config volume.

GPL-3.0-or-later. Uses Calibre-Web's worker and a separate ORM session; never
holds a library transaction while searching the network. Existing values win.
"""
import hashlib
import html
import io
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from datetime import datetime, timezone

from flask import abort, redirect, url_for
from sqlalchemy import text

from . import app, cli_param, config, db, logger
from .douban_policy import daily_due, exact_match, isbn13
from .services.worker import CalibreTask, WorkerThread

log = logger.create()
_run_lock = threading.Lock()


def enabled():
    return os.environ.get("DOUBAN_STARTUP_SCAN", "0") == "1"


def state_path():
    return Path(cli_param.settings_path).parent / "douban-startup.json"


def read_state():
    try:
        return json.loads(state_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"books": {}}


def write_state(state):
    target = state_path()
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, target)


def snapshot(book):
    return {
        "uuid": book.uuid, "title": book.title,
        "isbn": next((i.val for i in book.identifiers if i.type.lower() == "isbn"), ""),
        "publisher": [p.name for p in book.publishers],
        "comments": [c.text for c in book.comments],
        "tags": [t.name for t in book.tags],
        "pubdate": str(book.pubdate), "cover": bool(book.has_cover),
    }


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def missing(book):
    return (not book.publishers or not any(c.text.strip() for c in book.comments)
            or not book.tags or not book.pubdate or book.pubdate.year <= 101 or not book.has_cover)


def backup_library():
    folder = state_path().parent / "douban-backups"
    folder.mkdir(exist_ok=True)
    target = folder / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "-metadata.db")
    with sqlite3.connect(str(Path(config.get_book_path()) / "metadata.db")) as source:
        with sqlite3.connect(str(target)) as dest:
            source.backup(dest)
    os.chmod(target, 0o600)
    # Retain the last 14 scan backups, exclusively inside our own folder.
    for old in sorted(folder.glob("*-metadata.db"))[:-14]:
        old.unlink()


def download_cover(url):
    from . import cw_advocate
    from .douban_compat import cover_headers
    from PIL import Image
    headers = cover_headers(url)
    if not headers:
        return None
    with cw_advocate.get(url, headers=headers, timeout=(3, 10), stream=True,
                         allow_redirects=False) as response:
        response.raise_for_status()
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > 5 * 1024 * 1024:
                raise ValueError("Cover exceeds 5 MiB")
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 25000000:
            raise ValueError("Cover dimensions too large")
        output = io.BytesIO()
        image.convert("RGB").save(output, format="JPEG")
        return output.getvalue()


def apply_missing(calibre, book_id, expected, record, cover_data):
    """Recheck identity under a write lock after network I/O; never replace files."""
    calibre.session.rollback()
    # Calibre's books triggers call title_sort even when only pubdate/cover changes.
    calibre.create_functions(config)
    calibre.session.execute(text("BEGIN IMMEDIATE"))
    created_cover = None
    try:
        calibre.session.expire_all()
        book = calibre.get_book(book_id)
        if book is None or book.uuid != expected["uuid"] or isbn13(snapshot(book)["isbn"]) != isbn13(expected["isbn"]):
            calibre.session.rollback()
            return [], None
        changes = []
        if not book.publishers and record.publisher:
            publisher = calibre.session.query(db.Publishers).filter(db.Publishers.name == record.publisher).first()
            book.publishers.append(publisher or db.Publishers(record.publisher, record.publisher))
            changes.append("出版社")
        if not any(c.text.strip() for c in book.comments) and record.description:
            description = "<p>" + html.escape(record.description).replace("\n", "<br>") + "</p>"
            if book.comments:
                book.comments[0].text = description
            else:
                book.comments.append(db.Comments(description, book.id))
            changes.append("简介")
        if not book.tags and record.tags:
            for name in dict.fromkeys(record.tags):
                tag = calibre.session.query(db.Tags).filter(db.Tags.name == name).first()
                book.tags.append(tag or db.Tags(name))
            changes.append("标签")
        if (not book.pubdate or book.pubdate.year <= 101) and record.publishedDate:
            try:
                book.pubdate = datetime.strptime(record.publishedDate, "%Y-%m-%d")
                changes.append("出版日期")
            except ValueError:
                pass
        if not book.has_cover:
            root = Path(config.get_book_path()).resolve()
            cover = (root / book.path / "cover.jpg").resolve()
            if root not in cover.parents:
                raise ValueError("Book cover path is outside library")
            if cover.is_file():
                book.has_cover = 1
                changes.append("封面标记")
            elif cover_data:
                # Exclusive creation preserves a cover concurrently uploaded by a person.
                try:
                    with cover.open("xb") as output:
                        created_cover = cover
                        output.write(cover_data)
                    book.has_cover = 1
                    changes.append("封面")
                except FileExistsError:
                    pass
        if changes:
            book.last_modified = datetime.now(timezone.utc)
            calibre.set_metadata_dirty(book.id)
        final = snapshot(book)
        calibre.session.commit()
        return changes, final
    except Exception:
        calibre.session.rollback()
        if created_cover:
            created_cover.unlink(missing_ok=True)
        raise


class TaskDoubanStartup(CalibreTask):
    def __init__(self, manual=False):
        super().__init__("豆瓣：检查新书和缺失信息")
        self.manual = manual

    @property
    def name(self):
        return "Douban startup metadata"

    @property
    def is_cancellable(self):
        return False

    def run(self, worker_thread):
        if not _run_lock.acquire(blocking=False):
            self._handleSuccess()
            return
        try:
            self.scan()
            self._handleSuccess()
        finally:
            _run_lock.release()

    def scan(self):
        from .metadata_provider.douban import Douban
        if not enabled() or not config.db_configured or config.config_use_google_drive:
            return
        state = read_state()
        today = datetime.now().date().isoformat()
        if not self.manual and not daily_due(state.get("last_attempt"), today):
            return
        state.update(last_attempt=today, status="检查中", checked=0, updated=0, error="")
        write_state(state)
        limit = max(1, min(500, int(os.environ.get("DOUBAN_SCAN_LIMIT", "40"))))
        provider = Douban()
        backed_up = False
        with app.app_context():
            calibre = db.CalibreDB()
            try:
                ids = [row[0] for row in calibre.session.query(db.Books.id).all()]
                ids.sort(key=lambda i: (state["books"].get(str(i), {}).get("checked_date", ""), -i))
                calibre.session.rollback()
                for book_id in ids:
                    if state["checked"] >= limit:
                        break
                    book = calibre.get_book(book_id)
                    if book is None or not missing(book):
                        calibre.session.rollback()
                        continue
                    original = snapshot(book)
                    key = str(book_id)
                    previous = state["books"].get(key, {})
                    same = previous.get("fingerprint") == fingerprint(original)
                    # Resolved/pending records only retry after book edits; failures retry next day.
                    if same and (previous.get("status") in ("已补全", "待确认", "无可补字段") or previous.get("checked_date") == today):
                        calibre.session.rollback()
                        continue
                    calibre.session.rollback()
                    entry = {"title": original["title"], "fingerprint": fingerprint(original),
                             "checked_date": today, "status": "无结果", "changes": [], "candidates": []}
                    records = []
                    try:
                        records = provider.search(isbn13(original["isbn"]) or original["title"])
                        entry["candidates"] = [{"title": r.title, "url": r.url, "isbn": r.identifiers.get("isbn", "")} for r in records[:10]]
                        match = exact_match(original["isbn"], records)
                        if match:
                            cover = None
                            if not original["cover"]:
                                try:
                                    cover = download_cover(match.cover)
                                except Exception as error:
                                    entry["cover_error"] = str(error)
                            if not backed_up:
                                backup_library()
                                backed_up = True
                            changes, final = apply_missing(calibre, book_id, original, match, cover)
                            entry["changes"] = changes
                            entry["status"] = "已补全" if changes else "无可补字段"
                            if entry.get("cover_error"):
                                entry["status"] = "封面失败，次日重试"
                            if final:
                                entry["fingerprint"] = fingerprint(final)
                            state["updated"] += bool(changes)
                        elif records:
                            entry["status"] = "待确认"
                        elif getattr(provider, "last_error", ""):
                            entry.update(status="失败，次日重试", error=provider.last_error)
                    except Exception as error:
                        calibre.session.rollback()
                        entry.update(status="失败，次日重试", error=str(error))
                        log.warning("Douban startup book %s: %s", book_id, error)
                    state["books"][key] = entry
                    state["checked"] += 1
                    write_state(state)
                    self.progress = min(0.99, state["checked"] / limit)
                    time.sleep(2)  # A missing book is normal; only stop for an actual provider failure.
                    if not records and getattr(provider, "last_error", ""):
                        state["error"] = "豆瓣访问失败，本次提前结束，剩余书籍下次启动继续。"
                        break
                state["status"] = "完成"
                state["finished_at"] = datetime.now().isoformat(timespec="seconds")
                write_state(state)
            except Exception as error:
                state.update(status="失败", error=str(error))
                write_state(state)
                raise
            finally:
                calibre.session.close()


def register_routes(blueprint):
    from .admin import admin_required
    from .usermanagement import login_required
    from .render_template import render_title_template

    @blueprint.route("/admin/douban-automation", methods=["GET"])
    @login_required
    @admin_required
    def douban_automation_status():
        return render_title_template("douban_automation.html", title="豆瓣自动补全", page="admin",
                                     report=read_state(), automation_enabled=enabled(),
                                     scan_limit=max(1, min(500, int(os.environ.get("DOUBAN_SCAN_LIMIT", "40")))))

    @blueprint.route("/admin/douban-automation/run", methods=["POST"])
    @login_required
    @admin_required
    def douban_automation_run():
        if not enabled():
            abort(409)
        if not any(task.name == "Douban startup metadata" and not task.dead
                   for _, _, _, task, _ in WorkerThread.get_instance().tasks):
            WorkerThread.add(None, TaskDoubanStartup(manual=True))
        return redirect(url_for("admin.douban_automation_status"))
