"""Conversion queue orchestration, decoupled from the UI.

Runs the worker pool, owns the cancel/pause events, and maps each engine
ConversionResult onto its Job (the single place a Job is mutated). The UI passes
in callbacks; this module never touches Tk. Callbacks may be invoked from worker
threads, so the UI side is responsible for marshalling to its main thread.
"""
from __future__ import annotations

import concurrent.futures
import threading
import time
from dataclasses import replace
from typing import Callable, List

from .models import Job, JobStatus


class _JobCancel:
    """Cancel signal for one job: the whole batch was cancelled, or the job was removed."""
    def __init__(self, batch: threading.Event, removed: set, job: Job):
        self._batch, self._removed, self._id = batch, removed, id(job)

    def is_set(self) -> bool:
        return self._batch.is_set() or self._id in self._removed


class QueueController:
    def __init__(
        self,
        converter,
        *,
        refresh: Callable[[Job], None],
        record: Callable[[Job, object], None],
        set_overall: Callable[[float], None],
        finished: Callable[[int, int, int, int], None],
        concurrency: Callable[[], int],
        should_delete_source: Callable[[], bool],
    ):
        self._converter = converter
        self._refresh = refresh
        self._record = record
        self._set_overall = set_overall
        self._finished = finished
        self._concurrency = concurrency
        self._should_delete = should_delete_source
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()
        self._thread = None
        self._removed: set = set()      # ids of jobs taken off the list during this batch
        self._order: List[Job] = []     # jobs not started yet, in the list's current order
        self._order_lock = threading.Lock()

    def is_paused(self) -> bool:
        return self.pause_event.is_set()

    def start(self, pending: List[Job]) -> None:
        self.cancel_event.clear()
        self.pause_event.clear()
        self._removed = set()
        self._thread = threading.Thread(
            target=self._run, args=(list(pending),), daemon=True,
            name="conversion-queue",
        )
        self._thread.start()

    def cancel(self) -> None:
        self.cancel_event.set()
        self.pause_event.clear()      # let any paused workers proceed to cancel

    def remove(self, jobs) -> None:
        """Take jobs out of the running batch: not started yet are skipped, a running
        one is stopped (also while paused) and its partial file deleted."""
        self._removed.update(id(j) for j in jobs)

    def reorder(self, jobs) -> None:
        """Jobs not started yet run in this order (the list was sorted or dragged)."""
        rank = {id(j): i for i, j in enumerate(jobs)}
        with self._order_lock:
            self._order.sort(key=lambda j: rank.get(id(j), len(rank)))

    def toggle_pause(self) -> bool:
        if self.pause_event.is_set():
            self.pause_event.clear()
        else:
            self.pause_event.set()
        return self.pause_event.is_set()

    def join(self, timeout=None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    # --- internals ------------------------------------------------------------

    def _run(self, pending: List[Job]) -> None:
        total = len(pending)
        if total == 0:
            self._finished(0, 0, 0, 0)
            return

        n_workers = max(1, min(8, self._concurrency()))
        n_workers = min(n_workers, total)
        counts = {"done": 0, "fail": 0, "cancel": 0, "removed": 0, "completed": 0}
        lock = threading.Lock()
        running, overlapped = set(), set()   # ids of jobs converting now / alongside another
        retry_alone: List[Job] = []
        sources = frozenset(src for j in pending for src in j.sources())

        def update_overall():
            with lock:
                pct = counts["completed"] / total * 100
            self._set_overall(pct)

        def worker(job: Job, alone: bool = False):
            cancel = _JobCancel(self.cancel_event, self._removed, job)
            # Queue-level pause: a not-yet-started job waits here while paused.
            # Jobs already running keep going; only new starts are held back.
            while self.pause_event.is_set() and not cancel.is_set():
                if job.status != "Paused":
                    job.status = "Paused"
                    self._refresh(job)
                time.sleep(0.2)

            if id(job) in self._removed:     # taken off the list before it started
                with lock:
                    counts["removed"] += 1
                    counts["completed"] += 1
                update_overall()
                return
            if self.cancel_event.is_set():
                job.status = JobStatus.CANCELLED.value
                self._refresh(job)
                with lock:
                    counts["cancel"] += 1
                    counts["completed"] += 1
                update_overall()
                return

            job.status = "Running"
            job.started_at = time.time()      # the overall ETA times each file from here
            self._refresh(job)
            with lock:
                if running:
                    overlapped.update(running)
                    overlapped.add(id(job))
                running.add(id(job))

            def on_progress(ev, j=job):
                j.apply_progress(ev)
                self._refresh(j)

            # The engine is pure: it returns a result, the controller maps it
            # onto the Job here. pause_event also suspends a running ffmpeg.
            result = self._converter.convert(
                replace(job.to_request(), queued_sources=sources),
                on_progress, cancel, self.pause_event)
            with lock:
                running.discard(id(job))
            if result.disk_full and not alone and id(job) in overlapped:
                # Parallel jobs share the drive's free space: one that ran out of room
                # alongside others may fit alone, so retry it after them, one at a time.
                job.status, job.stage, job.progress_pct = (
                    "Queued", "Waiting to retry alone (drive was full)", 0.0)
                self._refresh(job)
                with lock:
                    retry_alone.append(job)
                return
            job.apply_result(result)
            if result.status in (JobStatus.DONE, JobStatus.FAILED):
                self._record(job, result)

            if result.status == JobStatus.SKIPPED:     # output already there: not a failure
                with lock:
                    counts["done"] += 1
            elif result.status == JobStatus.DONE:
                with lock:
                    counts["done"] += 1
                if self._should_delete() and job.out_path and job.out_path.exists():
                    out = job.out_path.resolve()
                    gone = 0
                    for src in job.sources():          # a joined file's parts, all of them
                        if src.resolve() != out:
                            try:
                                src.unlink()
                                gone += 1
                            except OSError:
                                pass
                    if gone:
                        job.stage = "Source deleted" if gone == 1 else f"{gone} sources deleted"
            elif result.status == JobStatus.CANCELLED:
                with lock:
                    counts["removed" if id(job) in self._removed else "cancel"] += 1
                if job.out_path and job.out_path.exists():
                    try:
                        job.out_path.unlink()
                    except OSError:
                        pass
            else:  # FAILED
                with lock:
                    counts["fail"] += 1

            self._refresh(job)
            with lock:
                counts["completed"] += 1
            update_overall()

        def run_next(_):
            # Take the next job when a worker frees up, not when the batch starts, so
            # sorting or dragging the list mid-batch changes what converts next.
            with self._order_lock:
                job = self._order.pop(0)
            worker(job)

        with self._order_lock:
            self._order = list(pending)
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=n_workers, thread_name_prefix="ffmpeg-worker"
        ) as pool:
            list(pool.map(run_next, range(total)))
        for job in retry_alone:              # one at a time, now that the others are done
            worker(job, alone=True)

        self._converter.end_batch([j.out_path for j in pending])
        # Removed files are no longer part of the batch, so not part of "x/y done" either.
        self._finished(counts["done"], counts["fail"], counts["cancel"], total - counts["removed"])
