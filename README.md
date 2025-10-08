Markdown

# URL Monitoring Dashboard

A lightweight, self-hosted URL monitor with:
- Web UI to add/remove URLs and see live status
- Background scheduler that checks URLs on a schedule
- Uptime percentage, response time, last status
- History modal with charts (response time) and a detailed table
- Times displayed in IST (Asia/Kolkata) by default
- SQLite storage (no external DB)
- Docker support

---

## Features

- Add/pause/delete URLs to monitor
- Configurable check interval per URL (10s–3600s)
- Tracks: status code, response time, is_up, error (if any)
- Uptime percentage over the last 50 checks (on the list view)
- History modal:
  - KPIs: samples, uptime, avg response, p95, last incident
  - Chart.js line+bar chart: response time + up/down timeline
  - Sortable (most recent first) history table
- API endpoints to integrate with other tools
- IST display end-to-end (API returns IST timestamps; UI renders IST)

---

## Project Structure
.
├── app.py
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
├── data/
│ └── monitor.db # created on first run (if you bind-mount)
└── README.md

text


---

## Requirements

- Python 3.9+ (3.11/3.12 recommended)
- Pip
- For Docker: Docker and Docker Compose

Python dependencies (from requirements.txt):
- Flask==3.0.3
- SQLAlchemy==2.0.35
- APScheduler==3.10.4
- requests==2.32.3
- gunicorn==21.2.0
- tzdata==2024.1

---

## Quickstart (local, without Docker)

1) Create and activate a virtual environment
```bash
python -m venv .venv
# macOS/Linux
source .venv/bin/activate
# Windows
.\.venv\Scripts\activate
Install dependencies
Bash

pip install -r requirements.txt
Run
Bash

python app.py
Open
http://localhost:5000
Notes:

The app uses a background scheduler. If you run with Flask’s auto-reloader (debug=True), it can start twice in dev. To avoid duplicate scheduling, either run via Docker (recommended) or set debug=False in app.py before running locally.
Run with Docker (recommended)
This setup runs Gunicorn with a single worker so the scheduler runs exactly once and persists the SQLite DB on the host.

Prepare the data directory and DB file
Bash

mkdir -p data
touch data/monitor.db
Build and start
Bash

docker compose up -d --build
Open
http://localhost:5000
Stop
Bash

docker compose down
Environment/behavior:

Container timezone: TZ=Asia/Kolkata
DB persistence: ./data/monitor.db on the host is mounted into /app/monitor.db in the container.
Do not scale this service to multiple replicas unless you externalize the scheduler.
Run without Compose:

Bash

docker build -t url-monitor .
docker run -d --name url-monitor -p 5000:5000 \
  -e TZ=Asia/Kolkata \
  -v "$PWD/data/monitor.db:/app/monitor.db" \
  url-monitor
Configuration
Timezone:
Backend converts timestamps to IST using ZoneInfo("Asia/Kolkata").
Frontend displays with toLocaleString(..., { timeZone: 'Asia/Kolkata' }).
To change globally, update both:
In app.py: the IST = ZoneInfo("Asia/Kolkata") constant
In INDEX_HTML script: const TZ = 'Asia/Kolkata'
Check interval:
Per URL on add (min 10s, max 3600s).
Ports:
App listens on 5000.
DB:
SQLite file monitor.db in the app directory (bind-mounted in Docker).
API
Base URL: http://localhost:5000

All timestamps returned by the API are in IST (Asia/Kolkata) as ISO strings.

List URLs

GET /api/urls
Response: [{ id, name, url, interval_seconds, active, created_at, last_checked_at, last_status_code, last_response_ms, is_up, fail_streak, uptime_pct_50 }]
Add URL

POST /api/urls
JSON body: { "url": "https://example.com", "name": "Example", "interval_seconds": 60 }
Response: the created/updated URL object
Toggle active/pause

POST /api/urls/{id}/toggle
Response: updated URL object
Delete URL

DELETE /api/urls/{id}
Response: { "ok": true }
History

GET /api/urls/{id}/history?limit=150
Response: [ { "checked_at": "2025-01-01T10:05:00+05:30", "status_code": 200, "response_ms": 123, "is_up": true, "error": null }, ... ]
Usage Tips
Adding URLs: you can omit http:// or https://; the app will default to http:// if missing.
Uptime% in the main table is calculated over the last 50 checks.
History modal:
KPIs show the current window stats
Chart:
Line: response time (ms)
Bars: green = UP, red = DOWN
Table lists the latest checks (newest first)
Troubleshooting
“can’t subtract offset-naive and offset-aware datetimes”

Fixed in code by normalizing to UTC for math. If you see this on an older DB, restart the app; the fix is applied in check_due.
Double checks / duplicate scheduler runs in dev

If you run python app.py with debug=True, Flask’s auto-reloader spawns a second process. Use Docker (preferred) or set debug=False in app.py.
SQLite “database is locked”

Avoid multiple processes writing to the same SQLite file. In Docker we run a single Gunicorn worker to prevent this. Don’t scale replicas without moving to Postgres.
Port already in use

Something else is on 5000. Change the mapping in docker-compose.yml ("5000:5000") or stop the conflicting process.
Extending
Alerts:
Add email/Slack/Discord alerts when fail_streak >= N in perform_check.
Auth:
Add simple auth (Flask-Login) if you expose publicly.
Checks:
Add keyword search in response, SSL expiry checks, custom headers.
Storage:
Switch to Postgres for concurrency/heavy loads.
UI:
Add filters (last 1h/6h/24h), CSV export, timezone picker.
Development
Lint/format: optional (black, isort, flake8)
Live reload (local only):
You can use Flask’s reloader, but remember the scheduler caveat.
DB reset:
Delete monitor.db and restart to recreate the schema.
