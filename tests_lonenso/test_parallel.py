import importlib.util
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'cps' / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value

parallel = module('metadata_parallel')
# test_policy supplies the lightweight cps package without starting the application.
from test_policy import network
import sys
health = sys.modules['cps.metadata_health']


class ParallelTests(unittest.TestCase):
    def test_bounded_parallel_and_single_consumer(self):
        lock = threading.Lock()
        active = maximum = 0
        consumer = threading.get_ident()
        seen = []
        def work(item):
            nonlocal active, maximum
            with lock:
                active += 1
                maximum = max(maximum, active)
            time.sleep(0.08 if item else 0.3)
            with lock:
                active -= 1
            return item * 2
        started = time.monotonic()
        for item, future in parallel.bounded_results(range(12), work, 4):
            self.assertEqual(threading.get_ident(), consumer)
            seen.append(item)
            self.assertEqual(future.result(), item * 2)
        elapsed = time.monotonic() - started
        self.assertEqual(set(seen), set(range(12)))
        self.assertNotEqual(seen[0], 0, 'Slow first book must not block ready books')
        self.assertEqual(maximum, 4)
        self.assertLess(elapsed, 0.8)

    def test_failures_remain_associated_with_their_book(self):
        def work(item):
            if item == 2:
                raise ValueError('fixture')
            return item
        results = {}
        for item, future in parallel.bounded_results(range(5), work, 2):
            try:
                results[item] = future.result()
            except ValueError:
                results[item] = 'failed'
        self.assertEqual(results, {0: 0, 1: 1, 2: 'failed', 3: 3, 4: 4})


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.override = patch.object(health, 'cli_param', SimpleNamespace(settings_path=self.folder.name + '/app.db'))
        self.override.start()
        health._last.clear()
        health._gates.clear()

    def tearDown(self):
        self.override.stop()
        self.folder.cleanup()

    def test_one_failed_request_skips_waiters_and_survives_reload(self):
        calls = []
        def request(_):
            try:
                with health.request_slot('fixture', interval=0):
                    calls.append(1)
                    time.sleep(0.03)
                    health.failure('fixture', 403)
            except health.SourceCooldown:
                pass
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(request, range(8)))
        self.assertEqual(len(calls), 1)
        self.assertGreater(health._read()['fixture']['retry_at'] - time.time(), 21000)
        health._gates.clear()
        with self.assertRaises(health.SourceCooldown):
            health.check('fixture')

    def test_source_locks_are_independent(self):
        entered = threading.Event()
        def slow():
            with health.request_slot('slow', interval=0):
                entered.set()
                time.sleep(0.2)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(slow)
            self.assertTrue(entered.wait(1))
            started = time.monotonic()
            with health.request_slot('fast', interval=0):
                pass
            self.assertLess(time.monotonic() - started, 0.1)
            future.result()

    def test_retry_after_backoff_and_success_reset(self):
        health.failure('fixture', 429, 7200)
        self.assertGreater(health._read()['fixture']['retry_at'] - time.time(), 7190)
        health.success('fixture')
        health.check('fixture')
        health.failure('fixture')
        first = health._read()['fixture']
        health.failure('fixture')
        second = health._read()['fixture']
        self.assertGreater(second['retry_at'] - first['retry_at'], 100)


if __name__ == '__main__':
    unittest.main()
