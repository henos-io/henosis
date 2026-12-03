from __future__ import annotations

import json

import pytest

from henosis.engine import geo

ADELAIDE = (138.6007, -34.9285)
MELBOURNE = (144.9631, -37.8136)
SQUARE = {
    "type": "Polygon",
    "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]],
}


def test_haversine_matches_known_city_distance() -> None:
    assert geo.haversine_km(ADELAIDE, MELBOURNE) == pytest.approx(654, abs=5)


def test_parse_accepts_json_text_dict_and_feature() -> None:
    point = {"type": "Point", "coordinates": [1.0, 2.0]}
    assert geo.parse(json.dumps(point)) == point
    assert geo.parse({"type": "Feature", "geometry": point}) == point
    assert geo.parse("not json") is None
    assert geo.parse(None) is None


def test_distance_to_line_uses_nearest_segment_not_vertex() -> None:
    line = {"type": "LineString", "coordinates": [[0.0, 0.0], [2.0, 0.0]]}
    # Directly above the middle of the segment: ~0.1 degree of latitude.
    assert geo.distance_km((1.0, 0.1), line) == pytest.approx(11.12, abs=0.05)


def test_distance_inside_polygon_is_zero() -> None:
    assert geo.distance_km((0.5, 0.5), SQUARE) == 0.0
    assert geo.distance_km((1.5, 0.5), SQUARE) == pytest.approx(55.6, abs=0.5)


def test_polygon_hole_is_outside() -> None:
    holed = {
        "type": "Polygon",
        "coordinates": [
            SQUARE["coordinates"][0],
            [[0.4, 0.4], [0.6, 0.4], [0.6, 0.6], [0.4, 0.6], [0.4, 0.4]],
        ],
    }
    assert not geo.within_polygon({"type": "Point", "coordinates": [0.5, 0.5]}, holed)
    assert geo.within_polygon({"type": "Point", "coordinates": [0.2, 0.2]}, holed)


def test_within_needs_every_vertex_inside() -> None:
    crossing = {"type": "LineString", "coordinates": [[0.5, 0.5], [1.5, 0.5]]}
    assert not geo.within_polygon(crossing, SQUARE)
    assert geo.within_bbox(crossing, 0.0, 0.0, 2.0, 1.0)
    assert not geo.within_bbox(crossing, 0.0, 0.0, 1.0, 1.0)


def test_geometry_distance_is_symmetric() -> None:
    a = {"type": "Point", "coordinates": [1.5, 0.5]}
    assert geo.geometry_distance_km(a, SQUARE) == pytest.approx(geo.geometry_distance_km(SQUARE, a))
