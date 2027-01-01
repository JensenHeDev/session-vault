"""Bounded, short-lived parsing workers for a large initial inventory."""
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
import multiprocessing


# Limit simultaneous large SQLite images, including their sidecars. A single
# larger file runs alone and is still subject to the reader's own size limits.
IN_FLIGHT_BYTES = 128 * 1024**2
MIN_FILES = 48


def parse_jobs(jobs, parse, workers, stopped):
    """Yield (job, result) as files finish. Never fork a running desktop/server."""
    queue = deque(jobs)
    if workers > 1 and len(queue) >= MIN_FILES and not stopped.is_set():
        pending = {}
        size = 0
        pool = None
        try:
            pool = ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("spawn"))
            while queue or pending:
                while queue and len(pending) < 2 * workers and not stopped.is_set():
                    job = queue[0]
                    cost = sum(part[0] for part in job[1])
                    if pending and size + cost > IN_FLIGHT_BYTES:
                        break
                    future = pool.submit(parse, job)
                    pending[future] = (queue.popleft(), cost)
                    size += cost
                if stopped.is_set():
                    return
                ready, _ = wait(pending, timeout=.1, return_when=FIRST_COMPLETED)
                for future in ready:
                    if stopped.is_set():
                        return
                    result = future.result()
                    job, cost = pending.pop(future)
                    size -= cost
                    yield job, result
        except (OSError, RuntimeError, ImportError, EOFError):
            # A restricted/broken process pool is not a source failure. Retry
            # only work that has not yet been returned, without logging paths.
            queue.extendleft(job for job, _ in reversed(pending.values()))
        finally:
            if pool is not None:
                pool.shutdown(cancel_futures=True)
    for job in queue:
        if stopped.is_set():
            return
        yield job, parse(job)
