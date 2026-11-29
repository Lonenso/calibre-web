"""Run ONLY against disposable /books + /config copies in an isolated container."""
import io
import os
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

assert os.environ.get("DOUBAN_TEST_COPY") == "1", "Disposable test copy required"
os.environ["DOUBAN_STARTUP_SCAN"] = "0"
sys.path.insert(0, "/app/calibre-web")
from cps import create_app, db, config
from cps.douban_automation import apply_missing, snapshot, backup_library, state_path, write_state, read_state, TaskDoubanStartup
from cps.services.Metadata import MetaRecord, MetaSourceInfo
from PIL import Image

app = create_app()
try:
    with app.app_context():
        calibre = db.CalibreDB()
        calibre.create_functions(config)
        book = calibre.session.query(db.Books).order_by(db.Books.id.desc()).first()
        identity = (book.title, book.uuid, book.path, [a.name for a in book.authors])
        book.publishers = []
        book.comments = []
        book.tags = []
        book.pubdate = datetime(101, 1, 1)
        book.has_cover = 0
        for identifier in list(book.identifiers):
            if identifier.type.lower() == "isbn":
                calibre.session.delete(identifier)
        calibre.session.flush()
        book.identifiers.append(db.Identifiers("9787121347962", "isbn", book.id))
        calibre.session.commit()
        expected = snapshot(book)
        book_id = book.id
        folder = Path("/books") / book.path
        folder.mkdir(parents=True, exist_ok=True)
        assert not (folder / "cover.jpg").exists()
        record = MetaRecord("123", "Must not rename", ["Must not replace author"],
                            "https://book.douban.com/subject/123/", MetaSourceInfo("douban", "Douban", ""),
                            publisher="Test publisher", description="Test <unsafe> description",
                            tags=["Test tag", "Test tag"], publishedDate="2020-01-02",
                            identifiers={"isbn": "9787121347962"})
        output = io.BytesIO()
        Image.new("RGB", (20, 30), "red").save(output, "JPEG")
        calibre.session.rollback()
        backup_library()
        changes, final = apply_missing(calibre, book_id, expected, record, output.getvalue())
        assert len(changes) == 5, changes
        book = calibre.get_book(book_id)
        assert (book.title, book.uuid, book.path, [a.name for a in book.authors]) == identity
        assert book.publishers[0].name == "Test publisher"
        assert "&lt;unsafe&gt;" in book.comments[0].text
        assert len(book.tags) == 1
        assert book.has_cover and (folder / "cover.jpg").read_bytes() == output.getvalue()
        assert calibre.session.query(db.Metadata_Dirtied).filter_by(book=book_id).first()
        # A second run, including a concurrent human edit, must preserve all values/files.
        book.comments[0].text = "Human edit wins"
        calibre.session.commit()
        record.publisher = "Must not replace"
        record.description = "Must not replace"
        changes, _ = apply_missing(calibre, book_id, expected, record, b"not an image")
        assert changes == [], changes
        book = calibre.get_book(book_id)
        assert book.comments[0].text == "Human edit wins"
        assert book.publishers[0].name == "Test publisher"
        assert (folder / "cover.jpg").read_bytes() == output.getvalue()
        stale = dict(expected, uuid="deleted-and-recreated")
        assert apply_missing(calibre, book_id, stale, record, None) == ([], None)
        assert list((state_path().parent / "douban-backups").glob("*-metadata.db"))
        book = calibre.get_book(book_id)
        book.tags = []
        calibre.session.commit()
        calibre.session.close()
    write_state({"books": {}})
    os.environ["DOUBAN_STARTUP_SCAN"] = "1"
    os.environ["DOUBAN_SCAN_LIMIT"] = "1"
    sources = {"douban": {"results": 1, "error": ""}, "google": {"results": 0, "error": ""}, "openlibrary": {"results": 0, "error": ""}}
    with patch("cps.metadata_enrichment.collect_candidates", return_value=([record], [record], "ISBN 精确匹配", sources)) as search, patch("cps.douban_automation.time.sleep"):
        TaskDoubanStartup().scan()
        assert read_state()["checked"] == 1, read_state()
        assert read_state()["updated"] == 1, read_state()
        assert search.call_count == 1
        TaskDoubanStartup().scan()
        assert search.call_count == 1, "Same-day container restart must not scrape again"
    with app.app_context():
        from cps.metadata_cleanup import prepare_cleanup, execute_cleanup, recover_cleanup
        calibre = db.CalibreDB()
        calibre.create_functions(config)
        # Actual source-labelled library entry, with disposable bytes instead of ebooks.
        labelled = calibre.session.query(db.Books).join(db.Data).filter(db.Books.id != book_id).first()
        labelled_id = labelled.id
        labelled.title = "Fixture title (Z-Library)"
        labelled.path = "Fixture Author/Fixture (Z-Library) ({})".format(labelled.id)
        for item in labelled.data:
            item.name = "Fixture (Z-Library) - Fixture Author"
        calibre.session.commit()
        expected = snapshot(labelled)
        original_path = labelled.path
        original_names = {str(f.id): f.name for f in labelled.data}
        folder = Path('/books') / labelled.path
        folder.mkdir(parents=True, exist_ok=True)
        for item in labelled.data:
            (folder / (item.name + '.' + item.format.lower())).write_bytes(b'unchanged ebook bytes')
        calibre.session.commit()
        # Failed DB commit must reverse file and directory renames.
        with patch.object(calibre.session, 'commit', side_effect=RuntimeError('simulated commit failure')):
            try:
                apply_missing(calibre, labelled.id, expected, None, None)
            except RuntimeError:
                pass
            else:
                raise AssertionError('Expected commit failure')
        assert folder.is_dir()
        calibre.session.expire_all()
        labelled = calibre.get_book(labelled_id)
        assert labelled.path == original_path and labelled.title == expected['title']
        changes, _ = apply_missing(calibre, labelled.id, expected, None, None)
        assert changes == ['清理 z-lib 标记']
        labelled = calibre.get_book(labelled_id)
        assert 'Z-Lib' not in labelled.title and 'Z-Lib' not in labelled.path
        for item in labelled.data:
            assert 'Z-Li' not in item.name
            assert (Path('/books') / labelled.path / (item.name + '.' + item.format.lower())).read_bytes() == b'unchanged ebook bytes'
        # Work-level matches must not assign an edition publisher, date or ISBN.
        from cps.metadata_enrichment import merged_record
        work_record = merged_record([record], '书名和作者高置信匹配')
        assert not work_record.publisher and not work_record.publishedDate and not work_record.identifiers
        calibre.session.close()
        # ISBN recommendation noise must fall back to a title query.
        from cps import metadata_enrichment as enrichment
        from cps.services.Metadata import MetaRecord, MetaSourceInfo
        from unittest.mock import Mock
        from types import SimpleNamespace
        providers = []
        for source in ('douban', 'weread', 'google', 'openlibrary'):
            info = MetaSourceInfo(source, source, 'https://example.test')
            wrong = MetaRecord('wrong', 'Unrelated recommendation', ['Other Author'], '', info)
            correct = MetaRecord('right', 'Fixture useful title', ['Test Author'], '', info)
            provider = SimpleNamespace(__id__=source, last_error='',
                                       search=Mock(side_effect=[[wrong], [correct]]), enrich=lambda record: record)
            providers.append(provider)
        with patch.object(enrichment, 'Douban', return_value=providers[0]), patch.object(enrichment, 'WeRead', return_value=providers[1]), patch.object(enrichment, 'Google', return_value=providers[2]), patch.object(enrichment, 'OpenLibrary', return_value=providers[3]):
            _, matches, _, _ = enrichment.collect_candidates({'title': 'Fixture useful title', 'authors': ['Test Author'], 'isbn': '9780306406157'})
        assert len(matches) == 4 and all(provider.search.call_count == 2 for provider in providers)
        saved_state = read_state()
        from cps.douban_automation import fingerprint
        retry_db = db.CalibreDB()
        retry_fingerprint = fingerprint(snapshot(retry_db.get_book(book_id)))
        retry_db.session.close()
        write_state({'books': {str(book_id): {'status': '无可补字段', 'checked_date': '2000-01-01', 'policy': 2, 'fingerprint': retry_fingerprint}}})
        with patch('cps.douban_automation.missing', side_effect=lambda book: book.id == book_id), patch('cps.metadata_enrichment.collect_candidates', return_value=([], [], '', {})) as retry_search, patch('cps.douban_automation.time.sleep'):
            TaskDoubanStartup(manual=True).scan()
        assert retry_search.call_count == 1, 'Missing fields should be retried on later days'
        with patch('cps.metadata_enrichment.collect_candidates', side_effect=RuntimeError('cannot schedule new futures after interpreter shutdown')):
            TaskDoubanStartup(manual=True, full=True).scan()
        assert read_state()['status'] == '检查中' and read_state()['checked'] == 0 and read_state()['pending_ids']
        from cps.douban_automation import write_state
        write_state(saved_state)
    # Check actual blueprint endpoint names used by the populated report template.
    from cps.admin import admi
    from cps.editbooks import editbook
    from cps.douban_automation import register_routes
    from flask import url_for
    from jinja2 import Environment, ChoiceLoader, DictLoader, FileSystemLoader
    register_routes(admi)
    app.register_blueprint(admi)
    app.register_blueprint(editbook)
    environment = Environment(loader=ChoiceLoader([
        DictLoader({"layout.html": "{% block body %}{% endblock %}"}),
        FileSystemLoader("/app/calibre-web/cps/templates")]), autoescape=True)
    with app.test_request_context():
        rendered = environment.get_template("douban_automation.html").render(
            url_for=url_for, csrf_token=lambda: "test", report=read_state(), automation_enabled=True, scan_limit=40)
        assert '/admin/book/' + str(book_id) in rendered
    print("INTEGRATION_OK: fill-only, cover preservation, HTML escaping, identity recheck, backup, dirty metadata, startup write, persisted daily restart guard report links, journalled filename cleanup and failed-write rollback", flush=True)
except Exception:
    import traceback
    traceback.print_exc()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1)
os._exit(0)
