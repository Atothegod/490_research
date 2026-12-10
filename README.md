# Citizen Disaster Agent

## Agent code

- [Citizen Agent](backend/incidents/01-citizen_agent/) receives citizen reports from web chat and LINE. Edit the DSPy prompt in `agent.py`, the web and webhook entry points in `api.py`, and LINE message handling in `line.py`. Its URLs are `/chat/`, `/api/chat/`, and `/webhooks/line/`.
- [Resource Planning Agent](backend/incidents/02-resource_agent/) proposes allocations for one incident or a selected area. Edit the API in `api.py`, single-incident planning in `allocation.py`, the rules-based area planner in `v1/service.py`, or V2 planning in `v2/service.py`. The V2 DSPy prompts are in `v2/demand_agent.py`. Its URLs are `/api/allocation-proposal/<incident_id>/` and `/api/resource-agent/v1/plan/` or `/api/resource-agent/v2/plan/`.

Each agent registers its endpoints in its own `urls.py`. The dashboard, taxonomy workflow, and database models are in the shared [incidents app](backend/incidents/).

## Baseline demand data

Store the dataset's `incident_id` in `external_incident_id` and its `timestamp` in `reported_at`. A time such as `08:00:12` needs a dataset date and timezone. Use `latitude`/`longitude` for `lat`/`lon`, `tambon`/`amphoe` for subdistrict/district, and `baseline_tax_id` for the dataset's `tax_id`. Normalize priority to `LOW`, `MEDIUM`, `HIGH`, or `CRITICAL`.

Use `problem` for the short label and `problem_desc` for the full report. Keep `explicit_request` (what the citizen asked for) and `inferred_resource`/`qty_needed` (the baseline assessment) separate. A road constraint such as `CONSTRAINT_NO_TRUCK` goes in `access_constraints`, with no resource code and a quantity of zero for a constraint-only report. For `affected_people` and `qty_needed`, use null for unknown and zero for a confirmed zero. `vulnerable_groups` stores counts by group, while `vulnerable_people` retains the list used by existing intake and planning code.

Each incident links to a conversation that records its intake channel. Web chat attaches each `conversation_id` to a Django citizen session. LINE records `line_user_id` when the verified webhook provides a user ID. Leave reporter identifiers out of research exports unless the analysis requires linking repeated reports.

## Songkhla mock data

After rebuilding the backend with `docker compose up -d --build backend`, preview and load the mock dataset:

```bash
docker compose exec backend python manage.py seed_songkhla_mock --dry-run
docker compose exec backend python manage.py seed_songkhla_mock --mock-coordinates --replace-legacy-resources
```

The command upserts 50 incidents with IDs `SK-MOCK-001` through `SK-MOCK-050` and loads 34 stock rows by default. This includes the 13 rows from `backend/incidents/data/songkhla_resources_2569.csv` and 21 simulated reinforcement rows spread across Hat Yai, Mueang Songkhla, and Sadao. Use `--resources PATH` to load a custom CSV by itself. It preserves existing incidents. The optional `--replace-legacy-resources` flag archives stock identified by the old fixture's resource IDs. The source CSV contains coordinates for two shelters. For simulation, `--mock-coordinates` places available stock with missing coordinates at one sample staging point in Hat Yai and flags those rows with `mock_coordinates`. The planners skip assigned or archived stock, stock with unknown coordinates, and fixed facilities such as shelters.

The default scenario uses totals of 86 pumps, 29 flat-bottom boats, and 52 high-clearance trucks from the [November 2568 joint flood response briefing](https://www.southpeace.go.th/?p=153808) as deployment-scale references. The distribution, availability and staging coordinates of the added stock are simulated. Water truck, medical team, generator and relief pack quantities are scenario assumptions.

The Citizen Agent receives the list in `backend/incidents/resource_catalog.py` and saves its primary resource assessment to `Incident.inferred_resource`, with `Incident.qty_needed` when a quantity is supported by the report. `Incident.explicit_request` is reserved for what the citizen asked for.

### Reproduce the current CP-SAT demo from Git

From `dev-gie01`, use the import script with the existing Django backend and database. If the backend image was built from `main`, rebuild it from `dev-gie01` first. For a new local checkout, copy `.env.example` to `.env`. The example enables CP-SAT and supplies the four demo warehouse mappings. Update `RESOURCE_V2_OSRM_URL` to point to an approved OSRM Table service.

```bash
docker compose up -d --build postgres backend
bash scripts/import-songkhla-demo.sh --dry-run
bash scripts/import-songkhla-demo.sh
```

This loads the same 50 mock incidents and 42 scenario inventory rows as the development demo. The opt-in fixture adds the transport fields for the base stock and one road vehicle and one boat per staging point. The fixture stores demo assumptions only. Django record IDs can differ across databases. Compare cases using `external_incident_id` and stock using `resource_id`.

Run the script against a development database. It upserts the known demo IDs. To also archive the older sample inventory for an exact demo comparison, add `--replace-legacy-resources`. For a controlled comparison, use the recorded incident requirements, keep the Gemini key blank, and use the same Songkhla OSRM road data.

## Songkhla routing and provincial plans

Build the local OSRM road graph and start the dashboard services:

```bash
bash scripts/setup-songkhla-osrm.sh
docker compose --profile routing up -d --build backend plan-worker osrm
```

The setup script downloads the Thailand OpenStreetMap extract from Geofabrik and keeps the
Songkhla graph in the ignored `.osrm-data/` directory. Django and the worker use
`http://osrm:5000` inside Compose. Start at `/dashboard/` and create a provincial draft.
The document shows the provincial allocation to districts, each district's split among tambons,
and the allocations to cases within each tambon's quota.
The proposed relay points come from the research notebook's `offices.json` fixture.
Confirm those points, downstream transport, and road conditions before dispatch.

## Experimental Resource Agent v2 optimizer

Add these settings to `.env` and rebuild with `docker compose up -d --build backend`.
Use the local Compose OSRM service or another approved endpoint reachable from the backend container.

```dotenv
RESOURCE_V2_OPTIMIZER_ENABLED=1
RESOURCE_V2_OSRM_URL=http://osrm:5000
```

Use the same Dashboard scope and incident selection with `RESOURCE_V2_OPTIMIZER_ENABLED=0` for the greedy baseline. Recreate the backend after changing its environment. The existing draft endpoint and review step are shared. For a controlled comparison, reuse the same assessment inputs instead of regenerating them with the LLM.

In Django Admin → Resources, fill in `transport_mode` and `payload_kg_per_unit` for a vehicle that can carry cargo, and `weight_kg_per_unit` for stock such as pumps, generators and relief kits. A resource row can represent several identical vehicles with the same load capacity per vehicle. Leave unverified values blank. For example, a row of two pumps each weighing 80.5 kg can use one road vehicle with a verified 200 kg payload. The allocator reserves that vehicle from the same inventory used for vehicle requests.

Use `RESOURCE_V2_WAREHOUSE_BY_RESOURCE` to explicitly map the vehicle's resource ID and the cargo's resource ID to the same warehouse with a single dispatch coordinate. Each resource row is its own warehouse by default. A shared coordinate alone does not establish a shared warehouse. The other two settings below remain available for experimental weights and a separate fleet. A database weight takes precedence over a configured weight. Keep vehicles recorded in the database distinct from those in the separate fleet.

```dotenv
RESOURCE_V2_WAREHOUSE_BY_RESOURCE='{"EXAMPLE-STOCK-A":"EXAMPLE-WAREHOUSE","EXAMPLE-STOCK-B":"EXAMPLE-WAREHOUSE"}'
RESOURCE_V2_CARGO_WEIGHTS='[{"resource_type":"ถุงยังชีพ","unit":"ชุด","weight_kg":2}]'
RESOURCE_V2_CARGO_VEHICLES='[{"vehicle_id":"EXAMPLE-VAN","warehouse_id":"EXAMPLE-WAREHOUSE","capacity_kg":250}]'
```

The experiment reports travel duration and distance, route failures, and cargo shortages. Equipment with unknown unit weight can appear as a stock proposal with transport unconfirmed. A straight-line distance on an unmet row is diagnostic. OSRM driving does not provide boat or aircraft routes or verify road conditions during a flood. General cargo trips use road vehicles, with water tankers reserved for water-truck requests. Each cargo vehicle can make one trip per draft. Drafts do not update inventory.

## Run

```bash
cp .env.example .env
# Add your Google AI Studio GEMINI_API_KEY to .env and change secrets for non-local use.
docker compose up --build
```

- Role selection: http://localhost:8002/
- Citizen chat: http://localhost:8002/chat/
- Incident map: http://localhost:8002/dashboard/
- Taxonomy explorer: http://localhost:8002/taxonomy/

Both roles accept any non-empty code for the demo. Citizen sessions open chat, and staff sessions open the dashboard.

Set `TAXONOMY_API_KEY` in `.env` before using the Taxonomy explorer. Django creates an in-memory `case_id,problem` CSV from current incidents and proxies it to the configured API without exposing the key to the browser.

`TAXONOMY_API_URL` defaults to the LAN Taxonomy API at `http://192.168.24.30:8000/v1/taxonomy`. The backend container needs network access to that host.

## LINE webhook

Set `LINE_CHANNEL_SECRET` from the Messaging API channel's Basic settings and `LINE_CHANNEL_ACCESS_TOKEN` from that channel's Messaging API settings. Set `GEMINI_API_KEY`, `NGROK_AUTHTOKEN`, and `NGROK_DOMAIN` in `.env`, then run `docker compose --profile routing up -d --build`. In LINE Developers, set Webhook URL to `https://<NGROK_DOMAIN>/webhooks/line/`, use Verify, and enable Use webhook. In LINE Official Account Manager → Response settings, disable Auto-response messages and Greeting message if the bot should send those replies. The gateway also serves `GET /shelters/` on the same domain.

Messaging API handles the one-to-one OA conversation and the native location picker. LINE and the web chat use the same Gemini intake and local recommendation tools. The native OA conversation presents messages and quick replies. The live Gemini call and voice review belong to the web UI. LIFF uses a separate LINE Login app and a publicly hosted web UI endpoint.

Upload the existing Rich Menu image in LINE Official Account Manager and configure the actions below. No Rich Menu API upload is needed.

| Menu | Action type | Value |
| --- | --- | --- |
| แจ้งเหตุน้ำท่วม | Text | แจ้งเหตุน้ำท่วม |
| ติดตามสถานะ | Text | ติดตามสถานะ |
| ปักหมุด | Link | `https://line.me/R/nv/location/` |
| ศูนย์พักพิง | Link | `https://<NGROK_DOMAIN>/shelters/` |
| โทร | Text | โทรขอความช่วยเหลือ |

To add a voice button to the OA Rich Menu, set a Text action to `โทรหานที` or a Link action to `https://<NGROK_DOMAIN>/call/natee/`. Set `LINE_OA_BASIC_ID` in `.env` for the landing page's button back into the OA. The OA replies with a private link that expires after 10 minutes. Opening the link and confirming starts a browser session for the LINE conversation, where the user can tap the phone button and allow microphone access. The inbox shows the call transcript in that LINE conversation. After case confirmation, the service attempts to send the case reference to the OA conversation.

Staff can update an incident's status and public note in Django Admin → Incidents. The LINE reply reads the status from the database and uses Gemini to summarize the public note when available. The shelter page requests GPS permission in the browser and uses the coordinates there to sort shelters by straight-line distance.

The browser supplies GPS, Django stores conversation memory and structured incidents in PostgreSQL, and DSPy returns Pydantic-typed fields. The dashboard uses MapLibre with the OpenFreeMap vector style, so it needs browser internet access.

### Incident pin in chat, voice, and LINE

On Citizen Chat, send or describe the incident first. If the conversation is missing a pin, the agent sends an inline **เลือกจุดเกิดเหตุ** action. It lets the reporter touch a point on the map or use the device's current location, optionally adding a landmark. The chat reuses its pin for typed reports and voice intake. Voice review also appears in the conversation.

For a LINE OA rich menu, add a **ปักหมุด** button with URI action `https://line.me/R/nv/location/`. In the one-to-one OA chat, the user selects and sends a pin. The webhook keeps it for the current intake, including when the user starts a first report after sending the pin. Gemini can offer **เลือกจุดเกิดเหตุ** for a report or **แชร์ตำแหน่งปัจจุบัน** for a nearby search. A pin sent for a lookup is used for that lookup. Web chat and LINE each keep their own conversation and location.
