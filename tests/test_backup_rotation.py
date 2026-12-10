from datetime import UTC, datetime, timedelta

from city.security import backup


def _dump(root, stamp):
    path = root / f"city-{stamp:%Y%m%d-%H%M%S}.dump"
    path.touch()
    return path


def test_daily_weekly_monthly_rotation_keeps_newest_per_period(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUPS", tmp_path)
    start = datetime(2026, 1, 1, 1, tzinfo=UTC)
    paths = [_dump(tmp_path, start + timedelta(days=day)) for day in range(40)]

    backup.prune(3, 2, 1)

    kept = {p.name for p in tmp_path.iterdir()}
    assert kept == {
        paths[39].name, paths[38].name, paths[37].name,
        paths[31].name, paths[24].name,
    }


def test_daily_only_keeps_newest_dump(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUPS", tmp_path)
    start = datetime(2026, 1, 1, 1, tzinfo=UTC)
    paths = [_dump(tmp_path, start + timedelta(days=day)) for day in range(5)]

    backup.prune(1, 0, 0)

    assert [p.name for p in tmp_path.iterdir()] == [paths[-1].name]


def test_unparsable_dump_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUPS", tmp_path)
    newest = _dump(tmp_path, datetime(2026, 1, 2, tzinfo=UTC))
    malformed = tmp_path / "city-not-a-date.dump"
    malformed.touch()

    backup.prune(1, 0, 0)

    assert {p.name for p in tmp_path.iterdir()} == {newest.name, malformed.name}


def test_newest_dump_survives_zero_rotation_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUPS", tmp_path)
    paths = [_dump(tmp_path, datetime(2026, 1, day, tzinfo=UTC)) for day in (1, 2)]

    backup.prune(0, 0, 0)

    assert [p.name for p in tmp_path.iterdir()] == [paths[-1].name]
