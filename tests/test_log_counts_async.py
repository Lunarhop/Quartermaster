"""Large log counts are cancellable, bounded and never run on the screen thread."""

import io
import threading

import pytest

from quartermaster.logbook import wigle
from quartermaster.ui.screens import logs
from tests.test_ui import make_app, press


@pytest.mark.parametrize("content", [b"", b"a", b"a\n", b"a\nb", b"a\n\n", b"a\r\nb\r\n",
                                     b"x" * (256 * 1024 - 1) + b"\ny\nz", b"x\n" * 300000])
@pytest.mark.parametrize("headers", [0, 1, 2])
def test_chunk_counts_match_physical_line_iterator(tmp_path, content, headers):
    path = tmp_path / "rows"
    path.write_bytes(content)
    with path.open("rb") as stream:
        expected = max(0, sum(1 for _ in stream) - headers)
    assert wigle.count_lines(path, headers) == expected
    assert wigle.count_lines(path, headers, limit=1) == min(expected, 1)


def test_chunk_count_can_be_cancelled_before_reading_or_between_chunks(tmp_path):
    path = tmp_path / "large"
    path.write_bytes(b"x\n" * 300000)
    assert wigle.data_rows(path, cancelled=lambda: True) is None
    checks = iter((False, True))
    assert wigle.data_rows(path, cancelled=lambda: next(checks)) is None


def test_upload_eligibility_reads_only_the_headers_and_first_record(monkeypatch):
    class Early(io.BytesIO):
        lines = 0

        def __next__(self):
            self.lines += 1
            assert self.lines <= 3
            return super().__next__()

        def read(self, *args):
            pytest.fail("an eligibility check must not read large chunks")

    source = Early(b"header\ncolumns\nrecord\n" * 1000)
    monkeypatch.setattr(wigle, "open", lambda *args, **kwargs: source, raising=False)
    assert wigle.data_rows("unused", limit=1) == 1 and source.lines == 3


def detail(tmp_path):
    app = make_app(tmp_path)
    path = app.logs_dir / "quartermaster_20261118-110640.wigle.csv"
    path.write_bytes(b"header\ncolumns\none\ntwo\n")
    path.with_name(path.name.replace(".wigle.csv", ".summary.csv")).write_bytes(b"columns\none\n")
    entry = app.log_files(refresh=True)[0]
    screen = logs.LogDetail(entry)
    app.push(screen)
    return app, screen, path


def finish(app, screen):
    screen.rows(app)
    if screen.worker is not None:
        screen.worker.join(2)
        assert not screen.worker.is_alive()
    press(app)


def test_blocked_disk_count_does_not_block_back_or_leave_a_late_screen_update(tmp_path, monkeypatch):
    app, screen, _ = detail(tmp_path)
    entered, release = threading.Event(), threading.Event()
    original = wigle.data_rows

    def slow(*args, **kwargs):
        if kwargs.get("limit"):
            return original(*args, **kwargs)
        entered.set()
        assert release.wait(2)
        return 2

    monkeypatch.setattr(wigle, "data_rows", slow)
    try:
        rows = screen.rows(app)
        assert any("Counting saved" in str(row) for row in rows)
        assert entered.wait(1)
        worker = screen.worker
        press(app, "ESC")
        assert screen.gone and app.screen is not screen
    finally:
        release.set()
        worker.join(2)
    press(app)
    assert screen.counts is None


def test_counts_wait_during_collection_and_read_after_stop(tmp_path, monkeypatch):
    app, screen, _ = detail(tmp_path)
    app.start_wardrive()
    screen = logs.LogDetail(screen.entry)
    app.push(screen)
    with monkeypatch.context() as patch:
        patch.setattr(wigle, "data_rows", lambda *a, **k: pytest.fail("counted while recording"))
        assert any("after the scan stops" in str(row) for row in screen.rows(app))
        assert screen.worker is None
    app.stop_wardrive()
    screen = logs.LogDetail(screen.entry)
    finish(app, screen)
    assert screen.counts == (2, 1)


def test_counts_are_cached_and_recomputed_when_file_changes(tmp_path, monkeypatch):
    app, screen, path = detail(tmp_path)
    finish(app, screen)
    assert screen.counts == (2, 1)
    cached = logs.LogDetail(screen.entry)
    with monkeypatch.context() as patch:
        patch.setattr(wigle, "data_rows", lambda *a, **k: pytest.fail("reread unchanged file"))
        cached.rows(app)
        assert cached.counts == (2, 1) and cached.worker is None
    with path.open("ab") as out:
        out.write(b"three\n")
    changed = logs.LogDetail(screen.entry)
    finish(app, changed)
    assert changed.counts == (3, 1)


def test_count_cache_is_bounded(tmp_path):
    app, screen, _ = detail(tmp_path)
    logs._counts.clear()
    for i in range(logs.COUNT_CACHE_SIZE + 5):
        screen.counted(((str(i), 10, 1, 1), ("missing-summary", None)), (i, None))
    assert len(logs._counts) == logs.COUNT_CACHE_SIZE
    logs._counts.clear()


@pytest.mark.parametrize("failed", ["rows", "devices"])
def test_reopening_retries_a_failed_count_with_unchanged_file_metadata(tmp_path, monkeypatch, failed):
    app, screen, _ = detail(tmp_path)
    original = wigle.data_rows
    with monkeypatch.context() as patch:
        if failed == "rows":
            patch.setattr(wigle, "data_rows", lambda *a, **k: original(*a, **k) if k.get("limit") else None)
        else:
            patch.setattr(logs, "line_count", lambda *a, **k: None)
        finish(app, screen)
        assert screen.counts == ((None, 1) if failed == "rows" else (2, None))
    reopened = logs.LogDetail(screen.entry)
    finish(app, reopened)
    assert reopened.counts == (2, 1)
