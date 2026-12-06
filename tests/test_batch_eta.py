"""Overall ETA: per-file speed from finished files, remaining files spread over the
workers in list order."""
from pathlib import Path

import pytest

import app
from tsconverter.models import Job, Mode

NOW = 1000.0


def _job(status, size, started=None, completed=None, duration=0.0, done=0.0,
         fmt="mkv", mode=Mode.AUTO):
    return Job(src=Path("x.ts"), out_dir=Path("."), file_size=size, started_at=started,
               completed_at=completed, duration=duration, seconds_done=done, status=status,
               out_format=fmt, mode=mode)


FINISHED = _job("Done", 1000, started=900, completed=910)        # 100 B/s, every phase


def test_speed_comes_from_finished_files_start_to_end():
    assert app.file_rate([FINISHED, _job("Queued", 5), _job("Failed", 9)]) == 100


def test_eta_one_file_at_a_time():
    jobs = [FINISHED,
            _job("Running", 1000, started=NOW - 4, duration=10, done=5),   # 6 s to go
            _job("Queued", 2000)]                                          # then 20 s
    assert app.batch_eta(jobs, NOW, workers=1) == pytest.approx(26)


def test_eta_with_two_in_parallel():
    jobs = [FINISHED, _job("Running", 1000, started=NOW - 2),            # 8 s to go
            _job("Queued", 1000), _job("Queued", 1000)]                   # 10 s each
    # free worker: 0 + 10 = 10; then the first to free up (8) takes the last: 18.
    assert app.batch_eta(jobs, NOW, workers=2) == pytest.approx(18)


def test_no_jump_when_the_next_file_starts():
    # A file that just started reports ~no speed; the old estimate went 20 min -> 4 h.
    first = _job("Done", 1000, started=NOW - 60.5, completed=NOW - 0.5)
    nxt = _job("Running", 1000, started=NOW - 0.5, duration=60, done=0.05)
    eta = app.batch_eta([first, nxt, _job("Queued", 1000)], NOW, workers=1)
    assert eta == pytest.approx(120, abs=1)                     # 2 files at 60 s each


def test_before_any_file_finishes_a_copys_bar_counts_half():
    # +faststart rewrites the whole file after the bar reaches 100%.
    copy = _job("Running", 1000, started=NOW - 10, duration=60, done=60, fmt="mp4")
    assert app.batch_eta([copy], NOW, workers=1) == pytest.approx(10)


def test_a_file_running_longer_than_expected_still_counts():
    slow = _job("Running", 1000, started=NOW - 30, duration=10, done=8)    # 80% after 30 s
    assert app.batch_eta([FINISHED, slow], NOW, workers=1) == pytest.approx(2)   # 200 B left


def test_last_batch_speed_until_a_file_finishes():
    assert app.batch_eta([_job("Queued", 6000)], NOW, 1, prior_rate=100) == pytest.approx(60)


def test_unknown_until_there_is_something_to_go_on():
    assert app.batch_eta([_job("Queued", 3000)], NOW, workers=2) == 0.0
