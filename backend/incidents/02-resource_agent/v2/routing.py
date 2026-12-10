import os
from dataclasses import dataclass
from math import isfinite
from urllib.parse import urlsplit

import requests

from ..v1.service import distance_km


ROAD_SNAP_LIMIT_METERS = 500


@dataclass(frozen=True)
class RoadCost:
    seconds: int
    meters: int


def road_table(pairs, base_url):
    """Return reachable coordinate pairs and a status for the configured OSRM service."""
    if not pairs:
        return {}, "NOT_NEEDED"
    if not base_url:
        return {}, "NOT_CONFIGURED"
    try:
        endpoint = urlsplit(base_url)
        endpoint.port  # Also validate a configured port before attempting requests.
    except ValueError:
        return {}, "INVALID_ENDPOINT"
    if (endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username
            or endpoint.password or endpoint.query or endpoint.fragment):
        return {}, "INVALID_ENDPOINT"

    origins = sorted({origin for origin, _ in pairs})
    destinations = sorted({destination for _, destination in pairs})
    costs = {}
    failed = False
    with requests.Session() as session:
        session.trust_env = False
        for i in range(0, len(origins), 20):
            for j in range(0, len(destinations), 30):
                starts, ends = origins[i:i + 20], destinations[j:j + 30]
                block = {(a, b) for a in starts for b in ends if (a, b) in pairs}
                if not block:
                    continue
                # Avoid sending irrelevant coordinates in sparse blocks.
                starts = [a for a in starts if any(a == start for start, _ in block)]
                ends = [b for b in ends if any(b == end for _, end in block)]
                try:
                    _read_block(session, base_url.rstrip("/"), starts, ends, block, costs)
                except requests.RequestException:
                    return costs, "PARTIAL" if costs else "UNAVAILABLE"
                except (ValueError, KeyError, TypeError, IndexError):
                    failed = True
    return costs, ("PARTIAL" if costs else "UNAVAILABLE") if failed else "OK"


def _read_block(session, base_url, starts, ends, block, costs):
    coords = ";".join(f"{lon},{lat}" for lon, lat in starts + ends)
    response = session.get(
        f"{base_url}/table/v1/driving/{coords}",
        params={
            "sources": ";".join(map(str, range(len(starts)))),
            "destinations": ";".join(map(str, range(len(starts), len(starts) + len(ends)))),
            "annotations": "duration,distance",
            "radiuses": ";".join([str(ROAD_SNAP_LIMIT_METERS)] * (len(starts) + len(ends))),
        },
        timeout=5,
        allow_redirects=False,
    )
    if response.status_code not in (200, 400):
        raise ValueError("unexpected OSRM Table status")
    table = response.json()
    if not isinstance(table, dict):
        raise ValueError("invalid OSRM Table response")
    if table.get("code") in {"NoSegment", "NoTable"}:
        if len(starts) == len(ends) == 1:
            return
        # An unsnappable point can invalidate the block. Isolate affected pairs.
        if len(starts) >= len(ends):
            cut = len(starts) // 2
            chunks = [(starts[:cut], ends), (starts[cut:], ends)]
        else:
            cut = len(ends) // 2
            chunks = [(starts, ends[:cut]), (starts, ends[cut:])]
        for subset_starts, subset_ends in chunks:
            if any((a, b) in block for a in subset_starts for b in subset_ends):
                _read_block(session, base_url, subset_starts, subset_ends, block, costs)
        return
    if table.get("code") != "Ok":
        raise ValueError("invalid OSRM Table response")
    results = {}
    for i, origin in enumerate(starts):
        for j, destination in enumerate(ends):
            pair = (origin, destination)
            if pair not in block:
                continue
            seconds, meters = table["durations"][i][j], table["distances"][i][j]
            if seconds is not None and meters is not None:
                if not all(type(value) in (float, int) and isfinite(value) and 0 <= value <= 1e9
                           for value in (seconds, meters)):
                    raise ValueError("invalid OSRM Table cost")
                results[pair] = RoadCost(round(seconds), round(meters))
    costs.update(results)


def road_route(start_lon, start_lat, end_lon, end_lat, *, base_url=None):
    fallback_distance = distance_km(start_lat, start_lon, end_lat, end_lon)
    fallback = {
        "distance_km": round(fallback_distance, 2), "duration_minutes": None,
        "geometry": [[float(start_lon), float(start_lat)], [float(end_lon), float(end_lat)]],
        "source": "STRAIGHT_LINE",
    }
    base = (base_url or os.getenv("OSRM_BASE_URL", "https://router.project-osrm.org")).rstrip("/")
    url = f"{base}/route/v1/driving/{float(start_lon)},{float(start_lat)};{float(end_lon)},{float(end_lat)}"
    params = {"overview": "simplified" if base_url else "full", "geometries": "geojson", "steps": "false"}
    try:
        if base_url:
            params["radiuses"] = f"{ROAD_SNAP_LIMIT_METERS};{ROAD_SNAP_LIMIT_METERS}"
            with requests.Session() as session:
                session.trust_env = False
                response = session.get(url, params=params, timeout=5, allow_redirects=False)
        else:
            response = requests.get(url, params=params, timeout=5)
        response.raise_for_status()
        route = (response.json().get("routes") or [])[0]
        geometry = route["geometry"]["coordinates"]
        if len(geometry) < 2:
            return fallback
        return {
            "distance_km": round(route["distance"] / 1000, 2),
            "duration_minutes": round(route["duration"] / 60, 1),
            "geometry": geometry, "source": "OSRM",
        }
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
        return fallback

