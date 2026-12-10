# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Tests for deadline.max_shared.utilities.file_sequence_utils
"""

import os
from pathlib import Path
from typing import List
from unittest.mock import patch

import pytest

from deadline.max_shared.utilities import file_sequence_utils
from deadline.max_shared.utilities.file_sequence_utils import expand_file_sequences


def _touch(directory: Path, *names: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / name).write_bytes(b"")


def _names(paths) -> set:
    return {os.path.basename(p) for p in paths}


class TestExpandFileSequences:
    def test_tycache_reported_frame_pulls_in_sequence_and_mesh_file(self, tmp_path):
        """GitHub partner report: only the displayed frame of a tyCache was attached."""
        cache = tmp_path / "cache"
        _touch(
            cache,
            "tyCache_00000.tyc",
            "tyCache_00001.tyc",
            "tyCache_00002.tyc",
            "tyCache__tyMesh.tyc",
            "tyCache_export.max",  # "Save copy of .max file with cache" isn't needed to render
        )

        result = expand_file_sequences([str(cache / "tyCache_00001.tyc")])

        assert _names(result) == {
            "tyCache_00000.tyc",
            "tyCache_00001.tyc",
            "tyCache_00002.tyc",
            "tyCache__tyMesh.tyc",
        }

    @pytest.mark.parametrize(
        "reported, sequence",
        [
            ("smoke_0012.vdb", ["smoke_0011.vdb", "smoke_0012.vdb", "smoke_0013.vdb"]),
            ("smoke.12.vdb", ["smoke.1.vdb", "smoke.12.vdb", "smoke.100.vdb"]),
            ("smoke-0012.vdb", ["smoke-0011.vdb", "smoke-0012.vdb"]),
            ("Phoenix_FD_0005.aur", ["Phoenix_FD_0004.aur", "Phoenix_FD_0005.aur"]),
            ("parts_0001.prt", ["parts_0001.prt", "parts_0002.prt"]),
        ],
    )
    def test_frame_number_after_separator(self, tmp_path, reported, sequence):
        _touch(tmp_path, *sequence)

        result = expand_file_sequences([str(tmp_path / reported)])

        assert _names(result) == set(sequence)

    def test_negative_and_positive_frames(self, tmp_path):
        _touch(tmp_path, "smoke_-002.vdb", "smoke_-001.vdb", "smoke_0000.vdb", "smoke_0001.vdb")

        for reported in ("smoke_-001.vdb", "smoke_0001.vdb"):
            result = expand_file_sequences([str(tmp_path / reported)])
            assert _names(result) == {
                "smoke_-002.vdb",
                "smoke_-001.vdb",
                "smoke_0000.vdb",
                "smoke_0001.vdb",
            }

    def test_hash_placeholder_is_expanded_and_kept(self, tmp_path):
        _touch(tmp_path, "smoke_0001.vdb", "smoke_0002.vdb")
        placeholder = str(tmp_path / "smoke_####.vdb")

        result = expand_file_sequences([placeholder])

        # The reported path is never dropped, even though no file has that name.
        assert placeholder in result
        assert _names(result) == {"smoke_####.vdb", "smoke_0001.vdb", "smoke_0002.vdb"}

    def test_other_sequences_and_formats_in_folder_are_left_out(self, tmp_path):
        _touch(
            tmp_path,
            "smoke_0001.vdb",
            "smoke_0002.vdb",
            "smoke_v2_0001.vdb",  # a different prefix
            "fire_0001.vdb",  # a different sequence
            "smoke_0001.exr",  # a different extension
            "smoke_0001.vdb.bak",
            "smoke_preview.vdb",  # no frame number
        )

        result = expand_file_sequences([str(tmp_path / "smoke_0001.vdb")])

        assert _names(result) == {"smoke_0001.vdb", "smoke_0002.vdb"}

    def test_version_number_is_not_a_frame_number(self, tmp_path):
        """A static file named with a version must not pull in its other versions."""
        _touch(tmp_path, "explosion_v1.vdb", "explosion_v2.vdb", "explosion_v3.vdb")
        reported = str(tmp_path / "explosion_v2.vdb")

        assert expand_file_sequences([reported]) == {reported}

    def test_non_cache_formats_are_unchanged(self, tmp_path):
        """Texture sequences use other mechanisms (IFL, Bitmap sequence) and aren't touched."""
        _touch(tmp_path, "wall_0001.png", "wall_0002.png", "proxy_0001.vrmesh", "proxy_0002.vrmesh")
        reported = {str(tmp_path / "wall_0001.png"), str(tmp_path / "proxy_0001.vrmesh")}

        assert expand_file_sequences(reported) == reported

    def test_case_insensitive_like_windows(self, tmp_path):
        _touch(tmp_path, "Smoke_0001.VDB", "smoke_0002.vdb")

        result = expand_file_sequences([str(tmp_path / "Smoke_0001.VDB")])

        assert _names(result) == {"Smoke_0001.VDB", "smoke_0002.vdb"}

    def test_missing_folder_keeps_reported_path(self, tmp_path):
        reported = str(tmp_path / "gone" / "smoke_0001.vdb")

        assert expand_file_sequences([reported]) == {reported}

    def test_directory_named_like_a_frame_is_skipped(self, tmp_path):
        _touch(tmp_path, "smoke_0001.vdb")
        (tmp_path / "smoke_0002.vdb").mkdir()

        result = expand_file_sequences([str(tmp_path / "smoke_0001.vdb")])

        assert _names(result) == {"smoke_0001.vdb"}

    def test_several_inputs_share_one_listing(self, tmp_path):
        _touch(tmp_path, "a_0001.vdb", "a_0002.vdb", "b_0001.tyc", "b_0002.tyc", "b__tyMesh.tyc")
        texture = str(tmp_path / "wood.png")

        result = expand_file_sequences(
            [str(tmp_path / "a_0002.vdb"), str(tmp_path / "b_0001.tyc"), texture]
        )

        assert _names(result) == {
            "a_0001.vdb",
            "a_0002.vdb",
            "b_0001.tyc",
            "b_0002.tyc",
            "b__tyMesh.tyc",
            "wood.png",
        }

    def test_each_sequence_is_scanned_once(self, tmp_path):
        """A plugin that reports every frame of a cache must not make each frame rescan the
        folder: that costs frames x folder entries pattern matches."""
        names = [f"smoke_{frame:04d}.vdb" for frame in range(1, 6)]
        _touch(tmp_path, *names, "other_0001.vdb")
        real_sequence_pattern = file_sequence_utils._sequence_pattern
        scans: List[str] = []

        class _CountingPattern:
            def __init__(self, pattern, filename):
                self.pattern = pattern.pattern
                self._pattern = pattern
                self._filename = filename

            def match(self, entry):
                scans.append(self._filename)
                return self._pattern.match(entry)

        def counting_sequence_pattern(filename):
            patterns = real_sequence_pattern(filename)
            if patterns is None:
                return None
            frames, sidecars = patterns
            return _CountingPattern(frames, filename), sidecars

        with patch.object(file_sequence_utils, "_sequence_pattern", counting_sequence_pattern):
            result = expand_file_sequences([str(tmp_path / name) for name in names])

        assert _names(result) == set(names)
        # One scan of the folder, by the first frame in sorted order. It matches the 5 entries
        # other than its own file.
        assert scans == ["smoke_0001.vdb"] * 5

    def test_empty_input(self):
        assert expand_file_sequences([]) == set()
