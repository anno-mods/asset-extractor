"""Snapshots must compare against the full previous state, not only the rows the previous snapshot wrote."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from assetextractor.versioning import snapshot
from assetextractor.versioning.database import VersionDatabase


class _FakeAsset(SimpleNamespace):
    def __str__(self) -> str:
        return f"Asset {self.guid}"


def _snapshot(tmp_path: Path, version: str, hashes: dict[int, str]) -> snapshot.SnapshotStatistics:
    elements = {g: _FakeAsset(guid=g, template=None, xml_hash=h) for g, h in hashes.items()}
    config: Any = SimpleNamespace(cache_path=tmp_path)
    assets: Any = SimpleNamespace(elements=elements)
    return snapshot.create_snapshot(config, version, tmp_path / "assets.db", assets=assets)


@pytest.fixture(autouse=True)
def _fake_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "get_asset_hash_recursive", lambda asset, hash_cache: asset.xml_hash)


def _counts(stats: snapshot.SnapshotStatistics) -> tuple[int, int, int]:
    return stats["added"], stats["changed"], stats["deleted"]


def test_unchanged_assets_stay_unchanged_across_several_snapshots(tmp_path: Path) -> None:
    _snapshot(tmp_path, "1", {1: "a", 2: "a", 3: "a"})
    assert _counts(_snapshot(tmp_path, "2", {1: "b", 2: "a", 3: "a"})) == (0, 1, 0)
    assert _counts(_snapshot(tmp_path, "3", {1: "b", 2: "a", 3: "a"})) == (0, 0, 0)

    with VersionDatabase(tmp_path / "assets.db") as db:
        third = db.get_version_by_string("3")
        assert third is not None
        assert db.get_asset_versions(third.id) == {}


def test_deletion_of_long_unchanged_asset_is_detected_and_readd_restores_it(tmp_path: Path) -> None:
    _snapshot(tmp_path, "1", {1: "a", 2: "a"})
    _snapshot(tmp_path, "2", {1: "b", 2: "a"})
    assert _counts(_snapshot(tmp_path, "3", {1: "b"})) == (0, 0, 1)
    _snapshot(tmp_path, "4", {1: "b", 2: "a"})

    # The schema holds one lifetime per asset, so the gap in version 3 is not kept
    with VersionDatabase(tmp_path / "assets.db") as db:
        asset = db.get_asset(2)
        assert asset is not None
        assert asset.version_deleted is None
        fourth = db.get_version_by_string("4")
        assert fourth is not None
        assert set(db.get_all_assets_in_version(fourth.id)) == {1, 2}
