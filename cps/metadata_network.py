"""Bounded, cached requests to public metadata APIs (GPL-3.0-or-later)."""
import hashlib
import json
import os
import re
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit, urljoin, parse_qs

import requests
from . import cli_param
from .metadata_health import request_slot, success, failure

HOSTS = {"www.googleapis.com", "books.googleapis.com", "openlibrary.org", "weread.qq.com"}


def public_cover_url(url):
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.port in (None, 443) and not p.username and not p.password
                and ((p.hostname == "covers.openlibrary.org" and p.path.startswith("/b/id/"))
                     or (p.hostname == "cdn.weread.qq.com" and (p.path.startswith("/weread/cover/") or re.fullmatch(r"/outpic/[0-9]+/[0-9]+\.jpg", p.path)))
                     or (p.hostname in ("books.google.com", "books.googleusercontent.com") and p.path.startswith("/books/content"))))
    except (ValueError, TypeError):
        return False


def cover_redirect_url(original, target):
    try:
        source, dest = urlsplit(original), urlsplit(target)
        if dest.scheme != "https" or dest.port not in (None, 443) or dest.username or dest.password:
            return False
        if source.hostname in ("books.google.com", "books.googleusercontent.com"):
            return public_cover_url(target) and dest.hostname in ("books.google.com", "books.googleusercontent.com")
        match = re.fullmatch(r"/b/id/(\d+)-([SML])\.jpg", source.path)
        if source.hostname != "covers.openlibrary.org" or not match:
            return False
        trusted_host = dest.hostname == "archive.org" or re.fullmatch(r"ia[0-9]+\.[a-z0-9-]+\.archive\.org", dest.hostname or "")
        if not trusted_host:
            return False
        if dest.path == "/view_archive.php":
            query = parse_qs(dest.query)
            return (set(query) == {"archive", "file"}
                    and len(query["archive"]) == 1 and len(query["file"]) == 1
                    and bool(re.fullmatch(r"/[0-9]+/items/(olcovers[0-9]+)/\1-" + match[2] + r"\.zip", query["archive"][0]))
                    and query["file"][0] == match[1] + "-" + match[2] + ".jpg")
        return bool(re.search(r"/olcovers[0-9]+/olcovers[0-9]+-" + match[2] + r"\.zip/" + match[1] + "-" + match[2] + r"\.jpg$", dest.path))
    except (ValueError, TypeError):
        return False


def proxy_options():
    proxy = os.environ.get("METADATA_HTTP_PROXY", "")
    return {"http": proxy, "https": proxy} if proxy else {}


def json_request(url, params=None):
    host = urlsplit(url).hostname
    if host not in HOSTS or urlsplit(url).scheme != "https":
        raise ValueError("Unsupported metadata API")
    folder = Path(cli_param.settings_path).parent / "metadata-cache"
    folder.mkdir(exist_ok=True)
    key = hashlib.sha256(json.dumps([url, params], sort_keys=True).encode()).hexdigest()
    cache = folder / (key + ".json")
    if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    with request_slot(host):
        # Concurrent books requesting the same record reuse the first response.
        if cache.exists() and time.time() - cache.stat().st_mtime < 7 * 86400:
            try:
                return json.loads(cache.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                pass
        return _fetch_json(url, params, host, cache)


def _fetch_json(url, params, host, cache):
    session = requests.Session()
    session.trust_env = False
    session.headers["User-Agent"] = "Lonenso-Calibre-Web/2.0 (+https://github.com/Lonenso/calibre-web)"
    status = 0
    retry_after = 0
    try:
        for _ in range(3):
            with session.get(url, params=params, proxies={} if host == "weread.qq.com" else proxy_options(), timeout=(2, 6),
                             stream=True, allow_redirects=False) as response:
                status = response.status_code
                try:
                    retry_after = int(response.headers.get("Retry-After", "0"))
                except ValueError:
                    pass
                if status in (301, 302, 303, 307, 308):
                    target = urljoin(url, response.headers.get("Location", ""))
                    if urlsplit(target).hostname != host or urlsplit(target).scheme != "https":
                        raise ValueError("Unexpected metadata redirect")
                    url, params = target, None
                    continue
                if status == 404:
                    success(host)
                    cache.write_text("{}", encoding="utf-8")
                    return {}
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_content(65536):
                    content.extend(chunk)
                    if len(content) > 5 * 1024 * 1024:
                        raise ValueError("Metadata response too large")
                data = json.loads(content)
                temp = cache.with_suffix("." + str(threading.get_ident()) + ".tmp")
                temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                os.replace(temp, cache)
                success(host)
                return data
        raise ValueError("Too many metadata redirects")
    except Exception as error:
        failure(host, status if status >= 400 else 0, retry_after)
        raise RuntimeError("{}: {}".format(host, "HTTP " + str(status) if status else type(error).__name__)) from None
    finally:
        session.close()
