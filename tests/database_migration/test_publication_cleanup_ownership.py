import importlib
import os
from pathlib import Path

import pytest


WRITERS = [
    "pg4_accounts", "pg4_account_state", "pg4_runtime_acceptance", "pg4_preflight",
    "pg5_messaging", "pg5_runtime_acceptance",
]


@pytest.mark.parametrize("module_name", WRITERS)
def test_failed_exclusive_open_preserves_other_writers_partial(tmp_path, monkeypatch, module_name):
    module = importlib.import_module(f"tools.database_migration.{module_name}")
    destination = tmp_path / "report.json"
    partial = tmp_path / "report.json.partial"
    original_open = os.open
    original_path_open = Path.open

    def racing_open(path, flags, *args, **kwargs):
        if Path(path) == partial:
            descriptor = original_open(path, flags, *args, **kwargs)
            os.write(descriptor, b"other writer")
            os.close(descriptor)
            raise FileExistsError("concurrent writer")
        return original_open(path, flags, *args, **kwargs)

    def racing_path_open(path, mode="r", *args, **kwargs):
        if path == partial and mode == "x":
            with original_path_open(path, "x", encoding="utf-8") as stream:
                stream.write("other writer")
            raise FileExistsError("concurrent writer")
        return original_path_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "open", racing_open)
    monkeypatch.setattr(Path, "open", racing_path_open)
    with pytest.raises((RuntimeError, FileExistsError)):
        module._write_report(destination, {"status": "test"})
    assert partial.read_text(encoding="utf-8") == "other writer"
    assert not destination.exists()


@pytest.mark.parametrize("module_name", WRITERS)
def test_concurrent_destination_is_preserved_and_owned_partial_removed(tmp_path, monkeypatch, module_name):
    module = importlib.import_module(f"tools.database_migration.{module_name}")
    destination = tmp_path / "report.json"
    partial = tmp_path / "report.json.partial"

    def racing_publication(source, target):
        assert Path(source) == partial and Path(target) == destination
        destination.write_text("other report", encoding="utf-8")
        raise FileExistsError("concurrent publication")

    # Windows publishes with its non-replacing rename; POSIX uses a hard link.
    monkeypatch.setattr(os, "rename" if os.name == "nt" else "link", racing_publication)
    with pytest.raises((RuntimeError, FileExistsError)):
        module._write_report(destination, {"status": "test"})
    assert destination.read_text(encoding="utf-8") == "other report"
    assert not partial.exists()
