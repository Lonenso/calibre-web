"""Collect candidates independently and merge only evidence-backed fields."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import re
import time
from .metadata_health import request_slot, success, failure, SourceCooldown
from .douban_policy import isbn13, search_identity, select_matches, author_aliases, title_similarity
from .metadata_provider.douban import Douban
from .metadata_provider.google import Google
from .metadata_provider.openlibrary import OpenLibrary
from .metadata_provider.weread import WeRead

def collect_candidates(identity):
    title, authors, _ = search_identity(identity["title"], identity.get("authors", []))
    query = re.split(r"[:：]|\s+(?=[\u4e00-\u9fff])|\(", title)[0].strip()
    if "..." in identity["title"]:
        query = re.sub(r"\s+\S+$", "", query)
    query = query or title
    isbn = isbn13(identity.get("isbn"))
    providers = [Douban(), WeRead(), Google(), OpenLibrary()]

    def search(provider):
        if provider.__id__ != "douban":
            return search_unlocked(provider)
        try:
            with request_slot("douban"):
                provider.max_results = 5
                provider, records = search_unlocked(provider)
                error = getattr(provider, "last_error", "")
                if error:
                    status = 403 if "403" in error else 429 if "429" in error else 0
                    failure("douban", status)
                    provider.last_error = "豆瓣 HTTP " + str(status) if status else "豆瓣网络请求失败"
                else:
                    success("douban")
                return provider, records
        except SourceCooldown as error:
            provider.last_error = str(error)
            return provider, []

    def search_unlocked(provider):
        try:
            records = provider.search(isbn or query)
            if isbn and not select_matches(identity, records)[0] and not getattr(provider, "last_error", ""):
                records = records + provider.search(query)
            return provider, records
        except Exception as error:
            provider.last_error = str(error)
            return provider, []

    records, sources = [], {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for provider, rows in pool.map(search, providers):
            records.extend(rows)
            sources[provider.__id__] = {"results": len(rows), "error": getattr(provider, "last_error", "")}
    matches, basis = select_matches(identity, records)
    if not matches:
        plausible = [r for r in records if r.source.id == "openlibrary" and title_similarity(identity["title"], r.title) >= 0.94]
        for record in plausible[:2]:
            providers[3].enrich(record, with_authors=True)
        matches, basis = select_matches(identity, records)
    # Fetch work descriptions only for candidates already accepted by identity checks.
    for record in matches:
        if record.source.id == "openlibrary":
            providers[3].enrich(record)
            if providers[3].last_error:
                sources["openlibrary"]["error"] = providers[3].last_error
    return records, matches, basis, sources


def merged_record(matches, basis):
    if not matches:
        return None
    # Prefer Chinese catalogue descriptions, followed by Google and OL work data.
    record = deepcopy(matches[0])
    record.description = next((r.description for r in matches if r.description), "")
    record.tags = list(dict.fromkeys(t for r in matches for t in (r.tags or []) if isinstance(t, str) and t.strip()))[:12]
    record.cover = next((r.cover for r in matches if r.cover and r.cover.startswith("https://")), "")
    record._cover_candidates = list(dict.fromkeys(r.cover for r in matches if r.cover and r.cover.startswith("https://")))
    if basis != "ISBN 精确匹配":
        # Work identity is enough for descriptions, but not for choosing an edition.
        record.publisher, record.publishedDate, record.identifiers = "", "", {}
    else:
        record.publisher = next((r.publisher for r in matches if r.publisher), "")
        record.publishedDate = next((r.publishedDate for r in matches if r.publishedDate), "")
    return record
