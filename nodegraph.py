"""Pure node-graph engine for the Light Controller.

This module must stay stdlib-only: it never imports app, fastapi, soundcard or
anything else from the running application.  app.py owns the glue.
"""

from __future__ import annotations

import colorsys
import copy
import json
import math
import os
import random
import time
from collections import deque
from pathlib import Path
from typing import Any

MAX_NODES = 128
MAX_LINKS = 512
MAX_GRAPH_BYTES = 256 * 1024
MAX_LIGHT_OUTPUTS = 8
MAX_DMX_OUTPUTS = 8
MAX_NODE_ID = 100000

FLOAT = "float"
COLOR = "color"
DMX = "dmx"
EXPR = "expr"

OUTPUT_TYPES = frozenset(("output.light", "output.dmx"))
SELECT_PARAM_KEYS = frozenset(("universe", "channel", "limit_from", "limit_to"))


class GraphError(Exception):
    """A graph was rejected; the running graph must keep running."""


class ExprError(GraphError):
    """A selection expression is invalid."""

    def __init__(self, message: str, position: int = 1) -> None:
        self.position = int(position)
        super().__init__(f"{message} at position {self.position}")


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------

def _input(
    key: str,
    name: str,
    kind: str,
    default: Any,
    widget: bool = False,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    default_from: str | None = None,
) -> dict:
    item = {"key": key, "name": name, "type": kind, "default": default, "widget": widget}
    if min_value is not None:
        item["min"] = min_value
    if max_value is not None:
        item["max"] = max_value
    if default_from is not None:
        item["default_from"] = default_from
    return item


def _output(key: str, name: str, kind: str) -> dict:
    return {"key": key, "name": name, "type": kind}


def _param(
    key: str,
    kind: str,
    default: Any,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    options: list[str] | None = None,
    var: str | None = None,
) -> dict:
    item = {
        "key": key,
        "kind": kind,
        "min": min_value,
        "max": max_value,
        "default": default,
        "options": options,
    }
    if var is not None:
        item["var"] = var
    return item


_RAMP_BLACK_WHITE = [
    {"pos": 0.0, "color": [0.0, 0.0, 0.0], "alpha": 1.0},
    {"pos": 1.0, "color": [1.0, 1.0, 1.0], "alpha": 1.0},
]


def _stop(pos: float, color: list[float], alpha: float = 1.0) -> dict:
    return {"pos": pos, "color": list(color), "alpha": alpha}


RAMP_PRESETS: dict[str, dict[str, Any]] = {
    "Rainbow": {
        "stops": [
            _stop(0.0, [1.0, 0.0, 0.0]),
            _stop(1 / 6, [1.0, 1.0, 0.0]),
            _stop(2 / 6, [0.0, 1.0, 0.0]),
            _stop(3 / 6, [0.0, 1.0, 1.0]),
            _stop(4 / 6, [0.0, 0.0, 1.0]),
            _stop(5 / 6, [1.0, 0.0, 1.0]),
            _stop(1.0, [1.0, 0.0, 0.0]),
        ],
        "interpolation": "linear",
        "color_mode": "rgb",
        "hue_interp": "near",
    },
    "Fire": {
        "stops": [
            _stop(0.0, [0.0, 0.0, 0.0]),
            _stop(0.4, [1.0, 0.0, 0.0]),
            _stop(0.7, [1.0, 0.5, 0.0]),
            _stop(0.9, [1.0, 1.0, 0.0]),
            _stop(1.0, [1.0, 1.0, 1.0]),
        ],
        "interpolation": "linear",
        "color_mode": "rgb",
        "hue_interp": "near",
    },
    "Ice": {
        "stops": [
            _stop(0.0, [0.0, 0.0, 0.3]),
            _stop(0.5, [0.0, 0.8, 1.0]),
            _stop(1.0, [1.0, 1.0, 1.0]),
        ],
        "interpolation": "linear",
        "color_mode": "rgb",
        "hue_interp": "near",
    },
    "Sunset": {
        "stops": [
            _stop(0.0, [0.3, 0.0, 0.5]),
            _stop(0.4, [1.0, 0.1, 0.3]),
            _stop(0.75, [1.0, 0.5, 0.0]),
            _stop(1.0, [1.0, 0.9, 0.4]),
        ],
        "interpolation": "linear",
        "color_mode": "rgb",
        "hue_interp": "near",
    },
    "Red to Blue": {
        "stops": [
            _stop(0.0, [1.0, 0.0, 0.0]),
            _stop(1.0, [0.0, 0.0, 1.0]),
        ],
        "interpolation": "linear",
        "color_mode": "rgb",
        "hue_interp": "near",
    },
    "Black to White": {
        "stops": [
            _stop(0.0, [0.0, 0.0, 0.0]),
            _stop(1.0, [1.0, 1.0, 1.0]),
        ],
        "interpolation": "linear",
        "color_mode": "rgb",
        "hue_interp": "near",
    },
}


NODE_CATALOG: list[dict[str, Any]] = [
    {
        "type": "input.current_look",
        "title": "Current Look",
        "category": "Input",
        "inputs": [],
        "outputs": [
            _output("Dimmer", "Dimmer", FLOAT),
            _output("Color", "Color", COLOR),
            _output("White", "White", FLOAT),
            _output("Pan", "Pan", FLOAT),
            _output("Tilt", "Tilt", FLOAT),
        ],
        "params": [],
    },
    {
        "type": "input.audio",
        "title": "Audio",
        "category": "Input",
        "inputs": [],
        "outputs": [
            _output("Bass", "Bass", FLOAT),
            _output("Mid", "Mid", FLOAT),
            _output("High", "High", FLOAT),
            _output("Beat", "Beat", FLOAT),
            _output("Presence", "Presence", FLOAT),
            _output("Beat Hit", "Beat Hit", FLOAT),
        ],
        "params": [],
    },
    {
        "type": "input.value",
        "title": "Value",
        "category": "Input",
        "inputs": [],
        "outputs": [_output("Value", "Value", FLOAT)],
        "params": [_param("value", "float", 0.0, min_value=-1e6, max_value=1e6)],
    },
    {
        "type": "input.color",
        "title": "Color",
        "category": "Input",
        "inputs": [],
        "outputs": [_output("Color", "Color", COLOR)],
        "params": [_param("color", "color", [1.0, 1.0, 1.0])],
    },
    {
        "type": "input.time",
        "title": "Time",
        "category": "Input",
        "inputs": [],
        "outputs": [_output("Seconds", "Seconds", FLOAT)],
        "params": [],
    },
    {
        "type": "input.fixture",
        "title": "Fixture",
        "category": "Input",
        "inputs": [],
        "outputs": [
            _output("Index", "Index", FLOAT),
            _output("Count", "Count", FLOAT),
            _output("Position X", "Position X", FLOAT),
            _output("Position Norm", "Position Norm", FLOAT),
            _output("Even", "Even", FLOAT),
        ],
        "params": [],
    },
    {
        "type": "input.button",
        "title": "Button",
        "category": "Input",
        "inputs": [],
        "outputs": [_output("Value", "Value", FLOAT)],
        "params": [_param("mode", "enum", "hold", options=["hold", "toggle"])],
    },
    {
        "type": "math.math",
        "title": "Math",
        "category": "Math",
        "inputs": [
            _input("A", "A", FLOAT, 0.0),
            _input("B", "B", FLOAT, 0.0),
        ],
        "outputs": [_output("Result", "Result", FLOAT)],
        "params": [
            _param(
                "op", "enum", "add",
                options=[
                    "add", "sub", "mul", "div", "min", "max", "mod", "pow",
                    "gt", "lt", "abs", "invert", "sine", "floor", "fract",
                ],
            ),
            _param("clamp", "bool", False),
        ],
    },
    {
        "type": "math.clamp",
        "title": "Clamp",
        "category": "Math",
        "inputs": [
            _input("Value", "Value", FLOAT, 0.0),
            _input("Min", "Min", FLOAT, 0.0),
            _input("Max", "Max", FLOAT, 1.0),
        ],
        "outputs": [_output("Result", "Result", FLOAT)],
        "params": [],
    },
    {
        "type": "math.map_range",
        "title": "Map Range",
        "category": "Math",
        "inputs": [
            _input("Value", "Value", FLOAT, 0.0),
            _input("From Min", "From Min", FLOAT, 0.0),
            _input("From Max", "From Max", FLOAT, 1.0),
            _input("To Min", "To Min", FLOAT, 0.0),
            _input("To Max", "To Max", FLOAT, 1.0),
        ],
        "outputs": [_output("Result", "Result", FLOAT)],
        "params": [_param("clamp", "bool", True)],
    },
    {
        "type": "math.mix",
        "title": "Mix",
        "category": "Math",
        "inputs": [
            _input("Fac", "Fac", FLOAT, 0.5),
            _input("A", "A", FLOAT, 0.0),
            _input("B", "B", FLOAT, 1.0),
        ],
        "outputs": [_output("Result", "Result", FLOAT)],
        "params": [],
    },
    {
        "type": "color.mix",
        "title": "Mix Color",
        "category": "Color",
        "inputs": [
            _input("Fac", "Fac", FLOAT, 0.5),
            _input("A", "A", COLOR, [0.0, 0.0, 0.0]),
            _input("B", "B", COLOR, [1.0, 1.0, 1.0]),
        ],
        "outputs": [_output("Color", "Color", COLOR)],
        "params": [
            _param("blend", "enum", "mix", options=["mix", "add", "multiply", "screen"]),
        ],
    },
    {
        "type": "trigger.threshold",
        "title": "Threshold",
        "category": "Trigger",
        "inputs": [_input("Value", "Value", FLOAT, 0.0)],
        "outputs": [_output("Out", "Out", FLOAT)],
        "params": [
            _param("threshold", "float", 0.5, min_value=0.0, max_value=1.0),
            _param("hysteresis", "float", 0.05, min_value=0.0, max_value=1.0),
        ],
    },
    {
        "type": "trigger.every_nth",
        "title": "Every Nth",
        "category": "Trigger",
        "inputs": [
            _input("Trigger", "Trigger", FLOAT, 0.0),
            _input("Reset", "Reset", FLOAT, 0.0),
        ],
        "outputs": [_output("Pulse", "Pulse", FLOAT)],
        "params": [_param("n", "int", 4, min_value=1, max_value=32)],
    },
    {
        "type": "trigger.counter",
        "title": "Counter",
        "category": "Trigger",
        "inputs": [
            _input("Trigger", "Trigger", FLOAT, 0.0),
            _input("Reset", "Reset", FLOAT, 0.0),
        ],
        "outputs": [_output("Count", "Count", FLOAT)],
        "params": [],
    },
    {
        "type": "trigger.timer",
        "title": "Timer",
        "category": "Trigger",
        "inputs": [
            _input("Rate", "Rate (Hz)", FLOAT, 2.0, True, min_value=0.05, max_value=10.0),
        ],
        "outputs": [_output("Pulse", "Pulse", FLOAT)],
        "params": [],
    },
    {
        "type": "trigger.random",
        "title": "Random",
        "category": "Trigger",
        "inputs": [_input("Trigger", "Trigger", FLOAT, 0.0)],
        "outputs": [_output("Value", "Value", FLOAT)],
        "params": [_param("per_fixture", "bool", False)],
    },
    {
        "type": "trigger.drop",
        "title": "Drop Detect",
        "category": "Trigger",
        "inputs": [_input(
            "Level", "Level", FLOAT, None, default_from="bass",
        )],
        "outputs": [_output("Pulse", "Pulse", FLOAT)],
        "params": [
            _param("quiet_level", "float", 0.15, min_value=0.0, max_value=1.0),
            _param("quiet_time", "float", 1.0, min_value=0.0, max_value=60.0),
            _param("return_level", "float", 0.5, min_value=0.0, max_value=1.0),
        ],
    },
    {
        "type": "shape.flash",
        "title": "Flash",
        "category": "Shape",
        "inputs": [_input("Trigger", "Trigger", FLOAT, 0.0)],
        "outputs": [_output("Value", "Value", FLOAT)],
        "params": [
            _param("peak", "float", 1.0, min_value=0.0, max_value=1.0),
            _param("decay", "float", 0.2, min_value=0.02, max_value=2.0),
            _param("curve", "enum", "linear", options=["linear", "exp"]),
        ],
    },
    {
        "type": "shape.strobe",
        "title": "Strobe",
        "category": "Shape",
        "inputs": [
            _input("Enable", "Enable", FLOAT, 0.0),
            _input("Rate", "Rate (Hz)", FLOAT, 2.0, True, min_value=0.05, max_value=20.0),
        ],
        "outputs": [_output("Out", "Out", FLOAT)],
        "params": [_param("duty", "float", 0.5, min_value=0.1, max_value=0.9)],
    },
    {
        "type": "shape.wave",
        "title": "Wave",
        "category": "Shape",
        "inputs": [_input("Phase", "Phase", FLOAT, 0.0)],
        "outputs": [_output("Out", "Out", FLOAT)],
        "params": [
            _param("shape", "enum", "sine", options=["sine", "triangle", "saw", "square"]),
        ],
    },
    {
        "type": "shape.smooth",
        "title": "Smooth",
        "category": "Shape",
        "inputs": [_input("Value", "Value", FLOAT, 0.0)],
        "outputs": [_output("Out", "Out", FLOAT)],
        "params": [
            _param("attack", "float", 0.2, min_value=0.0, max_value=10.0),
            _param("release", "float", 0.2, min_value=0.0, max_value=10.0),
        ],
    },
    {
        "type": "color.ramp",
        "title": "Color Ramp",
        "category": "Color",
        "inputs": [_input("Fac", "Fac", FLOAT, 0.5)],
        "outputs": [
            _output("Color", "Color", COLOR),
            _output("Alpha", "Alpha", FLOAT),
        ],
        "params": [
            _param("stops", "ramp", copy.deepcopy(_RAMP_BLACK_WHITE)),
            _param("interpolation", "enum", "linear", options=["linear", "ease", "constant"]),
            _param("color_mode", "enum", "rgb", options=["rgb", "hsv"]),
            _param("hue_interp", "enum", "near", options=["near", "far", "cw", "ccw"]),
        ],
        "presets": copy.deepcopy(RAMP_PRESETS),
    },
    {
        "type": "color.combine_hsv",
        "title": "Combine HSV",
        "category": "Color",
        "inputs": [
            _input("H", "H", FLOAT, 0.0),
            _input("S", "S", FLOAT, 0.0),
            _input("V", "V", FLOAT, 0.0),
        ],
        "outputs": [_output("Color", "Color", COLOR)],
        "params": [],
    },
    {
        "type": "color.combine_rgb",
        "title": "Combine RGB",
        "category": "Color",
        "inputs": [
            _input("R", "R", FLOAT, 0.0),
            _input("G", "G", FLOAT, 0.0),
            _input("B", "B", FLOAT, 0.0),
        ],
        "outputs": [_output("Color", "Color", COLOR)],
        "params": [],
    },
    {
        "type": "color.separate_rgb",
        "title": "Separate RGB",
        "category": "Color",
        "inputs": [_input("Color", "Color", COLOR, [0.0, 0.0, 0.0])],
        "outputs": [
            _output("R", "R", FLOAT),
            _output("G", "G", FLOAT),
            _output("B", "B", FLOAT),
        ],
        "params": [],
    },
    {
        "type": "color.hue_shift",
        "title": "Hue Shift",
        "category": "Color",
        "inputs": [
            _input("Color", "Color", COLOR, [0.0, 0.0, 0.0]),
            _input("Shift", "Shift", FLOAT, 0.0),
        ],
        "outputs": [_output("Color", "Color", COLOR)],
        "params": [],
    },
    {
        "type": "dmx.select",
        "title": "DMX Channel Selector",
        "category": "DMX",
        "inputs": [],
        "outputs": [_output("Target", "Target", DMX)],
        "params": [
            _param("universe", "expr", "1", var="u"),
            _param("channel", "expr", "1", var="x"),
            _param("limit_from", "int", 1, min_value=1, max_value=512),
            _param("limit_to", "int", 512, min_value=1, max_value=512),
        ],
    },
    {
        "type": "output.light",
        "title": "Light Output",
        "category": "Output",
        "inputs": [
            _input("Dimmer", "Dimmer", FLOAT, None),
            _input("Color", "Color", COLOR, None),
            _input("White", "White", FLOAT, None),
            _input("Pan", "Pan", FLOAT, None),
            _input("Tilt", "Tilt", FLOAT, None),
            _input("Target", "Target", DMX, None),
        ],
        "outputs": [],
        "params": [
            _param(
                "target", "enum", "all",
                options=["all", "washes", "heads", "left", "right", "even", "odd"],
            ),
        ],
    },
    {
        "type": "output.dmx",
        "title": "DMX Output",
        "category": "Output",
        "inputs": [
            _input("Data", "Data", FLOAT, 0.0, True, min_value=0.0, max_value=1.0),
            _input("Target", "Target", DMX, None),
        ],
        "outputs": [],
        "params": [],
    },
]

CATALOG_BY_TYPE: dict[str, dict[str, Any]] = {entry["type"]: entry for entry in NODE_CATALOG}


def catalog_json() -> list[dict[str, Any]]:
    """Return a defensive copy of the catalog for the UI snapshot."""
    return copy.deepcopy(NODE_CATALOG)


STARTER_GRAPH: dict[str, Any] = {
    "version": 1,
    "nodes": [
        {"id": 1, "type": "input.current_look", "x": 40, "y": 120, "params": {}},
        {"id": 2, "type": "output.light", "x": 360, "y": 120, "params": {"target": "all"}},
    ],
    "links": [{"from": [1, slot], "to": [2, slot]} for slot in range(5)],
}


# ---------------------------------------------------------------------------
# Small numeric helpers
# ---------------------------------------------------------------------------

def _finite(value: float) -> float:
    """NaN/inf become 0 and every float is clamped to +/-1e6."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(value):
        return 0.0
    if value > 1e6:
        return 1e6
    if value < -1e6:
        return -1e6
    return value


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, _finite(value)))


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, _finite(value)))


def _byte(value: float) -> int:
    return max(0, min(255, int(round(_finite(value) * 255.0))))


def _coord(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return max(-1e6, min(1e6, number))


# ---------------------------------------------------------------------------
# Selection expressions (hand-written tokenizer and parser, never eval)
# ---------------------------------------------------------------------------

EXPR_MAX_LENGTH = 120
EXPR_MAX_TOKENS = 200
EXPR_MAX_DEPTH = 24
EXPR_MAX_NUMBER = 1e9

_EXPR_TWO_CHAR = ("||", "&&", "==", "!=", "<=", ">=", "//")
_EXPR_SINGLE_CHAR = set("+-*/%()<>=!,^")
_EXPR_FUNCTIONS = ("abs", "min", "max")


def _tokenize_expression(text: Any, var: str) -> list[tuple[str, Any, int]]:
    if var not in ("x", "u"):
        raise ExprError("expression variable must be 'x' or 'u'", 1)
    if not isinstance(text, str):
        raise ExprError("expression must be text", 1)
    if len(text) > EXPR_MAX_LENGTH:
        raise ExprError(f"expression is longer than {EXPR_MAX_LENGTH} characters", 1)
    for index, char in enumerate(text):
        if ord(char) > 127:
            raise ExprError("non-ASCII character", index + 1)

    source = text.lower()
    tokens: list[tuple[str, Any, int]] = []
    index = 0
    while index < len(source):
        char = source[index]
        if char.isspace():
            index += 1
            continue
        if len(tokens) >= EXPR_MAX_TOKENS:
            raise ExprError(f"expression has more than {EXPR_MAX_TOKENS} tokens", index + 1)
        if char.isdigit() or (
            char == "." and index + 1 < len(source) and source[index + 1].isdigit()
        ):
            start = index
            while index < len(source) and source[index].isdigit():
                index += 1
            if index < len(source) and source[index] == ".":
                index += 1
                while index < len(source) and source[index].isdigit():
                    index += 1
            try:
                number = float(source[start:index])
            except ValueError as exc:
                raise ExprError("invalid number", start + 1) from exc
            if number > EXPR_MAX_NUMBER:
                raise ExprError(f"number literal is larger than {EXPR_MAX_NUMBER:g}", start + 1)
            tokens.append(("num", number, start + 1))
            continue
        if char.isalpha() or char == "_":
            start = index
            while index < len(source) and (source[index].isalnum() or source[index] == "_"):
                index += 1
            tokens.append(("name", source[start:index], start + 1))
            continue
        if source[index:index + 2] == "**":
            raise ExprError("use * to multiply; ^ is not supported", index + 1)
        if source[index:index + 2] in _EXPR_TWO_CHAR:
            tokens.append(("op", source[index:index + 2], index + 1))
            index += 2
            continue
        if char in _EXPR_SINGLE_CHAR:
            if char == "^":
                raise ExprError("use * to multiply; ^ is not supported", index + 1)
            if char == "=":
                raise ExprError("use == to compare", index + 1)
            tokens.append(("op", char, index + 1))
            index += 1
            continue
        raise ExprError(f"unexpected character {char!r}", index + 1)
    tokens.append(("eof", None, len(source) + 1))
    return tokens


class _ExprParser:
    def __init__(self, tokens: list[tuple[str, Any, int]], var: str) -> None:
        self.tokens = tokens
        self.var = var
        self.index = 0
        self.depth = 0

    def parse(self) -> tuple:
        expression = self._parse_or()
        token = self._peek()
        if token[0] != "eof":
            raise ExprError(f"unexpected token {token[1]!r}", token[2])
        return expression

    def _peek(self) -> tuple[str, Any, int]:
        return self.tokens[self.index]

    def _advance(self) -> tuple[str, Any, int]:
        token = self.tokens[self.index]
        self.index += 1
        return token

    def _is_operator(self, token: tuple[str, Any, int], operators: set[str]) -> bool:
        return token[0] in ("op", "name") and token[1] in operators

    def _match(self, operators: set[str]) -> tuple[str, Any, int] | None:
        token = self._peek()
        if self._is_operator(token, operators):
            self.index += 1
            return token
        return None

    def _binary(self, operand, operators: set[str]) -> tuple:
        left = operand()
        while True:
            token = self._match(operators)
            if token is None:
                return left
            right = operand()
            left = ("bin", token[1], left, right, token[2])

    def _parse_or(self) -> tuple:
        return self._binary(self._parse_and, {"or", "||"})

    def _parse_and(self) -> tuple:
        return self._binary(self._parse_not, {"and", "&&"})

    def _parse_not(self) -> tuple:
        token = self._peek()
        if self._is_operator(token, {"not", "!"}):
            self.index += 1
            return ("un", "not", self._parse_not(), token[2])
        return self._parse_compare()

    def _parse_compare(self) -> tuple:
        return self._binary(self._parse_add, {"==", "!=", "<", "<=", ">", ">="})

    def _parse_add(self) -> tuple:
        return self._binary(self._parse_multiply, {"+", "-"})

    def _parse_multiply(self) -> tuple:
        return self._binary(self._parse_unary, {"*", "/", "//", "%"})

    def _parse_unary(self) -> tuple:
        token = self._peek()
        if token[0] == "op" and token[1] in ("+", "-"):
            self.index += 1
            return ("un", token[1], self._parse_unary(), token[2])
        return self._parse_primary()

    def _enter(self, position: int) -> None:
        self.depth += 1
        if self.depth > EXPR_MAX_DEPTH:
            raise ExprError(f"expression is nested deeper than {EXPR_MAX_DEPTH}", position)

    def _leave(self) -> None:
        self.depth -= 1

    def _expect(self, value: str) -> tuple[str, Any, int]:
        token = self._peek()
        if token[0] != "op" or token[1] != value:
            raise ExprError(f"expected '{value}'", token[2])
        self.index += 1
        return token

    def _parse_primary(self) -> tuple:
        token = self._peek()
        if token[0] == "num":
            self.index += 1
            return ("num", token[1], token[2])
        if token[0] == "name":
            name = token[1]
            self.index += 1
            if name == self.var:
                return ("var", name, token[2])
            if name in _EXPR_FUNCTIONS:
                return self._parse_call(name, token[2])
            raise ExprError(f"unknown name '{name}'", token[2])
        if token[0] == "op" and token[1] == "(":
            self.index += 1
            self._enter(token[2])
            expression = self._parse_or()
            self._expect(")")
            self._leave()
            return expression
        if token[0] == "eof":
            raise ExprError("unexpected end of expression", token[2])
        raise ExprError(f"unexpected token {token[1]!r}", token[2])

    def _parse_call(self, name: str, position: int) -> tuple:
        self._expect("(")
        self._enter(position)
        arguments: list[tuple] = []
        if not (self._peek()[0] == "op" and self._peek()[1] == ")"):
            while True:
                arguments.append(self._parse_or())
                separator = self._peek()
                if separator[0] == "op" and separator[1] == ",":
                    self.index += 1
                    continue
                break
        self._expect(")")
        self._leave()
        if name == "abs" and len(arguments) != 1:
            raise ExprError("abs() takes exactly one argument", position)
        if name in ("min", "max") and len(arguments) < 1:
            raise ExprError(f"{name}() needs at least one argument", position)
        return ("call", name, tuple(arguments), position)


def parse_expression(text: Any, var: str) -> tuple:
    """Parse a selection expression into a tiny tuple AST."""
    if var not in ("x", "u"):
        raise ExprError("expression variable must be 'x' or 'u'", 1)
    parser = _ExprParser(_tokenize_expression(text, var), var)
    return parser.parse()


def _eval_expression_node(node: tuple, value: float) -> float:
    kind = node[0]
    if kind == "num":
        return float(node[1])
    if kind == "var":
        return value
    if kind == "un":
        operator = node[1]
        if operator == "not":
            return 0.0 if _eval_expression_node(node[2], value) else 1.0
        operand = _eval_expression_node(node[2], value)
        return -operand if operator == "-" else operand
    if kind == "bin":
        operator = node[1]
        left = _eval_expression_node(node[2], value)
        right = _eval_expression_node(node[3], value)
        if operator in ("or", "||"):
            return 1.0 if (left or right) else 0.0
        if operator in ("and", "&&"):
            return 1.0 if (left and right) else 0.0
        if operator == "==":
            return 1.0 if left == right else 0.0
        if operator == "!=":
            return 1.0 if left != right else 0.0
        if operator == "<":
            return 1.0 if left < right else 0.0
        if operator == "<=":
            return 1.0 if left <= right else 0.0
        if operator == ">":
            return 1.0 if left > right else 0.0
        if operator == ">=":
            return 1.0 if left >= right else 0.0
        if operator == "+":
            return left + right
        if operator == "-":
            return left - right
        if operator == "*":
            return left * right
        if operator in ("/", "//", "%"):
            if right == 0.0:
                return 0.0
            try:
                if operator == "/":
                    return left / right
                if operator == "//":
                    return left // right
                return left % right
            except (ZeroDivisionError, OverflowError, ValueError):
                return 0.0
        return 0.0
    if kind == "call":
        name = node[1]
        arguments = [_eval_expression_node(item, value) for item in node[2]]
        if name == "abs":
            return abs(arguments[0])
        if name == "min":
            return min(arguments)
        if name == "max":
            return max(arguments)
        return 0.0
    return 0.0


def eval_expression(ast: tuple, value: float) -> float:
    """Evaluate a parsed expression; non-finite results become 0."""
    result = _eval_expression_node(ast, float(value))
    if not math.isfinite(result):
        return 0.0
    return result


def expression_uses_var(ast: tuple) -> bool:
    kind = ast[0]
    if kind == "var":
        return True
    if kind == "un":
        return expression_uses_var(ast[2])
    if kind == "bin":
        return expression_uses_var(ast[2]) or expression_uses_var(ast[3])
    if kind == "call":
        return any(expression_uses_var(item) for item in ast[2])
    return False


def _selection_bounds(lo: Any, hi: Any) -> tuple[int, int]:
    try:
        low = int(lo)
    except (TypeError, ValueError):
        low = 1
    try:
        high = int(hi)
    except (TypeError, ValueError):
        high = 512
    low = max(1, min(512, low))
    high = max(1, min(512, high))
    if low > high:
        low, high = high, low
    return low, high


def _selector_numbers(
    ast: tuple,
    valid_low: int,
    valid_high: int,
    loop_low: int,
    loop_high: int,
) -> tuple[int, ...]:
    if not expression_uses_var(ast):
        number = eval_expression(ast, 0.0)
        rounded = int(round(number))
        if abs(number - rounded) > 1e-9 or not valid_low <= rounded <= valid_high:
            raise ExprError(f"must be a whole number {valid_low} to {valid_high}", 1)
        if not loop_low <= rounded <= loop_high:
            return ()
        return (rounded,)
    return tuple(
        number
        for number in range(loop_low, loop_high + 1)
        if eval_expression(ast, float(number)) != 0.0
    )


def select_channels(
    universe_text: Any,
    channel_text: Any,
    lo: Any,
    hi: Any,
) -> tuple[int, ...]:
    """Return the sorted global channels an expression pair selects."""
    universe_ast = parse_expression(universe_text, "u")
    channel_ast = parse_expression(channel_text, "x")
    low, high = _selection_bounds(lo, hi)
    universes = _selector_numbers(universe_ast, 1, 4, 1, 4)
    channels = _selector_numbers(channel_ast, 1, 512, low, high)
    return tuple(
        (universe - 1) * 512 + channel
        for universe in universes
        for channel in channels
    )


def preview_selection(
    universe_text: Any,
    channel_text: Any,
    lo: Any,
    hi: Any,
) -> dict[str, Any]:
    """Parse and summarize a selection without raising."""
    errors: dict[str, str | None] = {"universe": None, "channel": None}
    universe_ast = channel_ast = None
    try:
        universe_ast = parse_expression(universe_text, "u")
    except ExprError as exc:
        errors["universe"] = str(exc)
    try:
        channel_ast = parse_expression(channel_text, "x")
    except ExprError as exc:
        errors["channel"] = str(exc)

    low, high = _selection_bounds(lo, hi)
    universes: tuple[int, ...] = ()
    channels: tuple[int, ...] = ()
    if errors["universe"] is None:
        try:
            universes = _selector_numbers(universe_ast, 1, 4, 1, 4)
        except ExprError as exc:
            errors["universe"] = str(exc)
    if errors["channel"] is None:
        try:
            channels = _selector_numbers(channel_ast, 1, 512, low, high)
        except ExprError as exc:
            errors["channel"] = str(exc)

    if errors["universe"] or errors["channel"]:
        return {"ok": False, "errors": errors, "count": 0, "summary": ""}

    parts: list[str] = []
    for universe in universes:
        head = ",".join(str(channel) for channel in channels[:8])
        if len(channels) > 8:
            head += "..."
        parts.append(f"U{universe}: {len(channels)} ch ({head})")
    count = len(universes) * len(channels)
    if len(parts) > 3:
        parts = parts[:3] + [f"+{len(parts) - 3} more"]
    summary = ", ".join(parts) if parts else "No channels"
    return {"ok": True, "errors": errors, "count": count, "summary": summary}


# ---------------------------------------------------------------------------
# Param validation
# ---------------------------------------------------------------------------

def _need_number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise GraphError(f"{what} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise GraphError(f"{what} must be a finite number")
    return number


def _normalize_stops(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, (list, tuple)):
        raise GraphError("stops must be a list")
    if not 2 <= len(value) <= 32:
        raise GraphError("stops must contain between 2 and 32 entries")
    result: list[dict[str, Any]] = []
    for index, stop in enumerate(value):
        if not isinstance(stop, dict):
            raise GraphError(f"stop {index} must be an object")
        pos = _need_number(stop.get("pos"), f"stop {index} pos")
        if not 0.0 <= pos <= 1.0:
            raise GraphError(f"stop {index} pos must be between 0 and 1")
        color = stop.get("color")
        if not isinstance(color, (list, tuple)) or len(color) != 3:
            raise GraphError(f"stop {index} color must be [r, g, b]")
        components = []
        for channel, part in zip("rgb", color):
            component = _need_number(part, f"stop {index} color {channel}")
            components.append(max(0.0, min(1.0, component)))
        alpha = _need_number(stop.get("alpha", 1.0), f"stop {index} alpha")
        if not 0.0 <= alpha <= 1.0:
            raise GraphError(f"stop {index} alpha must be between 0 and 1")
        result.append({"pos": pos, "color": components, "alpha": alpha})
    # Stable sort: equal positions keep their original order, so the later
    # stop wins at a hard edge.
    result.sort(key=lambda item: item["pos"])
    return result


def _normalize_color(value: Any, what: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise GraphError(f"{what} must be [r, g, b]")
    return [max(0.0, min(1.0, _need_number(part, what))) for part in value]


def _normalize_param(defn: dict[str, Any], value: Any) -> Any:
    key = defn["key"]
    kind = defn["kind"]
    if kind == "float":
        number = _need_number(value, key)
        low = defn.get("min")
        high = defn.get("max")
        if low is not None:
            number = max(float(low), number)
        if high is not None:
            number = min(float(high), number)
        return number
    if kind == "int":
        number = _need_number(value, key)
        low = defn.get("min")
        high = defn.get("max")
        number = int(round(number))
        if low is not None:
            number = max(int(low), number)
        if high is not None:
            number = min(int(high), number)
        return number
    if kind == "bool":
        if not isinstance(value, bool):
            raise GraphError(f"{key} must be true or false")
        return value
    if kind == "enum":
        options = defn.get("options") or []
        if value not in options:
            raise GraphError(f"{key} must be one of {', '.join(options)}")
        return value
    if kind == "color":
        return _normalize_color(value, key)
    if kind == "ramp":
        return _normalize_stops(value)
    if kind == "expr":
        if not isinstance(value, str):
            raise GraphError(f"{key} must be text")
        parse_expression(value, defn.get("var", "x"))
        return value
    raise GraphError(f"unknown param kind {kind}")


def _normalize_widget(input_def: dict[str, Any], value: Any) -> Any:
    key = input_def["key"]
    if input_def["type"] == FLOAT:
        number = _need_number(value, key)
        low = input_def.get("min")
        high = input_def.get("max")
        if low is not None:
            number = max(float(low), number)
        if high is not None:
            number = min(float(high), number)
        return number
    return _normalize_color(value, key)


# ---------------------------------------------------------------------------
# Compiled plan
# ---------------------------------------------------------------------------

class _Param:
    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value


class _InputSpec:
    __slots__ = ("link", "holder", "constant")

    def __init__(self, link=None, holder=None, constant=None) -> None:
        self.link = link
        self.holder = holder
        self.constant = constant


class _NodePlan:
    __slots__ = (
        "topo_idx", "node_id", "node_type", "node", "inputs", "holders",
        "fn", "fixture_dep", "is_output", "channels",
    )

    def __init__(self, topo_idx, node, inputs, holders, fn, is_output) -> None:
        self.topo_idx = topo_idx
        self.node_id = node["id"]
        self.node_type = node["type"]
        self.node = node
        self.inputs = inputs
        self.holders = holders
        self.fn = fn
        self.fixture_dep = node["type"] == "input.current_look"
        self.is_output = is_output
        self.channels: tuple[int, ...] = ()


# ---------------------------------------------------------------------------
# Node evaluation
# ---------------------------------------------------------------------------

def _eval_current_look(plan, ctx, fixture_pair, args, state):
    index, fx = fixture_pair
    dimmer, r, g, b, white, pan, tilt = ctx.look(fx, index)
    return [dimmer, [r, g, b], white, pan, tilt]


def _eval_audio(plan, ctx, fixture_pair, args, state):
    count = getattr(ctx, "beat_count", 0)
    previous = state.get("beat_count")
    if ctx.resumed or previous is None:
        state["beat_count"] = count
        hit = 0.0
    elif count > previous:
        state["beat_count"] = count
        hit = 1.0
    else:
        state["beat_count"] = count
        hit = 0.0
    return [ctx.bass, ctx.mid, ctx.high, ctx.beat, ctx.presence, hit]


def _eval_value(plan, ctx, fixture_pair, args, state):
    return [plan.holders["value"].value]


def _eval_color(plan, ctx, fixture_pair, args, state):
    return [list(plan.holders["color"].value)]


def _eval_time(plan, ctx, fixture_pair, args, state):
    start = state.get("start")
    if start is None:
        start = ctx.now
        state["start"] = start
    return [max(0.0, ctx.now - start)]


def _eval_fixture(plan, ctx, fixture_pair, args, state):
    index, fx = fixture_pair
    count = len(ctx.fixtures)
    norm = 0.0 if count <= 1 else index / (count - 1)
    return [
        float(index),
        float(count),
        _finite(fx.get("x", 0.5)),
        norm,
        1.0 if index % 2 == 0 else 0.0,
    ]


def _eval_button(plan, ctx, fixture_pair, args, state):
    down = bool(ctx.buttons.get(plan.node_id, False))
    if plan.holders["mode"].value == "hold":
        state["down"] = down
        return [1.0 if down else 0.0]
    value = state.get("value", 0.0)
    if down and not state.get("down", False):
        value = 1.0 if value < 0.5 else 0.0
    state["down"] = down
    state["value"] = value
    return [value]


def _eval_math(plan, ctx, fixture_pair, args, state):
    a, b = args
    op = plan.holders["op"].value
    if op == "add":
        result = a + b
    elif op == "sub":
        result = a - b
    elif op == "mul":
        result = a * b
    elif op == "div":
        result = 0.0 if b == 0 else a / b
    elif op == "min":
        result = min(a, b)
    elif op == "max":
        result = max(a, b)
    elif op == "mod":
        result = 0.0 if b == 0 else math.fmod(a, b)
    elif op == "pow":
        if a < 0:
            result = 0.0
        else:
            try:
                result = math.pow(a, b)
            except (OverflowError, ValueError):
                result = 0.0
    elif op == "gt":
        result = 1.0 if a > b else 0.0
    elif op == "lt":
        result = 1.0 if a < b else 0.0
    elif op == "abs":
        result = abs(a)
    elif op == "invert":
        result = 1.0 - a
    elif op == "sine":
        result = 0.5 + 0.5 * math.sin(2.0 * math.pi * a)
    elif op == "floor":
        result = float(math.floor(a))
    elif op == "fract":
        result = a - math.floor(a)
    else:  # pragma: no cover - compile validates the enum
        result = 0.0
    if plan.holders["clamp"].value:
        result = _clamp01(result)
    return [result]


def _eval_clamp(plan, ctx, fixture_pair, args, state):
    value, low, high = args
    return [max(low, min(high, value))]


def _eval_map_range(plan, ctx, fixture_pair, args, state):
    value, from_min, from_max, to_min, to_max = args
    if from_max == from_min:
        result = to_min
    else:
        t = (value - from_min) / (from_max - from_min)
        result = to_min + t * (to_max - to_min)
    if plan.holders["clamp"].value:
        low, high = sorted((to_min, to_max))
        result = max(low, min(high, result))
    return [result]


def _eval_mix(plan, ctx, fixture_pair, args, state):
    fac, a, b = args
    fac = _clamp01(fac)
    return [a * (1.0 - fac) + b * fac]


def _as_color(value: Any) -> list[float]:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return [_clamp01(part) for part in value]
    grey = _clamp01(value)
    return [grey, grey, grey]


def _eval_color_mix(plan, ctx, fixture_pair, args, state):
    fac, a, b = args
    fac = _clamp01(fac)
    blend = plan.holders["blend"].value
    left_color = _as_color(a)
    right_color = _as_color(b)
    result = []
    for left, right in zip(left_color, right_color):
        if blend == "mix":
            mixed = right
        elif blend == "add":
            mixed = left + right
        elif blend == "multiply":
            mixed = left * right
        else:  # screen
            mixed = 1.0 - (1.0 - left) * (1.0 - right)
        result.append(left * (1.0 - fac) + mixed * fac)
    return [result]


def _eval_threshold(plan, ctx, fixture_pair, args, state):
    value = _finite(args[0])
    threshold = plan.holders["threshold"].value
    hysteresis = plan.holders["hysteresis"].value
    out = state.get("out")
    if ctx.resumed or out is None:
        out = value > threshold
    elif out:
        if value < threshold - hysteresis:
            out = False
    elif value > threshold:
        out = True
    state["out"] = out
    return [1.0 if out else 0.0]


def _eval_every_nth(plan, ctx, fixture_pair, args, state):
    trigger = _finite(args[0]) > 0.5
    reset = _finite(args[1]) > 0.5
    previous_trigger = state.get("trigger", False)
    previous_reset = state.get("reset", False)
    count = state.get("count", 0)
    pulse = 0.0
    if ctx.resumed:
        state.update(trigger=trigger, reset=reset, count=count)
        return [0.0]
    if reset and not previous_reset:
        count = 0
    if trigger and not previous_trigger:
        count += 1
        if count % plan.holders["n"].value == 0:
            pulse = 1.0
    state.update(trigger=trigger, reset=reset, count=count)
    return [pulse]


def _eval_counter(plan, ctx, fixture_pair, args, state):
    trigger = _finite(args[0]) > 0.5
    reset = _finite(args[1]) > 0.5
    previous_trigger = state.get("trigger", False)
    previous_reset = state.get("reset", False)
    count = state.get("count", 0)
    if ctx.resumed:
        state.update(trigger=trigger, reset=reset, count=count)
        return [float(count)]
    if reset and not previous_reset:
        count = 0
    if trigger and not previous_trigger:
        count += 1
    state.update(trigger=trigger, reset=reset, count=count)
    return [float(count)]


def _eval_timer(plan, ctx, fixture_pair, args, state):
    rate = _finite(args[0])
    if rate <= 0.0:
        return [0.0]
    tick = math.floor(ctx.now * rate + 1e-9)
    previous = state.get("tick")
    if ctx.resumed or previous is None:
        state["tick"] = tick
        return [0.0]
    if tick == previous:
        return [0.0]
    state["tick"] = tick
    return [1.0 if tick > previous else 0.0]


def _eval_random(plan, ctx, fixture_pair, args, state):
    trigger = _finite(args[0]) > 0.5
    previous = state.get("trigger", False)
    value = state.get("value", 0.0)
    if trigger and not previous:
        value = ctx.rng.random()
    state["trigger"] = trigger
    state["value"] = value
    return [value]


def _eval_drop(plan, ctx, fixture_pair, args, state):
    raw_level = args[0]
    level = ctx.bass if raw_level is None else _finite(raw_level)
    quiet_level = plan.holders["quiet_level"].value
    quiet_time = plan.holders["quiet_time"].value
    return_level = plan.holders["return_level"].value
    if ctx.resumed:
        state["quiet_since"] = ctx.now if level < quiet_level else None
        state["armed"] = False
        return [0.0]
    pulse = 0.0
    armed = state.get("armed", False)
    if level < quiet_level:
        quiet_since = state.get("quiet_since")
        if quiet_since is None:
            quiet_since = ctx.now
            state["quiet_since"] = quiet_since
        if ctx.now - quiet_since >= quiet_time:
            armed = True
    elif level > return_level and armed:
        pulse = 1.0
        armed = False
        state["quiet_since"] = None
    else:
        state["quiet_since"] = None
        armed = False
    state["armed"] = armed
    return [pulse]


def _eval_flash(plan, ctx, fixture_pair, args, state):
    trigger = _finite(args[0]) > 0.5
    previous = state.get("trigger", False)
    peak = plan.holders["peak"].value
    decay = plan.holders["decay"].value
    curve = plan.holders["curve"].value
    if ctx.resumed:
        state["trigger"] = trigger
        state["start"] = None
        state["last"] = None
        return [0.0]
    started = state.get("start")
    value = 0.0
    if started is not None and decay > 0.0:
        elapsed = max(0.0, ctx.now - started)
        if curve == "linear":
            value = peak * max(0.0, 1.0 - elapsed / decay)
        else:
            value = peak * math.exp(-elapsed / decay)
    if trigger and not previous:
        limit = ctx.max_flash_hz
        last = state.get("last")
        allowed = limit is None or last is None or (ctx.now - last) >= (1.0 / limit)
        if allowed:
            state["start"] = ctx.now
            state["last"] = ctx.now
            value = peak
    state["trigger"] = trigger
    return [value]


def _eval_strobe(plan, ctx, fixture_pair, args, state):
    enable = _finite(args[0]) > 0.5
    if ctx.resumed:
        state["enable"] = enable
        state["phase"] = ctx.now if enable else None
        return [0.0]
    previous = state.get("enable", False)
    if not enable:
        state["enable"] = False
        state["phase"] = None
        return [0.0]
    phase_start = state.get("phase")
    if phase_start is None or not previous:
        phase_start = ctx.now
        state["phase"] = phase_start
    rate = _finite(args[1])
    limit = ctx.max_flash_hz
    if limit is not None and rate > limit:
        rate = limit
    if rate <= 0.0:
        return [0.0]
    elapsed = max(0.0, ctx.now - phase_start)
    fraction = (elapsed * rate) % 1.0
    state["enable"] = True
    return [1.0 if fraction < plan.holders["duty"].value else 0.0]


def _eval_wave(plan, ctx, fixture_pair, args, state):
    phase = _finite(args[0])
    fraction = phase - math.floor(phase)
    shape = plan.holders["shape"].value
    if shape == "sine":
        return [0.5 + 0.5 * math.sin(2.0 * math.pi * phase)]
    if shape == "triangle":
        return [1.0 - abs(2.0 * fraction - 1.0)]
    if shape == "saw":
        return [fraction]
    return [1.0 if fraction < 0.5 else 0.0]


def _eval_smooth(plan, ctx, fixture_pair, args, state):
    target = _clamp01(args[0])
    value = state.get("out", 0.0)
    dt = max(0.0, _finite(getattr(ctx, "dt", 0.0)))
    tau = plan.holders["attack"].value if target > value else plan.holders["release"].value
    if tau <= 0.0:
        value = target
    else:
        step = dt / tau
        difference = target - value
        if abs(difference) <= step:
            value = target
        else:
            value += step if difference > 0 else -step
    value = _clamp01(value)
    state["out"] = value
    return [value]


def _eval_combine_hsv(plan, ctx, fixture_pair, args, state):
    h = _finite(args[0]) % 1.0
    s = _clamp01(args[1])
    v = _clamp01(args[2])
    return [list(colorsys.hsv_to_rgb(h, s, v))]


def _eval_combine_rgb(plan, ctx, fixture_pair, args, state):
    return [[_clamp01(args[0]), _clamp01(args[1]), _clamp01(args[2])]]


def _eval_separate_rgb(plan, ctx, fixture_pair, args, state):
    return _as_color(args[0])


def _eval_hue_shift(plan, ctx, fixture_pair, args, state):
    color = _as_color(args[0])
    shift = _finite(args[1])
    h, s, v = colorsys.rgb_to_hsv(*color)
    h = (h + shift) % 1.0
    return [list(colorsys.hsv_to_rgb(h, s, v))]


def _eval_dmx_select(plan, ctx, fixture_pair, args, state):
    # The Target value is the compile-time channel tuple on the plan.
    return []


def _hue_delta(h0: float, h1: float, mode: str) -> float:
    delta = h1 - h0
    if mode == "cw":
        return delta % 1.0
    if mode == "ccw":
        d = delta % 1.0
        return d - 1.0 if d else 0.0
    if delta == 0:
        return 0.0
    if mode == "near":
        if delta > 0.5:
            delta -= 1.0
        elif delta < -0.5:
            delta += 1.0
        return delta
    # far: take the longer way round.
    if delta <= 0.5:
        delta -= 1.0
    return delta


def _ramp_eval(
    stops: list[dict[str, Any]],
    fac: float,
    interpolation: str,
    color_mode: str,
    hue_interp: str,
) -> tuple[list[float], float]:
    fac = _clamp01(fac)
    first = stops[0]
    last = stops[-1]
    if fac <= first["pos"]:
        return list(first["color"]), first["alpha"]
    if fac >= last["pos"]:
        return list(last["color"]), last["alpha"]

    right_index = 1
    while right_index < len(stops) and stops[right_index]["pos"] <= fac:
        right_index += 1
    if right_index >= len(stops):
        return list(last["color"]), last["alpha"]
    left = stops[right_index - 1]
    right = stops[right_index]

    span = right["pos"] - left["pos"]
    t = 0.0 if span <= 0 else (fac - left["pos"]) / span
    shaped = t * t * (3.0 - 2.0 * t) if interpolation == "ease" else t
    alpha = left["alpha"] + (right["alpha"] - left["alpha"]) * t

    if interpolation == "constant":
        return list(left["color"]), alpha

    if color_mode == "hsv":
        h0, s0, v0 = colorsys.rgb_to_hsv(*left["color"])
        h1, s1, v1 = colorsys.rgb_to_hsv(*right["color"])
        if s0 == 0.0:
            h0 = h1
        if s1 == 0.0:
            h1 = h0
        h = (h0 + _hue_delta(h0, h1, hue_interp) * shaped) % 1.0
        s = s0 + (s1 - s0) * shaped
        v = v0 + (v1 - v0) * shaped
        return list(colorsys.hsv_to_rgb(h, s, v)), alpha

    color = [
        left["color"][i] + (right["color"][i] - left["color"][i]) * shaped
        for i in range(3)
    ]
    return color, alpha


def _eval_ramp(plan, ctx, fixture_pair, args, state):
    color, alpha = _ramp_eval(
        plan.holders["stops"].value,
        _clamp01(args[0]),
        plan.holders["interpolation"].value,
        plan.holders["color_mode"].value,
        plan.holders["hue_interp"].value,
    )
    return [color, alpha]


_EVALUATORS = {
    "input.current_look": _eval_current_look,
    "input.audio": _eval_audio,
    "input.value": _eval_value,
    "input.color": _eval_color,
    "input.time": _eval_time,
    "input.fixture": _eval_fixture,
    "input.button": _eval_button,
    "math.math": _eval_math,
    "math.clamp": _eval_clamp,
    "math.map_range": _eval_map_range,
    "math.mix": _eval_mix,
    "trigger.threshold": _eval_threshold,
    "trigger.every_nth": _eval_every_nth,
    "trigger.counter": _eval_counter,
    "trigger.timer": _eval_timer,
    "trigger.random": _eval_random,
    "trigger.drop": _eval_drop,
    "shape.flash": _eval_flash,
    "shape.strobe": _eval_strobe,
    "shape.wave": _eval_wave,
    "shape.smooth": _eval_smooth,
    "color.mix": _eval_color_mix,
    "color.ramp": _eval_ramp,
    "color.combine_hsv": _eval_combine_hsv,
    "color.combine_rgb": _eval_combine_rgb,
    "color.separate_rgb": _eval_separate_rgb,
    "color.hue_shift": _eval_hue_shift,
    "dmx.select": _eval_dmx_select,
}


def _matches_target(target: str, fx: dict[str, Any], index: int) -> bool:
    mode = fx.get("mode", "DRGBW")
    x = float(fx.get("x", 0.5))
    if target == "all":
        return True
    if target == "washes":
        return mode != "MOVING"
    if target == "heads":
        return mode == "MOVING"
    if target == "left":
        return x < 0.5
    if target == "right":
        return x >= 0.5
    if target == "even":
        return index % 2 == 0
    if target == "odd":
        return index % 2 == 1
    return False


def _sanitize_output(value: Any) -> Any:
    if isinstance(value, list):
        return [_finite(part) for part in value]
    return _finite(value)


# ---------------------------------------------------------------------------
# Compiled graph
# ---------------------------------------------------------------------------

class CompiledGraph:
    def __init__(self, graph: dict, plans: list[_NodePlan], by_id: dict[int, _NodePlan]) -> None:
        self.graph = graph
        self._plans = plans
        self._by_id = by_id
        self._light_outputs = sorted(
            (plan for plan in plans if plan.node_type == "output.light"),
            key=lambda plan: plan.node_id,
        )
        self._dmx_outputs = sorted(
            (plan for plan in plans if plan.node_type == "output.dmx"),
            key=lambda plan: plan.node_id,
        )
        self._state: dict[tuple[int, Any], dict[str, Any]] = {}
        self._slow_streak = 0

    # -- evaluation ---------------------------------------------------------

    def _eval_node(
        self,
        plan: _NodePlan,
        fixture_id: Any,
        fixture_pair: tuple[int, dict[str, Any]],
        ctx: Any,
        memo: dict,
    ) -> list:
        key = (plan.topo_idx, fixture_id if plan.fixture_dep else None)
        cached = memo.get(key)
        if cached is not None:
            return cached
        args = []
        for spec in plan.inputs:
            if spec.link is not None:
                source, slot = spec.link
                output = self._eval_node(source, fixture_id, fixture_pair, ctx, memo)
                args.append(output[slot])
            elif spec.holder is not None:
                args.append(spec.holder.value)
            else:
                args.append(spec.constant)
        outputs = plan.fn(plan, ctx, fixture_pair, args, self._state.setdefault(key, {}))
        outputs = [_sanitize_output(value) for value in outputs]
        memo[key] = outputs
        return outputs

    def evaluate(self, ctx: Any) -> list[tuple[dict[str, Any], list[float]]]:
        """Return semantic values for every audio_sync fixture (fresh list)."""
        return self._evaluate_fixture_outputs(ctx, {})

    def _evaluate_fixture_outputs(
        self,
        ctx: Any,
        memo: dict,
    ) -> list[tuple[dict[str, Any], list[float]]]:
        result: list[tuple[dict[str, Any], list[float]]] = []
        light_targets = []
        for output in self._light_outputs:
            target_spec = output.inputs[5] if len(output.inputs) > 5 else None
            light_targets.append((
                output,
                frozenset(target_spec.link[0].channels)
                if target_spec is not None and target_spec.link is not None
                else None,
            ))
        for index, fx in ctx.fixtures:
            if not fx.get("audio_sync", True):
                continue
            fixture_id = fx.get("id", index)
            values = [0.0, 1.0, 1.0, 1.0, 0.0, 0.5, 0.5]
            first_channel = (
                (int(fx.get("universe", 1)) - 1) * 512
                + int(fx.get("start_addr", 1))
            )
            for output, target_channels in light_targets:
                if target_channels is not None:
                    if first_channel not in target_channels:
                        continue
                elif not _matches_target(output.holders["target"].value, fx, index):
                    continue
                for slot, spec in enumerate(output.inputs):
                    if slot == 5 or spec.link is None:
                        continue
                    source, source_slot = spec.link
                    evaluated = self._eval_node(
                        source, fixture_id, (index, fx), ctx, memo
                    )
                    value = evaluated[source_slot]
                    if slot == 0:
                        values[0] = _clamp01(value)
                    elif slot == 1:
                        if isinstance(value, list):
                            values[1] = _clamp01(value[0])
                            values[2] = _clamp01(value[1])
                            values[3] = _clamp01(value[2])
                        else:
                            grey = _clamp01(value)
                            values[1] = values[2] = values[3] = grey
                    elif slot == 2:
                        values[4] = _clamp01(value)
                    elif slot == 3:
                        values[5] = _clamp01(value)
                    elif slot == 4:
                        values[6] = _clamp01(value)
            result.append((fx, values))
        return result

    def _evaluate_raw_dmx(self, ctx: Any, memo: dict) -> dict[int, int]:
        protected = getattr(ctx, "protected_channels", None) or set()
        guard = getattr(ctx, "flash_guard", None)
        guard_raw = bool(getattr(ctx, "guard_raw_dmx", True))
        raw: dict[int, int] = {}
        for output in self._dmx_outputs:
            if len(output.inputs) < 2:
                continue
            target_spec = output.inputs[1]
            if target_spec.link is None:
                continue
            selector = target_spec.link[0]
            channels = selector.channels
            if not channels:
                continue
            data_spec = output.inputs[0]
            if data_spec.link is not None:
                source, source_slot = data_spec.link
                evaluated = self._eval_node(source, None, (0, {}), ctx, memo)
                value = evaluated[source_slot] if source_slot < len(evaluated) else 0.0
            elif data_spec.holder is not None:
                value = data_spec.holder.value
            elif data_spec.constant is not None:
                value = data_spec.constant
            else:
                value = 0.0
            value = _clamp01(value)
            if guard is not None and guard_raw:
                value = _clamp01(guard.apply(
                    ("dmx", output.node_id),
                    ctx.now,
                    value,
                    1.0,
                    1.0,
                    1.0,
                    1.0,
                ))
            byte = max(0, min(255, int(round(value * 255.0))))
            for channel in channels:
                if channel in protected:
                    continue
                raw[channel] = byte
        return raw

    def selected_raw_channels(self) -> set[int]:
        """Every channel a connected DMX Output currently selects."""
        channels: set[int] = set()
        for output in self._dmx_outputs:
            if len(output.inputs) < 2:
                continue
            target_spec = output.inputs[1]
            if target_spec.link is not None:
                channels.update(target_spec.link[0].channels)
        return channels

    def frame_split(
        self,
        ctx: Any,
    ) -> tuple[list[tuple[int, int]], dict[int, int]]:
        """Evaluate one frame once; return fixture channels and raw DMX bytes."""
        started = time.perf_counter()
        memo: dict = {}
        values = self._evaluate_fixture_outputs(ctx, memo)
        guard = getattr(ctx, "flash_guard", None)
        if guard is not None:
            for fx, fixture_values in values:
                fixture_values[0] = _clamp01(guard.apply(
                    fx.get("id"),
                    ctx.now,
                    fixture_values[0],
                    fixture_values[1],
                    fixture_values[2],
                    fixture_values[3],
                    fixture_values[4],
                ))
        channels: list[tuple[int, int]] = []
        for fx, fixture_values in values:
            channels.extend(fixture_channels_from_values(fx, fixture_values))
        raw = self._evaluate_raw_dmx(ctx, memo)
        elapsed = time.perf_counter() - started
        if elapsed > 0.008:
            self._slow_streak += 1
            if self._slow_streak >= 10:
                raise GraphError("graph too slow")
        else:
            self._slow_streak = 0
        return channels, raw

    def frame(self, ctx: Any) -> list[tuple[int, int]]:
        """Evaluate one frame and return a fresh (global_channel, byte) list."""
        channels, raw = self.frame_split(ctx)
        channels.extend(sorted(raw.items()))
        return channels

    # -- live params --------------------------------------------------------

    def set_param(self, node_id: Any, key: Any, value: Any) -> Any:
        if isinstance(node_id, bool) or not isinstance(node_id, int):
            raise GraphError("node id must be an integer")
        plan = self._by_id.get(node_id)
        if plan is None:
            raise GraphError(f"unknown node id {node_id}")
        if not isinstance(key, str):
            raise GraphError("param key must be a string")
        holder = plan.holders.get(key)
        if holder is None:
            raise GraphError(f"node {node_id} has no param '{key}'")
        definition = _param_definitions(plan.node["type"]).get(key)
        if definition is None:
            input_def = _widget_input(plan.node["type"], key)
            if input_def is None:
                raise GraphError(f"node {node_id} has no param '{key}'")
            normalized = _normalize_widget(input_def, value)
        else:
            normalized = _normalize_param(definition, value)
        new_channels: tuple[int, ...] | None = None
        if plan.node_type == "dmx.select" and key in SELECT_PARAM_KEYS:
            candidate = copy.deepcopy(plan.node["params"])
            candidate[key] = normalized
            new_channels = select_channels(
                candidate["universe"],
                candidate["channel"],
                candidate["limit_from"],
                candidate["limit_to"],
            )
        holder.value = normalized
        plan.node["params"][key] = copy.deepcopy(normalized)
        if new_channels is not None:
            plan.channels = new_channels
        return normalized

    def prune_fixtures(self, live_ids: set) -> None:
        for key in list(self._state):
            if key[1] is not None and key[1] not in live_ids:
                del self._state[key]


def _param_definitions(node_type: str) -> dict[str, dict]:
    return {item["key"]: item for item in CATALOG_BY_TYPE[node_type]["params"]}


def _widget_input(node_type: str, key: str) -> dict | None:
    for item in CATALOG_BY_TYPE[node_type]["inputs"]:
        if item["key"] == key and item.get("widget"):
            return item
    return None


# ---------------------------------------------------------------------------
# Compilation
# ---------------------------------------------------------------------------

def _normalize_node(raw: Any, catalog: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise GraphError("every node must be an object")
    node_id = raw.get("id")
    if isinstance(node_id, bool) or not isinstance(node_id, int):
        raise GraphError("node id must be an integer")
    if not 1 <= node_id <= MAX_NODE_ID:
        raise GraphError(f"node id {node_id} is outside 1..{MAX_NODE_ID}")
    node_type = raw.get("type")
    entry = catalog.get(node_type) if isinstance(node_type, str) else None
    if entry is None:
        raise GraphError(f"unknown node type '{node_type}'")

    raw_params = raw.get("params", {})
    if not isinstance(raw_params, dict):
        raise GraphError(f"node {node_id} params must be an object")

    param_defs = {item["key"]: item for item in entry["params"]}
    widget_defs = {item["key"]: item for item in entry["inputs"] if item.get("widget")}
    allowed = set(param_defs) | set(widget_defs)
    for key in raw_params:
        if key not in allowed:
            raise GraphError(f"node {node_id} has unknown param '{key}'")

    params: dict[str, Any] = {}
    for key, definition in param_defs.items():
        value = raw_params.get(key, definition["default"])
        try:
            params[key] = _normalize_param(definition, copy.deepcopy(value))
        except GraphError as exc:
            if definition["kind"] == "expr":
                raise GraphError(f"node {node_id} field '{key}': {exc}") from exc
            raise
    for key, input_def in widget_defs.items():
        if key in raw_params:
            params[key] = _normalize_widget(input_def, raw_params[key])
        else:
            params[key] = _normalize_widget(
                input_def, copy.deepcopy(input_def["default"])
            )

    return {
        "id": node_id,
        "type": node_type,
        "x": _coord(raw.get("x", 0.0)),
        "y": _coord(raw.get("y", 0.0)),
        "params": params,
    }


def _normalize_links(
    raw_links: list[Any],
    nodes: dict[int, dict[str, Any]],
    catalog: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    links: list[dict[str, Any]] = []
    used_inputs: set[tuple[int, int]] = set()
    for raw in raw_links:
        if not isinstance(raw, dict):
            raise GraphError("every link must be an object")
        source = raw.get("from")
        target = raw.get("to")
        if not isinstance(source, (list, tuple)) or len(source) != 2:
            raise GraphError("link 'from' must be [node_id, slot_index]")
        if not isinstance(target, (list, tuple)) or len(target) != 2:
            raise GraphError("link 'to' must be [node_id, slot_index]")
        source_id, source_slot = source
        target_id, target_slot = target
        for number in (source_id, source_slot, target_id, target_slot):
            if isinstance(number, bool) or not isinstance(number, int):
                raise GraphError("link ids and slot indexes must be integers")
        if source_id not in nodes:
            raise GraphError(f"link references missing node {source_id}")
        if target_id not in nodes:
            raise GraphError(f"link references missing node {target_id}")
        source_entry = catalog[nodes[source_id]["type"]]
        target_entry = catalog[nodes[target_id]["type"]]
        if not 0 <= source_slot < len(source_entry["outputs"]):
            raise GraphError(f"node {source_id} has no output slot {source_slot}")
        if not 0 <= target_slot < len(target_entry["inputs"]):
            raise GraphError(f"node {target_id} has no input slot {target_slot}")
        key = (target_id, target_slot)
        if key in used_inputs:
            raise GraphError(f"node {target_id} input {target_slot} already has a link")
        used_inputs.add(key)
        source_type = source_entry["outputs"][source_slot]["type"]
        target_type = target_entry["inputs"][target_slot]["type"]
        if source_type == DMX or target_type == DMX:
            if source_type != DMX or target_type != DMX:
                raise GraphError("DMX Target can only connect to DMX Target")
        else:
            if source_type == COLOR and target_type == FLOAT:
                raise GraphError(
                    f"color output on node {source_id} cannot feed a float input on node {target_id}"
                )
            if source_type not in (FLOAT, COLOR) or target_type not in (FLOAT, COLOR):
                raise GraphError("unknown slot type")
        links.append({
            "from": [source_id, source_slot],
            "to": [target_id, target_slot],
        })
    return links


def _topological_order(
    nodes: dict[int, dict[str, Any]],
    links: list[dict[str, Any]],
) -> list[int]:
    adjacency: dict[int, list[int]] = {node_id: [] for node_id in nodes}
    in_degree: dict[int, int] = {node_id: 0 for node_id in nodes}
    for link in links:
        source, target = link["from"][0], link["to"][0]
        adjacency[source].append(target)
        in_degree[target] += 1
    queue = deque(node_id for node_id in nodes if in_degree[node_id] == 0)
    order: list[int] = []
    while queue:
        node_id = queue.popleft()
        order.append(node_id)
        for target in adjacency[node_id]:
            in_degree[target] -= 1
            if in_degree[target] == 0:
                queue.append(target)
    if len(order) != len(nodes):
        cycle = [str(node_id) for node_id in nodes if in_degree[node_id] > 0]
        raise GraphError(f"cycle detected: nodes {', '.join(cycle)}")
    return order


def compile_graph(graph_json: Any, catalog: dict[str, dict[str, Any]] | None = None) -> CompiledGraph:
    if catalog is None:
        catalog = CATALOG_BY_TYPE
    if not isinstance(graph_json, dict):
        raise GraphError("graph must be an object")
    try:
        encoded = json.dumps(graph_json, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise GraphError(f"graph is not valid JSON: {exc}") from exc
    if len(encoded.encode("utf-8")) > MAX_GRAPH_BYTES:
        raise GraphError("graph JSON is larger than 256 KB")

    version = graph_json.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version != 1:
        raise GraphError("graph version must be 1")

    raw_nodes = graph_json.get("nodes")
    raw_links = graph_json.get("links")
    if not isinstance(raw_nodes, list):
        raise GraphError("graph nodes must be a list")
    if not isinstance(raw_links, list):
        raise GraphError("graph links must be a list")
    if len(raw_nodes) > MAX_NODES:
        raise GraphError(f"graph has more than {MAX_NODES} nodes")
    if len(raw_links) > MAX_LINKS:
        raise GraphError(f"graph has more than {MAX_LINKS} links")

    nodes: dict[int, dict[str, Any]] = {}
    for raw in raw_nodes:
        node = _normalize_node(raw, catalog)
        if node["id"] in nodes:
            raise GraphError(f"duplicate node id {node['id']}")
        nodes[node["id"]] = node

    links = _normalize_links(raw_links, nodes, catalog)
    order = _topological_order(nodes, links)

    light_count = sum(1 for node in nodes.values() if node["type"] == "output.light")
    if light_count > MAX_LIGHT_OUTPUTS:
        raise GraphError(
            f"graph has {light_count} Light Output nodes; the maximum is {MAX_LIGHT_OUTPUTS}"
        )
    dmx_count = sum(1 for node in nodes.values() if node["type"] == "output.dmx")
    if dmx_count > MAX_DMX_OUTPUTS:
        raise GraphError(
            f"graph has {dmx_count} DMX Output nodes; the maximum is {MAX_DMX_OUTPUTS}"
        )

    incoming: dict[tuple[int, int], tuple[int, int]] = {}
    for link in links:
        incoming[(link["to"][0], link["to"][1])] = (
            link["from"][0], link["from"][1]
        )

    plans: list[_NodePlan] = []
    by_id: dict[int, _NodePlan] = {}
    for topo_idx, node_id in enumerate(order):
        node = nodes[node_id]
        entry = catalog[node["type"]]
        is_output = node["type"] in OUTPUT_TYPES
        param_defs = {item["key"]: item for item in entry["params"]}
        widget_defs = {item["key"]: item for item in entry["inputs"] if item.get("widget")}
        holders = {
            key: _Param(node["params"][key]) for key in param_defs
        }
        for key in widget_defs:
            if key in node["params"]:
                holders[key] = _Param(node["params"][key])

        inputs: list[_InputSpec] = []
        for slot, input_def in enumerate(entry["inputs"]):
            source = incoming.get((node_id, slot))
            if source is None:
                if input_def.get("widget") and input_def["key"] in holders:
                    inputs.append(_InputSpec(holder=holders[input_def["key"]]))
                elif is_output:
                    inputs.append(_InputSpec())
                elif input_def["key"] in holders:
                    inputs.append(_InputSpec(holder=holders[input_def["key"]]))
                else:
                    constant = copy.deepcopy(input_def["default"])
                    inputs.append(_InputSpec(constant=constant))
            else:
                source_id, source_slot = source
                inputs.append(_InputSpec(link=(by_id[source_id], source_slot)))

        plan = _NodePlan(
            topo_idx,
            node,
            inputs,
            holders,
            _EVALUATORS.get(node["type"]) if not is_output else None,
            is_output,
        )
        if plan.fn is None and not is_output:
            raise GraphError(f"node type '{node['type']}' has no evaluator")
        if node["type"] == "dmx.select":
            try:
                plan.channels = select_channels(
                    node["params"]["universe"],
                    node["params"]["channel"],
                    node["params"]["limit_from"],
                    node["params"]["limit_to"],
                )
            except ExprError as exc:
                raise GraphError(f"node {node_id} selection: {exc}") from exc
        if not is_output:
            plan.fixture_dep = (
                node["type"] in ("input.current_look", "input.fixture")
                or (
                    node["type"] == "trigger.random"
                    and node["params"].get("per_fixture", False)
                )
                or any(
                    spec.link is not None and spec.link[0].fixture_dep
                    for spec in inputs
                )
            )
        plans.append(plan)
        by_id[node_id] = plan

    for plan in plans:
        if plan.node_type != "output.dmx" or not plan.inputs:
            continue
        data_spec = plan.inputs[0]
        if data_spec.link is None:
            continue
        if data_spec.link[0].fixture_dep:
            raise GraphError(
                "DMX Output 'Data' cannot depend on per-fixture nodes "
                "(Current Look, Fixture...). Use Audio, Value, Math or Trigger nodes."
            )

    normalized_graph = {
        "version": 1,
        "nodes": [nodes[node_id] for node_id in order],
        "links": links,
    }
    return CompiledGraph(normalized_graph, plans, by_id)


# ---------------------------------------------------------------------------
# Output mapping
# ---------------------------------------------------------------------------

def fixture_channels_from_values(fx: dict[str, Any], values: list[float]) -> list[tuple[int, int]]:
    offset = (int(fx["universe"]) - 1) * 512
    base = offset + int(fx["start_addr"])
    mode = fx.get("mode", "DRGBW")
    dimmer, r, g, b, white, pan, tilt = values

    if mode == "RGB":
        dim_byte = _byte(dimmer)
        return [
            (base, max(0, min(255, int(round(_finite(r) * dim_byte))))),
            (base + 1, max(0, min(255, int(round(_finite(g) * dim_byte))))),
            (base + 2, max(0, min(255, int(round(_finite(b) * dim_byte))))),
        ]

    dim = _byte(dimmer)
    red = _byte(r)
    green = _byte(g)
    blue = _byte(b)
    white_byte = _byte(white)

    if mode == "MOVING":
        return [
            (base, _byte(pan)),
            (base + 1, _byte(tilt)),
            (base + 2, dim),
            (base + 3, red),
            (base + 4, green),
            (base + 5, blue),
            (base + 6, white_byte),
        ]

    return [
        (base, dim),
        (base + 1, red),
        (base + 2, green),
        (base + 3, blue),
        (base + 4, white_byte),
    ]


# ---------------------------------------------------------------------------
# Flash safety
# ---------------------------------------------------------------------------

def parse_max_flash_hz(value: Any) -> float | None:
    """Read nodes.max_flash_hz once at startup.

    0 / null / false disable the guard; a negative number or text warns and
    falls back to 3.0.
    """
    if value is None or value is False:
        return None
    if isinstance(value, bool):  # True
        return 1.0
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            print(f"[Nodes] Invalid max_flash_hz {value!r}; using 3.0")
            return 3.0
        if number == 0:
            return None
        if number < 0:
            print(f"[Nodes] Invalid max_flash_hz {value!r}; using 3.0")
            return 3.0
        return number
    print(f"[Nodes] Invalid max_flash_hz {value!r}; using 3.0")
    return 3.0


def parse_guard_raw_dmx(value: Any) -> bool:
    """Read nodes.guard_raw_dmx once at startup (default true)."""
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    print(f"[Nodes] Invalid guard_raw_dmx {value!r}; using true")
    return True


class FlashGuard:
    """Per-fixture brightness flash limiter (state lives here, not in app)."""

    def __init__(self, max_flash_hz: float | None) -> None:
        self.limit = None if max_flash_hz is None else float(max_flash_hz)
        self._samples: dict[Any, deque] = {}
        self._flashes: dict[Any, deque] = {}
        self._dimmers: dict[Any, deque] = {}
        self._active: dict[Any, bool] = {}
        self._below_since: dict[Any, float | None] = {}
        self._armed: dict[Any, bool] = {}

    @property
    def active(self) -> bool:
        return any(self._active.values())

    def reset(self) -> None:
        self._samples.clear()
        self._flashes.clear()
        self._dimmers.clear()
        self._active.clear()
        self._below_since.clear()
        self._armed.clear()

    def apply(
        self,
        fixture_id: Any,
        now: float,
        dimmer: float,
        r: float,
        g: float,
        b: float,
        white: float,
    ) -> float:
        if self.limit is None:
            return dimmer

        dimmer = _clamp01(dimmer)
        luminance = _clamp01(dimmer * max(_finite(r), _finite(g), _finite(b), _finite(white)))

        samples = self._samples.setdefault(fixture_id, deque())
        samples.append((now, luminance))
        while samples and samples[0][0] < now - 0.1:
            samples.popleft()
        if len(samples) >= 2:
            previous_l = samples[-2][1]
            recent_min = min(sample[1] for sample in samples)
            armed = self._armed.get(fixture_id, True)
            if luminance < previous_l:
                armed = True
            if armed and (luminance - previous_l >= 0.4 or luminance - recent_min >= 0.4):
                flashes = self._flashes.setdefault(fixture_id, deque())
                flashes.append(now)
                self._armed[fixture_id] = False
            else:
                self._armed[fixture_id] = armed
        else:
            self._armed.setdefault(fixture_id, True)

        flashes = self._flashes.setdefault(fixture_id, deque())
        while flashes and flashes[0] < now - 1.0:
            flashes.popleft()
        active = self._active.get(fixture_id, False)
        if len(flashes) > self.limit:
            active = True
            self._below_since[fixture_id] = None
        elif active:
            below_since = self._below_since.get(fixture_id)
            if below_since is None:
                below_since = now
                self._below_since[fixture_id] = now
            if now - below_since >= 1.0:
                active = False
                self._below_since[fixture_id] = None
        self._active[fixture_id] = active

        history = self._dimmers.setdefault(fixture_id, deque())
        history.append((now, dimmer))
        while history and history[0][0] < now - 1.0:
            history.popleft()
        if active and history:
            return sum(value for _t, value in history) / len(history)
        return dimmer


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------

def load_graph_file(path: str | os.PathLike[str]) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def save_graph_file(path: str | os.PathLike[str], graph: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    text = json.dumps(graph, indent=2)
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, target)


# ---------------------------------------------------------------------------
# Runtime owned by RigState
# ---------------------------------------------------------------------------

class NodeRuntime:
    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        nodes_config: dict[str, Any] | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else None
        config = nodes_config if isinstance(nodes_config, dict) else {}
        self.enabled = config.get("enable_on_start", False) is True
        self.max_flash_hz = parse_max_flash_hz(config.get("max_flash_hz", 3.0))
        if self.max_flash_hz is None:
            print("[Nodes] Flash limit is disabled")
        elif self.max_flash_hz > 3.0:
            print(
                f"[Nodes] Flash limit is {self.max_flash_hz:.1f} per second (default 3.0)"
            )
        self.guard = FlashGuard(self.max_flash_hz)
        self.guard_raw_dmx = parse_guard_raw_dmx(config.get("guard_raw_dmx", True))
        if not self.guard_raw_dmx:
            print("[Nodes] Raw DMX flash guard is disabled")
        self.raw_written: set[int] = set()
        self.enabled = bool(self.enabled)

        self.fault: str | None = None
        self.graph_rev = 0
        self._pending_save = False
        self._save_due = 0.0
        self._last_frame_now: float | None = None
        self._fixtures_obj: Any = None
        self._fixture_pairs: list[tuple[int, dict[str, Any]]] = []
        self._fixture_ids: set[Any] = set()
        self._protected_channels: set[int] = set()
        self.rng = rng if rng is not None else random.Random()
        self.buttons: dict[Any, bool] = {}

        graph: dict[str, Any] | None = None
        fault: str | None = None
        if self.path is not None and self.path.exists():
            try:
                graph = load_graph_file(self.path)
            except Exception as exc:
                fault = f"nodes.json: {exc}"
                self._backup_corrupt()
                graph = copy.deepcopy(STARTER_GRAPH)
        else:
            graph = copy.deepcopy(STARTER_GRAPH)

        try:
            compiled = compile_graph(graph)
        except Exception as exc:
            if fault is None:
                fault = f"nodes.json: {exc}"
            compiled = compile_graph(copy.deepcopy(STARTER_GRAPH))
        self.compiled: CompiledGraph | None = compiled
        self.graph: dict[str, Any] = compiled.graph
        self.fault = fault

    # -- persistence --------------------------------------------------------

    def _backup_corrupt(self) -> None:
        if self.path is None:
            return
        backup = self.path.with_name(self.path.name + ".bak")
        try:
            backup.write_text(self.path.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception as exc:
            print(f"[Nodes] Could not back up {self.path.name}: {exc}")

    def _save_now(self) -> None:
        if self.path is None:
            self._pending_save = False
            return
        save_graph_file(self.path, self.graph)
        self._pending_save = False

    def _maybe_save(self, now: float) -> None:
        if not self._pending_save or now < self._save_due:
            return
        try:
            self._save_now()
        except Exception as exc:
            print(f"[Nodes] Failed to save nodes.json: {exc}")
            self._save_due = now + 1.0

    def flush(self) -> None:
        if not self._pending_save:
            return
        try:
            self._save_now()
        except Exception as exc:
            print(f"[Nodes] Failed to save nodes.json: {exc}")

    # -- controls -----------------------------------------------------------

    def set_graph(self, graph_json: Any) -> None:
        compiled = compile_graph(graph_json)
        self.compiled = compiled
        self.graph = compiled.graph
        self.graph_rev += 1
        self.fault = None
        self.guard.reset()
        self.buttons.clear()
        self._last_frame_now = None
        self._pending_save = True
        self._save_due = 0.0
        try:
            self._save_now()
        except Exception as exc:
            print(f"[Nodes] Failed to save nodes.json: {exc}")

    def set_param(self, node_id: Any, key: Any, value: Any, now: float | None = None) -> Any:
        if self.compiled is None:
            raise GraphError("no graph is loaded")
        normalized = self.compiled.set_param(node_id, key, value)
        if now is None:
            now = time.monotonic()
        self._pending_save = True
        self._save_due = float(now) + 1.0
        return normalized

    def take_raw_release(self) -> list[tuple[int, int]]:
        """Zero every channel this runtime wrote raw, once, and clear them."""
        zeros = [(channel, 0) for channel in sorted(self.raw_written)]
        self.raw_written.clear()
        return zeros

    def raw_channel_keys(self) -> set[int]:
        """Channels written or currently selected by DMX Outputs."""
        keys = set(self.raw_written)
        if self.compiled is not None:
            keys.update(self.compiled.selected_raw_channels())
        return keys

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        self.fault = None
        self.guard.reset()
        self._last_frame_now = None

    def latch_fault(self, exc: BaseException) -> None:
        if self.fault is None:
            self.fault = str(exc)
            print(f"[Nodes] Fault: {self.fault}")

    @property
    def guard_active(self) -> bool:
        return self.guard.active

    # -- frame --------------------------------------------------------------

    def _refresh_fixtures(self, fixtures: Any) -> None:
        if fixtures is self._fixtures_obj:
            return
        self._fixtures_obj = fixtures
        self._fixture_pairs = [
            (index, fx) for index, fx in enumerate(fixtures)
        ]
        live_ids = {fx.get("id", index) for index, fx in self._fixture_pairs}
        self._fixture_ids = live_ids
        protected: set[int] = set()
        widths = {"RGB": 3, "DRGBW": 5, "MOVING": 7}
        for _index, fx in self._fixture_pairs:
            if fx.get("audio_sync", True):
                continue
            try:
                universe = max(1, min(4, int(fx.get("universe", 1))))
                start = max(1, min(512, int(fx.get("start_addr", 1))))
            except (TypeError, ValueError):
                continue
            width = widths.get(str(fx.get("mode", "DRGBW")).upper(), 5)
            base = (universe - 1) * 512 + start
            protected.update(base + offset for offset in range(width))
        self._protected_channels = protected
        if self.compiled is not None:
            self.compiled.prune_fixtures(live_ids)

    def frame(
        self,
        now: float,
        phase: float,
        state: Any,
        look,
    ) -> list[tuple[int, int]]:
        self._maybe_save(now)
        compiled = self.compiled
        if compiled is None:
            return []
        self._refresh_fixtures(getattr(state, "fixtures", []))

        last = self._last_frame_now
        if last is None:
            dt = 0.0
            resumed = True
        else:
            gap = now - last
            dt = max(0.0, min(0.25, gap))
            resumed = gap > 0.5
        if resumed:
            self.guard.reset()

        ctx = _RuntimeContext(
            now=now,
            dt=dt,
            resumed=resumed,
            bass=getattr(state, "bass", 0.0),
            mid=getattr(state, "mid", 0.0),
            high=getattr(state, "high", 0.0),
            beat=getattr(state, "beat", 0.0),
            presence=getattr(state, "presence", 1.0),
            beat_count=getattr(state, "beat_count", 0),
            fixtures=self._fixture_pairs,
            look=lambda fx, index: look(fx, index, phase),
            buttons=self.buttons,
            max_flash_hz=self.max_flash_hz,
            rng=self.rng,
            protected_channels=self._protected_channels,
            guard_raw_dmx=self.guard_raw_dmx,
        )
        ctx.flash_guard = self.guard
        try:
            channels, raw_now = compiled.frame_split(ctx)
            release = self.raw_written - set(raw_now)
            self.raw_written = set(raw_now)
            updates = [(channel, 0) for channel in sorted(release)]
            updates.extend(channels)
            updates.extend(sorted(raw_now.items()))
            return updates
        finally:
            self._last_frame_now = now


class _RuntimeContext:
    __slots__ = (
        "now", "dt", "resumed", "bass", "mid", "high", "beat", "presence",
        "beat_count", "fixtures", "look", "buttons", "max_flash_hz", "rng",
        "flash_guard", "protected_channels", "guard_raw_dmx",
    )

    def __init__(self, **values) -> None:
        for key, value in values.items():
            setattr(self, key, value)
        self.flash_guard = None
