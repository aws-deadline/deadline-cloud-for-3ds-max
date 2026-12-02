# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


class TestArnoldHandler:
    """Tests for ArnoldHandler renderer activation."""

    @pytest.mark.parametrize(
        "current_renderer_str,expected_set_called",
        [
            pytest.param(
                "Default_Scanline_Renderer:Default_Scanline_Renderer", True, id="from_scanline"
            ),
            pytest.param("V_Ray_6_Hotfix_3:V_Ray_6_Hotfix_3", True, id="from_vray"),
            pytest.param("Redshift_Renderer:Redshift_Renderer", True, id="from_redshift"),
            pytest.param("Arnold:Arnold", False, id="already_arnold_no_op"),
            # If MAXtoA ever ships a versioned class name, startswith("Arnold")
            # should keep us on the Arnold path instead of forcing a new
            # renderer instance.
            pytest.param("Arnold_7_x_x:Arnold_7_x_x", False, id="already_arnold_versioned_no_op"),
        ],
    )
    def test_check_renderer_sets_arnold_when_not_active(
        self, current_renderer_str: str, expected_set_called: bool
    ) -> None:
        """check_renderer() should set rt.Arnold() only when the active renderer is not already Arnold."""
        with patch("deadline.max_adaptor.MaxClient.render_handlers.arnold_handler.rt") as mock_rt:
            # Plain string assignment — handler does str(rt.renderers.current).split(":")[0],
            # which works on a string and yields the expected value before the colon.
            mock_rt.renderers.current = current_renderer_str

            from deadline.max_adaptor.MaxClient.render_handlers.arnold_handler import (
                ArnoldHandler,
            )

            handler = ArnoldHandler()
            handler.check_renderer()

            if expected_set_called:
                mock_rt.Arnold.assert_called_once()
                # And the new renderer should be assigned back into rt.renderers.current
                assert mock_rt.renderers.current is mock_rt.Arnold.return_value
            else:
                mock_rt.Arnold.assert_not_called()
                # current should not have been overwritten
                assert mock_rt.renderers.current == current_renderer_str


class _FakeArnoldRenderer:
    """Stands in for ``rt.renderers.current``, with a real ``use_render_view`` attribute."""

    def __init__(self, use_render_view: bool = True) -> None:
        self.use_render_view = use_render_view
        self.AOV_Manager = None


class _RendererWithoutRenderView:
    """A renderer whose ``use_render_view`` cannot be read, as on a MAXtoA without it."""

    AOV_Manager = None

    @property
    def use_render_view(self) -> bool:
        raise AttributeError('Unknown property: "use_render_view"')


class TestArnoldHandlerRenderView:
    """
    The Arnold RenderView is an OpenGL Qt window that crashes 3ds Max in Windows session 0,
    where workers run, so the handler turns it off before each frame.
    """

    _RT = "deadline.max_adaptor.MaxClient.render_handlers.arnold_handler.rt"

    def _handler(self):
        from deadline.max_adaptor.MaxClient.render_handlers.arnold_handler import ArnoldHandler

        handler = ArnoldHandler()
        handler.log_to_console = MagicMock()  # type: ignore[method-assign]
        return handler

    def test_turns_render_view_off(self) -> None:
        renderer = _FakeArnoldRenderer(use_render_view=True)
        with patch(self._RT) as mock_rt:
            mock_rt.renderers.current = renderer
            handler = self._handler()
            handler._disable_render_view()

        assert renderer.use_render_view is False
        handler.log_to_console.assert_called_once_with(
            "Turned off the Arnold RenderView for this render"
        )

    def test_already_off_is_left_alone(self) -> None:
        renderer = _FakeArnoldRenderer(use_render_view=False)
        with patch(self._RT) as mock_rt:
            mock_rt.renderers.current = renderer
            handler = self._handler()
            handler._disable_render_view()

        assert renderer.use_render_view is False
        handler.log_to_console.assert_not_called()

    def test_missing_property_logs_a_warning_and_does_not_raise(self) -> None:
        with patch(self._RT) as mock_rt:
            mock_rt.renderers.current = _RendererWithoutRenderView()
            handler = self._handler()
            handler._disable_render_view()

        (message,), _ = handler.log_to_console.call_args
        assert message.startswith("Warning: could not turn off the Arnold RenderView:")

    @pytest.mark.parametrize(
        "renderer_factory",
        [
            pytest.param(lambda: _FakeArnoldRenderer(use_render_view=True), id="aov_manager_none"),
            pytest.param(_RendererWithoutRenderView, id="no_render_view_property"),
        ],
    )
    def test_configure_renderer_output_turns_it_off_even_without_aovs(
        self, renderer_factory
    ) -> None:
        """The RenderView is turned off before the AOV work, which returns early without AOVs."""
        renderer = renderer_factory()
        with patch(self._RT) as mock_rt:
            mock_rt.renderers.current = renderer
            handler = self._handler()
            result = handler._configure_renderer_output(
                output_name="frame_0002", output_dir="C:/out", output_format=".bmp"
            )

        assert result is False
        if isinstance(renderer, _FakeArnoldRenderer):
            assert renderer.use_render_view is False

    def test_render_view_is_off_when_the_frame_renders(self) -> None:
        """start_render calls rt.render only after the RenderView has been turned off."""
        renderer = _FakeArnoldRenderer(use_render_view=True)
        seen_at_render: list = []
        with (
            patch(self._RT) as mock_rt,
            patch("deadline.max_adaptor.MaxClient.render_handlers.default_max_handler.rt", mock_rt),
            patch(
                "deadline.max_adaptor.MaxClient.render_handlers.default_max_handler.os.path.exists",
                return_value=True,
            ),
        ):
            mock_rt.renderers.current = renderer
            mock_rt.maxFileName = "scene.max"
            mock_rt.render.side_effect = lambda **kwargs: seen_at_render.append(
                renderer.use_render_view
            )
            handler = self._handler()
            handler.output_dir = "C:/out"
            handler.output_name = "frame_####"
            handler.output_format = ".bmp"
            handler.camera_node = MagicMock(name="Cam")
            with patch(
                "deadline.max_adaptor.MaxClient.render_handlers.default_max_handler.os.remove"
            ):
                handler.start_render({"frame": 2})

        assert seen_at_render == [False]
