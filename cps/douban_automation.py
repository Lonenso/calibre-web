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

from flask import abort, redirect, url_for, request
from sqlalchemy import text

from . import app, cli_param, config, db, logger
from .douban_policy import daily_due, isbn13, known_authors, POLICY_VERSION
from .metadata_cleanup import prepare_cleanup, execute_cleanup, finish_cleanup, rollback_cleanup, recover_cleanup
from .services.worker import CalibreTask, WorkerThread
from .metadata_parallel import bounded_results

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
        "uuid": book.uuid, "title": book.title, "authors": [a.name for a in book.authors],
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
            or not book.tags or not book.pubdate or book.pubdate.year <= 101 or not book.has_cover
            or not known_authors([a.name for a in book.authors]) or prepare_cleanup(book) is not None)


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
    from .metadata_network import proxy_options, public_cover_url, cover_redirect_url
    from urllib.parse import urljoin, urlsplit
    import requests
    from PIL import Image
    headers = cover_headers(url)
    if not headers and not public_cover_url(url):
        return None
    get = cw_advocate.get if headers else requests.get
    extra = {} if headers else {"proxies": {} if urlsplit(url).hostname == "cdn.weread.qq.com" else proxy_options()}
    current = url
    data = bytearray()
    for _ in range(4):
        with get(current, headers=headers, timeout=(3, 10), stream=True,
                 allow_redirects=False, **extra) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                target = urljoin(current, response.headers.get("Location", ""))
                if not cover_redirect_url(url, target):
                    raise ValueError("Unsupported cover redirect")
                current = target
                continue
            response.raise_for_status()
            for chunk in response.iter_content(65536):
                data.extend(chunk)
                if len(data) > 5 * 1024 * 1024:
                    raise ValueError("Cover exceeds 5 MiB")
            break
    if not data:
        raise ValueError("Cover was empty or redirected too often")
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 25000000:
            raise ValueError("Cover dimensions too large")
        output = io.BytesIO()
        image.convert("RGB").save(output, format="JPEG")
        return output.getvalue()


def apply_missing(calibre, book_id, expected, record, cover_data, basis="ISBN 精确匹配"):
    """Recheck identity under a write lock after network I/O; never replace files."""
    calibre.session.rollback()
    # Calibre's books triggers call title_sort even when only pubdate/cover changes.
    calibre.create_functions(config)
    calibre.session.execute(text("BEGIN IMMEDIATE"))
    created_cover = None
    cleanup = None
    committed = False
    try:
        calibre.session.expire_all()
        book = calibre.get_book(book_id)
        if (book is None or book.uuid != expected["uuid"] or book.title != expected["title"]
                or snapshot(book)["isbn"] != expected["isbn"]
                or (expected.get("authors") is not None and [a.name for a in book.authors] != expected["authors"])):
            calibre.session.rollback()
            return [], None
        cleanup = prepare_cleanup(book)
        changes = execute_cleanup(book, cleanup)
        if record and not book.publishers and record.publisher:
            publisher = calibre.session.query(db.Publishers).filter(db.Publishers.name == record.publisher).first()
            book.publishers.append(publisher or db.Publishers(record.publisher, record.publisher))
            changes.append("出版社")
        if record and not any(c.text.strip() for c in book.comments) and record.description:
            description = "<p>" + html.escape(record.description).replace("\n", "<br>") + "</p>"
            if book.comments:
                book.comments[0].text = description
            else:
                book.comments.append(db.Comments(description, book.id))
            changes.append("简介")
        if record and not book.tags and record.tags:
            for name in dict.fromkeys(record.tags):
                tag = calibre.session.query(db.Tags).filter(db.Tags.name == name).first()
                book.tags.append(tag or db.Tags(name))
            changes.append("标签")
        if record and (not book.pubdate or book.pubdate.year <= 101) and record.publishedDate:
            try:
                book.pubdate = datetime.strptime(record.publishedDate, "%Y-%m-%d")
                changes.append("出版日期")
            except ValueError:
                pass
        if record and not known_authors([a.name for a in book.authors]) and known_authors(record.authors):
            new_authors = []
            for name in dict.fromkeys(known_authors(record.authors)):
                author = calibre.session.query(db.Authors).filter(db.Authors.name == name).first()
                new_authors.append(author or db.Authors(name, name))
            book.authors = new_authors
            book.author_sort = " & ".join(a.sort or a.name for a in new_authors)
            changes.append("作者")
        if record and not book.has_cover:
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
        committed = True
        finish_cleanup(cleanup)
        return changes, final
    except Exception:
        calibre.session.rollback()
        if not committed:
            if created_cover:
                created_cover.unlink(missing_ok=True)
            rollback_cleanup(cleanup)
        raise


def prepare_metadata(job):
    """Network-only worker: the job contains plain values, never ORM objects."""
    from .metadata_enrichment import collect_candidates, merged_record
    _, original, _ = job
    started = time.monotonic()
    records, matches, basis, sources = collect_candidates(original)
    record = merged_record(matches, basis)
    cover, errors = None, []
    if record and not original['cover']:
        for url in getattr(record, '_cover_candidates', [record.cover]):
            try:
                cover = download_cover(url)
                if cover:
                    break
            except Exception as error:
                errors.append(type(error).__name__)
    return records, matches, basis, sources, record, cover, '; '.join(errors) if not cover else '', time.monotonic() - started


class TaskDoubanStartup(CalibreTask):
    def __init__(self, manual=False, full=False):
        super().__init__("多来源元数据：检查与补全")
        self.manual = manual
        self.full = full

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
        if not enabled() or not config.db_configured or config.config_use_google_drive:
            return
        state = read_state()
        today = datetime.now().date().isoformat()
        resume = not self.manual and state.get("status") == "检查中" and state.get("mode") == "full"
        if not self.manual and not resume and not daily_due(state.get("last_attempt"), today):
            return
        if not resume:
            state.update(last_attempt=today, status="检查中", checked=0, updated=0, matched=0,
                         cleaned=0, error="", finished_at=None, sources={},
                         mode="full" if self.full else "incremental")
        else:
            self.full = True
        write_state(state)
        backed_up = False
        workers = max(1, min(8, int(os.environ.get('METADATA_BOOK_WORKERS', '4'))))
        started = time.monotonic()
        previous_elapsed = state.get('elapsed_seconds', 0) if resume else 0
        state['workers'] = workers
        if not resume:
            state['started_at'] = datetime.now().isoformat(timespec='seconds')
        with app.app_context():
            calibre = db.CalibreDB()
            try:
                recover_cleanup(calibre)
                ids = [row[0] for row in calibre.session.query(db.Books.id).all()]
                ids.sort(key=lambda i: (state["books"].get(str(i), {}).get("checked_date", ""), -i))
                if resume:
                    ids = state.get("pending_ids", ids)
                limit = len(ids) if self.full else max(1, min(500, int(os.environ.get("DOUBAN_SCAN_LIMIT", "40"))))
                calibre.session.rollback()
                processed = 0
                jobs = []
                for book_id in ids:
                    if len(jobs) >= limit:
                        break
                    book = calibre.get_book(book_id)
                    if book is None or (not self.full and not missing(book)):
                        calibre.session.rollback()
                        continue
                    original = snapshot(book)
                    key = str(book_id)
                    previous = state["books"].get(key, {})
                    same = previous.get("fingerprint") == fingerprint(original) and previous.get("policy") == POLICY_VERSION
                    if not self.full and same and previous.get("checked_date") == today:
                        calibre.session.rollback()
                        continue
                    needs_cleanup = prepare_cleanup(book) is not None
                    calibre.session.rollback()
                    jobs.append((book_id, original, needs_cleanup))
                state['pending_ids'] = [job[0] for job in jobs]
                state['total'] = state['checked'] + len(jobs)
                write_state(state)
                results = bounded_results(jobs, prepare_metadata, workers)
                for (book_id, original, needs_cleanup), future in results:
                    key = str(book_id)
                    entry = {"title": original["title"], "fingerprint": fingerprint(original), "policy": POLICY_VERSION,
                             "checked_date": today, "status": "无结果", "changes": [], "candidates": []}
                    try:
                        records, matches, basis, sources, record, cover, cover_error, seconds = future.result()
                        entry['seconds'] = round(seconds, 2)
                        if cover_error:
                            entry['cover_error'] = cover_error
                        entry["sources"] = sources
                        entry["basis"] = basis
                        for source, result in sources.items():
                            summary = state["sources"].setdefault(source, {"searched": 0, "with_results": 0, "errors": 0})
                            summary["searched"] += 1
                            summary["with_results"] += bool(result["results"])
                            summary["errors"] += bool(result["error"])
                            if result["error"]:
                                summary["last_error"] = result["error"]
                        entry["candidates"] = [{"title": r.title, "authors": r.authors, "source": r.source.id,
                                                 "url": r.url, "isbn": r.identifiers.get("isbn", "")} for r in records[:20]]
                        if record or needs_cleanup:
                            if not backed_up:
                                backup_library()
                                backed_up = True
                            changes, final = apply_missing(calibre, book_id, original, record, cover, basis)
                            entry["changes"] = changes
                            entry["status"] = "已补全" if changes else "无可补字段"
                            if record:
                                state["matched"] += 1
                                entry["matched_sources"] = sorted({r.source.id for r in matches})
                            elif records:
                                entry["status"] = "已清理，匹配不足"
                            else:
                                entry["status"] = "已清理，无结果"
                            if entry.get("cover_error"):
                                entry["status"] = "封面失败，次日重试"
                            if final:
                                entry["title"] = final["title"]
                                entry["fingerprint"] = fingerprint(final)
                            state["updated"] += bool(changes)
                            state["cleaned"] += "清理 z-lib 标记" in changes
                        elif records:
                            entry["status"] = "匹配不足，未改动"
                        elif any(v["error"] for v in sources.values()):
                            entry["status"] = "部分来源失败，无匹配"
                    except Exception as error:
                        calibre.session.rollback()
                        if isinstance(error, RuntimeError) and "interpreter shutdown" in str(error):
                            # Keep this book in pending_ids so startup resumes it.
                            write_state(state)
                            return
                        entry.update(status="失败，次日重试", error=str(error))
                        log.warning("Metadata enrichment book %s: %s", book_id, error)
                    state["books"][key] = entry
                    state["checked"] += 1
                    processed += 1
                    state["pending_ids"] = [i for i in state["pending_ids"] if i != book_id]
                    state['elapsed_seconds'] = round(previous_elapsed + time.monotonic() - started, 2)
                    write_state(state)
                    self.progress = min(0.99, processed / max(1, limit))
                state["status"] = "完成"
                state["finished_at"] = datetime.now().isoformat(timespec="seconds")
                state["pending_ids"] = []
                write_state(state)
            except Exception as error:
                state.update(status="失败", error=str(error))
                write_state(state)
                raise
            finally:
                if 'results' in locals():
                    results.close()
                calibre.session.close()


def register_routes(blueprint):
    from .admin import admin_required
    from .usermanagement import login_required
    from .render_template import render_title_template

    @blueprint.route("/admin/douban-automation", methods=["GET"])
    @blueprint.route("/admin/metadata-automation", methods=["GET"])
    @login_required
    @admin_required
    def douban_automation_status():
        return render_title_template("douban_automation.html", title="元数据自动补全", page="admin",
                                     report=read_state(), automation_enabled=enabled(),
                                     scan_limit=max(1, min(500, int(os.environ.get("DOUBAN_SCAN_LIMIT", "40")))))

    @blueprint.route("/admin/douban-automation/run", methods=["POST"])
    @blueprint.route("/admin/metadata-automation/run", methods=["POST"])
    @login_required
    @admin_required
    def douban_automation_run():
        if not enabled():
            abort(409)
        if not any(task.name == "Douban startup metadata" and not task.dead
                   for _, _, _, task, _ in WorkerThread.get_instance().tasks):
            WorkerThread.add(None, TaskDoubanStartup(manual=True, full=request.form.get("scope") == "full"))
        return redirect(url_for("admin.douban_automation_status"))
