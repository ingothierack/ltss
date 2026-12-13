"""Tests for converting states to rows."""

from datetime import UTC, datetime
import json

import pytest

from custom_components.ltss.models import build_row
from homeassistant.core import State

TIME_FIRED = datetime(2026, 12, 1, 12, 0, 0, 123456, tzinfo=UTC)


def _row(state: State, *, with_location: bool = False):
    return build_row(
        state.entity_id, TIME_FIRED.timestamp(), state, with_location=with_location
    )


def test_basic_row() -> None:
    row = _row(State("sensor.temp", "21.5", {"unit_of_measurement": "°C"}))

    assert row is not None
    assert row["time"] == TIME_FIRED
    assert row["entity_id"] == "sensor.temp"
    assert row["state"] == "21.5"
    assert json.loads(row["attributes"]) == {"unit_of_measurement": "°C"}
    assert "location" not in row


def test_nul_characters() -> None:
    row = _row(
        State(
            "sensor.nul",
            "a\x00b",
            {
                "name": "c\x00d",
                "nested": {"k\x00": ["e\x00", 1, None]},
                "set": {"f\x00"},  # serialized by Home Assistant's encoder
            },
        )
    )

    assert row is not None
    assert row["state"] == "a\ufffdb"
    assert json.loads(row["attributes"]) == {
        "name": "c\ufffdd",
        "nested": {"k\ufffd": ["e\ufffd", 1, None]},
        "set": ["f\ufffd"],
    }
    assert b"\\u0000" not in row["attributes"]


def test_escaped_backslash_is_not_a_nul() -> None:
    # The text "\u0000" (backslash, u, 0000) is serialized as "\\u0000"
    row = _row(State("sensor.text", "on", {"text": "\\u0000"}))

    assert row is not None
    assert json.loads(row["attributes"]) == {"text": "\\u0000"}


def test_non_json_attributes_are_serialized_like_home_assistant() -> None:
    row = _row(State("sensor.set", "on", {"when": TIME_FIRED, "items": {1}}))

    assert row is not None
    assert json.loads(row["attributes"]) == {
        "when": TIME_FIRED.isoformat(),
        "items": [1],
    }


def test_unserializable_attributes_are_skipped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert _row(State("sensor.bad", "on", {"obj": object()})) is None
    assert "not JSON serializable" in caplog.text


@pytest.mark.parametrize(
    ("attributes", "location"),
    [
        ({"latitude": 52.5, "longitude": 13.4}, "SRID=4326;POINT(13.4 52.5)"),
        ({"latitude": 0.0, "longitude": 0}, "SRID=4326;POINT(0 0.0)"),
        ({"latitude": "52.5", "longitude": 13.4}, None),
        ({"latitude": True, "longitude": 13.4}, None),
        ({"latitude": 52.5}, None),
    ],
)
def test_location(attributes: dict, location: str | None) -> None:
    row = _row(State("device_tracker.phone", "home", attributes), with_location=True)

    assert row is not None
    assert row["location"] == location
    assert "latitude" not in json.loads(row["attributes"])
    assert "longitude" not in json.loads(row["attributes"])


def test_coordinates_kept_without_location_column() -> None:
    attributes = {"latitude": 52.5, "longitude": 13.4}
    row = _row(State("device_tracker.phone", "home", attributes))

    assert row is not None
    assert json.loads(row["attributes"]) == attributes
