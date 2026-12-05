# Citizen Disaster Agent

## Agent code

- [Citizen Agent](backend/incidents/01-citizen_agent/) receives citizen reports from web chat and LINE. Edit the DSPy prompt in `agent.py`, the web and webhook entry points in `api.py`, and LINE message handling in `line.py`. Its URLs are `/`, `/api/chat/`, and `/webhooks/line/`.
- [Resource Planning Agent](backend/incidents/02-resource_agent/) proposes allocations for one incident or a selected area. Edit the API in `api.py`, single-incident planning in `allocation.py`, the rules-based area planner in `v1/service.py`, or V2 planning in `v2/service.py`. The V2 DSPy prompts are in `v2/demand_agent.py`. Its URLs are `/api/allocation-proposal/<incident_id>/` and `/api/resource-agent/v1/plan/` or `/api/resource-agent/v2/plan/`.

Each agent registers its endpoints in its own `urls.py`. The dashboard, taxonomy workflow, and database models are in the shared [incidents app](backend/incidents/).

## Baseline demand data

Store the dataset's `incident_id` in `external_incident_id` and its `timestamp` in `reported_at`. A time such as `08:00:12` needs a dataset date and timezone. Use `latitude`/`longitude` for `lat`/`lon`, `tambon`/`amphoe` for subdistrict/district, and `baseline_tax_id` for the dataset's `tax_id`. Normalize priority to `LOW`, `MEDIUM`, `HIGH`, or `CRITICAL`.

Use `problem` for the short label and `problem_desc` for the full report. Keep `explicit_request` (what the citizen asked for) and `inferred_resource`/`qty_needed` (the baseline assessment) separate. A road constraint such as `CONSTRAINT_NO_TRUCK` goes in `access_constraints`, with no resource code and a quantity of zero for a constraint-only report. For `affected_people` and `qty_needed`, use null for unknown and zero for a confirmed zero. `vulnerable_groups` stores counts by group, while `vulnerable_people` retains the list used by existing intake and planning code.

Each incident links to a conversation that records its intake channel. Web chat uses the existing `conversation_id` as its session identifier. LINE records `line_user_id` when the verified webhook provides a user ID. Leave reporter identifiers out of research exports unless the analysis requires linking repeated reports.

## Songkhla mock data

After rebuilding the backend with `docker compose up -d --build backend`, preview and load the mock dataset:

```bash
docker compose exec backend python manage.py seed_songkhla_mock --dry-run
docker compose exec backend python manage.py seed_songkhla_mock --mock-coordinates --replace-legacy-resources
```

The command upserts 50 incidents with IDs `SK-MOCK-001` through `SK-MOCK-050` and loads 34 stock rows by default. This includes the 13 rows from `backend/incidents/data/songkhla_resources_2569.csv` and 21 simulated reinforcement rows spread across Hat Yai, Mueang Songkhla, and Sadao. Use `--resources PATH` to load a custom CSV by itself. It preserves existing incidents. The optional `--replace-legacy-resources` flag archives stock identified by the old fixture's resource IDs. The source CSV contains coordinates for two shelters. For simulation, `--mock-coordinates` places available stock with missing coordinates at one sample staging point in Hat Yai and flags those rows with `mock_coordinates`. The planners skip assigned or archived stock, stock with unknown coordinates, and fixed facilities such as shelters.

The default scenario uses totals of 86 pumps, 29 flat-bottom boats, and 52 high-clearance trucks from the [November 2568 joint flood response briefing](https://www.southpeace.go.th/?p=153808) as deployment-scale references. The distribution, availability and staging coordinates of the added stock are simulated. Water truck, medical team, generator and relief pack quantities are scenario assumptions.

The Citizen Agent receives the list in `backend/incidents/resource_catalog.py` and saves its primary resource assessment to `Incident.inferred_resource`, with `Incident.qty_needed` when a quantity is supported by the report. `Incident.explicit_request` is reserved for what the citizen asked for.

## Run

```bash
cp .env.example .env
# Add your Google AI Studio GEMINI_API_KEY to .env and change secrets for non-local use.
docker compose up --build
```

- Chat: http://localhost:8000/
- Incident map: http://localhost:8000/dashboard/
- Taxonomy explorer: http://localhost:8000/taxonomy/

Set `TAXONOMY_API_KEY` in `.env` before using the Taxonomy explorer. Django creates an in-memory `case_id,problem` CSV from current incidents and proxies it to the configured API without exposing the key to the browser.

`TAXONOMY_API_URL` defaults to the LAN Taxonomy API at `http://192.168.24.30:8000/v1/taxonomy`. The backend container needs network access to that host. The local ngrok service is used only for the LINE webhook.

## LINE webhook

Set `LINE_CHANNEL_SECRET`, `LINE_CHANNEL_ACCESS_TOKEN`, `NGROK_AUTHTOKEN`, and `NGROK_DOMAIN` in `.env`, then run `docker compose up -d --build`. The ngrok container exposes only the `line-gateway` service and `/webhooks/line/`; it cannot route directly to Django Admin or the dashboard. Inspect the tunnel with `docker compose logs ngrok` or http://localhost:4040.

The browser supplies GPS, Django stores conversation memory and structured incidents in PostgreSQL, and DSPy returns Pydantic-typed fields. The dashboard uses MapLibre with the OpenFreeMap vector style, so it needs browser internet access.
