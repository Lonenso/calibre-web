import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "cps" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


policy = load("douban_policy")
compat = load("douban_compat")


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
