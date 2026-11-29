"""Conservative, independently testable rules for startup enrichment (GPL-3.0)."""
import re
import unicodedata
from difflib import SequenceMatcher

POLICY_VERSION = 2
SOURCE_MARKER = r"(?:z(?:[\s._-]+lib(?:rary)?|library)(?:\.[a-z]{2,8})?|zlib\.[a-z]{2,8}|1lib\.[a-z]{2,8})"


def clean_source_label(value):
    """Remove recognizable source suffixes, including Calibre-truncated labels."""
    if not re.search(SOURCE_MARKER + r"|\(z[-_ ]li", value or "", re.I):
        return value or ""
    value = unicodedata.normalize("NFKC", value or "")
    value = re.sub(r"\s*[\[(]\s*" + SOURCE_MARKER + r"(?:\s*[,;/]\s*" + SOURCE_MARKER + r")*\s*[\])]", "", value, flags=re.I)
    value = re.sub(r"\s*[-_(\[]?\s*" + SOURCE_MARKER + r"\s*[)\]]?\s*$", "", value, flags=re.I)
    value = re.sub(r"\s*\(z[-_ ]li(?:b(?:r(?:a(?:r(?:y)?)?)?)?)?\s*$", "", value, flags=re.I)
    return value.strip().rstrip(" _-")


def norm(value):
    return re.sub(r"[^\w]", "", unicodedata.normalize("NFKC", value or "").casefold()).replace("_", "")


def known_authors(authors):
    return [a for a in authors if "译者" not in a and norm(a) not in ("", "未知", "佚名", "unknown", "anonymous", "作者不详")]


def search_identity(title, authors):
    cleaned = unicodedata.normalize("NFKC", clean_source_label(title))
    usable = known_authors(authors)
    hints = []
    # Source filenames often end in (Author One, Author Two) before (Z-Library).
    if not usable and re.search(SOURCE_MARKER, title, re.I):
        bracket = re.search(r"\(([^()]+)\)\s*$", cleaned)
        if bracket and not re.search(r"版|edition|vol\.|series|经典|全集", bracket[1], re.I):
            hints = known_authors([s.strip() for s in re.split(r"[,，;；]|\betc\.?\b", bracket[1]) if norm(s.strip())])
            cleaned = cleaned[:bracket.start()].strip()
        elif re.search(r"\s(?:美|英|法|德)\s.+?著", cleaned):
            m = re.search(r"\s(?:美|英|法|德)\s(.+?)著", cleaned)
            hints = [m[1].strip()]
            cleaned = cleaned[:m.start()].strip()
    # Remove advertising parentheses for search, while preserving the stored title.
    for _ in range(3):
        cleaned = re.sub(r"\([^()]*\)", "", cleaned)
    cleaned = re.sub(r"\s*(?:tg@|https?://|www\.).*$", "", cleaned, flags=re.I)
    cleaned = re.sub(r"^(?:作家榜经典|果麦经典|读客经典|译文经典)[:：]", "", cleaned)
    cleaned = re.sub(r"\.{2,}.*$", "", cleaned).strip()
    return cleaned, usable or hints, bool(hints)


def author_aliases(value):
    value = unicodedata.normalize("NFKC", value)
    value = re.sub(r"[\[【(](?:美|英|法|德|日|俄|意|中|加拿大|澳|奥|瑞典)[\]】)]", "", value)
    value = re.sub(r"作者|译者|编著|著|译", "", value)
    pieces = re.split(r"[()（）|]", value)
    if re.search(r"[·•]", value):
        surname = re.split(r"[·•]", value)[-1].strip()
        if re.fullmatch(r"[\u4e00-\u9fff]{2,}", surname):
            pieces.append(surname)
    chinese = "".join(re.findall(r"[\u4e00-\u9fff]+", value))
    if len(chinese) >= 2:
        pieces.append(chinese)
    return [p.strip() for p in pieces if norm(p.strip()) and p.strip() not in ("美", "英", "法", "德", "日", "俄", "中")]


def author_similarity(left, right):
    best = 0.0
    for a in left:
        for b in right:
            for x in author_aliases(a):
                for y in author_aliases(b):
                    nx, ny = norm(x), norm(y)
                    if nx == ny:
                        best = max(best, 1.0)
                    if min(len(nx), len(ny)) >= 8 and (nx in ny or ny in nx):
                        best = max(best, 0.98)
                    # Full English names may be inverted; initials are not surnames alone.
                    tx, ty = re.findall(r"[a-z]+", x.casefold()), re.findall(r"[a-z]+", y.casefold())
                    if len(tx) >= 2 and len(ty) >= 2 and sorted(tx) == sorted(ty):
                        best = max(best, 1.0)
                    if len(tx) >= 2 and len(ty) >= 2:
                        for vx in (tx, tx[1:] + tx[:1]):
                            for vy in (ty, ty[1:] + ty[:1]):
                                compatible = lambda u, v: u == v or (len(u) == 1 and v.startswith(u)) or (len(v) == 1 and u.startswith(v))
                                if (len(vx[-1]) >= 3 and vx[-1] == vy[-1] and compatible(vx[0], vy[0])
                                        and all(compatible(u, v) for u, v in zip(vx[1:-1], vy[1:-1]))):
                                    best = max(best, 0.98)
                    if len(nx) >= 6 and len(ny) >= 6:
                        score = SequenceMatcher(None, nx, ny).ratio()
                        if score >= 0.97:
                            best = max(best, score)
    return best


def title_similarity(left, right):
    a, _, _ = search_identity(left, [])
    b, _, _ = search_identity(right, [])
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    # A colon/subtitle or a truncated long title can identify the same work.
    amin = norm(re.split(r"[:：]|\s+(?=[\u4e00-\u9fff])", search_identity(left, ["known"])[0])[0])
    bmin = norm(re.split(r"[:：]|\s+(?=[\u4e00-\u9fff])", search_identity(right, ["known"])[0])[0])
    if amin == bmin and len(amin) >= 4:
        return 0.98
    short, long = sorted((a, b), key=len)
    if len(short) >= 16 and long.startswith(short):
        return 0.97
    return SequenceMatcher(None, a, b).ratio()


def select_matches(identity, records):
    """Return (compatible candidates, match basis); never invent an edition ISBN."""
    wanted = isbn13(identity.get("isbn"))
    exact = [r for r in records if wanted and isbn13(r.identifiers.get("isbn")) == wanted]
    if exact:
        return exact, "ISBN 精确匹配"
    title, authors, hinted = search_identity(identity["title"], identity.get("authors", []))
    matches = [r for r in records if volumes(identity["title"]) == volumes(r.title) and title_similarity(title, r.title) >= 0.94
               and authors and author_similarity(authors, getattr(r, "_author_aliases", r.authors)) >= 0.90]
    if matches:
        return matches, "书名和作者高置信匹配" + ("（作者来自文件名）" if hinted else "")
    # Unknown authors require agreement between two independent providers on an exact distinctive title.
    if not authors and len(norm(title)) >= 12:
        exact_titles = [r for r in records if volumes(identity["title"]) == volumes(r.title) and norm(search_identity(r.title, ["known"])[0]) == norm(title) and r.authors]
        for candidate in exact_titles:
            group = [r for r in exact_titles if author_similarity(candidate.authors, r.authors) >= 0.95]
            if len({r.source.id for r in group}) >= 2:
                return group, "多个来源的书名和作者一致"
    return [], "匹配置信度不足"


def volumes(title):
    value = unicodedata.normalize("NFKC", title).casefold()
    return tuple(sorted(re.findall(r"(?:第?[一二三四五六七八九十0-9]+[卷册部]|[上中下][卷册部]|\b(?:vol\.?|volume|part)\s*[0-9]+)", value)))


def isbn13(value):
    value = re.sub(r"[\s-]", "", str(value or "")).upper()
    if len(value) == 10 and value[:9].isdigit() and (value[-1].isdigit() or value[-1] == "X"):
        digits = [int(c) if c != "X" else 10 for c in value]
        if sum((10 - i) * n for i, n in enumerate(digits)) % 11:
            return ""
        value = "978" + value[:9]
        value += str((-sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(value))) % 10)
    if len(value) != 13 or not value.isdigit() or not value.startswith(("978", "979")):
        return ""
    return value if sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(value)) % 10 == 0 else ""


def exact_match(isbn, records):
    wanted = isbn13(isbn)
    matches = {str(r.id): r for r in records if wanted and isbn13(r.identifiers.get("isbn")) == wanted}
    return next(iter(matches.values())) if len(matches) == 1 else None


def daily_due(last_attempt, today):
    return last_attempt != today
