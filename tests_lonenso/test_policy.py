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
