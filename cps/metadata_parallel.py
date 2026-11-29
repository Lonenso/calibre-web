"""Bounded book prefetch; ORM and file mutations stay in the caller."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED


def bounded_results(items, function, workers=4):
    iterator = iter(items)
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="metadata-book")
    pending = {}
    try:
        for _ in range(workers):
            item = next(iterator, None)
            if item is not None:
                pending[pool.submit(function, item)] = item
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                item = pending.pop(future)
                yield item, future
                following = next(iterator, None)
                if following is not None:
                    pending[pool.submit(function, following)] = following
    finally:
        for future in pending:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)
