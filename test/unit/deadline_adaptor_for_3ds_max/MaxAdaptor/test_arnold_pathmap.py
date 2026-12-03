# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Tests for the Arnold pathmap file the 3ds Max adaptor writes for Arnold jobs (ARNOLD_PATHMAP).
"""

from __future__ import annotations

import json
import os
import re
from unittest.mock import Mock, patch

import pytest
from openjd.adaptor_runtime.adaptors import PathMappingRule

from deadline.max_adaptor.MaxAdaptor import MaxAdaptor
from deadline.max_adaptor.MaxAdaptor.adaptor import _arnold_pathmap_rules

_SESSION = "C:\\ProgramData\\Amazon\\OpenJD\\session-1234\\assetroot-abcd"


def _rule(source: str, destination: str, source_format: str = "windows") -> PathMappingRule:
    return PathMappingRule(
        source_path_format=source_format,
        source_path=source,
        destination_path=destination,
        destination_os="windows",
    )


def _arnold_map(entries: dict, path: str) -> str:
    """Apply pathmap entries the way Arnold describes: backslashes become forward slashes, then
    each regular expression is replaced. Python's re accepts the escapes the adaptor writes."""
    path = path.replace("\\", "/")
    for pattern, replacement in entries.items():
        path = re.sub(pattern, lambda _: replacement, path)
    return path


class TestArnoldPathmapRules:
    def test_rule_is_anchored_with_forward_slashes(self):
        entries, skipped = _arnold_pathmap_rules([_rule("C:\\Projects\\Shot01", _SESSION)])

        assert skipped == []
        assert entries == {
            "^[Cc]:/Projects/Shot01/": "C:/ProgramData/Amazon/OpenJD/session-1234/assetroot-abcd/"
        }

    @pytest.mark.parametrize(
        "scene_path, expected",
        [
            (
                "C:\\Projects\\Shot01\\cache\\smoke_0012.vdb",
                "C:/ProgramData/Amazon/OpenJD/session-1234/assetroot-abcd/cache/smoke_0012.vdb",
            ),
            (
                "c:/Projects/Shot01/tex/wood.tx",
                "C:/ProgramData/Amazon/OpenJD/session-1234/assetroot-abcd/tex/wood.tx",
            ),
            # Only whole folder names match.
            ("C:/Projects/Shot010/smoke.vdb", "C:/Projects/Shot010/smoke.vdb"),
            # The source must be at the start of the path.
            ("D:/backup/C:/Projects/Shot01/x.vdb", "D:/backup/C:/Projects/Shot01/x.vdb"),
        ],
    )
    def test_maps_paths_under_the_source_only(self, scene_path, expected):
        entries, _ = _arnold_pathmap_rules([_rule("C:\\Projects\\Shot01", _SESSION)])

        assert _arnold_map(entries, scene_path) == expected

    def test_regex_characters_in_source_are_literal(self):
        entries, _ = _arnold_pathmap_rules(
            [_rule("C:\\Program Files (x86)\\maps+v1.0", "D:\\session\\root")]
        )

        [pattern] = entries
        assert pattern == "^[Cc]:/Program Files \\(x86\\)/maps\\+v1\\.0/"
        assert (
            _arnold_map(entries, "C:/Program Files (x86)/maps+v1.0/brick.png")
            == "D:/session/root/brick.png"
        )
        # "." must not match any character.
        assert _arnold_map(entries, "C:/Program Files (x86)/maps+v1x0/brick.png").startswith("C:/")

    def test_unc_source(self):
        entries, _ = _arnold_pathmap_rules([_rule("\\\\nas\\projects$\\show", "D:\\session\\root")])

        assert entries == {"^//nas/projects\\$/show/": "D:/session/root/"}
        assert (
            _arnold_map(entries, "\\\\nas\\projects$\\show\\fx\\a.vdb")
            == "D:/session/root/fx/a.vdb"
        )

    def test_rule_whose_destination_is_under_its_source_is_skipped(self):
        """Job attachments uses the drive root as the source when assets span top-level folders,
        and the session folder is on the same drive. Arnold would map paths the adaptor and
        Deadline Cloud already mapped a second time."""
        entries, skipped = _arnold_pathmap_rules(
            [_rule("C:\\", _SESSION), _rule("D:\\Assets", "C:\\ProgramData\\s\\assetroot-b")]
        )

        assert skipped == [f"C:\\ -> {_SESSION}"]
        assert list(entries) == ["^[Dd]:/Assets/"]

    def test_skip_compares_windows_paths_without_case(self):
        entries, skipped = _arnold_pathmap_rules([_rule("c:\\programdata", _SESSION)])

        assert entries == {}
        assert len(skipped) == 1

    def test_already_mapped_paths_are_not_mapped_again(self):
        """For the rules that are kept, a mapped path never matches a source again."""
        rules = [
            _rule("C:\\Projects", "C:\\ProgramData\\s\\assetroot-a"),
            _rule("D:\\Library", "C:\\ProgramData\\s\\assetroot-b"),
        ]
        entries, _ = _arnold_pathmap_rules(rules)

        once = _arnold_map(entries, "C:\\Projects\\fx\\smoke_0001.vdb")
        assert once == "C:/ProgramData/s/assetroot-a/fx/smoke_0001.vdb"
        assert _arnold_map(entries, once) == once

    def test_no_rules(self):
        assert _arnold_pathmap_rules([]) == ({}, [])


@pytest.fixture
def clean_environ():
    with patch.dict(os.environ):
        os.environ.pop("ARNOLD_PATHMAP", None)
        yield


def _adaptor(renderer: str, rules: list[PathMappingRule]) -> MaxAdaptor:
    return MaxAdaptor(
        {"renderer": renderer, "scene_file": "C:/Projects/Shot01/shot.max"},
        path_mapping_data={"path_mapping_rules": [r.to_dict() for r in rules]},
    )


@pytest.mark.usefixtures("clean_environ")
class TestSetupArnoldPathmapping:
    def test_writes_pathmap_and_sets_environment(self):
        adaptor = _adaptor("Arnold", [_rule("C:\\Projects\\Shot01", _SESSION)])

        adaptor._setup_arnold_pathmapping()
        try:
            pathmap_file = os.environ["ARNOLD_PATHMAP"]
            with open(pathmap_file, encoding="utf8") as f:
                assert json.load(f) == {
                    "windows": {
                        "^[Cc]:/Projects/Shot01/": (
                            "C:/ProgramData/Amazon/OpenJD/session-1234/assetroot-abcd/"
                        )
                    }
                }
        finally:
            adaptor._cleanup_arnold_pathmapping()

        assert "ARNOLD_PATHMAP" not in os.environ
        assert not os.path.exists(pathmap_file)

    def test_existing_pathmap_is_kept(self):
        os.environ["ARNOLD_PATHMAP"] = "C:/studio/arnold_pathmap.json"
        adaptor = _adaptor("Arnold", [_rule("C:\\Projects\\Shot01", _SESSION)])

        adaptor._setup_arnold_pathmapping()
        adaptor._cleanup_arnold_pathmapping()

        assert os.environ["ARNOLD_PATHMAP"] == "C:/studio/arnold_pathmap.json"
        assert adaptor._arnold_pathmap_dir is None

    def test_skipped_rule_is_a_warning(self, caplog):
        adaptor = _adaptor("Arnold", [_rule("C:\\", _SESSION)])

        with caplog.at_level("WARNING", logger="deadline.max_adaptor.MaxAdaptor.adaptor"):
            adaptor._setup_arnold_pathmapping()

        (record,) = [r for r in caplog.records if "Not passing path mapping rule" in r.message]
        assert record.levelname == "WARNING"
        assert "won't be mapped" in record.message

    @pytest.mark.parametrize(
        "rules", [[], [_rule("C:\\", _SESSION)]], ids=["no_rules", "only_skipped_rules"]
    )
    def test_nothing_to_map_sets_nothing(self, rules):
        adaptor = _adaptor("Arnold", rules)

        adaptor._setup_arnold_pathmapping()

        assert "ARNOLD_PATHMAP" not in os.environ
        assert adaptor._arnold_pathmap_dir is None

    def test_cleanup_without_setup_is_a_no_op(self):
        _adaptor("Arnold", []).on_cleanup()

        assert "ARNOLD_PATHMAP" not in os.environ

    @pytest.mark.parametrize(
        "renderer, expected",
        [
            ("Arnold", True),
            ("V_Ray_6_Hotfix_3", False),
            ("Default_Scanline_Renderer", False),
            ("Redshift_Renderer", False),
            # render_handlers.get_render_handler picks ArnoldHandler only for "Arnold", so any
            # other name gets no ARNOLD_PATHMAP either.
            ("Arnold_7_x_x", False),
        ],
    )
    @patch("deadline.max_adaptor.MaxAdaptor.adaptor.LoggingSubprocess")
    def test_set_before_max_starts_for_arnold_only(
        self, mock_logging_subprocess: Mock, renderer: str, expected: bool
    ):
        adaptor = _adaptor(renderer, [_rule("C:\\Projects\\Shot01", _SESSION)])
        seen_by_max: list = []
        mock_logging_subprocess.side_effect = lambda **_: seen_by_max.append(
            os.environ.get("ARNOLD_PATHMAP")
        )

        with (
            patch.object(MaxAdaptor, "max_client_path", "C:/max_client.py"),
            patch.object(adaptor, "_executable_handler"),
        ):
            adaptor._start_max_client()
        try:
            assert (seen_by_max[0] is not None) is expected
        finally:
            adaptor._cleanup_arnold_pathmapping()
