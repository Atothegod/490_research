#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  printf 'Usage: bash scripts/import-new-data.sh RESOURCE.csv SHELTER.csv\n' >&2
  exit 2
fi

for csv_path in "$@"; do
  if [[ ! -f "$csv_path" || ! -r "$csv_path" || ! -s "$csv_path" ]]; then
    printf 'Expected a readable, nonempty CSV: %s\n' "$csv_path" >&2
    exit 2
  fi
done

# Resolve CSV paths before changing to the Compose project directory.
resource_csv="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
shelter_csv="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

docker compose build backend
docker compose run --rm --no-deps \
  -v "$PWD/backend/incidents/migrations:/app/incidents/migrations" \
  backend python manage.py makemigrations incidents --noinput
docker compose up -d --build backend
docker compose exec -T backend python manage.py migrate --noinput

import_dir="$(docker compose exec -T backend mktemp -d)"
trap 'docker compose exec -T backend rm -rf -- "$import_dir"' EXIT
docker compose cp "$resource_csv" "backend:$import_dir/resources.csv"
docker compose cp "$shelter_csv" "backend:$import_dir/shelters.csv"

docker compose exec -T backend python - "$import_dir" <<'PY'
import os
from pathlib import Path
import sys

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.core.management import call_command
from django.db import transaction

directory = Path(sys.argv[1])
with transaction.atomic():
    call_command("import_shelters_csv", str(directory / "shelters.csv"))
    call_command("import_resource_csv", str(directory / "resources.csv"))
print("Both imports committed.")
PY
