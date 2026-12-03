"""Great-circle distance and containment over GeoJSON geometries in WGS84 lon/lat."""

from __future__ import annotations

import json
import math
from typing import Any

EARTH_RADIUS_KM = 6371.0088

Point = tuple[float, float]


def parse(geometry: Any) -> dict[str, Any] | None:
    """A GeoJSON geometry dict from a source value (JSON text or dict), or None."""
    if geometry is None:
        return None
    if isinstance(geometry, str):
        try:
            geometry = json.loads(geometry)
        except ValueError:
            return None
    if isinstance(geometry, dict) and geometry.get("type") == "Feature":
        geometry = geometry.get("geometry")
    if not isinstance(geometry, dict) or "coordinates" not in geometry:
        return None
    return geometry


def haversine_km(a: Point, b: Point) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(h)))


def _parts(geom: dict[str, Any]) -> tuple[list[Point], list[list[Point]], list[list[list[Point]]]]:
    """(points, lines, polygons) making up a geometry; polygons are lists of rings."""
    kind = geom.get("type")
    c: Any = geom.get("coordinates") or []
    pts: list[Point] = []
    lines: list[list[Point]] = []
    polys: list[list[list[Point]]] = []

    def pt(p: Any) -> Point:
        return (float(p[0]), float(p[1]))

    if kind == "Point":
        pts.append(pt(c))
    elif kind == "MultiPoint":
        pts.extend(pt(p) for p in c)
    elif kind == "LineString":
        lines.append([pt(p) for p in c])
    elif kind == "MultiLineString":
        lines.extend([pt(p) for p in ln] for ln in c)
    elif kind == "Polygon":
        polys.append([[pt(p) for p in ring] for ring in c])
    elif kind == "MultiPolygon":
        polys.extend([[pt(p) for p in ring] for ring in poly] for poly in c)
    elif kind == "GeometryCollection":
        for g in geom.get("geometries", []):
            p, ln, pg = _parts(g)
            pts.extend(p)
            lines.extend(ln)
            polys.extend(pg)
    return pts, lines, polys


def _segment_km(p: Point, a: Point, b: Point) -> float:
    """Distance from p to segment ab, projected locally (equirectangular) around p."""
    kx = math.cos(math.radians(p[1]))
    ax, ay = (a[0] - p[0]) * kx, a[1] - p[1]
    bx, by = (b[0] - p[0]) * kx, b[1] - p[1]
    dx, dy = bx - ax, by - ay
    seg2 = dx * dx + dy * dy
    t = 0.0 if seg2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg2))
    nearest = (p[0] + (ax + t * dx) / kx, p[1] + ay + t * dy)
    return haversine_km(p, nearest)


def _in_ring(p: Point, ring: list[Point]) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        (xi, yi), (xj, yj) = ring[i], ring[j]
        if (yi > p[1]) != (yj > p[1]) and p[0] < (xj - xi) * (p[1] - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _in_polygon(p: Point, rings: list[list[Point]]) -> bool:
    return bool(rings) and _in_ring(p, rings[0]) and not any(_in_ring(p, h) for h in rings[1:])


def distance_km(point: Point, geom: dict[str, Any]) -> float:
    """Shortest distance from a point to a geometry; 0 inside a polygon."""
    pts, lines, polys = _parts(geom)
    best = math.inf
    for q in pts:
        best = min(best, haversine_km(point, q))
    for line in lines:
        for a, b in zip(line, line[1:], strict=False):
            best = min(best, _segment_km(point, a, b))
        if len(line) == 1:
            best = min(best, haversine_km(point, line[0]))
    for rings in polys:
        if _in_polygon(point, rings):
            return 0.0
        for ring in rings:
            for a, b in zip(ring, ring[1:], strict=False):
                best = min(best, _segment_km(point, a, b))
    return best


def vertices(geom: dict[str, Any]) -> list[Point]:
    pts, lines, polys = _parts(geom)
    return pts + [p for ln in lines for p in ln] + [p for pg in polys for r in pg for p in r]


def geometry_distance_km(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Shortest distance between two geometries, measured from each one's vertices."""
    best = min((distance_km(p, b) for p in vertices(a)), default=math.inf)
    if best == 0.0:
        return 0.0
    return min(best, min((distance_km(p, a) for p in vertices(b)), default=math.inf))


def within_polygon(geom: dict[str, Any], area: dict[str, Any]) -> bool:
    """True when every vertex of `geom` lies inside the polygon(s) of `area`."""
    _, _, polys = _parts(area)
    pts = vertices(geom)
    return bool(polys and pts) and all(any(_in_polygon(p, r) for r in polys) for p in pts)


def within_bbox(geom: dict[str, Any], west: float, south: float, east: float, north: float) -> bool:
    pts = vertices(geom)
    return bool(pts) and all(west <= x <= east and south <= y <= north for x, y in pts)
