from pathlib import Path

from watch_me.storage import default_database_url


def test_new_installation_uses_branded_database(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert default_database_url(tmp_path) == f"sqlite:///{tmp_path / 'data' / 'watch.me.db'}"


def test_existing_database_remains_readable_until_renamed(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    data = tmp_path / "data"
    data.mkdir()
    legacy = data / "netwatch.db"
    legacy.touch()
    assert default_database_url(tmp_path) == f"sqlite:///{legacy}"
    canonical = data / "watch.me.db"
    canonical.touch()
    assert default_database_url(tmp_path) == f"sqlite:///{canonical}"


def test_explicit_database_url_is_not_rewritten(tmp_path, monkeypatch):
    configured = "sqlite:///custom/runtime.db"
    monkeypatch.setenv("DATABASE_URL", configured)
    assert default_database_url(tmp_path) == configured


def test_entrypoints_reference_existing_renamed_package():
    root = Path(__file__).resolve().parent.parent
    for name, entrypoint in (
        ("run_watch.me.sh", "watch_me.main:app"),
        ("run_watch.me_poller.sh", "watch_me.poller"),
        ("backup_watch.me.sh", "watch_me.backup"),
        ("restore_watch.me.sh", "watch_me.backup"),
    ):
        assert entrypoint in (root / "scripts" / name).read_text()
    assert "<title>watch.me</title>" in (root / "web" / "index.html").read_text()
    assert (root / "watch.me_architecture.svg").exists()
