from __future__ import annotations

from pathlib import Path

import pytest

from tether.util import container_path_for_extra_mount


def test_extra_mount_path_uses_dedicated_container_root(
    tmp_path: Path,
) -> None:
    path = tmp_path / "bin"

    assert container_path_for_extra_mount(path) == (f"/mnt/tether{path}")


def test_extra_mount_path_resolves_relative_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    assert container_path_for_extra_mount(Path("bin")) == (
        f"/mnt/tether{tmp_path}/bin"
    )
