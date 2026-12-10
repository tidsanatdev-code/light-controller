"""Phase 1 tests for nodegraph.py (stdlib only, no app import)."""

from __future__ import annotations

import ast
import copy
import io
import json
import math
import random
import re
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import nodegraph


def make_graph(nodes, links):
    return {"version": 1, "nodes": nodes, "links": links}


def make_node(node_id, node_type, params=None, x=0, y=0):
    node = {"id": node_id, "type": node_type, "x": x, "y": y}
    if params is not None:
        node["params"] = params
    return node


def make_link(src, src_slot, dst, dst_slot):
    return {"from": [src, src_slot], "to": [dst, dst_slot]}


def fixture(
    fixture_id="fx_1",
    universe=1,
    start_addr=1,
    mode="DRGBW",
    x=0.5,
    audio_sync=True,
):
    return {
        "id": fixture_id,
        "label": fixture_id,
        "universe": universe,
        "start_addr": start_addr,
        "mode": mode,
        "truss_id": "truss_1",
        "x": x,
        "y": 0.2,
        "audio_sync": audio_sync,
    }


DEFAULT_LOOK = (0.5, 0.2, 0.4, 0.6, 0.1, 0.5, 0.5)


def make_ctx(
    fixtures=None,
    *,
    now=0.0,
    dt=0.0,
    resumed=False,
    bass=0.0,
    mid=0.0,
    high=0.0,
    beat=0.0,
    presence=1.0,
    beat_count=0,
    look_values=None,
    rng=None,
    max_flash_hz=3.0,
    buttons=None,
):
    if fixtures is None:
        fixtures = [fixture()]
    look = look_values if look_values is not None else DEFAULT_LOOK
    return SimpleNamespace(
        now=now,
        dt=dt,
        resumed=resumed,
        bass=bass,
        mid=mid,
        high=high,
        beat=beat,
        presence=presence,
        beat_count=beat_count,
        fixtures=[(i, fx) for i, fx in enumerate(fixtures)],
        look=lambda fx, index: look,
        buttons=dict(buttons or {}),
        max_flash_hz=max_flash_hz,
        rng=rng if rng is not None else random.Random(1),
    )


def starter_graph():
    nodes = [
        make_node(1, "input.current_look"),
        make_node(2, "output.light", {"target": "all"}),
    ]
    links = [make_link(1, i, 2, i) for i in range(5)]
    return make_graph(nodes, links)


def value_dimmer_graph(value):
    return make_graph(
        [
            make_node(1, "input.value", {"value": value}),
            make_node(2, "output.light", {"target": "all"}),
        ],
        [make_link(1, 0, 2, 0)],
    )


def math_graph(a, b, op, clamp=False):
    return make_graph(
        [
            make_node(1, "input.value", {"value": a}),
            make_node(2, "input.value", {"value": b}),
            make_node(3, "math.math", {"op": op, "clamp": clamp}),
            make_node(4, "output.light", {"target": "all"}),
        ],
        [
            make_link(1, 0, 3, 0),
            make_link(2, 0, 3, 1),
            make_link(3, 0, 4, 0),
        ],
    )


def color_graph(color_params, color_type="input.color", color_params_key="color"):
    nodes = [
        make_node(1, color_type, {color_params_key: color_params}),
        make_node(2, "output.light", {"target": "all"}),
        make_node(3, "input.value", {"value": 1.0}),
        make_node(4, "output.light", {"target": "all"}),
    ]
    links = [
        make_link(1, 0, 2, 1),
        make_link(3, 0, 4, 0),
    ]
    return make_graph(nodes, links)


def ramp_graph(params, fac=0.5):
    nodes = [
        make_node(1, "input.value", {"value": fac}),
        make_node(2, "color.ramp", params),
        make_node(3, "output.light", {"target": "all"}),
        make_node(4, "input.value", {"value": 1.0}),
        make_node(5, "output.light", {"target": "all"}),
    ]
    links = [
        make_link(1, 0, 2, 0),
        make_link(2, 0, 3, 1),
        make_link(4, 0, 5, 0),
    ]
    return make_graph(nodes, links)


def red_blue_ramp(**overrides):
    params = {
        "stops": [
            {"pos": 0.0, "color": [1.0, 0.0, 0.0], "alpha": 1.0},
            {"pos": 1.0, "color": [0.0, 0.0, 1.0], "alpha": 1.0},
        ],
        "interpolation": "linear",
        "color_mode": "rgb",
        "hue_interp": "near",
    }
    params.update(overrides)
    return params


def drgbw_bytes(dim, r, g, b, w=0, base=1):
    return [(base, dim), (base + 1, r), (base + 2, g), (base + 3, b), (base + 4, w)]


class CatalogTests(unittest.TestCase):
    def test_phase_two_types_are_exactly_the_table(self) -> None:
        types = {entry["type"] for entry in nodegraph.NODE_CATALOG}
        self.assertEqual(
            types,
            {
                "input.current_look",
                "input.audio",
                "input.value",
                "input.color",
                "input.time",
                "input.fixture",
                "input.button",
                "math.math",
                "math.clamp",
                "math.map_range",
                "math.mix",
                "trigger.threshold",
                "trigger.every_nth",
                "trigger.counter",
                "trigger.timer",
                "trigger.random",
                "trigger.drop",
                "shape.flash",
                "shape.strobe",
                "shape.wave",
                "shape.smooth",
                "color.mix",
                "color.ramp",
                "color.combine_hsv",
                "color.combine_rgb",
                "color.separate_rgb",
                "color.hue_shift",
                "dmx.select",
                "output.light",
                "output.dmx",
            },
        )
        self.assertEqual(len(types), 30)

    def test_catalog_entry_shape(self) -> None:
        for entry in nodegraph.NODE_CATALOG:
            self.assertIn("title", entry)
            self.assertIn("category", entry)
            self.assertIn("inputs", entry)
            self.assertIn("outputs", entry)
            self.assertIn("params", entry)
            for item in entry["inputs"]:
                self.assertIn("key", item)
                self.assertIn("name", item)
                self.assertIn("type", item)
                self.assertIn(item["type"], ("float", "color", "dmx"))
            for item in entry["outputs"]:
                self.assertIn(item["type"], ("float", "color", "dmx"))
            for item in entry["params"]:
                self.assertIn(
                    item["kind"],
                    ("float", "int", "bool", "enum", "color", "ramp", "expr"),
                )

    def test_catalog_json_is_a_copy(self) -> None:
        first = nodegraph.catalog_json()
        first[0]["title"] = "changed"
        second = nodegraph.catalog_json()
        self.assertNotEqual(second[0]["title"], "changed")

    def test_catalog_carries_the_ramp_presets(self) -> None:
        entry = next(
            item for item in nodegraph.catalog_json() if item["type"] == "color.ramp"
        )
        self.assertEqual(entry.get("presets"), nodegraph.RAMP_PRESETS)

    def test_ramp_presets_exist_and_are_linear_rgb(self) -> None:
        self.assertEqual(
            set(nodegraph.RAMP_PRESETS),
            {"Rainbow", "Fire", "Ice", "Sunset", "Red to Blue", "Black to White"},
        )
        for preset in nodegraph.RAMP_PRESETS.values():
            self.assertEqual(preset["interpolation"], "linear")
            self.assertEqual(preset["color_mode"], "rgb")
            self.assertEqual(len(preset["stops"]), len({stop["pos"] for stop in preset["stops"]}))

    def test_ramp_preset_literal_colours(self) -> None:
        rainbow = nodegraph.RAMP_PRESETS["Rainbow"]["stops"]
        self.assertEqual([s["pos"] for s in rainbow], [0.0, 1 / 6, 2 / 6, 3 / 6, 4 / 6, 5 / 6, 1.0])
        self.assertEqual(rainbow[0]["color"], [1.0, 0.0, 0.0])
        self.assertEqual(rainbow[1]["color"], [1.0, 1.0, 0.0])
        self.assertEqual(rainbow[2]["color"], [0.0, 1.0, 0.0])
        self.assertEqual(rainbow[3]["color"], [0.0, 1.0, 1.0])
        self.assertEqual(rainbow[4]["color"], [0.0, 0.0, 1.0])
        self.assertEqual(rainbow[5]["color"], [1.0, 0.0, 1.0])
        self.assertEqual(rainbow[6]["color"], [1.0, 0.0, 0.0])
        fire = nodegraph.RAMP_PRESETS["Fire"]["stops"]
        self.assertEqual(
            [(s["pos"], s["color"]) for s in fire],
            [
                (0.0, [0.0, 0.0, 0.0]),
                (0.4, [1.0, 0.0, 0.0]),
                (0.7, [1.0, 0.5, 0.0]),
                (0.9, [1.0, 1.0, 0.0]),
                (1.0, [1.0, 1.0, 1.0]),
            ],
        )


class StarterGraphTests(unittest.TestCase):
    def test_starter_graph_shape(self) -> None:
        graph = nodegraph.STARTER_GRAPH
        self.assertEqual(graph["version"], 1)
        self.assertEqual([n["type"] for n in graph["nodes"]], ["input.current_look", "output.light"])
        self.assertEqual(graph["nodes"][1]["params"]["target"], "all")
        self.assertEqual(
            graph["links"],
            [make_link(1, i, 2, i) for i in range(5)],
        )

    def test_starter_graph_matches_current_look_bytes(self) -> None:
        compiled = nodegraph.compile_graph(starter_graph())
        channels = compiled.frame(make_ctx())
        self.assertEqual(channels, drgbw_bytes(128, 51, 102, 153, 26))

    def test_frame_returns_a_fresh_list(self) -> None:
        compiled = nodegraph.compile_graph(starter_graph())
        ctx = make_ctx()
        first = compiled.frame(ctx)
        second = compiled.frame(ctx)
        self.assertEqual(first, second)
        self.assertIsNot(first, second)

    def test_compiled_graph_keeps_a_normalised_graph(self) -> None:
        compiled = nodegraph.compile_graph(starter_graph())
        self.assertEqual(compiled.graph["version"], 1)
        self.assertEqual(len(compiled.graph["nodes"]), 2)


class OutputMappingTests(unittest.TestCase):
    def test_fixture_channels_from_values_drgbw(self) -> None:
        fx = fixture(mode="DRGBW", universe=1, start_addr=6)
        self.assertEqual(
            nodegraph.fixture_channels_from_values(fx, (0.5, 0.2, 0.4, 0.6, 0.1, 0.5, 0.5)),
            [(6, 128), (7, 51), (8, 102), (9, 153), (10, 26)],
        )

    def test_fixture_channels_from_values_rgb_uses_dimmer_byte(self) -> None:
        fx = fixture(mode="RGB", universe=1, start_addr=1)
        self.assertEqual(
            nodegraph.fixture_channels_from_values(fx, (1.0, 0.5, 0.25, 0.75, 0.0, 0.5, 0.5)),
            [(1, 128), (2, 64), (3, 191)],
        )

    def test_fixture_channels_from_values_moving(self) -> None:
        fx = fixture(mode="MOVING", universe=2, start_addr=10)
        self.assertEqual(
            nodegraph.fixture_channels_from_values(fx, (0.5, 0.2, 0.4, 0.6, 0.1, 0.25, 0.75)),
            [(522, 64), (523, 191), (524, 128), (525, 51), (526, 102), (527, 153), (528, 26)],
        )

    def test_unknown_mode_uses_drgbw_layout(self) -> None:
        fx = fixture(mode="WHATEVER", universe=1, start_addr=1)
        self.assertEqual(
            nodegraph.fixture_channels_from_values(fx, (1.0, 1.0, 0.0, 0.0, 0.0, 0.5, 0.5)),
            [(1, 255), (2, 255), (3, 0), (4, 0), (5, 0)],
        )

    def test_values_are_clamped_to_dmx_range(self) -> None:
        fx = fixture(mode="DRGBW")
        self.assertEqual(
            nodegraph.fixture_channels_from_values(fx, (5.0, -2.0, 2.0, 0.5, 1.0, 0.5, 0.5)),
            [(1, 255), (2, 0), (3, 255), (4, 128), (5, 255)],
        )

    def test_audio_and_value_nodes(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.audio"),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0)],  # Bass -> Dimmer
        )
        compiled = nodegraph.compile_graph(graph)
        channels = compiled.frame(make_ctx(bass=0.5))
        self.assertEqual(channels, drgbw_bytes(128, 255, 255, 255, 0))

    def test_value_node_constant(self) -> None:
        compiled = nodegraph.compile_graph(value_dimmer_graph(0.5))
        self.assertEqual(compiled.frame(make_ctx()), drgbw_bytes(128, 255, 255, 255, 0))

    def test_constant_color_and_dimmer_layer(self) -> None:
        compiled = nodegraph.compile_graph(color_graph([1.0, 0.0, 0.0]))
        self.assertEqual(compiled.frame(make_ctx()), drgbw_bytes(255, 255, 0, 0, 0))

    def test_color_output_into_float_input_is_rejected(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.color", {"color": [1.0, 0.0, 0.0]}),
                make_node(2, "math.math", {"op": "add"}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 2, 0),
                make_link(2, 0, 3, 0),
            ],
        )
        with self.assertRaisesRegex(nodegraph.GraphError, "color"):
            nodegraph.compile_graph(graph)

    def test_float_output_into_color_input_becomes_grey(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.5}),
                make_node(2, "output.light", {"target": "all"}),
                make_node(3, "input.value", {"value": 1.0}),
                make_node(4, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 2, 1),  # Value -> Color (grey)
                make_link(3, 0, 4, 0),  # Value -> Dimmer
            ],
        )
        compiled = nodegraph.compile_graph(graph)
        self.assertEqual(compiled.frame(make_ctx()), drgbw_bytes(255, 128, 128, 128, 0))


class MathNodeTests(unittest.TestCase):
    def _dim(self, graph):
        return nodegraph.compile_graph(graph).frame(make_ctx())[0][1]

    def test_ops_literal_values(self) -> None:
        cases = [
            ("add", 0.25, 0.5, 191),
            ("sub", 0.25, 0.5, 0),          # negative clamps at the output
            ("mul", 0.25, 0.5, 32),
            ("div", 0.25, 0.5, 128),
            ("min", 0.25, 0.5, 64),
            ("max", 0.25, 0.5, 128),
            ("mod", 0.75, 0.5, 64),
            ("pow", 2.0, 3.0, 255),         # 8 clamps to 1
            ("pow", -2.0, 0.5, 0),
            ("gt", 0.25, 0.5, 0),
            ("gt", 0.75, 0.5, 255),
            ("lt", 0.25, 0.5, 255),
            ("abs", -0.5, 0.0, 128),
            ("invert", 0.25, 0.0, 191),
            ("sine", 0.25, 0.0, 255),
            ("sine", 0.0, 0.0, 128),
            ("floor", 0.75, 0.0, 0),
            ("fract", 0.75, 0.0, 191),
        ]
        for op, a, b, expected in cases:
            with self.subTest(op=op, a=a, b=b):
                self.assertEqual(self._dim(math_graph(a, b, op)), expected)

    def test_divide_and_modulo_by_zero_give_zero(self) -> None:
        self.assertEqual(self._dim(math_graph(0.5, 0.0, "div")), 0)
        self.assertEqual(self._dim(math_graph(0.5, 0.0, "mod")), 0)

    def test_clamp_param_clamps_result_to_unit_range(self) -> None:
        self.assertEqual(self._dim(math_graph(0.25, 0.5, "add", clamp=True)), 191)
        self.assertEqual(self._dim(math_graph(2.0, 3.0, "add", clamp=True)), 255)
        self.assertEqual(self._dim(math_graph(-2.0, 0.0, "add", clamp=True)), 0)

    def test_math_clamp_node(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.5}),
                make_node(2, "input.value", {"value": 0.2}),
                make_node(3, "input.value", {"value": 0.8}),
                make_node(4, "math.clamp"),
                make_node(5, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 4, 0),
                make_link(2, 0, 4, 1),
                make_link(3, 0, 4, 2),
                make_link(4, 0, 5, 0),
            ],
        )
        self.assertEqual(self._dim(graph), 128)

    def test_map_range(self) -> None:
        def map_graph(value, to_max, clamp):
            return make_graph(
                [
                    make_node(1, "input.value", {"value": value}),
                    make_node(2, "input.value", {"value": 0.0}),
                    make_node(3, "input.value", {"value": 1.0}),
                    make_node(4, "input.value", {"value": 0.0}),
                    make_node(5, "input.value", {"value": to_max}),
                    make_node(6, "math.map_range", {"clamp": clamp}),
                    make_node(7, "output.light", {"target": "all"}),
                ],
                [
                    make_link(1, 0, 6, 0),
                    make_link(2, 0, 6, 1),
                    make_link(3, 0, 6, 2),
                    make_link(4, 0, 6, 3),
                    make_link(5, 0, 6, 4),
                    make_link(6, 0, 7, 0),
                ],
            )

        self.assertEqual(self._dim(map_graph(0.25, 1.0, False)), 64)
        self.assertEqual(self._dim(map_graph(2.0, 0.5, True)), 128)
        self.assertEqual(self._dim(map_graph(2.0, 0.5, False)), 255)

    def test_map_range_equal_from_ends_gives_to_min(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.5}),
                make_node(2, "input.value", {"value": 0.5}),
                make_node(3, "input.value", {"value": 0.5}),
                make_node(4, "input.value", {"value": 0.25}),
                make_node(5, "input.value", {"value": 0.75}),
                make_node(6, "math.map_range", {"clamp": False}),
                make_node(7, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 6, 0),
                make_link(2, 0, 6, 1),
                make_link(3, 0, 6, 2),
                make_link(4, 0, 6, 3),
                make_link(5, 0, 6, 4),
                make_link(6, 0, 7, 0),
            ],
        )
        self.assertEqual(self._dim(graph), 64)

    def test_mix_node(self) -> None:
        def mix_graph(fac):
            return make_graph(
                [
                    make_node(1, "input.value", {"value": fac}),
                    make_node(2, "input.value", {"value": 0.0}),
                    make_node(3, "input.value", {"value": 1.0}),
                    make_node(4, "math.mix"),
                    make_node(5, "output.light", {"target": "all"}),
                ],
                [
                    make_link(1, 0, 4, 0),
                    make_link(2, 0, 4, 1),
                    make_link(3, 0, 4, 2),
                    make_link(4, 0, 5, 0),
                ],
            )

        self.assertEqual(self._dim(mix_graph(0.25)), 64)
        self.assertEqual(self._dim(mix_graph(2.0)), 255)

    def test_nan_and_infinity_params_are_rejected(self) -> None:
        for bad in (math.nan, math.inf, -math.inf):
            with self.subTest(bad=bad):
                with self.assertRaises(nodegraph.GraphError):
                    nodegraph.compile_graph(value_dimmer_graph(bad))


class ColorMixTests(unittest.TestCase):
    def _rgb(self, blend, a, b, fac=0.5):
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": fac}),
                make_node(2, "input.color", {"color": a}),
                make_node(3, "input.color", {"color": b}),
                make_node(4, "color.mix", {"blend": blend}),
                make_node(5, "output.light", {"target": "all"}),
                make_node(6, "input.value", {"value": 1.0}),
                make_node(7, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 4, 0),
                make_link(2, 0, 4, 1),
                make_link(3, 0, 4, 2),
                make_link(4, 0, 5, 1),
                make_link(6, 0, 7, 0),
            ],
        )
        return nodegraph.compile_graph(graph).frame(make_ctx())[1:4]

    def test_mix(self) -> None:
        self.assertEqual(
            self._rgb("mix", [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]),
            [(2, 128), (3, 0), (4, 128)],
        )

    def test_add(self) -> None:
        self.assertEqual(
            self._rgb("add", [1.0, 0.0, 0.0], [0.0, 0.0, 1.0], fac=1.0),
            [(2, 255), (3, 0), (4, 255)],
        )

    def test_multiply(self) -> None:
        self.assertEqual(
            self._rgb("multiply", [0.5, 0.5, 0.5], [0.5, 0.5, 0.5], fac=1.0),
            [(2, 64), (3, 64), (4, 64)],
        )

    def test_screen(self) -> None:
        self.assertEqual(
            self._rgb("screen", [0.5, 0.5, 0.5], [0.5, 0.5, 0.5], fac=1.0),
            [(2, 191), (3, 191), (4, 191)],
        )

    def test_fac_is_clamped(self) -> None:
        self.assertEqual(
            self._rgb("mix", [1.0, 0.0, 0.0], [0.0, 0.0, 1.0], fac=5.0),
            [(2, 0), (3, 0), (4, 255)],
        )


class ColorRampTests(unittest.TestCase):
    def _color_bytes(self, params, fac):
        channels = nodegraph.compile_graph(ramp_graph(params, fac)).frame(make_ctx())
        # Output 3 writes the colour; output 5 writes dimmer 255.
        return channels[1:4]

    def test_red_to_blue_linear_rgb(self) -> None:
        cases = [
            (0.0, (255, 0, 0)),
            (0.25, (191, 0, 64)),
            (0.5, (128, 0, 128)),
            (0.75, (64, 0, 191)),
            (1.0, (0, 0, 255)),
            (-1.0, (255, 0, 0)),
            (2.0, (0, 0, 255)),
        ]
        for fac, expected in cases:
            with self.subTest(fac=fac):
                self.assertEqual(
                    self._color_bytes(red_blue_ramp(), fac),
                    [(2, expected[0]), (3, expected[1]), (4, expected[2])],
                )

    def test_ease(self) -> None:
        self.assertEqual(
            self._color_bytes(red_blue_ramp(interpolation="ease"), 0.25),
            [(2, 215), (3, 0), (4, 40)],
        )
        self.assertEqual(
            self._color_bytes(red_blue_ramp(interpolation="ease"), 0.5),
            [(2, 128), (3, 0), (4, 128)],
        )

    def test_constant(self) -> None:
        self.assertEqual(
            self._color_bytes(red_blue_ramp(interpolation="constant"), 0.99),
            [(2, 255), (3, 0), (4, 0)],
        )
        self.assertEqual(
            self._color_bytes(red_blue_ramp(interpolation="constant"), 1.0),
            [(2, 0), (3, 0), (4, 255)],
        )

    def test_hard_edge_at_the_same_position(self) -> None:
        params = red_blue_ramp(
            stops=[
                {"pos": 0.0, "color": [0.0, 0.0, 0.0], "alpha": 1.0},
                {"pos": 0.5, "color": [1.0, 0.0, 0.0], "alpha": 1.0},
                {"pos": 0.5, "color": [0.0, 0.0, 1.0], "alpha": 1.0},
                {"pos": 1.0, "color": [1.0, 1.0, 1.0], "alpha": 1.0},
            ]
        )
        self.assertEqual(
            self._color_bytes(params, 0.49),
            [(2, 250), (3, 0), (4, 0)],
        )
        self.assertEqual(
            self._color_bytes(params, 0.5),
            [(2, 0), (3, 0), (4, 255)],
        )

    def test_unsorted_stops_match_sorted_stops(self) -> None:
        params = red_blue_ramp(
            stops=[
                {"pos": 1.0, "color": [0.0, 0.0, 1.0], "alpha": 1.0},
                {"pos": 0.0, "color": [1.0, 0.0, 0.0], "alpha": 1.0},
            ]
        )
        self.assertEqual(
            self._color_bytes(params, 0.25),
            [(2, 191), (3, 0), (4, 64)],
        )

    def test_hsv_hue_paths(self) -> None:
        stops = [
            {"pos": 0.0, "color": [1.0, 0.0, 0.0], "alpha": 1.0},
            {"pos": 1.0, "color": [0.0, 0.0, 1.0], "alpha": 1.0},
        ]
        expected = {
            "near": (255, 0, 255),
            "far": (0, 255, 0),
            "cw": (0, 255, 0),
            "ccw": (255, 0, 255),
        }
        for mode, rgb in expected.items():
            with self.subTest(mode=mode):
                params = red_blue_ramp(stops=stops, color_mode="hsv", hue_interp=mode)
                self.assertEqual(
                    self._color_bytes(params, 0.5),
                    [(2, rgb[0]), (3, rgb[1]), (4, rgb[2])],
                )

    def test_hsv_grey_end_takes_the_other_hue(self) -> None:
        params = red_blue_ramp(
            stops=[
                {"pos": 0.0, "color": [1.0, 1.0, 1.0], "alpha": 1.0},
                {"pos": 1.0, "color": [1.0, 0.0, 0.0], "alpha": 1.0},
            ],
            color_mode="hsv",
        )
        self.assertEqual(
            self._color_bytes(params, 0.5),
            [(2, 255), (3, 128), (4, 128)],
        )

    def test_alpha_output(self) -> None:
        params = red_blue_ramp(
            stops=[
                {"pos": 0.0, "color": [1.0, 0.0, 0.0], "alpha": 0.0},
                {"pos": 1.0, "color": [0.0, 0.0, 1.0], "alpha": 1.0},
            ]
        )
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.5}),
                make_node(2, "color.ramp", params),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 2, 0),
                make_link(2, 1, 3, 0),  # Alpha -> Dimmer
            ],
        )
        channels = nodegraph.compile_graph(graph).frame(make_ctx())
        self.assertEqual(channels[0], (1, 128))

    def test_stop_count_validation(self) -> None:
        base = red_blue_ramp()

        def stops(count):
            return [
                {"pos": i / max(1, count - 1), "color": [1.0, 1.0, 1.0], "alpha": 1.0}
                for i in range(count)
            ]

        ok = red_blue_ramp(stops=stops(32))
        nodegraph.compile_graph(ramp_graph(ok))  # must not raise

        for count in (1, 33):
            with self.subTest(count=count):
                with self.assertRaises(nodegraph.GraphError):
                    nodegraph.compile_graph(ramp_graph(red_blue_ramp(stops=stops(count))))

    def test_bad_stop_fields_are_rejected(self) -> None:
        bad_stops = [
            [
                {"pos": 0.0, "color": [1.0, 0.0, 0.0], "alpha": 1.0},
                {"pos": 1.5, "color": [0.0, 0.0, 1.0], "alpha": 1.0},
            ],
            [
                {"pos": 0.0, "color": [1.0, 0.0, 0.0], "alpha": 1.0},
                {"pos": 1.0, "color": [math.nan, 0.0, 1.0], "alpha": 1.0},
            ],
            [
                {"pos": 0.0, "color": [1.0, 0.0, 0.0], "alpha": 2.0},
                {"pos": 1.0, "color": [0.0, 0.0, 1.0], "alpha": 1.0},
            ],
        ]
        for stops in bad_stops:
            with self.subTest(stops=stops):
                with self.assertRaises(nodegraph.GraphError):
                    nodegraph.compile_graph(ramp_graph(red_blue_ramp(stops=stops)))


class LayeringTests(unittest.TestCase):
    def test_later_output_overrides_only_its_connected_input(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.current_look"),
                make_node(2, "output.light", {"target": "all"}),
                make_node(3, "input.value", {"value": 0.25}),
                make_node(4, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 2, 0),   # Current Look Dimmer
                make_link(3, 0, 4, 2),   # White only
            ],
        )
        channels = nodegraph.compile_graph(graph).frame(make_ctx())
        self.assertEqual(channels, drgbw_bytes(128, 255, 255, 255, 64))

    def test_ascending_node_id_wins(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.25}),
                make_node(2, "output.light", {"target": "all"}),
                make_node(3, "input.value", {"value": 0.75}),
                make_node(4, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 2, 0),
                make_link(3, 0, 4, 0),
            ],
        )
        channels = nodegraph.compile_graph(graph).frame(make_ctx())
        self.assertEqual(channels[0], (1, 191))

    def test_two_outputs_target_different_subsets(self) -> None:
        fixtures = [
            fixture("a", mode="DRGBW", x=0.2),
            fixture("b", universe=2, mode="MOVING", x=0.8),
        ]
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.25}),
                make_node(2, "output.light", {"target": "left"}),
                make_node(3, "input.value", {"value": 0.75}),
                make_node(4, "output.light", {"target": "right"}),
            ],
            [
                make_link(1, 0, 2, 0),
                make_link(3, 0, 4, 0),
            ],
        )
        channels = nodegraph.compile_graph(graph).frame(make_ctx(fixtures=fixtures))
        self.assertEqual(
            channels,
            [(1, 64), (2, 255), (3, 255), (4, 255), (5, 0),
             (513, 128), (514, 128), (515, 191), (516, 255), (517, 255), (518, 255), (519, 0)],
        )


class TargetAndAudioSyncTests(unittest.TestCase):
    def _targeted_dims(self, target):
        fixtures = [
            fixture("a", universe=1, start_addr=1, mode="DRGBW", x=0.2),
            fixture("b", universe=1, start_addr=10, mode="MOVING", x=0.8),
            fixture("c", universe=1, start_addr=30, mode="DRGBW", x=0.3, audio_sync=False),
            fixture("d", universe=2, start_addr=1, mode="RGB", x=0.7),
        ]
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 1.0}),
                make_node(2, "output.light", {"target": target}),
            ],
            [make_link(1, 0, 2, 0)],
        )
        channels = nodegraph.compile_graph(graph).frame(make_ctx(fixtures=fixtures))
        by_channel = dict(channels)
        dims = {}
        if 1 in by_channel:
            dims["a"] = by_channel[1]
        if 10 in by_channel:
            dims["b"] = by_channel[12]
        if 30 in by_channel:
            dims["c"] = by_channel[30]
        if 513 in by_channel:
            dims["d"] = by_channel[513]
        return dims

    def test_targets(self) -> None:
        self.assertEqual(self._targeted_dims("all"), {"a": 255, "b": 255, "d": 255})
        self.assertEqual(self._targeted_dims("washes"), {"a": 255, "b": 0, "d": 255})
        self.assertEqual(self._targeted_dims("heads"), {"a": 0, "b": 255, "d": 0})
        self.assertEqual(self._targeted_dims("left"), {"a": 255, "b": 0, "d": 0})
        self.assertEqual(self._targeted_dims("right"), {"a": 0, "b": 255, "d": 255})
        self.assertEqual(self._targeted_dims("even"), {"a": 255, "b": 0, "d": 0})
        self.assertEqual(self._targeted_dims("odd"), {"a": 0, "b": 255, "d": 255})

    def test_untargeted_fixture_is_dark_and_audio_sync_false_is_absent(self) -> None:
        fixtures = [
            fixture("a", universe=1, start_addr=1, mode="MOVING", x=0.2),
            fixture("b", universe=2, start_addr=1, mode="DRGBW", x=0.8, audio_sync=False),
        ]
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 1.0}),
                make_node(2, "output.light", {"target": "none-of-them-if-possible"}),
            ],
            [make_link(1, 0, 2, 0)],
        )
        # "none-of-them" is not a catalog target, so use a valid target that
        # cannot match: a single fixture at x=0.2 with target right.
        graph["nodes"][1]["params"]["target"] = "right"
        channels = nodegraph.compile_graph(graph).frame(make_ctx(fixtures=fixtures))
        self.assertEqual(
            channels,
            [(1, 128), (2, 128), (3, 0), (4, 255), (5, 255), (6, 255), (7, 0)],
        )

    def test_graph_with_no_light_output_is_dark(self) -> None:
        compiled = nodegraph.compile_graph(make_graph([make_node(1, "input.audio")], []))
        self.assertEqual(compiled.frame(make_ctx()), drgbw_bytes(0, 255, 255, 255, 0))


class LightOutputTargetInputTests(unittest.TestCase):
    def _graph(self, channel="1", universe="1", limit_from=1, limit_to=512, target="all"):
        return make_graph(
            [
                make_node(1, "dmx.select", {
                    "universe": universe,
                    "channel": channel,
                    "limit_from": limit_from,
                    "limit_to": limit_to,
                }),
                make_node(2, "output.light", {"target": target}),
                make_node(3, "input.value", {"value": 1.0}),
            ],
            [make_link(1, 0, 2, 5), make_link(3, 0, 2, 0)],
        )

    def _fixtures(self):
        return [
            fixture("a", universe=1, start_addr=1, mode="DRGBW"),
            fixture("b", universe=1, start_addr=6, mode="DRGBW"),
            fixture("c", universe=1, start_addr=11, mode="DRGBW"),
        ]

    def _dims(self, graph, fixtures=None):
        channels = dict(
            nodegraph.compile_graph(graph).frame(
                make_ctx(fixtures=fixtures if fixtures is not None else self._fixtures())
            )
        )
        return channels

    def test_catalog_appends_a_dmx_target_socket(self) -> None:
        entry = nodegraph.CATALOG_BY_TYPE["output.light"]
        self.assertEqual(
            [item["key"] for item in entry["inputs"]],
            ["Dimmer", "Color", "White", "Pan", "Tilt", "Target"],
        )
        self.assertEqual(entry["inputs"][5]["name"], "Target")
        self.assertEqual(entry["inputs"][5]["type"], nodegraph.DMX)

    def test_selector_expression_matches_the_first_channel_only(self) -> None:
        dims = self._dims(self._graph("x<=6"))
        self.assertEqual(dims[1], 255)
        self.assertEqual(dims[6], 255)
        self.assertEqual(dims[11], 0)

    def test_selector_odd_expression_lights_first_and_third(self) -> None:
        dims = self._dims(self._graph("x%2==1"))
        self.assertEqual(dims[1], 255)
        self.assertEqual(dims[6], 0)
        self.assertEqual(dims[11], 255)

    def test_selector_limits_apply_to_the_first_channel(self) -> None:
        dims = self._dims(self._graph("x<=20", limit_from=6, limit_to=10))
        self.assertEqual(dims[1], 0)
        self.assertEqual(dims[6], 255)
        self.assertEqual(dims[11], 0)

    def test_selector_universe_expression_picks_only_that_universe(self) -> None:
        fixtures = [
            fixture("u1", universe=1, start_addr=1),
            fixture("u2", universe=2, start_addr=1),
        ]
        dims = self._dims(self._graph("x==1", universe="u==2"), fixtures)
        self.assertEqual(dims[1], 0)
        self.assertEqual(dims[513], 255)

    def test_group_combo_is_ignored_while_target_is_linked(self) -> None:
        dims = self._dims(self._graph("x==1", target="heads"))
        self.assertEqual(dims[1], 255)

    def test_unlinked_output_keeps_the_group_combo_behaviour(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 1.0}),
                make_node(2, "output.light", {"target": "heads"}),
            ],
            [make_link(1, 0, 2, 0)],
        )
        dims = self._dims(graph, [fixture("a", mode="DRGBW")])
        self.assertEqual(dims[1], 0)

    def test_float_to_target_and_target_to_float_are_rejected(self) -> None:
        with self.assertRaisesRegex(nodegraph.GraphError, "DMX Target"):
            nodegraph.compile_graph(make_graph(
                [
                    make_node(1, "input.value", {"value": 0.5}),
                    make_node(2, "output.light", {"target": "all"}),
                ],
                [make_link(1, 0, 2, 5)],
            ))
        with self.assertRaisesRegex(nodegraph.GraphError, "DMX Target"):
            nodegraph.compile_graph(make_graph(
                [
                    make_node(1, "dmx.select"),
                    make_node(2, "output.light", {"target": "all"}),
                ],
                [make_link(1, 0, 2, 0)],
            ))

    def test_set_param_changes_the_lit_fixtures_live(self) -> None:
        compiled = nodegraph.compile_graph(self._graph("x==1"))
        ctx = make_ctx(fixtures=self._fixtures())
        dims = dict(compiled.frame(ctx))
        self.assertEqual(dims[1], 255)
        self.assertEqual(dims[6], 0)

        compiled.set_param(1, "channel", "x==6")

        dims = dict(compiled.frame(ctx))
        self.assertEqual(dims[1], 0)
        self.assertEqual(dims[6], 255)

    def test_audio_sync_false_is_never_written_by_target(self) -> None:
        graph = self._graph("x==1")
        channels = nodegraph.compile_graph(graph).frame(
            make_ctx(fixtures=[fixture("a", start_addr=1, audio_sync=False)])
        )
        self.assertEqual(channels, [])


class ValidationTests(unittest.TestCase):
    def _assert_rejected(self, graph, pattern=None):
        with self.assertRaises(nodegraph.GraphError) as caught:
            nodegraph.compile_graph(graph)
        if pattern:
            self.assertRegex(str(caught.exception), pattern)
        return str(caught.exception)

    def test_unknown_node_type(self) -> None:
        self._assert_rejected(
            make_graph([make_node(1, "input.no_such_thing")], []), "unknown"
        )

    def test_bad_params(self) -> None:
        self._assert_rejected(
            make_graph([make_node(1, "input.value", {"value": "hot"})], []), "value"
        )
        self._assert_rejected(
            make_graph([make_node(1, "math.math", {"op": "explode"})], []), "op"
        )
        self._assert_rejected(
            make_graph([make_node(1, "output.light", {"target": "up"})], []), "target"
        )
        self._assert_rejected(
            make_graph([make_node(1, "input.value", {"nonsense": 1.0})], []), "nonsense"
        )

    def test_two_links_into_one_input(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.25}),
                make_node(2, "input.value", {"value": 0.75}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 3, 0),
                make_link(2, 0, 3, 0),
            ],
        )
        self._assert_rejected(graph, "input")

    def test_cycle_names_the_nodes(self) -> None:
        graph = make_graph(
            [
                make_node(1, "math.math", {"op": "add"}),
                make_node(2, "math.math", {"op": "add"}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 2, 0),
                make_link(2, 0, 1, 0),
                make_link(1, 0, 3, 0),
            ],
        )
        message = self._assert_rejected(graph, "cycle")
        self.assertIn("1", message)
        self.assertIn("2", message)

    def test_too_many_nodes(self) -> None:
        nodes = [make_node(i, "input.value", {"value": 0.0}) for i in range(1, 130)]
        self._assert_rejected(make_graph(nodes, []), "128")

    def test_too_many_links(self) -> None:
        nodes = [make_node(1, "input.value", {"value": 0.0}), make_node(2, "output.light", {"target": "all"})]
        links = [make_link(1, 0, 2, 0) for _ in range(513)]
        self._assert_rejected(make_graph(nodes, links), "512")

    def test_oversized_graph(self) -> None:
        node = make_node(1, "input.value", {"value": 0.0})
        node["blob"] = "x" * (256 * 1024)
        self._assert_rejected(make_graph([node], []), "256")

    def test_bad_ids(self) -> None:
        for bad_id in (0, 100001, -1, 1.5, True, "1"):
            with self.subTest(bad_id=bad_id):
                self._assert_rejected(
                    make_graph([make_node(bad_id, "input.value", {"value": 0.0})], [])
                )
        self._assert_rejected(
            make_graph(
                [
                    make_node(1, "input.value", {"value": 0.0}),
                    make_node(1, "input.audio"),
                ],
                [],
            ),
            "duplicate",
        )

    def test_link_to_missing_node_or_slot(self) -> None:
        self._assert_rejected(
            make_graph(
                [make_node(1, "output.light", {"target": "all"})],
                [make_link(9, 0, 1, 0)],
            ),
            "9",
        )
        self._assert_rejected(
            make_graph(
                [
                    make_node(1, "input.audio"),
                    make_node(2, "output.light", {"target": "all"}),
                ],
                [make_link(1, 9, 2, 0)],
            ),
            "slot",
        )

    def test_version_is_required_and_must_be_one(self) -> None:
        for graph in (
            {"nodes": [], "links": []},
            {"version": 2, "nodes": [], "links": []},
            {"version": "1", "nodes": [], "links": []},
        ):
            with self.subTest(graph=graph):
                with self.assertRaises(nodegraph.GraphError):
                    nodegraph.compile_graph(graph)

    def test_eight_light_outputs_ok_nine_rejected(self) -> None:
        def outputs(count):
            return make_graph(
                [make_node(i, "output.light", {"target": "all"}) for i in range(1, count + 1)],
                [],
            )

        nodegraph.compile_graph(outputs(8))
        self._assert_rejected(outputs(9), "8")

    def test_empty_graph_is_valid_and_dark(self) -> None:
        compiled = nodegraph.compile_graph(make_graph([], []))
        self.assertEqual(compiled.frame(make_ctx()), drgbw_bytes(0, 255, 255, 255, 0))

    def test_structure_must_be_dicts_and_lists(self) -> None:
        for graph in (None, [], "x", {"version": 1, "nodes": {}, "links": []},
                      {"version": 1, "nodes": [], "links": {}}):
            with self.subTest(graph=graph):
                with self.assertRaises(nodegraph.GraphError):
                    nodegraph.compile_graph(graph)


class FlashLimitParsingTests(unittest.TestCase):
    def test_values(self) -> None:
        self.assertEqual(nodegraph.parse_max_flash_hz(3.0), 3.0)
        self.assertEqual(nodegraph.parse_max_flash_hz(12), 12.0)
        self.assertEqual(nodegraph.parse_max_flash_hz(0.25), 0.25)
        self.assertIsNone(nodegraph.parse_max_flash_hz(0))
        self.assertIsNone(nodegraph.parse_max_flash_hz(None))
        self.assertIsNone(nodegraph.parse_max_flash_hz(False))
        self.assertEqual(nodegraph.parse_max_flash_hz(True), 1.0)

    def test_negative_and_text_fall_back_with_a_warning(self) -> None:
        for bad in (-1, -0.5, "12", "abc", [], {}):
            with self.subTest(bad=bad):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(nodegraph.parse_max_flash_hz(bad), 3.0)
                self.assertIn("[Nodes]", buf.getvalue())

    def test_non_finite_numbers_fall_back(self) -> None:
        for bad in (math.nan, math.inf, -math.inf):
            with self.subTest(bad=bad):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    self.assertEqual(nodegraph.parse_max_flash_hz(bad), 3.0)
                self.assertIn("[Nodes]", buf.getvalue())


class FlashGuardTests(unittest.TestCase):
    def _feed(self, guard, pattern, duration, dt=1 / 100.0, start=0.0):
        outputs = []
        t = start
        while t < start + duration:
            dimmer = 1.0 if pattern(t) else 0.0
            outputs.append((t, guard.apply("fx", t, dimmer, 1.0, 1.0, 1.0, 1.0)))
            t += dt
        return outputs

    def test_ten_hz_square_wave_becomes_steady(self) -> None:
        guard = nodegraph.FlashGuard(3.0)
        self._feed(guard, lambda t: (t % 0.1) < 0.05, 3.0)
        self.assertTrue(guard.active)
        tail = self._feed(guard, lambda t: (t % 0.1) < 0.05, 0.5, start=3.0)
        values = [value for _t, value in tail]
        self.assertLess(max(values) - min(values), 0.05)
        self.assertAlmostEqual(sum(values) / len(values), 0.5, delta=0.05)

    def test_two_hz_flash_passes_untouched(self) -> None:
        guard = nodegraph.FlashGuard(3.0)
        outputs = self._feed(guard, lambda t: (t % 0.5) < 0.25, 4.0)
        self.assertFalse(guard.active)
        self.assertTrue(all(value == dimmer for (_t, value), dimmer in (
            (item, 1.0 if (item[0] % 0.5) < 0.25 else 0.0) for item in outputs
        )))

    def test_guard_releases_after_flashing_stops(self) -> None:
        guard = nodegraph.FlashGuard(3.0)
        self._feed(guard, lambda t: (t % 0.1) < 0.05, 3.0)
        self.assertTrue(guard.active)
        self._feed(guard, lambda _t: False, 1.2, start=3.0)
        self.assertTrue(guard.active)
        self._feed(guard, lambda _t: False, 1.2, start=4.2)
        self.assertFalse(guard.active)

    def test_disabled_guard_never_activates(self) -> None:
        guard = nodegraph.FlashGuard(None)
        outputs = self._feed(guard, lambda t: (t % 0.1) < 0.05, 2.0)
        self.assertFalse(guard.active)
        self.assertTrue(all(value in (0.0, 1.0) for _t, value in outputs))

    def test_small_rise_is_not_a_flash(self) -> None:
        guard = nodegraph.FlashGuard(3.0)
        t = 0.0
        guard.apply("fx", t, 0.2, 1.0, 1.0, 1.0, 1.0)
        t += 0.02
        guard.apply("fx", t, 0.5, 1.0, 1.0, 1.0, 1.0)  # +0.3, below 0.4
        self.assertFalse(guard.active)


class NodeRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "nodes.json"
        self.state = SimpleNamespace(
            fixtures=[fixture()],
            bass=0.0,
            mid=0.0,
            high=0.0,
            beat=0.0,
            presence=1.0,
            beat_count=0,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _runtime(self, nodes=None, **kwargs):
        config = {"enable_on_start": False, "max_flash_hz": 3.0}
        if nodes is not None:
            config = nodes
        return nodegraph.NodeRuntime(self.path, config, **kwargs)

    def _look(self, fx, index, phase):
        return (1.0, 0.0, 0.0, 0.0, 0.0, 0.5, 0.5)

    def test_starts_with_the_starter_graph_and_off(self) -> None:
        runtime = self._runtime()
        self.assertFalse(runtime.enabled)
        self.assertIsNone(runtime.fault)
        self.assertEqual(runtime.graph_rev, 0)
        self.assertEqual(runtime.graph, nodegraph.STARTER_GRAPH)
        self.assertFalse(self.path.exists())

    def test_enable_on_start_is_honoured_at_construction(self) -> None:
        runtime = self._runtime({"enable_on_start": True, "max_flash_hz": 3.0})
        self.assertTrue(runtime.enabled)

    def test_set_graph_saves_immediately_and_bumps_rev(self) -> None:
        runtime = self._runtime()
        graph = value_dimmer_graph(0.25)
        runtime.set_graph(graph)
        self.assertEqual(runtime.graph_rev, 1)
        self.assertTrue(self.path.exists())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), runtime.graph)

    def test_invalid_graph_does_not_replace_the_running_graph(self) -> None:
        runtime = self._runtime()
        before = runtime.graph
        rev = runtime.graph_rev
        with self.assertRaises(nodegraph.GraphError):
            runtime.set_graph(make_graph([make_node(1, "nope")], []))
        self.assertEqual(runtime.graph, before)
        self.assertEqual(runtime.graph_rev, rev)
        self.assertFalse(self.path.exists())

    def test_set_param_updates_graph_and_compiled_node_without_rev(self) -> None:
        runtime = self._runtime()
        runtime.set_graph(value_dimmer_graph(0.5))
        rev = runtime.graph_rev
        runtime.set_param(1, "value", 0.25, now=10.0)
        self.assertEqual(runtime.graph_rev, rev)
        self.assertEqual(runtime.graph["nodes"][0]["params"]["value"], 0.25)
        channels = runtime.frame(10.0, 0.0, self.state, self._look)
        self.assertEqual(channels, drgbw_bytes(64, 255, 255, 255, 0))

    def test_set_param_rejects_bad_values(self) -> None:
        runtime = self._runtime()
        runtime.set_graph(value_dimmer_graph(0.5))
        with self.assertRaises(nodegraph.GraphError):
            runtime.set_param(1, "value", "hot", now=10.0)
        with self.assertRaises(nodegraph.GraphError):
            runtime.set_param(1, "nope", 1.0, now=10.0)
        with self.assertRaises(nodegraph.GraphError):
            runtime.set_param(99, "value", 1.0, now=10.0)

    def test_param_save_is_debounced_and_flush_writes_it(self) -> None:
        runtime = self._runtime()
        runtime.set_graph(value_dimmer_graph(0.5))
        self.path.unlink()
        runtime.set_param(1, "value", 0.25, now=10.0)
        runtime.set_param(1, "value", 0.75, now=10.5)
        runtime.frame(11.4, 0.0, self.state, self._look)  # due at 11.5
        self.assertFalse(self.path.exists())
        runtime.frame(11.6, 0.0, self.state, self._look)
        self.assertTrue(self.path.exists())
        runtime.set_param(1, "value", 0.1, now=20.0)
        self.path.unlink()
        runtime.flush()
        self.assertTrue(self.path.exists())

    def test_corrupt_file_is_backed_up_and_starter_loaded(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        runtime = self._runtime()
        backup = self.path.with_name(self.path.name + ".bak")
        self.assertEqual(backup.read_text(encoding="utf-8"), "{not json")
        self.assertEqual(runtime.graph, nodegraph.STARTER_GRAPH)
        self.assertIsNotNone(runtime.fault)
        self.assertIn("nodes.json", runtime.fault)

    def test_fault_clears_on_successful_graph_and_on_toggle(self) -> None:
        runtime = self._runtime()
        runtime.fault = "boom"
        runtime.set_graph(starter_graph())
        self.assertIsNone(runtime.fault)
        runtime.fault = "boom"
        runtime.set_enabled(False)
        self.assertIsNone(runtime.fault)
        self.assertFalse(runtime.enabled)
        runtime.set_enabled(True)
        self.assertTrue(runtime.enabled)

    def test_set_graph_releases_held_buttons(self) -> None:
        runtime = self._runtime()
        runtime.buttons[7] = True
        runtime.set_graph(starter_graph())
        self.assertEqual(runtime.buttons, {})

    def test_frame_is_fresh_and_skips_audio_sync_false(self) -> None:
        self.state.fixtures = [
            fixture("a", universe=1, start_addr=1),
            fixture("b", universe=1, start_addr=10, audio_sync=False),
        ]
        runtime = self._runtime()
        runtime.set_enabled(True)
        first = runtime.frame(1.0, 0.0, self.state, self._look)
        second = runtime.frame(1.1, 0.0, self.state, self._look)
        self.assertEqual(first, [(1, 255), (2, 0), (3, 0), (4, 0), (5, 0)])
        self.assertIsNot(first, second)

    def test_max_flash_hz_logging(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            self._runtime({"enable_on_start": False, "max_flash_hz": 12})
        self.assertIn("[Nodes] Flash limit is 12.0 per second (default 3.0)", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self._runtime({"enable_on_start": False, "max_flash_hz": None})
        self.assertIn("[Nodes] Flash limit is disabled", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            self._runtime({"enable_on_start": False, "max_flash_hz": 3.0})
        self.assertEqual(buf.getvalue(), "")

    def test_runtime_exposes_disabled_limit(self) -> None:
        runtime = self._runtime({"enable_on_start": False, "max_flash_hz": 0})
        self.assertIsNone(runtime.max_flash_hz)
        self.assertIsNotNone(runtime.guard)


def _catalog_entry(node_type):
    return next(entry for entry in nodegraph.NODE_CATALOG if entry["type"] == node_type)


def _dims_by_fixture(channels, fixtures):
    by_channel = dict(channels)
    result = {}
    for index, fx in enumerate(fixtures):
        base = (int(fx["universe"]) - 1) * 512 + int(fx["start_addr"])
        offset = 2 if fx.get("mode") == "MOVING" else 0
        result[fx["id"]] = by_channel[base + offset]
    return result


class PhaseTwoCatalogTests(unittest.TestCase):
    def test_beat_hit_is_the_sixth_audio_output(self) -> None:
        outputs = _catalog_entry("input.audio")["outputs"]
        self.assertEqual(
            [item["key"] for item in outputs],
            ["Bass", "Mid", "High", "Beat", "Presence", "Beat Hit"],
        )

    def test_timer_rate_widget(self) -> None:
        entry = _catalog_entry("trigger.timer")
        rate = entry["inputs"][0]
        self.assertEqual(rate["key"], "Rate")
        self.assertTrue(rate["widget"])
        self.assertEqual(rate["default"], 2.0)
        self.assertEqual((rate["min"], rate["max"]), (0.05, 10.0))

    def test_strobe_rate_widget(self) -> None:
        rate = _catalog_entry("shape.strobe")["inputs"][1]
        self.assertEqual(rate["key"], "Rate")
        self.assertTrue(rate["widget"])
        self.assertEqual(rate["default"], 2.0)

    def test_trigger_input_defaults(self) -> None:
        nth = _catalog_entry("trigger.every_nth")
        self.assertEqual([item["default"] for item in nth["inputs"]], [0.0, 0.0])
        counter = _catalog_entry("trigger.counter")
        self.assertEqual([item["default"] for item in counter["inputs"]], [0.0, 0.0])

    def test_every_nth_range(self) -> None:
        param = _catalog_entry("trigger.every_nth")["params"][0]
        self.assertEqual(param["key"], "n")
        self.assertEqual((param["min"], param["max"]), (1, 32))

    def test_drop_level_defaults_to_live_bass(self) -> None:
        level = _catalog_entry("trigger.drop")["inputs"][0]
        self.assertEqual(level["key"], "Level")
        self.assertEqual(level["default"], None)
        self.assertEqual(level.get("default_from"), "bass")
        params = {item["key"]: item["default"] for item in _catalog_entry("trigger.drop")["params"]}
        self.assertEqual(
            params,
            {"quiet_level": 0.15, "quiet_time": 1.0, "return_level": 0.5},
        )

    def test_shape_ranges(self) -> None:
        flash = {item["key"]: item for item in _catalog_entry("shape.flash")["params"]}
        self.assertEqual((flash["decay"]["min"], flash["decay"]["max"]), (0.02, 2.0))
        self.assertEqual(flash["peak"]["default"], 1.0)
        self.assertEqual(flash["curve"]["options"], ["linear", "exp"])
        strobe = {item["key"]: item for item in _catalog_entry("shape.strobe")["params"]}
        self.assertEqual((strobe["duty"]["min"], strobe["duty"]["max"]), (0.1, 0.9))
        wave = {item["key"]: item for item in _catalog_entry("shape.wave")["params"]}
        self.assertEqual(wave["shape"]["options"], ["sine", "triangle", "saw", "square"])

    def test_button_and_color_entries(self) -> None:
        button = _catalog_entry("input.button")
        self.assertEqual(button["params"][0]["key"], "mode")
        self.assertEqual(button["params"][0]["options"], ["hold", "toggle"])
        for node_type in (
            "color.combine_hsv",
            "color.combine_rgb",
            "color.hue_shift",
        ):
            with self.subTest(node_type=node_type):
                self.assertEqual(_catalog_entry(node_type)["outputs"][0]["type"], "color")
        self.assertEqual(
            [item["type"] for item in _catalog_entry("color.separate_rgb")["outputs"]],
            ["float", "float", "float"],
        )


class TimeAndFixtureNodeTests(unittest.TestCase):
    def _dims(self, graph, ctx, fixtures):
        channels = nodegraph.compile_graph(graph).frame(ctx)
        return _dims_by_fixture(channels, fixtures)

    def test_time_starts_at_the_first_evaluation(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.time"),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        self.assertEqual(compiled.frame(make_ctx(now=5.0))[0], (1, 0))
        self.assertEqual(compiled.frame(make_ctx(now=5.5))[0], (1, 128))
        self.assertEqual(compiled.frame(make_ctx(now=6.0))[0], (1, 255))

    def _fixture_graph(self, slot):
        return make_graph(
            [
                make_node(1, "input.fixture"),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, slot, 2, 0)],
        )

    def test_position_norm_x_even_index_and_count(self) -> None:
        fixtures = [
            fixture("a", start_addr=1, x=0.2),
            fixture("b", start_addr=10, x=0.5),
            fixture("c", start_addr=20, x=0.8),
        ]
        expected = {
            0: {"a": 0, "b": 255, "c": 255},      # index 0,1,2
            1: {"a": 255, "b": 255, "c": 255},    # count 3
            2: {"a": 51, "b": 128, "c": 204},     # position x
            3: {"a": 0, "b": 128, "c": 255},      # position norm
            4: {"a": 255, "b": 0, "c": 255},      # even
        }
        for slot, dims in expected.items():
            with self.subTest(slot=slot):
                self.assertEqual(
                    self._dims(self._fixture_graph(slot), make_ctx(fixtures=fixtures), fixtures),
                    dims,
                )

    def test_position_norm_is_zero_with_one_fixture(self) -> None:
        fixtures = [fixture("only", start_addr=1, x=0.4)]
        self.assertEqual(
            self._dims(self._fixture_graph(3), make_ctx(fixtures=fixtures), fixtures),
            {"only": 0},
        )


class TriggerNodeTests(unittest.TestCase):
    @staticmethod
    def _dim(compiled, ctx):
        return compiled.frame(ctx)[0][1]

    def test_threshold_uses_hysteresis(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.3}),
                make_node(2, "trigger.threshold", {"threshold": 0.5, "hysteresis": 0.1}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
        )
        compiled = nodegraph.compile_graph(graph)

        def at(value):
            compiled.set_param(1, "value", value)
            return self._dim(compiled, make_ctx())

        self.assertEqual(at(0.3), 0)
        self.assertEqual(at(0.6), 255)
        self.assertEqual(at(0.45), 255)  # in the hysteresis band, stays high
        self.assertEqual(at(0.39), 0)
        self.assertEqual(at(0.45), 0)    # in the band, stays low
        self.assertEqual(at(0.6), 255)

    def test_every_nth_pulses_on_the_fourth_and_eighth_hit(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.0}),
                make_node(2, "trigger.every_nth", {"n": 4}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        pulses = []
        compiled.set_param(1, "value", 0.0)
        compiled.frame(make_ctx())
        for _hit in range(9):
            compiled.set_param(1, "value", 1.0)
            pulses.append(self._dim(compiled, make_ctx()))
            compiled.set_param(1, "value", 0.0)
            compiled.frame(make_ctx())
        self.assertEqual(pulses, [0, 0, 0, 255, 0, 0, 0, 255, 0])

    def test_counter_counts_and_resets(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.0}),
                make_node(2, "trigger.counter"),
                make_node(3, "input.value", {"value": 0.1}),
                make_node(4, "math.math", {"op": "mul"}),
                make_node(5, "output.light", {"target": "all"}),
                make_node(6, "input.value", {"value": 0.0}),
            ],
            [
                make_link(1, 0, 2, 0),
                make_link(6, 0, 2, 1),
                make_link(2, 0, 4, 0),
                make_link(3, 0, 4, 1),
                make_link(4, 0, 5, 0),
            ],
        )
        compiled = nodegraph.compile_graph(graph)

        def frames(trigger, reset=0.0):
            compiled.set_param(1, "value", trigger)
            compiled.set_param(6, "value", reset)
            return self._dim(compiled, make_ctx())

        frames(0.0)
        self.assertEqual(frames(1.0), 26)   # count 1 * 0.1
        frames(0.0)
        self.assertEqual(frames(1.0), 51)   # count 2
        frames(0.0)
        self.assertEqual(frames(1.0), 77)   # count 3
        frames(0.0)
        self.assertEqual(frames(0.0, 1.0), 0)  # reset on a rising edge
        frames(0.0, 0.0)
        self.assertEqual(frames(1.0), 26)

    def test_timer_is_phase_locked_to_now(self) -> None:
        graph = make_graph(
            [
                make_node(1, "trigger.timer", {"Rate": 2.0}),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.0)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.25)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.5)), 255)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.75)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.0)), 255)

    def test_timer_rate_ten(self) -> None:
        graph = make_graph(
            [
                make_node(1, "trigger.timer", {"Rate": 10.0}),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.0)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.05)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.1)), 255)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.15)), 0)

    def test_timer_widget_can_be_edited_even_when_it_started_as_a_default(self) -> None:
        graph = make_graph(
            [
                make_node(1, "trigger.timer"),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        self.assertEqual(compiled.graph["nodes"][0]["params"]["Rate"], 2.0)
        compiled.set_param(1, "Rate", 5.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.0)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.2)), 255)

    def test_random_is_seeded_and_can_be_per_fixture(self) -> None:
        fixtures = [
            fixture("a", start_addr=1, x=0.2),
            fixture("b", start_addr=10, x=0.8),
        ]

        def run(per_fixture, seed=42):
            graph = make_graph(
                [
                    make_node(1, "input.value", {"value": 0.0}),
                    make_node(2, "trigger.random", {"per_fixture": per_fixture}),
                    make_node(3, "output.light", {"target": "all"}),
                ],
                [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
            )
            compiled = nodegraph.compile_graph(graph)
            compiled.frame(make_ctx(fixtures=fixtures, rng=random.Random(seed)))
            compiled.set_param(1, "value", 1.0)
            ctx = make_ctx(fixtures=fixtures, rng=random.Random(seed))
            # One throwaway frame consumes the seeded first value; compare the
            # next seeded runs instead of a hard-coded random number.
            first = _dims_by_fixture(compiled.frame(ctx), fixtures)
            second_run = nodegraph.compile_graph(graph)
            second_run.frame(make_ctx(fixtures=fixtures, rng=random.Random(seed)))
            second_run.set_param(1, "value", 1.0)
            second = _dims_by_fixture(
                second_run.frame(make_ctx(fixtures=fixtures, rng=random.Random(seed))),
                fixtures,
            )
            return first, second

        first, second = run(per_fixture=False)
        self.assertEqual(first["a"], first["b"])
        self.assertEqual(first, second)
        first, second = run(per_fixture=True)
        self.assertNotEqual(first["a"], first["b"])
        self.assertEqual(first, second)

    def test_drop_detect_pulses_after_a_long_quiet_spell(self) -> None:
        graph = make_graph(
            [
                make_node(1, "trigger.drop"),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        levels = [
            (0.0, 0.6, 0),
            (0.1, 0.1, 0),
            (0.5, 0.1, 0),
            (1.0, 0.1, 0),
            (1.05, 0.1, 0),
            (1.15, 0.1, 0),
            (1.2, 0.6, 255),
            (1.25, 0.6, 0),
        ]
        for now, bass, expected in levels:
            with self.subTest(now=now):
                self.assertEqual(
                    self._dim(compiled, make_ctx(now=now, bass=bass)),
                    expected,
                )

    def test_drop_detect_needs_the_full_quiet_time(self) -> None:
        graph = make_graph(
            [
                make_node(1, "trigger.drop"),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        for now, bass in ((0.0, 0.6), (0.1, 0.1), (0.5, 0.1), (0.6, 0.6)):
            self.assertEqual(self._dim(compiled, make_ctx(now=now, bass=bass)), 0)


class ShapeNodeTests(unittest.TestCase):
    @staticmethod
    def _dim(compiled, ctx):
        return compiled.frame(ctx)[0][1]

    def _flash_graph(self, params):
        return make_graph(
            [
                make_node(1, "input.value", {"value": 0.0}),
                make_node(2, "shape.flash", params),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
        )

    def test_flash_peak_linear_decay(self) -> None:
        compiled = nodegraph.compile_graph(
            self._flash_graph({"peak": 1.0, "decay": 0.5, "curve": "linear"})
        )
        self.assertEqual(self._dim(compiled, make_ctx(now=1.0)), 0)
        compiled.set_param(1, "value", 1.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.0)), 255)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.25)), 128)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.5)), 0)

    def test_flash_exponential_decay(self) -> None:
        compiled = nodegraph.compile_graph(
            self._flash_graph({"peak": 1.0, "decay": 0.5, "curve": "exp"})
        )
        compiled.frame(make_ctx(now=1.0))
        compiled.set_param(1, "value", 1.0)
        compiled.frame(make_ctx(now=1.0))
        self.assertEqual(self._dim(compiled, make_ctx(now=1.25)), 155)

    def test_flash_ignores_triggers_faster_than_the_guard(self) -> None:
        compiled = nodegraph.compile_graph(
            self._flash_graph({"peak": 1.0, "decay": 0.5, "curve": "linear"})
        )
        compiled.frame(make_ctx(now=1.0))
        compiled.set_param(1, "value", 1.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.0)), 255)
        # At most 3 per second: a trigger at 1.2 s is too soon.
        compiled.set_param(1, "value", 0.0)
        compiled.frame(make_ctx(now=1.1))
        compiled.set_param(1, "value", 1.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.2)), 153)
        compiled.set_param(1, "value", 0.0)
        compiled.frame(make_ctx(now=1.3))
        compiled.set_param(1, "value", 1.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.34)), 255)

    def test_strobe_wave_duty_and_restart(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.0}),
                make_node(2, "shape.strobe", {"Rate": 2.0, "duty": 0.5}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.0)), 0)
        compiled.set_param(1, "value", 1.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.0)), 255)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.1)), 255)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.25)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.4)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.5)), 255)
        compiled.set_param(1, "value", 0.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.2)), 0)
        compiled.set_param(1, "value", 1.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=2.0)), 255)

    def test_strobe_rate_is_clamped_to_the_flash_limit(self) -> None:
        def run(limit):
            graph = make_graph(
                [
                    make_node(1, "input.value", {"value": 0.0}),
                    make_node(2, "shape.strobe", {"Rate": 10.0, "duty": 0.5}),
                    make_node(3, "output.light", {"target": "all"}),
                ],
                [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
            )
            compiled = nodegraph.compile_graph(graph)
            compiled.frame(make_ctx(now=1.0, max_flash_hz=limit))
            compiled.set_param(1, "value", 1.0)
            compiled.frame(make_ctx(now=1.0, max_flash_hz=limit))
            return compiled.frame(make_ctx(now=1.3, max_flash_hz=limit))[0][1]

        self.assertEqual(run(3.0), 0)     # 10 Hz clamped to 3 Hz, frac 0.9
        self.assertEqual(run(None), 255)  # 10 Hz unclamped, frac 0.0

    def test_wave_shapes(self) -> None:
        def wave_dim(shape, phase):
            graph = make_graph(
                [
                    make_node(1, "input.value", {"value": phase}),
                    make_node(2, "shape.wave", {"shape": shape}),
                    make_node(3, "output.light", {"target": "all"}),
                ],
                [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
            )
            return self._dim(nodegraph.compile_graph(graph), make_ctx())

        self.assertEqual(
            [wave_dim("sine", p) for p in (0.0, 0.25, 0.5, 0.75)],
            [128, 255, 128, 0],
        )
        self.assertEqual(
            [wave_dim("triangle", p) for p in (0.0, 0.25, 0.5, 0.75)],
            [0, 128, 255, 128],
        )
        self.assertEqual(
            [wave_dim("saw", p) for p in (0.0, 0.25, 0.5, 0.75)],
            [0, 64, 128, 191],
        )
        self.assertEqual(
            [wave_dim("square", p) for p in (0.0, 0.25, 0.5, 0.75)],
            [255, 255, 0, 0],
        )

    def test_smooth_attack_and_release(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 1.0}),
                make_node(2, "shape.smooth", {"attack": 0.5, "release": 0.5}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.0, dt=0.0)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.1, dt=0.1)), 51)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.2, dt=0.1)), 102)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.3, dt=0.1)), 153)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.4, dt=0.1)), 204)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.5, dt=0.1)), 255)
        compiled.set_param(1, "value", 0.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.6, dt=0.1)), 204)
        self.assertEqual(self._dim(compiled, make_ctx(now=0.7, dt=0.1)), 153)


class ColorPhaseTwoTests(unittest.TestCase):
    @staticmethod
    def _colors(compiled, ctx):
        return compiled.frame(ctx)[1:4]

    def test_combine_hsv_wraps_hue(self) -> None:
        def hsv_bytes(h, s=1.0, v=1.0):
            graph = make_graph(
                [
                    make_node(1, "input.value", {"value": h}),
                    make_node(2, "input.value", {"value": s}),
                    make_node(3, "input.value", {"value": v}),
                    make_node(4, "color.combine_hsv"),
                    make_node(5, "output.light", {"target": "all"}),
                ],
                [
                    make_link(1, 0, 4, 0),
                    make_link(2, 0, 4, 1),
                    make_link(3, 0, 4, 2),
                    make_link(4, 0, 5, 1),
                ],
            )
            return self._colors(nodegraph.compile_graph(graph), make_ctx())

        self.assertEqual(hsv_bytes(0.5), [(2, 0), (3, 255), (4, 255)])
        self.assertEqual(hsv_bytes(1.0), [(2, 255), (3, 0), (4, 0)])
        self.assertEqual(hsv_bytes(-0.5), [(2, 0), (3, 255), (4, 255)])

    def test_combine_and_separate_rgb(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.value", {"value": 0.5}),
                make_node(2, "input.value", {"value": 0.25}),
                make_node(3, "input.value", {"value": 0.75}),
                make_node(4, "color.combine_rgb"),
                make_node(5, "output.light", {"target": "all"}),
            ],
            [
                make_link(1, 0, 4, 0),
                make_link(2, 0, 4, 1),
                make_link(3, 0, 4, 2),
                make_link(4, 0, 5, 1),
            ],
        )
        self.assertEqual(
            self._colors(nodegraph.compile_graph(graph), make_ctx()),
            [(2, 128), (3, 64), (4, 191)],
        )

        for slot, expected in ((0, 255), (1, 64), (2, 191)):
            separate = make_graph(
                [
                    make_node(1, "input.color", {"color": [1.0, 0.25, 0.75]}),
                    make_node(2, "color.separate_rgb"),
                    make_node(3, "output.light", {"target": "all"}),
                ],
                [
                    make_link(1, 0, 2, 0),
                    make_link(2, slot, 3, 0),
                ],
            )
            self.assertEqual(
                nodegraph.compile_graph(separate).frame(make_ctx())[0][1],
                expected,
            )

    def test_hue_shift(self) -> None:
        def shifted(color, shift):
            graph = make_graph(
                [
                    make_node(1, "input.color", {"color": color}),
                    make_node(2, "input.value", {"value": shift}),
                    make_node(3, "color.hue_shift"),
                    make_node(4, "output.light", {"target": "all"}),
                ],
                [
                    make_link(1, 0, 3, 0),
                    make_link(2, 0, 3, 1),
                    make_link(3, 0, 4, 1),
                ],
            )
            return self._colors(nodegraph.compile_graph(graph), make_ctx())

        self.assertEqual(shifted([1.0, 0.0, 0.0], 0.5), [(2, 0), (3, 255), (4, 255)])
        self.assertEqual(
            shifted([1.0, 0.0, 0.0], -1 / 6),
            [(2, 255), (3, 0), (4, 255)],
        )
        self.assertEqual(shifted([0.5, 0.5, 0.5], 0.5), [(2, 128), (3, 128), (4, 128)])


class ButtonNodeTests(unittest.TestCase):
    @staticmethod
    def _button_graph(mode):
        return make_graph(
            [
                make_node(1, "input.button", {"mode": mode}),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0)],
        )

    def test_hold_mode_is_a_level(self) -> None:
        compiled = nodegraph.compile_graph(self._button_graph("hold"))
        self.assertEqual(compiled.frame(make_ctx(buttons={1: True}))[0][1], 255)
        self.assertEqual(compiled.frame(make_ctx(buttons={1: False}))[0][1], 0)

    def test_toggle_mode_flips_on_press(self) -> None:
        compiled = nodegraph.compile_graph(self._button_graph("toggle"))
        self.assertEqual(compiled.frame(make_ctx(buttons={1: True}))[0][1], 255)
        self.assertEqual(compiled.frame(make_ctx(buttons={1: False}))[0][1], 255)
        self.assertEqual(compiled.frame(make_ctx(buttons={1: True}))[0][1], 0)
        self.assertEqual(compiled.frame(make_ctx(buttons={1: False}))[0][1], 0)


class BeatHitAndResumeTests(unittest.TestCase):
    @staticmethod
    def _dim(compiled, ctx):
        return compiled.frame(ctx)[0][1]

    def test_beat_hit_pulses_once_per_increase(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.audio"),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 5, 2, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        self.assertEqual(self._dim(compiled, make_ctx(beat_count=0)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(beat_count=0)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(beat_count=1)), 255)
        self.assertEqual(self._dim(compiled, make_ctx(beat_count=1)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(beat_count=3)), 255)
        self.assertEqual(self._dim(compiled, make_ctx(beat_count=3)), 0)

    def test_resumed_refreshes_beat_count_without_a_false_hit(self) -> None:
        graph = make_graph(
            [
                make_node(1, "input.audio"),
                make_node(2, "output.light", {"target": "all"}),
            ],
            [make_link(1, 5, 2, 0)],
        )
        compiled = nodegraph.compile_graph(graph)
        self.assertEqual(self._dim(compiled, make_ctx(beat_count=5, resumed=True)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(beat_count=5)), 0)
        self.assertEqual(self._dim(compiled, make_ctx(beat_count=6)), 255)

    def test_resumed_does_not_fire_every_nth_counter_or_flash(self) -> None:
        nth = make_graph(
            [
                make_node(1, "input.value", {"value": 1.0}),
                make_node(2, "trigger.every_nth", {"n": 2}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
        )
        compiled = nodegraph.compile_graph(nth)
        self.assertEqual(self._dim(compiled, make_ctx(resumed=True)), 0)
        compiled.set_param(1, "value", 0.0)
        compiled.frame(make_ctx())
        compiled.set_param(1, "value", 1.0)
        self.assertEqual(self._dim(compiled, make_ctx()), 0)  # first counted edge

        counter = make_graph(
            [
                make_node(1, "input.value", {"value": 1.0}),
                make_node(2, "trigger.counter"),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
        )
        compiled = nodegraph.compile_graph(counter)
        self.assertEqual(self._dim(compiled, make_ctx(resumed=True)), 0)
        compiled.set_param(1, "value", 0.0)
        compiled.frame(make_ctx())
        compiled.set_param(1, "value", 1.0)
        self.assertEqual(self._dim(compiled, make_ctx()), 255)  # count 1

        flash = make_graph(
            [
                make_node(1, "input.value", {"value": 1.0}),
                make_node(2, "shape.flash", {"peak": 1.0, "decay": 0.5}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 2, 0), make_link(2, 0, 3, 0)],
        )
        compiled = nodegraph.compile_graph(flash)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.0, resumed=True)), 0)
        compiled.set_param(1, "value", 0.0)
        compiled.frame(make_ctx(now=1.1))
        compiled.set_param(1, "value", 1.0)
        self.assertEqual(self._dim(compiled, make_ctx(now=1.2)), 255)


class RecipeTests(unittest.TestCase):
    """Section 11 recipes as behaviour tests."""

    @staticmethod
    def _starter():
        return [
            make_node(1, "input.current_look"),
            make_node(2, "output.light", {"target": "all"}),
        ]

    @staticmethod
    def _starter_links():
        return [make_link(1, i, 2, i) for i in range(5)]

    @staticmethod
    def _look(dimmer=0.2):
        return (dimmer, 1.0, 1.0, 1.0, 0.0, 0.5, 0.5)

    def _channels(self, graph, ctx):
        return dict(nodegraph.compile_graph(graph).frame(ctx))

    def test_recipe_one_beat_flash_on_washes(self) -> None:
        nodes = self._starter() + [
            make_node(10, "input.audio"),
            make_node(11, "shape.flash", {"peak": 1.0, "decay": 0.15, "curve": "linear"}),
            make_node(12, "math.math", {"op": "max"}),
            make_node(13, "output.light", {"target": "washes"}),
        ]
        links = self._starter_links() + [
            make_link(10, 5, 11, 0),
            make_link(1, 0, 12, 0),
            make_link(11, 0, 12, 1),
            make_link(12, 0, 13, 0),
        ]
        graph = make_graph(nodes, links)
        fixtures = [
            fixture("wash", start_addr=1, mode="DRGBW", x=0.5),
            fixture("head", start_addr=10, mode="MOVING", x=0.5),
        ]
        compiled = nodegraph.compile_graph(graph)
        look = self._look()
        first = dict(compiled.frame(make_ctx(fixtures=fixtures, now=0.0, look_values=look)))
        self.assertEqual(first[1], 51)
        self.assertEqual(first[12], 51)
        beat = dict(compiled.frame(make_ctx(
            fixtures=fixtures, now=0.02, dt=0.02, beat_count=1, look_values=look,
        )))
        self.assertEqual(beat[1], 255)
        self.assertEqual(beat[12], 51)  # heads are not washed
        tail = dict(compiled.frame(make_ctx(
            fixtures=fixtures, now=0.17, dt=0.02, beat_count=1, look_values=look,
        )))
        self.assertEqual(tail[1], 51)

    def test_recipe_two_strobe_while_held(self) -> None:
        nodes = self._starter() + [
            make_node(10, "input.button", {"mode": "hold"}),
            make_node(11, "shape.strobe", {"Rate": 4.0, "duty": 0.5}),
            make_node(12, "math.math", {"op": "max"}),
            make_node(13, "output.light", {"target": "all"}),
        ]
        links = self._starter_links() + [
            make_link(10, 0, 11, 0),
            make_link(1, 0, 12, 0),
            make_link(11, 0, 12, 1),
            make_link(12, 0, 13, 0),
        ]
        graph = make_graph(nodes, links)
        compiled = nodegraph.compile_graph(graph)
        look = self._look()

        def dim(now, down):
            ctx = make_ctx(now=now, look_values=look, buttons={10: down})
            return compiled.frame(ctx)[0][1]

        self.assertEqual(dim(1.0, True), 255)   # phase restarts on enable
        self.assertEqual(dim(1.1, True), 255)
        self.assertEqual(dim(1.2, True), 51)    # clamped to 3 Hz, low half
        self.assertEqual(dim(1.3, False), 51)   # disabled: base look only

    def test_recipe_three_ping_pong(self) -> None:
        nodes = self._starter() + [
            make_node(10, "input.time"),
            make_node(11, "input.value", {"value": 0.5}),
            make_node(12, "math.math", {"op": "mul"}),
            make_node(13, "input.fixture"),
            make_node(14, "input.value", {"value": 0.5}),
            make_node(15, "math.math", {"op": "mul"}),
            make_node(16, "math.math", {"op": "add"}),
            make_node(17, "shape.wave", {"shape": "sine"}),
            make_node(18, "output.light", {"target": "all"}),
        ]
        links = self._starter_links() + [
            make_link(10, 0, 12, 0),
            make_link(11, 0, 12, 1),
            make_link(13, 4, 15, 0),
            make_link(14, 0, 15, 1),
            make_link(12, 0, 16, 0),
            make_link(15, 0, 16, 1),
            make_link(16, 0, 17, 0),
            make_link(17, 0, 18, 0),
        ]
        graph = make_graph(nodes, links)
        fixtures = [
            fixture("a", start_addr=1, x=0.3),
            fixture("b", start_addr=10, x=0.7),
        ]
        look = self._look()
        compiled = nodegraph.compile_graph(graph)
        first = dict(compiled.frame(make_ctx(
            fixtures=fixtures, now=0.0, look_values=look,
        )))
        self.assertEqual(first[1], 128)   # sine at 0 and 0.5 are both 0.5
        self.assertEqual(first[10], 128)
        swapped = dict(compiled.frame(make_ctx(
            fixtures=fixtures, now=0.5, look_values=look,
        )))
        self.assertEqual(swapped[1], 0)    # even fixture at sine 0.75
        self.assertEqual(swapped[10], 255)  # odd fixture at sine 0.25
        back = dict(compiled.frame(make_ctx(
            fixtures=fixtures, now=1.5, look_values=look,
        )))
        self.assertEqual(back[1], 255)
        self.assertEqual(back[10], 0)

    def test_recipe_four_chase(self) -> None:
        nodes = self._starter() + [
            make_node(10, "input.time"),
            make_node(11, "input.value", {"value": 0.8}),
            make_node(12, "math.math", {"op": "mul"}),
            make_node(13, "input.fixture"),
            make_node(14, "math.math", {"op": "sub"}),
            make_node(15, "shape.wave", {"shape": "triangle"}),
            make_node(16, "output.light", {"target": "all"}),
        ]
        links = self._starter_links() + [
            make_link(10, 0, 12, 0),
            make_link(11, 0, 12, 1),
            make_link(12, 0, 14, 0),
            make_link(13, 3, 14, 1),
            make_link(14, 0, 15, 0),
            make_link(15, 0, 16, 0),
        ]
        graph = make_graph(nodes, links)
        fixtures = [
            fixture("a", start_addr=1, x=0.25),
            fixture("b", start_addr=10, x=0.5),
            fixture("c", start_addr=20, x=0.75),
        ]
        look = self._look()
        compiled = nodegraph.compile_graph(graph)
        first = dict(compiled.frame(make_ctx(
            fixtures=fixtures, now=0.0, look_values=look,
        )))
        self.assertEqual((first[1], first[10], first[20]), (0, 255, 0))
        later = dict(compiled.frame(make_ctx(
            fixtures=fixtures, now=1.0, look_values=look,
        )))
        self.assertEqual((later[1], later[10], later[20]), (102, 153, 102))

    def test_recipe_five_drop_burst(self) -> None:
        nodes = self._starter() + [
            make_node(10, "trigger.drop"),
            make_node(11, "shape.flash", {"peak": 1.0, "decay": 0.4, "curve": "linear"}),
            make_node(12, "math.math", {"op": "max"}),
            make_node(13, "output.light", {"target": "all"}),
        ]
        links = self._starter_links() + [
            make_link(10, 0, 11, 0),
            make_link(1, 0, 12, 0),
            make_link(11, 0, 12, 1),
            make_link(12, 0, 13, 0),
        ]
        graph = make_graph(nodes, links)
        compiled = nodegraph.compile_graph(graph)
        look = self._look()

        def dim(now, bass):
            return compiled.frame(make_ctx(now=now, bass=bass, look_values=look))[0][1]

        self.assertEqual(dim(0.0, 0.6), 51)
        self.assertEqual(dim(0.1, 0.1), 51)
        self.assertEqual(dim(1.15, 0.1), 51)
        self.assertEqual(dim(1.2, 0.6), 255)
        self.assertEqual(dim(1.4, 0.6), 128)
        self.assertEqual(dim(1.6, 0.6), 51)

    def test_recipe_six_sparkle_is_tamed_by_the_flash_limit(self) -> None:
        nodes = self._starter() + [
            make_node(10, "trigger.timer", {"Rate": 8.0}),
            make_node(11, "trigger.random", {"per_fixture": True}),
            make_node(12, "trigger.threshold", {"threshold": 0.8, "hysteresis": 0.0}),
            make_node(13, "shape.flash", {"peak": 1.0, "decay": 0.08, "curve": "linear"}),
            make_node(14, "output.light", {"target": "all"}),
        ]
        links = self._starter_links() + [
            make_link(10, 0, 11, 0),
            make_link(11, 0, 12, 0),
            make_link(12, 0, 13, 0),
            make_link(13, 0, 14, 0),
        ]
        graph = make_graph(nodes, links)
        fixtures = [
            fixture("a", start_addr=1, x=0.2),
            fixture("b", start_addr=10, x=0.8),
        ]
        compiled = nodegraph.compile_graph(graph)
        guard = nodegraph.FlashGuard(3.0)
        look = self._look()
        rng = random.Random(7)
        values = []
        bright = 0
        for frame_index in range(120):
            ctx = make_ctx(
                fixtures=fixtures,
                now=frame_index / 60.0,
                dt=1 / 60.0,
                look_values=look,
                rng=rng,
            )
            ctx.flash_guard = guard
            channels = dict(compiled.frame(ctx))
            values.extend((channels[1], channels[10]))
            bright += sum(1 for value in (channels[1], channels[10]) if value > 51)
        self.assertTrue(bright > 0)
        self.assertTrue(all(0 <= value <= 255 for value in values))

    def test_recipe_seven_colour_step(self) -> None:
        nodes = self._starter() + [
            make_node(10, "input.audio"),
            make_node(11, "trigger.every_nth", {"n": 4}),
            make_node(12, "trigger.counter"),
            make_node(13, "math.math", {"op": "mod"}),
            make_node(14, "math.math", {"op": "div"}),
            make_node(15, "color.ramp", nodegraph.RAMP_PRESETS["Rainbow"]),
            make_node(16, "output.light", {"target": "all"}),
            make_node(17, "input.value", {"value": 6.0}),
            make_node(18, "input.value", {"value": 6.0}),
        ]
        links = self._starter_links() + [
            make_link(10, 5, 11, 0),
            make_link(11, 0, 12, 0),
            make_link(12, 0, 13, 0),
            make_link(17, 0, 13, 1),
            make_link(13, 0, 14, 0),
            make_link(18, 0, 14, 1),
            make_link(14, 0, 15, 0),
            make_link(15, 0, 16, 1),
        ]
        graph = make_graph(nodes, links)
        compiled = nodegraph.compile_graph(graph)
        look = self._look(0.5)

        def colour(beat_count):
            # A second frame with the same count clears Beat Hit for the next
            # rising edge, like the 45 Hz DMX loop does.
            compiled.frame(make_ctx(beat_count=beat_count, look_values=look))
            channels = dict(compiled.frame(make_ctx(beat_count=beat_count, look_values=look)))
            return (channels[2], channels[3], channels[4])

        self.assertEqual(colour(0), (255, 0, 0))
        results = {beat: colour(beat) for beat in range(1, 9)}
        self.assertEqual(results[3], (255, 0, 0))
        self.assertEqual(results[4], (255, 255, 0))
        self.assertEqual(results[7], (255, 255, 0))
        self.assertEqual(results[8], (0, 255, 0))

    def test_recipe_eight_rainbow_across_the_rig(self) -> None:
        nodes = self._starter() + [
            make_node(10, "input.fixture"),
            make_node(11, "color.ramp", nodegraph.RAMP_PRESETS["Rainbow"]),
            make_node(12, "output.light", {"target": "all"}),
        ]
        links = self._starter_links() + [
            make_link(10, 2, 11, 0),
            make_link(11, 0, 12, 1),
        ]
        graph = make_graph(nodes, links)
        fixtures = [
            fixture("a", start_addr=1, x=0.0),
            fixture("b", start_addr=10, x=0.5),
            fixture("c", start_addr=20, x=1.0),
        ]
        channels = dict(nodegraph.compile_graph(graph).frame(make_ctx(
            fixtures=fixtures, look_values=self._look(0.5),
        )))
        self.assertEqual((channels[2], channels[3], channels[4]), (255, 0, 0))
        self.assertEqual((channels[11], channels[12], channels[13]), (0, 255, 255))
        self.assertEqual((channels[21], channels[22], channels[23]), (255, 0, 0))


class ExpressionParserTests(unittest.TestCase):
    def _eval(self, text, value=0.0, var="x"):
        return nodegraph.eval_expression(nodegraph.parse_expression(text, var), value)

    def test_accepts_the_examples(self) -> None:
        self.assertEqual(self._eval("5"), 5.0)
        self.assertEqual(self._eval("2+3"), 5.0)
        self.assertEqual(self._eval("2.0"), 2.0)
        self.assertEqual(self._eval("2*3+4"), 10.0)
        self.assertEqual(self._eval("2*(3+4)"), 14.0)
        self.assertEqual(self._eval("x%2==1", 3), 1.0)
        self.assertEqual(self._eval("x%2==1", 4), 0.0)
        self.assertEqual(self._eval("x%2==1 and x<=16", 15), 1.0)
        self.assertEqual(self._eval("x%2==1 and x<=16", 17), 0.0)
        self.assertEqual(self._eval("x-5", 6), 1.0)
        self.assertEqual(self._eval("x-5", 5), 0.0)
        self.assertEqual(self._eval("u==2", 2, var="u"), 1.0)
        self.assertEqual(self._eval("u==2", 1, var="u"), 0.0)

    def test_boolean_unary_and_functions(self) -> None:
        self.assertEqual(self._eval("not 0"), 1.0)
        self.assertEqual(self._eval("not 3"), 0.0)
        self.assertEqual(self._eval("!0"), 1.0)
        self.assertEqual(self._eval("0 or 2"), 1.0)
        self.assertEqual(self._eval("0 && 2"), 0.0)
        self.assertEqual(self._eval("abs(-3)"), 3.0)
        self.assertEqual(self._eval("min(4,2,7)"), 2.0)
        self.assertEqual(self._eval("max(4,2)"), 4.0)

    def test_comparisons(self) -> None:
        self.assertEqual(self._eval("3<4"), 1.0)
        self.assertEqual(self._eval("4<=4"), 1.0)
        self.assertEqual(self._eval("4>3"), 1.0)
        self.assertEqual(self._eval("4>=5"), 0.0)
        self.assertEqual(self._eval("4==4"), 1.0)
        self.assertEqual(self._eval("4!=4"), 0.0)

    def test_division_by_zero_and_non_finite_become_zero(self) -> None:
        for text in ("1/0", "1//0", "1%0", "x/0", "x%0"):
            with self.subTest(text=text):
                self.assertEqual(self._eval(text, 2), 0.0)
        self.assertEqual(self._eval("x*10", 1e308), 0.0)

    def test_rejects_the_examples(self) -> None:
        cases = {
            "abc": "unknown name 'abc'",
            "y": "unknown name 'y'",
            "x%2=1": "use == to compare",
            "x^2": "use * to multiply",
            "x**2": "use * to multiply",
            "1+": "unexpected end of expression",
            "(1": "expected ')'",
        }
        for text, message in cases.items():
            with self.subTest(text=text):
                with self.assertRaises(nodegraph.ExprError) as caught:
                    nodegraph.parse_expression(text, "x")
                self.assertIn(message, str(caught.exception))
                self.assertGreaterEqual(caught.exception.position, 1)

    def test_limits(self) -> None:
        with self.assertRaises(nodegraph.ExprError):
            nodegraph.parse_expression("1" * 121, "x")
        with self.assertRaises(nodegraph.ExprError):
            nodegraph.parse_expression("(" * 25 + "1" + ")" * 25, "x")
        with self.assertRaises(nodegraph.ExprError):
            nodegraph.parse_expression("x" + "é", "x")
        with self.assertRaises(nodegraph.ExprError):
            nodegraph.parse_expression(("1+" * 100) + "1", "x")
        with self.assertRaises(nodegraph.ExprError):
            nodegraph.parse_expression("1000000001", "x")
        nodegraph.parse_expression("(" * 24 + "1" + ")" * 24, "x")
        nodegraph.parse_expression("1000000000", "x")

    def test_expression_uses_var(self) -> None:
        self.assertFalse(nodegraph.expression_uses_var(nodegraph.parse_expression("2+3", "x")))
        self.assertTrue(nodegraph.expression_uses_var(nodegraph.parse_expression("x-5", "x")))
        self.assertTrue(nodegraph.expression_uses_var(nodegraph.parse_expression("not x", "x")))
        self.assertTrue(nodegraph.expression_uses_var(nodegraph.parse_expression("min(x,1)", "x")))

    def test_no_eval_scan(self) -> None:
        banned = {"eval", "exec", "compile", "__import__"}
        for name in ("nodegraph.py", "app.py"):
            tree = ast.parse((Path(__file__).resolve().parent / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, banned, name)
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name, {"ast", "importlib"}, name)
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn(node.module, {"ast", "importlib"}, name)


class SelectionTests(unittest.TestCase):
    def test_odd_channels(self) -> None:
        channels = nodegraph.select_channels("1", "x%2==1", 1, 512)
        self.assertEqual(channels, tuple(range(1, 512, 2)))
        self.assertEqual(len(channels), 256)
        self.assertEqual(channels[-1], 511)

    def test_plain_numbers(self) -> None:
        self.assertEqual(nodegraph.select_channels("1", "5", 1, 512), (5,))
        self.assertEqual(nodegraph.select_channels("1", "2+3", 1, 512), (5,))
        self.assertEqual(nodegraph.select_channels("1", "2.0", 1, 512), (2,))
        self.assertEqual(nodegraph.select_channels("1", "x", 1, 3), (1, 2, 3))
        self.assertEqual(nodegraph.select_channels("1", "5", 6, 20), ())
        for text in ("0", "513", "1/0"):
            with self.subTest(text=text):
                with self.assertRaises(nodegraph.ExprError) as caught:
                    nodegraph.select_channels("1", text, 1, 512)
                self.assertIn("must be a whole number 1 to 512", str(caught.exception))
        self.assertEqual(nodegraph.select_channels("1", "x%0", 1, 512), ())

    def test_channel_expression_can_limit_itself(self) -> None:
        self.assertEqual(
            nodegraph.select_channels("1", "x%2==1 and x<=16", 1, 512),
            (1, 3, 5, 7, 9, 11, 13, 15),
        )
        self.assertEqual(len(nodegraph.select_channels("1", "x-5", 1, 512)), 511)
        self.assertNotIn(5, nodegraph.select_channels("1", "x-5", 1, 512))

    def test_universe_expressions(self) -> None:
        self.assertEqual(
            nodegraph.select_channels("u==2", "x<=16", 1, 512),
            tuple(range(513, 529)),
        )
        self.assertEqual(nodegraph.select_channels("u==2 and u==3", "x", 1, 512), ())

    def test_limits_are_clamped_and_swapped(self) -> None:
        self.assertEqual(nodegraph.select_channels("1", "x", 10, 12), (10, 11, 12))
        self.assertEqual(nodegraph.select_channels("1", "x", 12, 10), (10, 11, 12))
        self.assertEqual(len(nodegraph.select_channels("1", "x", 0, 513)), 512)

    def test_preview_summary(self) -> None:
        result = nodegraph.preview_selection("1", "x%2==1", 1, 512)
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 256)
        self.assertEqual(result["summary"], "U1: 256 ch (1,3,5,7,9,11,13,15...)")
        self.assertEqual(result["errors"], {"universe": None, "channel": None})

    def test_preview_errors_and_empty_selection(self) -> None:
        result = nodegraph.preview_selection("1", "x%2=1", 1, 512)
        self.assertFalse(result["ok"])
        self.assertEqual(result["count"], 0)
        self.assertIn("use == to compare", result["errors"]["channel"])
        self.assertIsNone(result["errors"]["universe"])
        empty = nodegraph.preview_selection("1", "x>512", 1, 512)
        self.assertTrue(empty["ok"])
        self.assertEqual(empty["count"], 0)
        self.assertEqual(empty["summary"], "U1: 0 ch ()")

    def test_preview_lists_three_universes_then_more(self) -> None:
        result = nodegraph.preview_selection("u<=5", "x<=10", 1, 512)
        self.assertEqual(result["count"], 40)
        self.assertIn("U1: 10 ch", result["summary"])
        self.assertIn("U3: 10 ch", result["summary"])
        self.assertNotIn("U4:", result["summary"])
        self.assertIn("+1 more", result["summary"])


def dmx_graph(
    *,
    value=1.0,
    universe="1",
    channel="1",
    limit_from=1,
    limit_to=512,
    dmx_id=3,
    selector_id=2,
):
    nodes = [
        make_node(1, "input.value", {"value": value}),
        make_node(selector_id, "dmx.select", {
            "universe": universe,
            "channel": channel,
            "limit_from": limit_from,
            "limit_to": limit_to,
        }),
        make_node(dmx_id, "output.dmx"),
    ]
    links = [
        make_link(1, 0, dmx_id, 0),
        make_link(selector_id, 0, dmx_id, 1),
    ]
    return make_graph(nodes, links)


class DmxCatalogAndCompileTests(unittest.TestCase):
    def test_catalog_describes_the_new_nodes(self) -> None:
        selector = _catalog_entry("dmx.select")
        self.assertEqual(selector["title"], "DMX Channel Selector")
        self.assertEqual(selector["category"], "DMX")
        self.assertEqual(selector["inputs"], [])
        self.assertEqual(selector["outputs"][0]["key"], "Target")
        self.assertEqual(selector["outputs"][0]["type"], "dmx")
        params = {item["key"]: item for item in selector["params"]}
        self.assertEqual(params["universe"]["kind"], "expr")
        self.assertEqual(params["universe"]["var"], "u")
        self.assertEqual(params["channel"]["kind"], "expr")
        self.assertEqual(params["channel"]["var"], "x")
        self.assertEqual((params["limit_from"]["default"], params["limit_from"]["min"], params["limit_from"]["max"]), (1, 1, 512))
        self.assertEqual((params["limit_to"]["default"], params["limit_to"]["min"], params["limit_to"]["max"]), (512, 1, 512))

        output = _catalog_entry("output.dmx")
        self.assertEqual(output["title"], "DMX Output")
        self.assertEqual(output["category"], "Output")
        self.assertEqual([(item["key"], item["type"]) for item in output["inputs"]], [
            ("Data", "float"), ("Target", "dmx"),
        ])
        self.assertTrue(output["inputs"][0]["widget"])
        self.assertEqual(output["inputs"][0]["default"], 0.0)
        self.assertFalse(output["inputs"][1]["widget"])

    def test_compiles_and_writes_raw_bytes(self) -> None:
        compiled = nodegraph.compile_graph(dmx_graph(value=0.5))
        channels = compiled.frame(make_ctx(fixtures=[]))
        self.assertEqual(channels, [(1, 128)])

    def test_unlinked_target_writes_nothing(self) -> None:
        graph = make_graph(
            [make_node(1, "input.value", {"value": 1.0}), make_node(2, "output.dmx")],
            [make_link(1, 0, 2, 0)],
        )
        self.assertEqual(nodegraph.compile_graph(graph).frame(make_ctx(fixtures=[])), [])

    def test_fixture_dependent_data_is_rejected(self) -> None:
        graphs = []
        graphs.append(make_graph(
            [make_node(1, "input.current_look"), make_node(2, "dmx.select"), make_node(3, "output.dmx")],
            [make_link(1, 0, 3, 0), make_link(2, 0, 3, 1)],
        ))
        graphs.append(make_graph(
            [
                make_node(1, "input.current_look"),
                make_node(2, "input.value", {"value": 1.0}),
                make_node(3, "math.math", {"op": "add", "clamp": False}),
                make_node(4, "dmx.select"),
                make_node(5, "output.dmx"),
            ],
            [
                make_link(1, 0, 3, 0), make_link(2, 0, 3, 1),
                make_link(3, 0, 5, 0), make_link(4, 0, 5, 1),
            ],
        ))
        graphs.append(make_graph(
            [make_node(1, "input.fixture"), make_node(2, "dmx.select"), make_node(3, "output.dmx")],
            [make_link(1, 0, 3, 0), make_link(2, 0, 3, 1)],
        ))
        graphs.append(make_graph(
            [
                make_node(1, "trigger.random", {"per_fixture": True}),
                make_node(2, "dmx.select"),
                make_node(3, "output.dmx"),
            ],
            [make_link(1, 0, 3, 0), make_link(2, 0, 3, 1)],
        ))
        for graph in graphs:
            with self.assertRaises(nodegraph.GraphError) as caught:
                nodegraph.compile_graph(graph)
            self.assertEqual(
                str(caught.exception),
                "DMX Output 'Data' cannot depend on per-fixture nodes "
                "(Current Look, Fixture...). Use Audio, Value, Math or Trigger nodes.",
            )

    def test_dmx_links_only_connect_to_dmx(self) -> None:
        to_light = make_graph(
            [
                make_node(1, "dmx.select"),
                make_node(2, "input.value", {"value": 1.0}),
                make_node(3, "output.light", {"target": "all"}),
            ],
            [make_link(1, 0, 3, 0), make_link(2, 0, 3, 1)],
        )
        from_float = make_graph(
            [make_node(1, "input.value", {"value": 1.0}), make_node(2, "output.dmx")],
            [make_link(1, 0, 2, 1)],
        )
        for graph in (to_light, from_float):
            with self.assertRaises(nodegraph.GraphError) as caught:
                nodegraph.compile_graph(graph)
            self.assertIn("DMX Target", str(caught.exception))

    def test_invalid_expression_names_node_and_field(self) -> None:
        graph = dmx_graph(channel="x%2=1")
        with self.assertRaises(nodegraph.GraphError) as caught:
            nodegraph.compile_graph(graph)
        message = str(caught.exception)
        self.assertIn("node 2", message)
        self.assertIn("field 'channel'", message)
        self.assertIn("use == to compare", message)

    def test_max_dmx_outputs(self) -> None:
        nodes = [make_node(i, "output.dmx") for i in range(1, 10)]
        with self.assertRaises(nodegraph.GraphError) as caught:
            nodegraph.compile_graph(make_graph(nodes, []))
        self.assertIn("DMX Output", str(caught.exception))

    def test_set_param_swaps_selection_and_keeps_last_good_value(self) -> None:
        compiled = nodegraph.compile_graph(dmx_graph(channel="x%2==1"))
        self.assertEqual(compiled.frame(make_ctx(fixtures=[])), [
            (channel, 255) for channel in range(1, 512, 2)
        ])
        compiled.set_param(2, "channel", "x%2==0")
        self.assertEqual(compiled.frame(make_ctx(fixtures=[])), [
            (channel, 255) for channel in range(2, 513, 2)
        ])
        with self.assertRaises(nodegraph.GraphError):
            compiled.set_param(2, "channel", "x%2=1")
        self.assertEqual(compiled.frame(make_ctx(fixtures=[])), [
            (channel, 255) for channel in range(2, 513, 2)
        ])

    def test_later_output_id_wins_and_raw_bytes_follow_fixtures(self) -> None:
        nodes = [
            make_node(1, "input.current_look"),
            make_node(2, "output.light", {"target": "all"}),
            make_node(3, "input.value", {"value": 0.2}),
            make_node(4, "input.value", {"value": 0.8}),
            make_node(5, "dmx.select", {"channel": "1"}),
            make_node(6, "output.dmx"),
            make_node(7, "output.dmx"),
        ]
        links = [
            *[make_link(1, slot, 2, slot) for slot in range(5)],
            make_link(3, 0, 6, 0), make_link(5, 0, 6, 1),
            make_link(4, 0, 7, 0), make_link(5, 0, 7, 1),
        ]
        channels = nodegraph.compile_graph(make_graph(nodes, links)).frame(make_ctx())
        self.assertEqual(channels.count((1, 204)), 1)
        self.assertGreater(channels.index((1, 204)), channels.index((1, 128)))

    def test_stateful_node_ticks_once_for_light_and_dmx(self) -> None:
        nodes = [
            make_node(1, "trigger.timer"),
            make_node(2, "output.light", {"target": "all"}),
            make_node(3, "dmx.select", {"channel": "100"}),
            make_node(4, "output.dmx"),
        ]
        links = [
            make_link(1, 0, 2, 0),
            make_link(1, 0, 4, 0),
            make_link(3, 0, 4, 1),
        ]
        compiled = nodegraph.compile_graph(make_graph(nodes, links))
        compiled.frame(make_ctx(now=0.0))
        channels = dict(compiled.frame(make_ctx(now=1.1)))
        self.assertEqual(channels[1], 255)
        self.assertEqual(channels[100], 255)

    def test_starter_graph_and_nodes_file_still_load(self) -> None:
        nodegraph.compile_graph(starter_graph())
        path = Path(__file__).resolve().parent / "nodes.json"
        if path.exists():
            nodegraph.compile_graph(nodegraph.load_graph_file(path))

    def test_dmx_graph_is_faster_than_one_millisecond(self) -> None:
        nodes = [
            make_node(1, "input.current_look"),
            make_node(2, "output.light", {"target": "all"}),
            make_node(3, "input.value", {"value": 0.5}),
        ]
        links = [*[make_link(1, slot, 2, slot) for slot in range(5)]]
        for index in range(4):
            selector_id = 10 + index * 2
            output_id = selector_id + 1
            nodes.append(make_node(selector_id, "dmx.select"))
            nodes.append(make_node(output_id, "output.dmx"))
            links.append(make_link(3, 0, output_id, 0))
            links.append(make_link(selector_id, 0, output_id, 1))
        graph = make_graph(nodes, links)
        ctx = make_ctx()

        def measure(compiled):
            for _ in range(20):
                compiled.frame(ctx)
            started = time.perf_counter()
            for _ in range(200):
                compiled.frame(ctx)
            return (time.perf_counter() - started) / 200.0

        baseline = measure(nodegraph.compile_graph(starter_graph()))
        with_dmx = measure(nodegraph.compile_graph(graph))
        self.assertLess(with_dmx - baseline, 0.001)
        print(f"\n[benchmark] 4x512 raw DMX adds {1000 * (with_dmx - baseline):.3f} ms/frame")


class DmxRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "nodes.json"
        self.state = SimpleNamespace(
            fixtures=[],
            bass=0.0,
            mid=0.0,
            high=0.0,
            beat=0.0,
            presence=1.0,
            beat_count=0,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _runtime(self, config=None):
        return nodegraph.NodeRuntime(
            self.path,
            config or {"enable_on_start": True, "max_flash_hz": 3.0},
        )

    def _look(self, fx, index, phase):
        return (1.0, 1.0, 1.0, 1.0, 0.0, 0.5, 0.5)

    def _frame(self, runtime, now=1.0):
        return runtime.frame(now, 0.0, self.state, self._look)

    def test_release_writes_one_zero_then_stops(self) -> None:
        runtime = self._runtime()
        runtime.set_graph(dmx_graph(channel="1"))
        self.assertEqual(self._frame(runtime), [(1, 255)])
        runtime.set_param(2, "channel", "2")
        self.assertEqual(self._frame(runtime, 1.1), [(1, 0), (2, 255)])
        self.assertEqual(self._frame(runtime, 1.2), [(2, 255)])

    def test_graph_swap_releases_old_channels(self) -> None:
        runtime = self._runtime()
        runtime.set_graph(dmx_graph(channel="1"))
        self._frame(runtime)
        runtime.set_graph(dmx_graph(channel="3"))
        self.assertEqual(self._frame(runtime, 1.1), [(1, 0), (3, 255)])
        self.assertEqual(self._frame(runtime, 1.2), [(3, 255)])

    def test_take_raw_release_zeros_once(self) -> None:
        runtime = self._runtime()
        runtime.set_graph(dmx_graph(channel="7"))
        self._frame(runtime)
        self.assertEqual(runtime.take_raw_release(), [(7, 0)])
        self.assertEqual(runtime.take_raw_release(), [])

    def test_protected_audio_sync_false_channels_are_never_written(self) -> None:
        self.state.fixtures = [
            fixture("fixed", universe=2, start_addr=299, mode="RGB", audio_sync=False),
        ]
        runtime = self._runtime()
        runtime.set_graph(dmx_graph(universe="2", channel="300"))
        self.assertEqual(self._frame(runtime), [])
        self.assertEqual(runtime.raw_written, set())
        runtime.set_param(2, "channel", "304")
        self.assertEqual(self._frame(runtime, 1.1), [(816, 255)])

    def test_guard_limits_a_fast_square_wave(self) -> None:
        nodes = [
            make_node(1, "input.time"),
            make_node(2, "input.value", {"value": 45.0}),
            make_node(3, "math.math", {"op": "mul", "clamp": False}),
            make_node(4, "shape.wave", {"shape": "square"}),
            make_node(5, "dmx.select", {"channel": "1"}),
            make_node(6, "output.dmx"),
        ]
        links = [
            make_link(1, 0, 3, 0), make_link(2, 0, 3, 1),
            make_link(3, 0, 4, 0),
            make_link(4, 0, 6, 0), make_link(5, 0, 6, 1),
        ]
        graph = make_graph(nodes, links)
        runtime = self._runtime()
        runtime.set_graph(graph)
        values = [dict(self._frame(runtime, index / 45.0)).get(1) for index in range(120)]
        self.assertTrue(runtime.guard.active)
        self.assertTrue(any(value not in (0, 255) for value in values))

        unguarded = self._runtime({
            "enable_on_start": True, "max_flash_hz": 3.0, "guard_raw_dmx": False,
        })
        unguarded.set_graph(graph)
        values = [dict(self._frame(unguarded, index / 45.0)).get(1) for index in range(120)]
        self.assertFalse(unguarded.guard.active)
        self.assertTrue(set(values) <= {0, 255})

    def test_parity_with_a_fixture_first_channel(self) -> None:
        start = 37
        fixture_graph = value_dimmer_graph(0.5)
        fixture_values = dict(nodegraph.compile_graph(fixture_graph).frame(make_ctx(
            fixtures=[fixture("parity", start_addr=start)],
        )))
        self.state.fixtures = [fixture("parity", start_addr=start)]
        runtime = self._runtime()
        runtime.set_graph(dmx_graph(value=0.5, channel=str(start)))
        raw = dict(self._frame(runtime))
        self.assertEqual(raw[start], fixture_values[start])

    def test_engine_channel_keys_include_selected_and_written_raw(self) -> None:
        runtime = self._runtime()
        runtime.set_graph(dmx_graph(universe="2", channel="300"))
        self.assertIn(812, runtime.raw_channel_keys())
        self._frame(runtime)
        self.assertIn(812, runtime.raw_channel_keys())
        runtime.set_param(2, "channel", "400")
        self._frame(runtime, 1.1)
        self.assertNotIn(812, runtime.raw_channel_keys())
        self.assertIn(912, runtime.raw_channel_keys())


class NodeExampleFileTests(unittest.TestCase):
    """Phase 4 examples: the JSON shipped with the Node tab must be loadable."""

    @classmethod
    def setUpClass(cls) -> None:
        html = (Path(__file__).resolve().parent / "static" / "index.html").read_text(encoding="utf-8")
        match = re.search(r'<script[^>]*id="nodeExamplesData"[^>]*>(.*?)</script>', html, re.S)
        if match is None:
            raise AssertionError("the nodeExamplesData JSON block is missing")
        data = json.loads(match.group(1))
        starter = data["starter"]
        cls.examples = [
            {
                "title": example["title"],
                "graph": {
                    "version": data["version"],
                    "nodes": copy.deepcopy(starter["nodes"]) + copy.deepcopy(example["nodes"]),
                    "links": copy.deepcopy(starter["links"]) + copy.deepcopy(example["links"]),
                },
            }
            for example in data["examples"]
        ]

    def test_titles_cover_the_eight_recipes(self) -> None:
        self.assertEqual(
            [example["title"] for example in self.examples],
            [
                "Beat Flash on washes",
                "Strobe while held",
                "Ping-pong",
                "Chase",
                "Drop burst",
                "Sparkle",
                "Colour step",
                "Rainbow across the rig",
            ],
        )

    def test_every_example_starts_from_the_starter_graph(self) -> None:
        for example in self.examples:
            graph = example["graph"]
            self.assertEqual(graph["version"], 1)
            self.assertEqual([node["id"] for node in graph["nodes"][:2]], [1, 2])
            self.assertEqual(
                graph["links"][:5],
                [{"from": [1, slot], "to": [2, slot]} for slot in range(5)],
                example["title"],
            )

    def test_every_example_compiles_and_evaluates(self) -> None:
        fixtures = [
            fixture("wash", start_addr=1, mode="DRGBW", x=0.25),
            fixture("head", start_addr=10, mode="MOVING", x=0.75),
        ]
        for example in self.examples:
            compiled = nodegraph.compile_graph(example["graph"])
            channels = dict(compiled.frame(make_ctx(
                fixtures=fixtures,
                now=0.5,
                dt=0.02,
                bass=0.4,
                beat_count=2,
                look_values=(0.5, 0.2, 0.4, 0.6, 0.1, 0.5, 0.5),
            )))
            self.assertTrue(channels, example["title"])
            for value in channels.values():
                self.assertGreaterEqual(value, 0, example["title"])
                self.assertLessEqual(value, 255, example["title"])

    def test_colour_examples_use_the_rainbow_preset(self) -> None:
        ramp_examples = 0
        for example in self.examples:
            ramp = next(
                (node for node in example["graph"]["nodes"] if node["type"] == "color.ramp"),
                None,
            )
            if ramp is None:
                continue
            ramp_examples += 1
            self.assertEqual(ramp["params"], nodegraph.RAMP_PRESETS["Rainbow"], example["title"])
        self.assertEqual(ramp_examples, 2)


class FileHelperTests(unittest.TestCase):
    def test_save_is_atomic_and_load_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "nodes.json"
            graph = value_dimmer_graph(0.25)
            nodegraph.save_graph_file(path, graph)
            self.assertEqual(nodegraph.load_graph_file(path), graph)
            self.assertFalse(path.with_name(path.name + ".tmp").exists())


if __name__ == "__main__":
    unittest.main()
