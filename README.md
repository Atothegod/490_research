# Citizen Disaster Agent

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

`TAXONOMY_API_URL` points to the external Taxonomy API running from Colab/ngrok. The local ngrok service is used only for the LINE webhook.

## LINE webhook

Set `LINE_CHANNEL_SECRET`, `LINE_CHANNEL_ACCESS_TOKEN`, `NGROK_AUTHTOKEN`, and `NGROK_DOMAIN` in `.env`, then run `docker compose up -d --build`. The ngrok container exposes only the `line-gateway` service and `/webhooks/line/`; it cannot route directly to Django Admin or the dashboard. Inspect the tunnel with `docker compose logs ngrok` or http://localhost:4040.

The browser supplies GPS, Django stores conversation memory and structured incidents in PostgreSQL, and DSPy returns Pydantic-typed fields. The dashboard uses MapLibre with the OpenFreeMap vector style, so it needs browser internet access.
