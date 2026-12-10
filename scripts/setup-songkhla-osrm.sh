#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
data="$PWD/.osrm-data"
image="${OSRM_IMAGE:-ghcr.io/project-osrm/osrm-backend@sha256:e1929ae2818226284d7ef007329098a30851c11528ab3712bc9c8d68da78278b}"
mkdir -p "$data"

if [[ ! -s "$data/graph/songkhla.osrm.hsgr" ]]; then
  if [[ ! -s "$data/thailand.osm.pbf" ]]; then
    curl --fail --location --retry 2 --show-error \
      https://download.geofabrik.de/asia/thailand-latest.osm.pbf \
      --output "$data/thailand.osm.pbf.part"
    mv "$data/thailand.osm.pbf.part" "$data/thailand.osm.pbf"
  fi

  work="$(mktemp -d "$data/build.XXXXXX")"
  trap 'rm -rf -- "$work"' EXIT
  if command -v osmium >/dev/null 2>&1; then
    osmium extract -b 99.55,5.98,101.55,8.0 -s smart \
      "$data/thailand.osm.pbf" -o "$work/songkhla.osm.pbf"
  else
    docker run --rm -v "$data/thailand.osm.pbf:/source.osm.pbf:ro" -v "$work:/work" debian:bookworm-slim \
      sh -ec 'apt-get update -qq && apt-get install -qy --no-install-recommends osmium-tool &&
              osmium extract -b 99.55,5.98,101.55,8.0 -s smart /source.osm.pbf -o /work/songkhla.osm.pbf'
  fi
  docker run --rm --network none -v "$work:/work" "$image" \
    osrm-extract --threads 2 -p /opt/car.lua /work/songkhla.osm.pbf
  docker run --rm --network none -v "$work:/work" "$image" \
    osrm-contract --threads 2 /work/songkhla.osrm
  mkdir -p "$data/graph"
  mv "$work"/songkhla.osrm.* "$data/graph/"
fi

OSRM_IMAGE="$image" docker compose --profile routing up -d osrm
for attempt in $(seq 1 20); do
  if curl --fail --silent --max-time 3 \
      'http://127.0.0.1:5917/route/v1/driving/100.474,7.005;100.596,7.205?overview=false' >/dev/null; then
    printf 'OSRM is ready on http://127.0.0.1:5917\n'
    exit 0
  fi
  sleep 1
done
printf 'OSRM did not return a test route. Check docker compose logs osrm.\n' >&2
exit 1
