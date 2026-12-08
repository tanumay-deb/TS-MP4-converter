"""A track picked in "Audio tracks…" goes only to files whose audio tracks have the same
languages in the same order: elsewhere the number is another language, or missing (the
video then came out with no sound at all)."""
from pathlib import Path

import app
from tsconverter.models import Job


def test_pick_goes_only_to_files_with_the_same_tracks(monkeypatch):
    langs = {"a.ts": ["jpn", "eng"], "b.ts": ["jpn", "eng"], "c.ts": ["jpn"],
             "d.ts": ["eng", "jpn"], "e.ts": []}                # e: couldn't be read
    monkeypatch.setattr(app, "audio_tracks",
                        lambda src: [{"lang": lang} for lang in langs[Path(src).name]])
    jobs = [Job(src=Path(name), out_dir=Path(".")) for name in langs]
    assert [j.src.name for j in app.same_audio_tracks(jobs, ["jpn", "eng"])] == ["a.ts", "b.ts"]
