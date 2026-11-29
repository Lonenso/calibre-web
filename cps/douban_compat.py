# Local Douban cover compatibility patch, 2026-11-29.
import re
from urllib.parse import urlsplit

def cover_headers(url):
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except (TypeError, ValueError):
        return {}
    if (parsed.scheme == "https" and port in (None, 443)
            and not parsed.username and not parsed.password
            and re.fullmatch(r"img[0-9]+\.doubanio\.com", parsed.hostname or "")
            and re.fullmatch(r"/view/subject/[a-z]+/public/s[0-9]+\.(jpg|png|webp)", parsed.path)
            and not parsed.query and not parsed.fragment):
        return {"Referer": "https://book.douban.com/",
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"}
    return {}
