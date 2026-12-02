# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Tests for deadline.max_shared.utilities.tyflow_utils

``rt`` is replaced by a small fake 3ds Max runtime whose loaded classes, scene instances and
properties the tests control, so the same code paths run with and without tyFlow installed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List
from unittest.mock import patch

import pytest

from deadline.max_shared.utilities import tyflow_utils
from deadline.max_shared.utilities.file_sequence_utils import expand_file_sequences


class _MaxClass:
    def __init__(self, name: str) -> None:
        self.name = name

    def __str__(self) -> str:
        return self.name


class _Superclass:
    def __init__(self, classes: List[_MaxClass]) -> None:
        self.classes = classes


class _Reader:
    """A tyCache object or modifier with a filename property."""

    def __init__(self, filename) -> None:
        self.props: Dict[str, object] = {"filename": filename}


class _FakeRuntime:
    def __init__(self, tyflow: bool, readers: Dict[str, List[_Reader]]) -> None:
        geometry = [_MaxClass("Teapot"), _MaxClass("Box")]
        modifiers = [_MaxClass("Bend")]
        self._instances: Dict[int, List[_Reader]] = {}
        if tyflow:
            tycache_object = _MaxClass("tyCache")
            tycache_modifier = _MaxClass("TYCACHE")  # MAXScript names ignore case
            geometry.append(tycache_object)
            modifiers.append(tycache_modifier)
            self._instances[id(tycache_object)] = readers["object"]
            self._instances[id(tycache_modifier)] = readers["modifier"]
        self.GeometryClass = _Superclass(geometry)
        self.Modifier = _Superclass(modifiers)
        self.set_calls: List[tuple] = []

    def getClassInstances(self, cls):
        return list(self._instances.get(id(cls), []))

    def getProperty(self, obj, name):
        if name not in obj.props:
            raise RuntimeError(f'Unknown property: "{name}"')
        return obj.props[name]

    def setProperty(self, obj, name, value):
        self.set_calls.append((name, value))
        obj.props[name] = value


def _runtime(tyflow: bool = True, objects=(), modifiers=()) -> _FakeRuntime:
    return _FakeRuntime(
        tyflow,
        {"object": [_Reader(f) for f in objects], "modifier": [_Reader(f) for f in modifiers]},
    )


def _touch(folder: Path, *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"")


class TestWithoutTyFlow:
    """tyFlow isn't installed: nothing is found, nothing is changed and nothing raises."""

    def test_not_available(self) -> None:
        with patch.object(tyflow_utils, "rt", _runtime(tyflow=False)):
            assert tyflow_utils.is_tyflow_available() is False
            assert tyflow_utils.get_tyflow_cache_readers() == []

    def test_no_cache_files(self, tmp_path: Path) -> None:
        with patch.object(tyflow_utils, "rt", _runtime(tyflow=False)):
            assert tyflow_utils.get_tyflow_cache_files(str(tmp_path)) == set()

    def test_retarget_does_nothing(self) -> None:
        fake = _runtime(tyflow=False)
        with patch.object(tyflow_utils, "rt", fake):
            assert tyflow_utils.retarget_tyflow_cache_readers(lambda p: "D:/mapped") == 0
        assert fake.set_calls == []

    def test_runtime_without_class_lists(self) -> None:
        """A runtime that can't list classes at all is treated as having no tyFlow."""

        class _Broken:
            @property
            def GeometryClass(self):
                raise RuntimeError("no such global")

            Modifier = GeometryClass

        with patch.object(tyflow_utils, "rt", _Broken()):
            assert tyflow_utils.is_tyflow_available() is False
            assert tyflow_utils.get_tyflow_cache_files("C:/scene") == set()


class TestCacheFiles:
    def test_tycache_object_sequence(self, tmp_path: Path) -> None:
        cache = tmp_path / "cache"
        _touch(cache, "smoke_00000.tyc", "smoke_00001.tyc", "smoke_00002.tyc", "smoke__tyMesh.tyc")
        fake = _runtime(objects=[str(cache / "smoke_00001.tyc")])
        with patch.object(tyflow_utils, "rt", fake):
            assert tyflow_utils.is_tyflow_available() is True
            found = tyflow_utils.get_tyflow_cache_files(str(tmp_path))

        assert found == {str(cache / "smoke_00001.tyc")}
        # The submitter passes the result through expand_file_sequences, which adds the frames.
        assert {Path(p).name for p in expand_file_sequences(found)} == {
            "smoke_00000.tyc",
            "smoke_00001.tyc",
            "smoke_00002.tyc",
            "smoke__tyMesh.tyc",
        }

    def test_relative_filename_resolves_against_scene_folder(self, tmp_path: Path) -> None:
        fake = _runtime(objects=["cache\\smoke_00001.tyc"])
        with patch.object(tyflow_utils, "rt", fake):
            found = tyflow_utils.get_tyflow_cache_files(str(tmp_path))

        assert len(found) == 1
        (path,) = found
        assert Path(path).is_absolute()
        assert Path(path).name.endswith("smoke_00001.tyc")

    def test_prt_partitions(self, tmp_path: Path) -> None:
        _touch(
            tmp_path,
            "dust_part1of3_0010.prt",
            "dust_part2of3_0010.prt",
            "dust_part3of3_0010.prt",
            "dust_part1of3_0011.prt",
            "other_part1of3_0010.prt",
        )
        fake = _runtime(objects=[str(tmp_path / "dust_part2of3_0010.prt")])
        with patch.object(tyflow_utils, "rt", fake):
            found = tyflow_utils.get_tyflow_cache_files(str(tmp_path))

        assert {Path(p).name for p in found} == {
            "dust_part1of3_0010.prt",
            "dust_part2of3_0010.prt",
            "dust_part3of3_0010.prt",
        }
        assert "dust_part1of3_0011.prt" in {Path(p).name for p in expand_file_sequences(found)}

    def test_instanced_modifier_caches(self, tmp_path: Path) -> None:
        _touch(tmp_path, "cache.tycm", "cache [P1TV39].tycm", "cache_[A8MMDR].tycm", "cache2.tycm")
        fake = _runtime(modifiers=[str(tmp_path / "cache.tycm")])
        with patch.object(tyflow_utils, "rt", fake):
            found = tyflow_utils.get_tyflow_cache_files(str(tmp_path))

        assert {Path(p).name for p in found} == {
            "cache.tycm",
            "cache [P1TV39].tycm",
            "cache_[A8MMDR].tycm",
        }

    @pytest.mark.parametrize("filename", ["", None, "undefined"])
    def test_reader_without_a_file_is_skipped(self, tmp_path: Path, filename) -> None:
        fake = _runtime(objects=[filename], modifiers=[filename])
        with patch.object(tyflow_utils, "rt", fake):
            assert tyflow_utils.get_tyflow_cache_files(str(tmp_path)) == set()

    def test_reader_without_filename_property_is_skipped(self, tmp_path: Path) -> None:
        fake = _runtime(objects=["C:/cache/a_0001.tyc"])
        for readers in fake._instances.values():
            for reader in readers:
                reader.props.clear()
        with patch.object(tyflow_utils, "rt", fake):
            assert tyflow_utils.get_tyflow_cache_files(str(tmp_path)) == set()


class TestRetarget:
    def test_maps_each_reader(self) -> None:
        fake = _runtime(objects=["C:/proj/cache/smoke_0001.tyc"], modifiers=["C:/proj/c.tycm"])
        logged: List[str] = []
        with patch.object(tyflow_utils, "rt", fake):
            changed = tyflow_utils.retarget_tyflow_cache_readers(
                lambda p: p.replace("C:/proj", "D:/session"), log=logged.append
            )

        assert changed == 2
        assert sorted(v for _, v in fake.set_calls) == [
            "D:/session/c.tycm",
            "D:/session/cache/smoke_0001.tyc",
        ]
        assert all(name == "filename" for name, _ in fake.set_calls)
        assert len(logged) == 2

    def test_skips_paths_already_mapped(self) -> None:
        """A file an Asset Tracking retarget already mapped isn't mapped a second time."""
        fake = _runtime(objects=["D:\\Session\\cache\\smoke_0001.tyc"])
        with patch.object(tyflow_utils, "rt", fake):
            changed = tyflow_utils.retarget_tyflow_cache_readers(
                lambda p: "E:/twice/" + p, skip=["d:/session/cache/smoke_0001.tyc"]
            )

        assert changed == 0
        assert fake.set_calls == []

    def test_unmapped_path_is_left_alone(self) -> None:
        fake = _runtime(objects=["C:/elsewhere/a_0001.tyc"])
        with patch.object(tyflow_utils, "rt", fake):
            assert tyflow_utils.retarget_tyflow_cache_readers(lambda p: p) == 0
        assert fake.set_calls == []

    def test_mapping_error_is_logged_and_skipped(self) -> None:
        fake = _runtime(objects=["C:/a_0001.tyc", "C:/b_0001.tyc"])
        logged: List[str] = []

        def map_path(path: str) -> str:
            if path.startswith("C:/a"):
                raise ValueError("bad rule")
            return "D:" + path[2:]

        with patch.object(tyflow_utils, "rt", fake):
            changed = tyflow_utils.retarget_tyflow_cache_readers(map_path, log=logged.append)

        assert changed == 1
        assert fake.set_calls == [("filename", "D:/b_0001.tyc")]
        assert any("bad rule" in line for line in logged)
