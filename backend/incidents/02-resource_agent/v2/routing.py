import os

import requests

from ..v1.service import distance_km


def road_route(start_lon, start_lat, end_lon, end_lat):
    fallback_distance = distance_km(start_lat, start_lon, end_lat, end_lon)
    fallback = {
        "distance_km": round(fallback_distance, 2), "duration_minutes": None,
        "geometry": [[float(start_lon), float(start_lat)], [float(end_lon), float(end_lat)]],
        "source": "STRAIGHT_LINE",
    }
    base = os.getenv("OSRM_BASE_URL", "https://router.project-osrm.org").rstrip("/")
    try:
        response = requests.get(
            f"{base}/route/v1/driving/{float(start_lon)},{float(start_lat)};{float(end_lon)},{float(end_lat)}",
            params={"overview": "full", "geometries": "geojson", "steps": "false"}, timeout=5,
        )
        response.raise_for_status()
        route = (response.json().get("routes") or [])[0]
        return {
            "distance_km": round(route["distance"] / 1000, 2),
            "duration_minutes": round(route["duration"] / 60, 1),
            "geometry": route["geometry"]["coordinates"], "source": "OSRM",
        }
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
        return fallback

