import tarfile

from city.security import backup


def test_mask_secrets_only_changes_secret_like_assignments():
    text = 'api_key = "x"\nopenai_key="y"\n[provider]\ntoken = "z"\nmax_running = 4\nallow_paid_workers = true\n'

    assert backup.mask_secrets(text) == (
        'api_key = "(hidden)"\nopenai_key = "(hidden)"\n[provider]\n'
        'token = "(hidden)"\nmax_running = 4\nallow_paid_workers = true\n'
    )


def test_files_archive_contains_only_approved_files_and_masks_secrets(tmp_path, monkeypatch):
    root = tmp_path / "city"
    workers = root / "workers"
    (root / "projects").mkdir(parents=True)
    (root / "app").mkdir()
    workers.mkdir()
    (root / "settings.toml").write_text('api_key = "settings-secret"\nmax_running = 4\n')
    (workers / "a.toml").write_text('token = "worker-secret"\nallow_paid_workers = true\n')
    (workers / "ignored.txt").write_text("no")
    (root / "projects" / "CLAUDE.md").write_text("planner notes")
    (root / "app" / "TESTS_METIERS.md").write_text("admin rules")
    (root / "secrets").mkdir()
    (root / "secrets" / "credentials").write_text("must not be read")
    outside = tmp_path / "outside.toml"
    outside.write_text('secret = "outside"')
    try:
        (workers / "linked.toml").symlink_to(outside)
    except OSError:
        pass
    monkeypatch.setenv("CITY_ROOT", str(root))
    monkeypatch.setattr(backup, "BACKUPS", tmp_path / "backups")

    result = backup.files_archive("20261210-030000")

    assert result == tmp_path / "backups" / "city-20261210-030000.files.tar.gz"
    assert result.stat().st_mode & 0o777 == 0o640
    with tarfile.open(result, "r:gz") as archive:
        assert archive.getnames() == [
            "settings.toml", "planner-notes/CLAUDE.md", "TESTS_METIERS.md", "workers/a.toml",
        ]
        assert all(item.isfile() and item.mode == 0o640 for item in archive.getmembers())
        contents = {name: archive.extractfile(name).read().decode() for name in archive.getnames()}
    assert contents["settings.toml"] == 'api_key = "(hidden)"\nmax_running = 4\n'
    assert contents["workers/a.toml"] == 'token = "(hidden)"\nallow_paid_workers = true\n'


def test_prune_removes_matching_and_orphan_archives(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUPS", tmp_path)
    old_dump = tmp_path / "city-20251231-010000.dump"
    old_dump.touch()
    dump = tmp_path / "city-20260101-010000.dump"
    dump.touch()
    matching = tmp_path / "city-20251231-010000.files.tar.gz"
    matching.touch()
    orphan = tmp_path / "city-20250101-010000.files.tar.gz"
    orphan.touch()

    backup.prune(1, 0, 0)

    assert not matching.exists()
    assert not orphan.exists()
    assert not old_dump.exists()
    assert dump.exists()


def test_a_backup_keeps_the_archive_made_with_its_dump(tmp_path, monkeypatch):
    """The whole backup, clean-up included: a wrong stamp once got every archive deleted at once."""
    import asyncio

    (tmp_path / "root").mkdir()
    (tmp_path / "root" / "settings.toml").write_text("max_running = 4\n")
    monkeypatch.setenv("CITY_ROOT", str(tmp_path / "root"))
    monkeypatch.setattr(backup, "BACKUPS", tmp_path / "backups")

    class Docker:
        async def service_containers(self, project, service):
            return [{"Id": "db"}]

        async def exec_run(self, cid, cmd, sink):
            sink(backup.DUMP_MAGIC + b"rows")
            return 0, "", ""

    class Records:
        async def backup_record(self, *row):
            self.row = row

    said = []
    dump = asyncio.run(backup.backup(Docker(), Records(), log=said.append))
    assert sorted(p.name for p in (tmp_path / "backups").iterdir()) == [dump.name, dump.name.replace(".dump", ".files.tar.gz")], said
