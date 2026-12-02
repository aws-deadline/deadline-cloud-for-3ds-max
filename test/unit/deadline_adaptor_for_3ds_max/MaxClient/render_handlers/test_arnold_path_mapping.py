# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

"""
Tests for path mapping of scene assets in Arnold jobs: DefaultMaxHandler._retarget_scene_assets
and ArnoldHandler._apply_path_mapping.
"""

from __future__ import annotations

from typing import Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from deadline.max_adaptor.MaxClient.render_handlers.arnold_handler import ArnoldHandler
from deadline.max_adaptor.MaxClient.render_handlers.default_max_handler import (
    _RETARGET_ASSET_MXS,
    DefaultMaxHandler,
)

_RT = "deadline.max_adaptor.MaxClient.render_handlers.default_max_handler.rt"
_IS_OUTPUT = "deadline.max_adaptor.MaxClient.render_handlers.default_max_handler.is_output_asset"

_MAPPING = {
    "C:/Projects/Shot01/cache/tyCache_00012.tyc": "C:/session/root-a/cache/tyCache_00012.tyc",
    "C:/Projects/Shot01/cache/tyCache__tyMesh.tyc": "C:/session/root-a/cache/tyCache__tyMesh.tyc",
    "C:/Projects/Shot01/fx/smoke_0012.vdb": "C:/session/root-a/fx/smoke_0012.vdb",
    "D:/Library/wood.png": "C:/session/root-b/wood.png",
}


def _scene(
    mock_rt: MagicMock,
    files: List[str],
    asset_types: Optional[Dict[str, str]] = None,
    retarget_result: bool = True,
) -> set:
    mock_rt.maxFilePath = "C:/session/root-a/"
    mock_rt.maxFileName = "shot.max"
    mock_rt.ATSOps.GetFiles.return_value = (len(files), files)
    outputs = {p for p, t in (asset_types or {}).items() if t in ("#RenderOutput", "#VideoPost")}
    mock_rt.DeadlineCloud_RetargetAsset.return_value = retarget_result
    return outputs


def _handler(handler_type=DefaultMaxHandler):
    handler = handler_type()
    handler.map_path = MagicMock(side_effect=lambda path: _MAPPING.get(path, path))
    return handler


@pytest.fixture(autouse=True)
def _outputs():
    """Files is_output_asset reports as render outputs; empty unless a test adds to it."""
    outputs: set = set()
    with patch(_IS_OUTPUT, side_effect=lambda path: path in outputs):
        yield outputs


_RETARGET_TYFLOW = (
    "deadline.max_adaptor.MaxClient.render_handlers.default_max_handler"
    ".retarget_tyflow_cache_readers"
)


@patch(_RT)
class TestRetargetTyFlowCacheReaders:
    """After the Asset Tracking retarget, tyFlow's cache readers are repointed too (when tyFlow is
    loaded), skipping the files the Asset Tracking retarget already mapped."""

    def test_called_with_the_paths_already_mapped(self, mock_rt: MagicMock, capsys) -> None:
        _scene(mock_rt, list(_MAPPING))
        handler = _handler()

        with patch(_RETARGET_TYFLOW, return_value=1) as mock_tyflow:
            handler._retarget_scene_assets()

        mock_tyflow.assert_called_once()
        args, kwargs = mock_tyflow.call_args
        assert args == (handler.map_path,)
        assert kwargs["skip"] == set(_MAPPING.values())
        assert kwargs["log"] == handler.log_to_console
        assert "Retargeted 1 tyFlow cache reader(s)" in capsys.readouterr().out

    def test_refused_retarget_is_not_skipped(self, mock_rt: MagicMock) -> None:
        """A file 3ds Max refused to retarget is still at its original path, so the tyFlow step
        may map it."""
        _scene(mock_rt, list(_MAPPING), retarget_result=False)
        handler = _handler()

        with patch(_RETARGET_TYFLOW, return_value=0) as mock_tyflow:
            handler._retarget_scene_assets()

        assert mock_tyflow.call_args.kwargs["skip"] == set()

    def test_not_called_without_map_path(self, mock_rt: MagicMock) -> None:
        handler = DefaultMaxHandler()
        handler.map_path = None

        with patch(_RETARGET_TYFLOW) as mock_tyflow:
            handler._retarget_scene_assets()

        mock_tyflow.assert_not_called()


class TestTyFlowCachesForEveryRenderer:
    """tyCache objects belong to the scene, not to a renderer, so every handler repoints them."""

    @pytest.mark.parametrize(
        "module, cls",
        [
            ("default_max_handler", "DefaultMaxHandler"),
            ("art_handler", "ArtHandler"),
            ("corona_handler", "CoronaHandler"),
            ("redshift_handler", "RedshiftHandler"),
        ],
    )
    def test_handlers_without_their_own_mapping(self, module, cls) -> None:
        import importlib

        handler_type = getattr(
            importlib.import_module(f"deadline.max_adaptor.MaxClient.render_handlers.{module}"),
            cls,
        )
        handler = handler_type()
        handler.map_path = MagicMock(side_effect=lambda p: p)
        with patch(_RETARGET_TYFLOW, return_value=0) as mock_tyflow:
            handler._apply_path_mapping()

        mock_tyflow.assert_called_once()
        assert mock_tyflow.call_args.args == (handler.map_path,)
        assert set(mock_tyflow.call_args.kwargs["skip"]) == set()

    @patch.dict(
        "os.environ",
        {
            "VRAY_FOR_3DSMAX2025_MAIN": "/path/to/main",
            "VRAY_FOR_3DSMAX2025_PLUGINS": "/path/to/plugins",
            "VRAY_MDL_PATH_3DSMAX2025": "/path/to/mdl",
        },
    )
    @patch(
        "deadline.max_adaptor.MaxClient.render_handlers.vray_handler.get_max_version_year",
        new=lambda: 2025,
    )
    @patch("deadline.max_adaptor.MaxClient.render_handlers.vray_handler.rt")
    def test_vray_repoints_tyflow_caches_after_its_own_assets(self, mock_rt: MagicMock) -> None:
        from deadline.max_adaptor.MaxClient.render_handlers.vray_handler import VrayHandler

        mock_rt.objects = []
        handler = VrayHandler(gpu=False)
        handler.map_path = MagicMock(side_effect=lambda p: p)
        order: List[str] = []

        def tyflow_step(*args, **kwargs) -> int:
            order.append("tyflow")
            return 0

        with (
            patch.object(handler, "_apply_vray_proxy_path_mapping", lambda: order.append("proxy")),
            patch.object(handler, "_apply_bitmap_path_mapping", lambda: order.append("bitmap")),
            patch(_RETARGET_TYFLOW, side_effect=tyflow_step),
        ):
            handler._apply_path_mapping()

        assert order == ["proxy", "bitmap", "tyflow"]

    def test_no_map_path_does_nothing(self) -> None:
        handler = DefaultMaxHandler()
        handler.map_path = None
        with patch(_RETARGET_TYFLOW) as mock_tyflow:
            handler._apply_path_mapping()
        mock_tyflow.assert_not_called()


@patch(_RT)
class TestRetargetSceneAssets:
    def test_retargets_every_mapped_asset(self, mock_rt: MagicMock, capsys) -> None:
        _scene(mock_rt, list(_MAPPING))
        handler = _handler()

        handler._retarget_scene_assets()

        mock_rt.ATSOps.Refresh.assert_called_once()
        mock_rt.execute.assert_called_once_with(_RETARGET_ASSET_MXS)
        assert [c.args for c in mock_rt.DeadlineCloud_RetargetAsset.call_args_list] == list(
            _MAPPING.items()
        )
        assert "4 assets retargeted" in capsys.readouterr().out

    def test_skips_scene_outputs_unmapped_and_undefined(
        self, mock_rt: MagicMock, _outputs: set
    ) -> None:
        files = [
            "C:\\session\\root-a\\shot.max",  # the open scene, already at its mapped path
            "C:/Projects/Shot01/render/beauty.exr",  # render output; the adaptor sets outputs
            "C:/Windows/Fonts/arial.ttf",  # no rule maps it
            "undefined",
            "",
            "D:/Library/wood.png",
        ]
        _outputs.update(
            _scene(
                mock_rt,
                files,
                asset_types={"C:/Projects/Shot01/render/beauty.exr": "#RenderOutput"},
            )
        )
        handler = _handler()

        handler._retarget_scene_assets()

        mock_rt.DeadlineCloud_RetargetAsset.assert_called_once_with(
            "D:/Library/wood.png", "C:/session/root-b/wood.png"
        )
        mapped = [c.args[0] for c in handler.map_path.call_args_list]
        assert "C:/Projects/Shot01/render/beauty.exr" not in mapped
        assert "C:\\session\\root-a\\shot.max" not in mapped

    def test_no_map_path_does_nothing(self, mock_rt: MagicMock) -> None:
        handler = DefaultMaxHandler()
        handler.map_path = None

        handler._retarget_scene_assets()

        mock_rt.ATSOps.GetFiles.assert_not_called()
        mock_rt.DeadlineCloud_RetargetAsset.assert_not_called()

    def test_asset_listing_failure_is_logged(self, mock_rt: MagicMock, capsys) -> None:
        mock_rt.ATSOps.GetFiles.side_effect = RuntimeError("ATS unavailable")
        handler = _handler()

        handler._retarget_scene_assets()

        mock_rt.DeadlineCloud_RetargetAsset.assert_not_called()
        assert "could not list scene assets" in capsys.readouterr().out

    def test_one_failure_does_not_stop_the_rest(self, mock_rt: MagicMock, capsys) -> None:
        _scene(mock_rt, list(_MAPPING))
        handler = _handler()
        handler.map_path.side_effect = lambda path: (
            (_ for _ in ()).throw(RuntimeError("server gone"))
            if path.endswith(".vdb")
            else _MAPPING.get(path, path)
        )
        mock_rt.DeadlineCloud_RetargetAsset.side_effect = lambda old, new: (
            (_ for _ in ()).throw(RuntimeError("bad owner")) if old.endswith(".png") else True
        )

        handler._retarget_scene_assets()

        out = capsys.readouterr().out
        assert "path mapping failed for 'C:/Projects/Shot01/fx/smoke_0012.vdb'" in out
        assert "failed to retarget asset 'D:/Library/wood.png'" in out
        assert "2 assets retargeted" in out

    def test_retarget_refused_by_max_is_reported(self, mock_rt: MagicMock, capsys) -> None:
        _scene(mock_rt, ["D:/Library/wood.png"], retarget_result=False)
        handler = _handler()

        handler._retarget_scene_assets()

        out = capsys.readouterr().out
        assert "3ds Max did not retarget asset 'D:/Library/wood.png'" in out
        assert "0 assets retargeted" in out


class TestRetargetFunctionSource:
    def test_paths_are_arguments_not_source(self) -> None:
        """The MAXScript source is a constant; paths reach it only as call arguments."""
        assert "fn DeadlineCloud_RetargetAsset oldPath newPath" in _RETARGET_ASSET_MXS
        assert "ATSOps.RetargetAssets sceneRoot oldPath newPath" in _RETARGET_ASSET_MXS
        assert "CreateOutputFolder:false" in _RETARGET_ASSET_MXS


class TestArnoldApplyPathMapping:
    def test_arnold_retargets_scene_assets(self) -> None:
        handler = _handler(ArnoldHandler)

        with patch.object(ArnoldHandler, "_retarget_scene_assets") as mock_retarget:
            handler._apply_path_mapping()

        mock_retarget.assert_called_once_with()

    def test_arnold_without_map_path_does_nothing(self) -> None:
        handler = ArnoldHandler()
        handler.map_path = None

        with patch.object(ArnoldHandler, "_retarget_scene_assets") as mock_retarget:
            handler._apply_path_mapping()

        mock_retarget.assert_not_called()

    @pytest.mark.parametrize("handler_type", [DefaultMaxHandler])
    def test_other_handlers_do_not_retarget_every_asset(self, handler_type) -> None:
        handler = _handler(handler_type)

        with patch.object(handler_type, "_retarget_scene_assets") as mock_retarget:
            handler._apply_path_mapping()

        mock_retarget.assert_not_called()
