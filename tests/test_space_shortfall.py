"""Free-space check before Start: warn per drive when the outputs probably won't fit."""
import shutil

import app


def test_warns_only_when_the_drive_is_too_small(tmp_path):
    free = shutil.disk_usage(tmp_path).free
    assert app.space_shortfall([(tmp_path, 1000)]) == []
    short = app.space_shortfall([(tmp_path, free), (tmp_path, free)])   # sums per drive
    assert len(short) == 1 and short[0][1] == 2 * free


def test_output_folder_that_does_not_exist_yet_uses_its_drive(tmp_path):
    free = shutil.disk_usage(tmp_path).free
    short = app.space_shortfall([(tmp_path / "new" / "folder", free + 1)])
    assert short and short[0][0] == tmp_path
