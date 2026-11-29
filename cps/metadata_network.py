"""Bounded, cached requests to public metadata APIs (GPL-3.0-or-later)."""
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit, urljoin

import requests
from . import cli_param

_lock = threading.Lock()
_last = {}
_blocked = {}
HOSTS = {"www.googleapis.com", "books.googleapis.com", "openlibrary.org"}


def public_cover_url(url):
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.port in (None, 443) and not p.username and not p.password
                and ((p.hostname == "covers.openlibrary.org" and p.path.startswith("/b/id/"))
                     or (p.hostname in ("books.google.com", "books.googleusercontent.com") and p.path.startswith("/books/content"))))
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
    with _lock:
        if _blocked.get(host, 0) > time.monotonic():
            raise RuntimeError(host + " 暂不可用，冷却后重试")
        delay = 1.1 - (time.monotonic() - _last.get(host, 0))
        if delay > 0:
            time.sleep(delay)
        _last[host] = time.monotonic()
    session = requests.Session()
    session.trust_env = False
    session.headers["User-Agent"] = "Lonenso-Calibre-Web/2.0 (+https://github.com/Lonenso/calibre-web)"
    status = 0
    try:
        for _ in range(3):
            with session.get(url, params=params, proxies=proxy_options(), timeout=(3, 12),
                             stream=True, allow_redirects=False) as response:
                status = response.status_code
                if status in (301, 302, 303, 307, 308):
                    target = urljoin(url, response.headers.get("Location", ""))
                    if urlsplit(target).hostname != host or urlsplit(target).scheme != "https":
                        raise ValueError("Unexpected metadata redirect")
                    url, params = target, None
                    continue
                if status == 404:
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
                return data
        raise ValueError("Too many metadata redirects")
    except Exception as error:
        with _lock:
            _blocked[host] = time.monotonic() + (600 if status in (403, 429) else 60)
        raise RuntimeError("{}: {}".format(host, "HTTP " + str(status) if status else type(error).__name__)) from None
    finally:
        session.close()
