import atexit
import datetime as dt
from typing import Optional, List

import requests
from flask import Flask, jsonify, render_template_string, request
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    func,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker
from apscheduler.schedulers.background import BackgroundScheduler
from zoneinfo import ZoneInfo

# -----------------------
# Timezone
# -----------------------
IST = ZoneInfo("Asia/Kolkata")

def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)

def to_ist_iso(d: Optional[dt.datetime]) -> Optional[str]:
    if d is None:
        return None
    # If datetime is naive, treat as UTC for safety
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(IST).isoformat()

# -----------------------
# Database setup
# -----------------------
class Base(DeclarativeBase):
    pass

class MonitoredURL(Base):
    __tablename__ = "monitored_urls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(String(2048), unique=True, nullable=False)
    name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    interval_seconds: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    last_checked_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    last_status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    last_response_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_up: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    fail_streak: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    checks: Mapped[List["CheckResult"]] = relationship(
        back_populates="url_ref",
        cascade="all, delete-orphan",
        order_by="desc(CheckResult.checked_at)",
    )

class CheckResult(Base):
    __tablename__ = "check_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("monitored_urls.id", ondelete="CASCADE"), index=True)
    checked_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: dt.datetime.now(dt.timezone.utc),
    )
    status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    response_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    url_ref: Mapped[MonitoredURL] = relationship(back_populates="checks")

# SQLite engine
engine = create_engine("sqlite:///monitor.db", echo=False, connect_args={"check_same_thread": False})
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
Base.metadata.create_all(engine)

# -----------------------
# Flask app
# -----------------------
app = Flask(__name__)

# -----------------------
# Utilities
# -----------------------
SESSION_HTTP = requests.Session()
SESSION_HTTP.headers.update({"User-Agent": "SimpleURLMonitor/1.0 (+https://localhost)"})


def perform_check(db, url_obj: MonitoredURL):
    status_code = None
    response_ms = None
    is_up = False
    err = None

    try:
        resp = SESSION_HTTP.get(url_obj.url, timeout=10, allow_redirects=True, stream=True)
        status_code = resp.status_code
        response_ms = int(resp.elapsed.total_seconds() * 1000)
        is_up = status_code < 400
        resp.close()
    except Exception as e:
        err = str(e)[:1000]

    # Record result
    check = CheckResult(
        url_id=url_obj.id,
        checked_at=now_utc(),
        status_code=status_code,
        response_ms=response_ms,
        is_up=is_up,
        error=err,
    )
    db.add(check)

    # Update URL summary
    url_obj.last_checked_at = check.checked_at
    url_obj.last_status_code = status_code
    url_obj.last_response_ms = response_ms
    url_obj.is_up = is_up
    if is_up:
        url_obj.fail_streak = 0
    else:
        url_obj.fail_streak += 1

    db.commit()


def check_due(url_obj: MonitoredURL) -> bool:
    if not url_obj.active:
        return False
    if url_obj.last_checked_at is None:
        return True
    delta = now_utc() - url_obj.last_checked_at
    return delta.total_seconds() >= url_obj.interval_seconds


def compute_uptime_pct(db, url_id: int, window: int = 50) -> Optional[float]:
    q = (
        select(CheckResult.is_up)
        .where(CheckResult.url_id == url_id)
        .order_by(CheckResult.checked_at.desc())
        .limit(window)
    )
    rows = db.execute(q).all()
    if not rows:
        return None
    ups = sum(1 for (is_up,) in rows if is_up)
    return round((ups / len(rows)) * 100.0, 1)


def url_to_dict(db, u: MonitoredURL):
    return {
        "id": u.id,
        "name": u.name,
        "url": u.url,
        "interval_seconds": u.interval_seconds,
        "active": u.active,
        "created_at": to_ist_iso(u.created_at),            # IST for display
        "last_checked_at": to_ist_iso(u.last_checked_at),  # IST for display
        "last_status_code": u.last_status_code,
        "last_response_ms": u.last_response_ms,
        "is_up": u.is_up,
        "fail_streak": u.fail_streak,
        "uptime_pct_50": compute_uptime_pct(db, u.id, 50),
    }

# -----------------------
# Scheduler
# -----------------------
scheduler = BackgroundScheduler()

def scheduler_job():
    db = SessionLocal()
    try:
        urls = db.query(MonitoredURL).filter(MonitoredURL.active == True).all()  # noqa: E712
        for u in urls:
            try:
                if check_due(u):
                    perform_check(db, u)
            except Exception as e:
                print(f"[check error] {u.url}: {e}")
    finally:
        db.close()

scheduler.add_job(scheduler_job, "interval", seconds=15, coalesce=True, max_instances=1)
scheduler.start()
atexit.register(lambda: scheduler.shutdown(wait=False))

# -----------------------
# API routes
# -----------------------
@app.get("/api/urls")
def list_urls():
    db = SessionLocal()
    try:
        urls = db.query(MonitoredURL).order_by(MonitoredURL.created_at.desc()).all()
        return jsonify([url_to_dict(db, u) for u in urls])
    finally:
        db.close()

@app.post("/api/urls")
def add_url():
    data = request.get_json(force=True, silent=True) or request.form
    raw_url = (data.get("url") or "").strip()
    name = (data.get("name") or "").strip() or None
    interval = data.get("interval_seconds", 60)

    if not raw_url:
        return jsonify({"error": "url is required"}), 400
    if not raw_url.startswith(("http://", "https://")):
        raw_url = "http://" + raw_url
    try:
        interval = int(interval)
        if interval < 10:
            interval = 10
        if interval > 3600:
            interval = 3600
    except ValueError:
        interval = 60

    db = SessionLocal()
    try:
        existing = db.query(MonitoredURL).filter(MonitoredURL.url == raw_url).first()
        if existing:
            return jsonify(url_to_dict(db, existing)), 200

        u = MonitoredURL(url=raw_url, name=name, interval_seconds=interval, active=True)
        db.add(u)
        db.commit()
        return jsonify(url_to_dict(db, u)), 201
    finally:
        db.close()

@app.delete("/api/urls/<int:url_id>")
def delete_url(url_id: int):
    db = SessionLocal()
    try:
        u = db.get(MonitoredURL, url_id)
        if not u:
            return jsonify({"error": "not found"}), 404
        db.delete(u)
        db.commit()
        return jsonify({"ok": True})
    finally:
        db.close()

@app.post("/api/urls/<int:url_id>/toggle")
def toggle_url(url_id: int):
    db = SessionLocal()
    try:
        u = db.get(MonitoredURL, url_id)
        if not u:
            return jsonify({"error": "not found"}), 404
        u.active = not u.active
        db.commit()
        return jsonify(url_to_dict(db, u))
    finally:
        db.close()

@app.get("/api/urls/<int:url_id>/history")
def url_history(url_id: int):
    limit = request.args.get("limit", 150, type=int)
    limit = max(1, min(limit, 500))
    db = SessionLocal()
    try:
        u = db.get(MonitoredURL, url_id)
        if not u:
            return jsonify({"error": "not found"}), 404
        rows = (
            db.query(CheckResult)
            .filter(CheckResult.url_id == url_id)
            .order_by(CheckResult.checked_at.desc())
            .limit(limit)
            .all()
        )
        return jsonify(
            [
                {
                    "checked_at": to_ist_iso(r.checked_at),  # IST for display
                    "status_code": r.status_code,
                    "response_ms": r.response_ms,
                    "is_up": r.is_up,
                    "error": r.error,
                }
                for r in rows
            ]
        )
    finally:
        db.close()

# -----------------------
# Frontend (single file with charts + history table + IST)
# -----------------------
INDEX_HTML = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>URL Monitor</title>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <style>
    :root { --ok:#16a34a; --warn:#f59e0b; --err:#dc2626; --bg:#0b1020; --card:#121832; --text:#e6e9f0; --muted:#9aa3b2; }
    body { font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); margin: 0; }
    header { padding: 16px 20px; background: #0f1530; border-bottom: 1px solid #243056; position: sticky; top: 0; z-index: 10; }
    h1 { margin: 0; font-size: 18px; }
    .container { padding: 18px 20px; max-width: 1100px; margin: 0 auto; }
    .card { background: var(--card); border: 1px solid #1e284d; border-radius: 10px; padding: 14px; }
    .row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
    input, button, select { padding: 10px 12px; border-radius: 8px; border: 1px solid #26325f; background: #0e1430; color: var(--text); }
    input { width: 320px; max-width: 100%; }
    button { cursor: pointer; }
    button.primary { background: #1d4ed8; border-color: #1d4ed8; }
    table { width: 100%; border-collapse: collapse; margin-top: 12px; }
    th, td { border-bottom: 1px solid #223058; padding: 10px; text-align: left; font-size: 14px; vertical-align: top; }
    .badge { display: inline-flex; align-items: center; gap: 6px; padding: 4px 8px; border-radius: 999px; font-size: 12px; }
    .up { background: rgba(22,163,74,.15); color: #60d394; border: 1px solid rgba(22,163,74,.35); }
    .down { background: rgba(220,38,38,.15); color: #ff8a8a; border: 1px solid rgba(220,38,38,.35); }
    .muted { color: var(--muted); }
    .actions button { margin-right: 6px; }
    .small { font-size: 12px; color: var(--muted); }
    .pill { padding: 2px 8px; border: 1px solid #2a3769; border-radius: 9999px; font-size: 12px; color: #b8c2d9; }
    .modal { position: fixed; inset: 0; background: rgba(0,0,0,.5); display: none; align-items: center; justify-content: center; }
    .modal-inner { width: min(1100px, 94%); background: var(--card); border: 1px solid #1e284d; border-radius: 12px; padding: 14px; max-height: 85vh; overflow: auto; }
    .flex { display: flex; gap: 10px; align-items: center; justify-content: space-between; }
    .right { text-align: right; }
    .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
    .kpis { display:flex; gap:8px; flex-wrap:wrap; margin:8px 0 }
    .kpi { background:#0e1430; border:1px solid #2a3769; border-radius:8px; padding:6px 10px; }
    .kpi .label { color:#9aa3b2; font-size:12px; }
    .kpi .value { font-weight:700; margin-left:6px; }
    .table-wrap { overflow:auto; max-height: 50vh; }
  </style>

  <!-- Charts -->
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.4"></script>
  <script src="https://cdn.jsdelivr.net/npm/chartjs-adapter-date-fns@3"></script>
</head>
<body>
  <header><h1>URL Monitoring Dashboard</h1></header>
  <div class="container">
    <div class="card">
      <div class="row">
        <input id="name" placeholder="Name (optional)" />
        <input id="url" placeholder="https://example.com" />
        <input id="interval" type="number" min="10" max="3600" value="60" title="Check interval (seconds)" />
        <button class="primary" onclick="addUrl()">Add URL</button>
        <span class="small">Checks run in the background. Interval min 10s.</span>
      </div>
    </div>

    <div class="card" style="margin-top:12px;">
      <div class="flex">
        <strong>Monitored URLs</strong>
        <span class="small" id="lastRefresh"></span>
      </div>
      <table>
        <thead>
          <tr>
            <th>URL</th>
            <th>Status</th>
            <th>Resp (ms)</th>
            <th>Uptime (last 50)</th>
            <th>Interval</th>
            <th>Last Check</th>
            <th class="right">Actions</th>
          </tr>
        </thead>
        <tbody id="rows">
          <tr><td colspan="7" class="muted">No URLs yet. Add one above.</td></tr>
        </tbody>
      </table>
    </div>
  </div>

  <div class="modal" id="historyModal" onclick="closeModal(event)">
    <div class="modal-inner" onclick="event.stopPropagation()">
      <div class="flex">
        <h3 id="histTitle">History</h3>
        <button onclick="hideHistory()">Close</button>
      </div>

      <div id="histSummary" class="kpis"></div>

      <div class="card" style="margin-top:8px;">
        <canvas id="histChart" height="160"></canvas>
      </div>

      <div class="card" style="margin-top:8px;">
        <div class="flex">
          <strong>Recent checks</strong>
          <span class="small">Most recent first</span>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Status</th>
                <th>Code</th>
                <th>Resp (ms)</th>
                <th>Error</th>
              </tr>
            </thead>
            <tbody id="histTableBody"></tbody>
          </table>
        </div>
      </div>
    </div>
  </div>

<script>
const TZ = 'Asia/Kolkata';
const LOCALE = 'en-IN';
const DISPLAY_OPTS = {
  timeZone: TZ,
  hour12: false,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit'
};

let histChart = null;

function formatIST(dateInput) {
  if (!dateInput) return '-';
  return new Date(dateInput).toLocaleString(LOCALE, DISPLAY_OPTS);
}

function percentile(arr, p) {
  if (!arr.length) return null;
  const sorted = [...arr].sort((a,b) => a-b);
  const idx = Math.ceil((p / 100) * sorted.length) - 1;
  return sorted[Math.max(0, Math.min(sorted.length - 1, idx))];
}

function kpi(label, value) {
  return `<div class="kpi"><span class="label">${label}</span><span class="value">${value}</span></div>`;
}

function escapeHtml(s){return s.replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}

async function addUrl() {
  const url = document.getElementById('url').value.trim();
  const name = document.getElementById('name').value.trim();
  const interval = parseInt(document.getElementById('interval').value, 10) || 60;
  if (!url) { alert('Please enter a URL'); return; }

  const res = await fetch('/api/urls', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ url, name, interval_seconds: interval })
  });
  if (!res.ok) {
    const e = await res.json().catch(()=>({error:'Error'}));
    alert('Failed to add: ' + (e.error || res.statusText));
  } else {
    document.getElementById('url').value = '';
    refresh();
  }
}

async function refresh() {
  const rowsEl = document.getElementById('rows');
  const res = await fetch('/api/urls');
  const data = await res.json();
  rowsEl.innerHTML = '';
  if (!data.length) {
    rowsEl.innerHTML = '<tr><td colspan="7" class="muted">No URLs yet. Add one above.</td></tr>';
  }
  for (const u of data) {
    const statusBadge = u.is_up === null
      ? '<span class="badge down">unknown</span>'
      : (u.is_up ? '<span class="badge up">UP</span>' : '<span class="badge down">DOWN</span>');

    const resp = u.last_response_ms != null ? u.last_response_ms : '-';
    const uptime = (u.uptime_pct_50 != null) ? (u.uptime_pct_50 + '%') : '-';
    const last = formatIST(u.last_checked_at);

    const activePill = u.active ? '<span class="pill">active</span>' : '<span class="pill" style="opacity:.7">paused</span>';

    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td>
        <div>${(u.name ? `<strong>${escapeHtml(u.name)}</strong> — ` : '')}<a href="${u.url}" target="_blank">${escapeHtml(u.url)}</a></div>
        <div class="small">ID: ${u.id} ${activePill}</div>
      </td>
      <td>${statusBadge} ${u.last_status_code ?? ''}</td>
      <td>${resp}</td>
      <td>${uptime}</td>
      <td>${u.interval_seconds}s</td>
      <td>${last}</td>
      <td class="right actions">
        <button onclick="showHistory(${u.id}, '${encodeURIComponent(u.name || u.url)}')">History</button>
        <button onclick="toggleUrl(${u.id})">${u.active ? 'Pause' : 'Resume'}</button>
        <button onclick="delUrl(${u.id})" style="color:#ffb4b4;border-color:#7a2333;background:#3b0e16;">Delete</button>
      </td>
    `;
    rowsEl.appendChild(tr);
  }
  document.getElementById('lastRefresh').textContent =
    'Times in IST (UTC+5:30) • Last refresh: ' + new Date().toLocaleString(LOCALE, DISPLAY_OPTS);
}

async function toggleUrl(id) {
  const res = await fetch(`/api/urls/${id}/toggle`, { method: 'POST' });
  if (!res.ok) alert('Failed to toggle');
  refresh();
}
async function delUrl(id) {
  if (!confirm('Delete this URL and its history?')) return;
  const res = await fetch(`/api/urls/${id}`, { method: 'DELETE' });
  if (!res.ok) alert('Failed to delete');
  refresh();
}

async function showHistory(id, labelEnc) {
  const label = decodeURIComponent(labelEnc);
  document.getElementById('histTitle').textContent = 'History — ' + label;

  const res = await fetch(`/api/urls/${id}/history?limit=150`);
  const data = await res.json();

  if (!Array.isArray(data)) {
    document.getElementById('histSummary').innerHTML = kpi('Status', escapeHtml(data.error || 'No data'));
    document.getElementById('histTableBody').innerHTML = '';
    if (histChart) { histChart.destroy(); histChart = null; }
    document.getElementById('historyModal').style.display = 'flex';
    return;
  }

  // KPIs
  const total = data.length;
  const ups = data.filter(r => r.is_up).length;
  const uptimePct = total ? ((ups / total) * 100).toFixed(1) + '%' : '-';
  const responses = data.map(r => r.response_ms).filter(v => v != null);
  const avg = responses.length ? Math.round(responses.reduce((a,b)=>a+b,0)/responses.length) + ' ms' : '-';
  const p95 = responses.length ? percentile(responses, 95) + ' ms' : '-';
  const lastDown = data.find(r => !r.is_up);
  const recentIncident = lastDown ? (formatIST(lastDown.checked_at)) : 'None';

  document.getElementById('histSummary').innerHTML =
    kpi('Samples', total) +
    kpi('Uptime (window)', uptimePct) +
    kpi('Avg resp', avg) +
    kpi('p95 resp', p95) +
    kpi('Last incident', recentIncident);

  // Chart data: chronological for the chart
  const chartData = [...data].reverse();
  const pointsResp = chartData.map(r => ({ x: new Date(r.checked_at), y: r.response_ms ?? null }));
  const pointsUp = chartData.map(r => ({ x: new Date(r.checked_at), y: r.is_up ? 1 : 0 }));

  const ctx = document.getElementById('histChart').getContext('2d');
  if (histChart) { histChart.destroy(); }

  histChart = new Chart(ctx, {
    type: 'line',
    data: {
      datasets: [
        {
          label: 'Response (ms)',
          data: pointsResp,
          borderColor: '#60a5fa',
          backgroundColor: 'rgba(96,165,250,.25)',
          tension: 0.25,
          spanGaps: true,
          yAxisID: 'y',
          pointRadius: 0,
          order: 1
        },
        {
          type: 'bar',
          label: 'Up/Down',
          data: pointsUp,
          yAxisID: 'y2',
          backgroundColor: pointsUp.map(p => p.y ? 'rgba(34,197,94,.35)' : 'rgba(239,68,68,.55)'),
          borderWidth: 0,
          barThickness: 6,
          order: 2
        }
      ]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { labels: { color: '#b8c2d9' } },
        tooltip: {
          callbacks: {
            title: items => items.length ? new Date(items[0].parsed.x).toLocaleString(LOCALE, DISPLAY_OPTS) : ''
          }
        }
      },
      scales: {
        x: {
          type: 'time',
          time: { displayFormats: { minute: 'HH:mm', hour: 'HH:mm' } },
          ticks: {
            color: '#9aa3b2',
            maxRotation: 0,
            callback: (val) => {
              const ts = typeof val === 'number' ? val : Date.parse(val);
              return new Date(ts).toLocaleTimeString(LOCALE, { timeZone: TZ, hour12:false, hour:'2-digit', minute:'2-digit' });
            }
          },
          grid: { color: 'rgba(255,255,255,.06)' }
        },
        y: {
          title: { display: true, text: 'Response (ms)', color: '#b8c2d9' },
          ticks: { color: '#9aa3b2' },
          grid: { color: 'rgba(255,255,255,.06)' }
        },
        y2: {
          display: false,
          min: -0.1,
          max: 1.1,
          grid: { display: false }
        }
      }
    }
  });

  // Build table (most recent first)
  const tbody = document.getElementById('histTableBody');
  tbody.innerHTML = data.map(r => {
    const upBadge = r.is_up ? '<span class="badge up">UP</span>' : '<span class="badge down">DOWN</span>';
    return `
      <tr>
        <td class="mono">${formatIST(r.checked_at)}</td>
        <td>${upBadge}</td>
        <td>${r.status_code ?? '-'}</td>
        <td>${r.response_ms ?? '-'}</td>
        <td class="mono">${r.error ? escapeHtml(r.error) : ''}</td>
      </tr>
    `;
  }).join('');

  document.getElementById('historyModal').style.display = 'flex';
}

function hideHistory(){
  document.getElementById('historyModal').style.display = 'none';
  if (histChart) { histChart.destroy(); histChart = null; }
}
function closeModal(e){ if (e.target.id==='historyModal') hideHistory(); }

refresh();
setInterval(refresh, 10000);
</script>
</body>
</html>
"""

@app.get("/")
def index():
    return render_template_string(INDEX_HTML)

# -----------------------
# Run
# -----------------------
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)