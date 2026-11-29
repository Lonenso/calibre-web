import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
import sys
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "cps" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


policy = load("douban_policy")
compat = load("douban_compat")

placeholder = ModuleType("cps")
placeholder.__path__ = [str(ROOT / 'cps')]
placeholder.cli_param = SimpleNamespace(settings_path="/tmp/app.db")
previous = sys.modules.get("cps")
sys.modules["cps"] = placeholder
try:
    spec = importlib.util.spec_from_file_location("cps.metadata_network", ROOT / "cps/metadata_network.py")
    network = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(network)
finally:
    if previous is None:
        sys.modules.pop("cps", None)
    else:
        sys.modules["cps"] = previous


class PolicyTests(unittest.TestCase):
    def record(self, title, authors, source="douban", isbn=""):
        return SimpleNamespace(id="1", title=title, authors=authors,
                               source=SimpleNamespace(id=source), identifiers={"isbn": isbn})

    def test_missing_isbn_title_and_author(self):
        identity = {"title": "C语言接口与实现 创建可重用软件的技术", "authors": ["[美]戴维 R.汉森（David R. Hanson）"], "isbn": ""}
        good = self.record("C语言接口与实现", ["David R. Hanson"])
        bad = self.record("C语言接口与实现", ["Different Person"])
        records, basis = policy.select_matches(identity, [bad, good])
        self.assertEqual(records, [good])
        self.assertIn("书名和作者", basis)

    def test_zlibrary_author_hint_and_labels(self):
        title = "算法引论 一种创造性方法 (Udi Manber) (Z-Library)"
        query, authors, hinted = policy.search_identity(title, ["未知"])
        self.assertTrue(hinted)
        self.assertEqual(authors, ["Udi Manber"])
        self.assertNotIn("Z-Library", policy.clean_source_label(title))
        candidate = self.record("算法引论：一种创造性方法", ["Udi Manber"])
        self.assertEqual(policy.select_matches({"title": title, "authors": ["未知"]}, [candidate])[0], [candidate])
        self.assertEqual(policy.clean_source_label("原书（第2版）"), "原书（第2版）")
        self.assertEqual(policy.clean_source_label("Understanding zlib"), "Understanding zlib")
        self.assertEqual(policy.search_identity("从文自传（畅销纪念版）", ["沈从文"])[0], "从文自传")
        self.assertGreaterEqual(policy.author_similarity(["F Harary"], ["Frank Harary"]), 0.95)
        self.assertEqual(policy.clean_source_label("Book (z-library.sk, 1lib.sk, z-lib.sk)"), "Book")

    def test_unknown_author_needs_independent_agreement(self):
        cleaned = 'The implementation of functional programming languages (Simon L Peyton Jones)'
        _, hints, hinted = policy.search_identity(cleaned, ['未知'])
        self.assertTrue(hinted)
        self.assertEqual(hints, ['Simon L Peyton Jones'])
        identity = {"title": "Practical Binary Analysis", "authors": ["未知"]}
        a = self.record(identity["title"], ["Dennis Andriesse"])
        b = self.record(identity["title"], ["Dennis Andriesse"], "openlibrary")
        self.assertEqual(policy.select_matches(identity, [a])[0], [])
        self.assertEqual(len(policy.select_matches(identity, [a, b])[0]), 2)
        b.authors = ["Different Author"]
        self.assertEqual(policy.select_matches(identity, [a, b])[0], [])

    def test_wrong_authors_and_nearby_titles_are_rejected(self):
        self.assertLess(policy.author_similarity(["John Smith"], ["Jon Smith"]), 0.9)
        self.assertLess(policy.author_similarity(["（美）A Person"], ["（美）Other Person"]), 0.9)
        self.assertLess(policy.title_similarity("人性的弱点", "人性的优点"), 0.94)
        matches, _ = policy.select_matches({"title": "Python Cookbook", "authors": ["David Beazley"]},
                                           [self.record("Python Cookbook", ["Alex Martelli"])])
        self.assertEqual(matches, [])
        self.assertEqual(policy.select_matches({"title": "从文自传", "authors": ["沈从文"]},
                                              [self.record("从文自传（上册）", ["沈从文"])])[0], [])

    def test_openlibrary_cover_redirects_stay_on_matching_archive_cover(self):
        original = "https://covers.openlibrary.org/b/id/4171156-L.jpg?default=false"
        target = "https://archive.org/download/olcovers417/olcovers417-L.zip/4171156-L.jpg"
        self.assertTrue(network.cover_redirect_url(original, target))
        self.assertFalse(network.cover_redirect_url(original, target.replace('4171156-L.jpg', '123-L.jpg')))
        self.assertFalse(network.cover_redirect_url(original, target.replace('archive.org', 'evil.test')))
        self.assertFalse(network.cover_redirect_url(original, target.replace('https:', 'http:')))
        self.assertTrue(network.public_cover_url('https://cdn.weread.qq.com/weread/cover/a/s_a.jpg'))
        self.assertTrue(network.public_cover_url('https://cdn.weread.qq.com/outpic/651/3000476651.jpg'))
        archive = 'https://ia600606.us.archive.org/view_archive.php?archive=/30/items/olcovers417/olcovers417-L.zip&file=4171156-L.jpg'
        self.assertTrue(network.cover_redirect_url(original, archive))
        self.assertFalse(network.cover_redirect_url(original, archive.replace('file=4171156', 'file=123')))
        self.assertFalse(network.cover_redirect_url(original, archive.replace('olcovers417-L.zip', '../../other.zip')))
        self.assertFalse(network.cover_redirect_url(original, archive + '&redirect=https://evil.test'))
        self.assertFalse(network.public_cover_url('https://cdn.weread.qq.com.evil.test/weread/cover/a/s_a.jpg'))

    def test_invalid_isbn_never_matches(self):
        for value in ("", "9787121347963", "not-isbn", "1234567891"):
            self.assertEqual(policy.isbn13(value), "")

    def test_isbn10_conversion_and_unique_match(self):
        record = SimpleNamespace(id="1", identifiers={"isbn": "9780306406157"})
        self.assertEqual(policy.isbn13("0-306-40615-2"), "9780306406157")
        self.assertIs(policy.exact_match("0306406152", [record]), record)
        self.assertIsNone(policy.exact_match("9787121347962", [record]))
        self.assertIsNone(policy.exact_match("", [record]))
        other = SimpleNamespace(id="2", identifiers=record.identifiers)
        self.assertIsNone(policy.exact_match("0306406152", [record, other]))

    def test_daily_restart_guard(self):
        self.assertFalse(policy.daily_due("2026-11-29", "2026-11-29"))
        self.assertTrue(policy.daily_due("2026-11-29", "2026-11-30"))
        self.assertTrue(policy.daily_due(None, "2026-11-29"))

    def test_cover_allowlist(self):
        good = "https://img9.doubanio.com/view/subject/l/public/s123.jpg"
        self.assertIn("Referer", compat.cover_headers(good))
        for value in ("http://127.0.0.1/a", good.replace("https", "http"),
                      good + "?redirect=x", good.replace("img9.doubanio.com", "evil.com"),
                      good.replace("img9.doubanio.com", "img9.doubanio.com:bad"),
                      good.replace("img9.doubanio.com", "user@img9.doubanio.com")):
            self.assertEqual(compat.cover_headers(value), {})


if __name__ == "__main__":
    unittest.main()
