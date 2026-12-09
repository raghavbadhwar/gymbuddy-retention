# GymBuddy

GymBuddy helps fitness centers onboard members, show workout and meal plans, book classes, and collect weekly check-ins over WhatsApp. The local browser dashboard exercises the same booking and check-in flows.

## Run locally

Python 3.11+ and SQLite are sufficient for the local demo. The app uses sample plans if you leave both AI keys blank.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open [the demo](http://127.0.0.1:8000/dashboard/) or [the API docs](http://127.0.0.1:8000/docs). The demo keeps a synthetic member ID for the browser session. Use an isolated local database for demo data.

To try booking, create a future class via `POST /api/v1/classes/` in the API docs. Set `scheduled_at` to an ISO timestamp with an explicit offset, such as `2027-01-15T18:00:00+05:30`, using a date in the next three days. The API interprets legacy timestamps without an offset as UTC and shows the schedule in `GYM_TIMEZONE`.

| Chat command | Action |
| --- | --- |
| `workout`, `diet` | View or generate plans |
| `classes`, `book` | Select and confirm a reservation |
| `my bookings`, `cancel` | Check or cancel reservations |
| `done`, `streak`, `progress` | Log a workout and review progress |
| `checkin` | Save or update this week's check-in |
| `help` | Show commands |

Confirmed bookings can be cancelled up to four hours before class. Waitlisted members can leave the queue until class starts. Cancelling a confirmed reservation promotes the first waitlisted member. Members can check promotion status with `my bookings`.

## Connect WhatsApp or deploy the API

- Set `WHATSAPP_VERIFY_TOKEN` to the token you enter in Meta's webhook configuration. Set `WHATSAPP_APP_SECRET` to the Meta app secret used to verify event signatures. Point the callback to `/api/v1/webhooks/whatsapp` and subscribe to the `messages` field.
- Set `WHATSAPP_PHONE_NUMBER_ID` and `WHATSAPP_ACCESS_TOKEN` for outbound delivery. Configure `GYM_PHONE`, `GYM_HOURS`, `GYM_ADDRESS`, `GYM_PRICING`, and `GYM_FACILITIES` to give members verified gym information.
- Set `APP_ENV=production` and a unique `ADMIN_API_KEY` for hosting. Send `Authorization: Bearer <key>` to the members, classes, and chat APIs. Use an operator key when exposing a development callback through a tunnel. The browser demo is available in local-only development mode.
- Set `AI_PROVIDER` and its matching key to generate plans with OpenAI or Gemini. `/health` checks database readiness and reports configured integrations. Live provider access requires a separate smoke test with your account.
- New PostgreSQL databases install the current schema on startup. If an existing PostgreSQL database has an integer `weekly_checkins.weight_kg` column, migrate it to preserve decimal kilograms before rollout.

```sql
ALTER TABLE weekly_checkins ALTER COLUMN weight_kg TYPE double precision;
```

## Test

```bash
python -m pytest app/tests -q
```

The workflow tests use temporary SQLite databases and mock WhatsApp sends. To also run them against a dedicated PostgreSQL test database, set `GYMBUDDY_TEST_POSTGRES_URL`. The tests create and remove a separate schema per test.

MIT License
