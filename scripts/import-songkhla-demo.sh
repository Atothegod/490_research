#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
flags=(--optimizer-demo)

for flag in "$@"; do
  case "$flag" in
    --dry-run|--replace-legacy-resources)
      flags+=("$flag")
      ;;
    -h|--help)
      printf 'Usage: bash scripts/import-songkhla-demo.sh [--dry-run] [--replace-legacy-resources]\n'
      exit 0
      ;;
    *)
      printf 'Unknown option: %s\n' "$flag" >&2
      exit 2
      ;;
  esac
done

manage=(docker compose exec -T backend python manage.py)
seed_help=$("${manage[@]}" help seed_songkhla_mock)
if [[ "$seed_help" != *--optimizer-demo* ]]; then
  printf 'The running backend is older. Rebuild it from dev-gie01 first: docker compose up -d --build backend\n' >&2
  exit 1
fi

"${manage[@]}" seed_songkhla_mock "${flags[@]}"
