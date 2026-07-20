#!/usr/bin/env python3
#
# Usage:
#   ./cdr_report.py cdr-Q2-2026.csv          (writes cdr-Q2-2026.html)
#   ./cdr_report.py --latest                 (old behavior: newest CSV in ./export)
#   ./cdr_report.py -h                       (help)
#
import os, glob, re, json, argparse, datetime as dt
import pandas as pd
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))

# Pick newest CSV in THIS folder (prefers cdr__*.csv)
EXPORT_DIR = os.path.join(HERE, "export")

ap = argparse.ArgumentParser(
    description="Generate call-details.html report from a FreePBX CDR CSV export. "
                "An input CSV is required unless --latest is used."
)
ap.add_argument("csv", nargs="?", default=None,
                help="Path to input CDR CSV file (required unless --latest is given)")
ap.add_argument("--latest", action="store_true",
                help="Ignore the csv argument and use the newest CSV in {} (prefers cdr__*.csv)".format(EXPORT_DIR))
args = ap.parse_args()

if args.latest:
    candidates = (
        glob.glob(os.path.join(EXPORT_DIR, "cdr__*.csv")) +
        glob.glob(os.path.join(EXPORT_DIR, "*.csv"))
    )
    if not candidates:
        raise FileNotFoundError(f"No CSV files found in {EXPORT_DIR}")

    SRC = max(candidates, key=os.path.getmtime)
elif args.csv:
    if not os.path.isfile(args.csv):
        ap.error(f"Input CSV not found: {args.csv}")
    SRC = args.csv
else:
    ap.error("An input CSV is required. Provide a CSV path, or use --latest to pick the newest CSV in ./export. See -h for help.")


# Output HTML uses the same name prefix as the input CSV (written alongside it)
OUT = os.path.splitext(SRC)[0] + ".html"

# Read CSV (low_memory=False avoids mixed-type DtypeWarning + is more consistent)
df = pd.read_csv(SRC, low_memory=False)

# ----------------------------
# Time normalization (PST seam)
# ----------------------------
# Parse the exported calldate
df["calldate"] = pd.to_datetime(df.get("calldate"), errors="coerce")
df["calldate_pst"] = df["calldate"]

# Fix timezone seam:
# Before 2026-02-04 ~16:16 the PBX was effectively UTC-06; PST is UTC-08 => subtract 2 hours.
# A small buffer is used to avoid misclassifying rows written during the change.
SEAM = pd.Timestamp("2026-02-04 16:20:00")
PRE_SEAM_SHIFT_HOURS = 2
mask = df["calldate"].notna() & (df["calldate"] < SEAM)
df.loc[mask, "calldate_pst"] = df.loc[mask, "calldate"] - pd.Timedelta(hours=PRE_SEAM_SHIFT_HOURS)

# Numeric columns
for c in ["duration", "billsec"]:
    if c in df.columns:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)

df["disposition"] = df.get("disposition", "UNKNOWN").fillna("UNKNOWN").astype(str)

# Caller name: quoted portion of CLID, else Unknown
def clid_to_name(clid):
    s = "" if pd.isna(clid) else str(clid)
    m = re.search(r'"([^"]+)"', s)
    if m:
        name = m.group(1).strip()
        return name if name else "Unknown"
    m2 = re.search(r'^(.*?)\s*<', s)
    if m2:
        name = m2.group(1).strip().strip('"')
        return name if name else "Unknown"
    return "Unknown"

df["caller_name"] = df.get("clid", pd.Series([""] * len(df))).apply(clid_to_name)

# Ensure columns exist
for c in ["src", "dst", "did", "uniqueid", "linkedid"]:
    if c not in df.columns:
        df[c] = ""

# Dedupe: group by uniqueid (fallback linkedid, then row index)
fallback_key = df["uniqueid"].astype(str).replace({"nan": ""})
callkey = fallback_key.where(fallback_key.str.strip() != "", df["linkedid"].astype(str))
callkey = callkey.where(callkey.str.strip() != "", df.index.astype(str))
df["_callkey"] = callkey

# Rank disposition to pick the "best" leg
disp_rank = {"ANSWERED": 4, "BUSY": 3, "NO ANSWER": 2, "FAILED": 1}
df["_disp_rank"] = df["disposition"].str.upper().map(disp_rank).fillna(0).astype(int)

def agg_disposition(s):
    u = [x.upper() for x in s.astype(str)]
    if "ANSWERED" in u: return "ANSWERED"
    if "BUSY" in u: return "BUSY"
    if "NO ANSWER" in u: return "NO ANSWER"
    if "FAILED" in u: return "FAILED"
    return s.astype(str).value_counts().index[0] if len(s) else "UNKNOWN"

# Representative row per callkey (using PST-normalized time for ordering)
df_sorted = df.sort_values(
    by=["_callkey", "_disp_rank", "billsec", "duration", "calldate_pst"],
    ascending=[True, False, False, False, False],
    na_position="last",
)
rep = df_sorted.groupby("_callkey", as_index=False).first()

# Aggregate call stats
agg = df.groupby("_callkey").agg(
    billsec_max=("billsec", "max"),
    duration_max=("duration", "max"),
    disposition_agg=("disposition", agg_disposition),
    legs=("uniqueid", "size"),
).reset_index()

calls = rep.merge(agg, on="_callkey", how="left")

# Defensive: make sure calldate_pst survived merge
if "calldate_pst" not in calls.columns:
    calls["calldate_pst"] = calls["calldate"]

# Display columns
calls["calldate_pst_display"] = calls["calldate_pst"].dt.strftime("%Y-%m-%d %H:%M:%S")
calls["duration_display"] = calls["duration_max"].fillna(0).astype(int)
calls["billsec_display"] = calls["billsec_max"].fillna(0).astype(int)
calls["disposition_display"] = calls["disposition_agg"].fillna(calls["disposition"]).astype(str)

# Time range (based on deduped calls)
t_min = calls["calldate_pst"].min()
t_max = calls["calldate_pst"].max()

def fmt_dt(x):
    if pd.isna(x):
        return "Unknown"
    return pd.to_datetime(x).strftime("%Y-%m-%d %H:%M:%S")

time_range_display = f"{fmt_dt(t_min)} to {fmt_dt(t_max)}"

# Time-of-day counts (deduped, PST-normalized)
calls["hour"] = calls["calldate_pst"].dt.hour
hour_counts_full = calls["hour"].value_counts().reindex(range(24), fill_value=0).astype(int)

# Focus window (7AM–7PM)
BUSY_START = 7
BUSY_END = 19  # inclusive (19:00 hour)
busy_hours = list(range(BUSY_START, BUSY_END + 1))
hour_counts_busy = [int(hour_counts_full.loc[h]) for h in busy_hours]

# Summary
total_calls = int(len(calls))
answered = int((calls["disposition_display"].str.upper() == "ANSWERED").sum())
missed = int(total_calls - answered)
total_talk = int(calls["billsec_display"].sum())
avg_talk = float(calls["billsec_display"].mean() if total_calls else 0.0)

# Peak hour within busy window
busy_peak_idx = int(np.argmax(hour_counts_busy)) if hour_counts_busy else 0
busy_peak_hour = busy_hours[busy_peak_idx] if hour_counts_busy else BUSY_START
busy_peak_calls = hour_counts_busy[busy_peak_idx] if hour_counts_busy else 0

top_callers = calls["caller_name"].value_counts().head(10)
top_dsts = calls["dst"].astype(str).value_counts().head(10)

# Limit table rows for large datasets (keeps browser fast)
MAX_ROWS = 2000
calls_for_table = calls.sort_values("calldate_pst", ascending=False).head(MAX_ROWS)

payload = {
    "meta": {
        "title": "Color Services Call Detail Report",
        "source_file": os.path.basename(SRC),
        "generated": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "raw_rows": int(len(df)),
        "deduped_calls": total_calls,
        "deduped_calls_total": int(len(calls)),
        "table_rows": int(len(calls_for_table)),
        "answered": answered,
        "missed": missed,
        "total_talk_sec": total_talk,
        "avg_talk_sec": avg_talk,
        "time_range": time_range_display,
        "seam_note": "",
        "busy_window": f"{BUSY_START:02d}:00–{BUSY_END:02d}:59",
        "busy_peak_hour": busy_peak_hour,
        "busy_peak_calls": busy_peak_calls,
    },
    "hour_counts_full": hour_counts_full.astype(int).tolist(),
    "busy_hours": busy_hours,
    "hour_counts_busy": hour_counts_busy,
    "top_callers": [{"label": k, "value": int(v)} for k, v in top_callers.items()],
    "top_dsts": [{"label": k, "value": int(v)} for k, v in top_dsts.items()],
    "records": []
}

# Human table columns only
show_cols = [
    "calldate_pst_display",
    "caller_name",
    "src",
    "dst",
    "did",
    "disposition_display",
    "duration_display",
    "billsec_display",
]
for c in show_cols:
    if c not in calls_for_table.columns:
        calls_for_table[c] = ""

payload["records"] = calls_for_table[show_cols].fillna("").to_dict(orient="records")

# ----------------------------
# HTML (token replacement)
# ----------------------------
HTML_TEMPLATE = r'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>__TITLE__</title>
<style>
  :root {
    --text: #111;
    --muted: #555;
    --line: #d9d9d9;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;
    --sans: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, Helvetica, Arial;
  }
  html, body { height: 100%; }
  body {
    margin: 0;
    font-family: var(--sans);
    background: #fff;
    color: var(--text);
  }
  .wrap { max-width: 1100px; margin: 0 auto; padding: 20px 18px 28px; }
  header {
    display:flex; gap:14px; align-items:flex-end; justify-content:space-between;
    padding: 12px 12px 10px;
    border: 1px solid var(--line);
    border-radius: 12px;
    background: #fff;
  }
  h1 { margin:0; font-size: 20px; }
  .sub { margin:6px 0 0; color: var(--muted); font-size: 13px; }
  .meta-right { text-align: right; color: var(--muted); font-size: 13px; }
  .grid { display:grid; grid-template-columns: 1fr; gap: 12px; margin-top: 12px; }
  .card {
    border: 1px solid var(--line);
    border-radius: 12px;
    background: #fff;
    padding: 12px;
  }
  .card h2 { margin:0 0 10px; font-size: 15px; }
  .kpis {
    display:grid;
    grid-template-columns: repeat(5, minmax(0, 1fr));
    gap: 10px;
  }
  .kpi {
    border: 1px solid var(--line);
    border-radius: 12px;
    padding: 10px 10px 8px;
    background: #fff;
  }
  .kpi .label { font-size: 12px; color: var(--muted); }
  .kpi .value { margin-top: 6px; font-size: 18px; font-family: var(--mono); }
  .kpi .hint { margin-top: 4px; font-size: 12px; color: var(--muted); }
  .chart {
    width: 100%;
    height: 320px;
    border-radius: 12px;
    background: #fff;
    border: 1px solid var(--line);
    overflow: hidden;
  }
  .lists { display:grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 10px; }
  .list { display:flex; flex-direction:column; gap: 8px; font-family: var(--mono); font-size: 12px; }
  .list .item {
    display:flex; justify-content:space-between; gap: 10px;
    padding: 8px 10px;
    border: 1px solid #e6e6e6;
    border-radius: 10px;
    background: #fff;
  }
  .filters {
    display:flex; flex-wrap:wrap; gap: 10px;
    align-items:center;
    padding: 10px 10px;
    border: 1px solid var(--line);
    border-radius: 12px;
    background: #fff;
  }
  input[type="text"], select {
    color: #111;
    background: #fff;
    border: 1px solid #cfcfcf;
    border-radius: 10px;
    padding: 9px 10px;
    font-size: 13px;
    outline: none;
  }
  input[type="text"] { flex: 1; min-width: 240px; }
  select { min-width: 180px; }
  button {
    cursor:pointer;
    border: 1px solid #cfcfcf;
    background: #f6f6f6;
    color: #111;
    border-radius: 10px;
    padding: 9px 12px;
    font-size: 13px;
  }
  button:hover { background: #efefef; }
  .tablewrap {
    margin-top: 12px;
    border: 1px solid var(--line);
    border-radius: 12px;
    overflow:hidden;
    background: #fff;
  }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  thead th {
    position: sticky; top: 0;
    background: #f2f2f2;
    border-bottom: 1px solid var(--line);
    color: #111;
    text-align: left;
    padding: 10px 10px;
    font-weight: 600;
    cursor: pointer;
    user-select: none;
  }
  thead th .sort { color: #777; font-weight: 400; margin-left: 6px; }
  tbody td {
    border-top: 1px solid #e6e6e6;
    padding: 9px 10px;
    vertical-align: top;
    color: #111;
  }
  .tag {
    display:inline-flex; align-items:center;
    border-radius: 999px; padding: 3px 8px;
    border: 1px solid #cfcfcf;
    font-family: var(--mono); font-size: 12px;
    background: #fff;
  }
  .tag.good { border-color: rgba(52,211,153,0.9); color: #0b6b4f; }
  .tag.bad { border-color: rgba(251,113,133,0.9); color: #9a1d2f; }
  .tag.warn { border-color: rgba(251,191,36,0.9); color: #7a5400; }
  .mono { font-family: var(--mono); }
  .muted { color: var(--muted); }
  .small { font-size: 12px; }

  @media (max-width: 980px) {
    .kpis { grid-template-columns: repeat(2, minmax(0,1fr)); }
    .lists { grid-template-columns: 1fr; }
  }

  @media print {
    button, .filters { display: none !important; }
    .card { break-inside: avoid; page-break-inside: avoid; }
    thead { display: table-header-group; }
    tr { break-inside: avoid; page-break-inside: avoid; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>__TITLE__</h1>
      <div class="sub">Range: __TIME_RANGE__</div>
      <div class="sub small">__SEAM_NOTE__</div>
    </div>
    <div class="meta-right">
      <div>Generated: __GENERATED__</div>
      <div>Source: __SOURCE__</div>
      <div>Raw rows: __RAW_ROWS__ • Deduped calls: __CALLS__</div>
      <div>Chart window: __BUSY_WINDOW__</div>
    </div>
  </header>

  <section class="grid">
    <div class="card">
      <h2>Summary</h2>
      <div class="kpis" id="kpis"></div>
    </div>

    <div class="card">
      <h2>Call volume by time of day (PST)</h2>
      <div class="chart" id="chartHour"></div>
      <div class="muted small" style="margin-top:8px;">Chart focuses on __BUSY_WINDOW__. Counts are labeled on bars.</div>

      <div class="lists">
        <div>
          <h2 style="margin-top:14px;">Top callers</h2>
          <div class="list" id="topCallers"></div>
        </div>
        <div>
          <h2 style="margin-top:14px;">Top destinations</h2>
          <div class="list" id="topDsts"></div>
        </div>
      </div>
    </div>

    <div class="card">
      <h2>Call Detail</h2>
      <div class="filters">
        <input id="q" type="text" placeholder="Search caller/src/dst/DID/disposition..."/>
        <select id="disp"><option value="">Disposition: All</option></select>
        <select id="dstSel"><option value="">Dst: All</option></select>
        <button id="reset">Reset</button>
        <button id="exportCsv">Export filtered CSV</button>
      </div>

      <div class="tablewrap">
        <table id="tbl">
          <thead>
            <tr>
              <th data-k="calldate_pst_display">Time (PST)<span class="sort" id="s_calldate_pst_display"></span></th>
              <th data-k="caller_name">Caller<span class="sort" id="s_caller_name"></span></th>
              <th data-k="src">Src<span class="sort" id="s_src"></span></th>
              <th data-k="dst">Dst<span class="sort" id="s_dst"></span></th>
              <th data-k="did">DID<span class="sort" id="s_did"></span></th>
              <th data-k="disposition_display">Disposition<span class="sort" id="s_disposition_display"></span></th>
              <th data-k="duration_display">Dur<span class="sort" id="s_duration_display"></span></th>
              <th data-k="billsec_display">Talk<span class="sort" id="s_billsec_display"></span></th>
            </tr>
          </thead>
          <tbody id="tbody"></tbody>
        </table>
      </div>

      <div class="muted small" style="margin-top:10px;">
        Dedupe: grouped by uniqueid when present; picks the best leg (ANSWERED &gt; others, then max talk time), and aggregates disposition per call. Table shows most recent __TABLE_ROWS__ calls for performance.
      </div>
    </div>
  </section>
</div>

<script>
const REPORT = __PAYLOAD_JSON__;
</script>

<script>
function fmtHMS(seconds) {
  seconds = Math.max(0, Number(seconds || 0));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.floor(seconds % 60);
  if (h > 0) return `${h}h ${m}m ${s}s`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

function dispositionTag(d) {
  const v = String(d || '').toUpperCase();
  if (v === 'ANSWERED') return `<span class="tag good">ANSWERED</span>`;
  if (v === 'BUSY') return `<span class="tag warn">BUSY</span>`;
  if (v === 'FAILED') return `<span class="tag bad">FAILED</span>`;
  if (v === 'NO ANSWER') return `<span class="tag bad">NO ANSWER</span>`;
  return `<span class="tag">${v || 'UNKNOWN'}</span>`;
}

function svgBarChartWithAxisAndLabels(container, labels, values) {
  const el = document.getElementById(container);
  const width = el.clientWidth || 900;
  const height = el.clientHeight || 320;

  const padL = 44, padR = 16, padT = 22, padB = 36;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;

  const max = Math.max(1, ...values);
  const n = Math.max(1, values.length);
  const barW = plotW / n;
  const gap = Math.min(6, barW * 0.25);

  const ticks = 4;
  let grid = '';
  for (let i=0;i<=ticks;i++) {
    const v = Math.round((max / ticks) * i);
    const y = padT + plotH - (v / max) * plotH;
    grid += `
      <line x1="${padL}" y1="${y}" x2="${width-padR}" y2="${y}" stroke="#e6e6e6" />
      <text x="${padL-8}" y="${y+4}" text-anchor="end" font-size="11"
        fill="#333" font-family="ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace">${v}</text>
    `;
  }

  let bars = '';
  values.forEach((val, i) => {
    const x = padL + i * barW + gap/2;
    const bw = Math.max(6, barW - gap);
    const h = (val / max) * plotH;
    const y = padT + plotH - h;

    const showLabel = (val > 0) || (i % 6 === 0);
    const labelY = Math.max(12, y - 6);

    const lbl = labels[i] ?? '';

    bars += `
      <g>
        <rect x="${x}" y="${y}" width="${bw}" height="${h}" rx="7"
          fill="rgba(125,211,252,0.60)" stroke="rgba(0,0,0,0.18)" />
        ${ showLabel ? `<text x="${x + bw/2}" y="${labelY}" text-anchor="middle"
            font-size="11" fill="#111"
            font-family="ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace">${val}</text>` : '' }
        <text x="${x + bw/2}" y="${height - 10}" text-anchor="middle"
            font-size="10" fill="#333">${lbl}</text>
      </g>
    `;
  });

  el.innerHTML = `
    <svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" xmlns="http://www.w3.org/2000/svg">
      <rect x="0" y="0" width="${width}" height="${height}" fill="#fff" />
      ${grid}
      <line x1="${padL}" y1="${padT+plotH}" x2="${width-padR}" y2="${padT+plotH}" stroke="#cfcfcf" />
      ${bars}
      <text x="${padL}" y="14" font-size="12" fill="#333">Calls</text>
    </svg>
  `;
}

function renderKpis() {
  const m = REPORT.meta;
  const kpis = [
    { label: 'Total Calls', value: m.deduped_calls, hint: 'Deduped calls (all time)' },
    { label: 'Answered', value: m.answered, hint: 'Calls with any answered leg' },
    { label: 'Missed', value: m.missed, hint: 'Answered' },
    { label: 'Total Talk Time', value: fmtHMS(m.total_talk_sec), hint: 'Sum of talk seconds' },
    { label: 'Peak Hour', value: String(m.busy_peak_hour).padStart(2,'0') + ':00', hint: `${m.busy_peak_calls} calls` },
  ];
  document.getElementById('kpis').innerHTML = kpis.map(k => `
    <div class="kpi">
      <div class="label">${k.label}</div>
      <div class="value">${k.value}</div>
      <div class="hint">${k.hint}</div>
    </div>
  `).join('');
}

function renderTopLists() {
  document.getElementById('topCallers').innerHTML = REPORT.top_callers.map(x => `
    <div class="item"><span>${x.label}</span><span class="muted">${x.value}</span></div>
  `).join('');
  document.getElementById('topDsts').innerHTML = REPORT.top_dsts.map(x => `
    <div class="item"><span>${x.label}</span><span class="muted">${x.value}</span></div>
  `).join('');
}

function uniqueSorted(arr) {
  const set = new Set(arr.filter(v => v !== null && v !== undefined && String(v).trim() !== ''));
  return Array.from(set).sort((a,b) => String(a).localeCompare(String(b), undefined, {numeric:true}));
}

const state = { q:'', disp:'', dst:'', sortKey:'calldate_pst_display', sortDir:'desc' };

function escapeHtml(s) {
  return String(s ?? '')
    .replaceAll('&','&amp;')
    .replaceAll('<','&lt;')
    .replaceAll('>','&gt;')
    .replaceAll('"','&quot;')
    .replaceAll("'",'&#039;');
}

function matches(r) {
  if (state.disp && String(r.disposition_display).toUpperCase() !== state.disp) return false;
  if (state.dst && String(r.dst) !== state.dst) return false;

  const q = state.q.trim().toLowerCase();
  if (!q) return true;

  const hay = [
    r.calldate_pst_display, r.caller_name, r.src, r.dst, r.did, r.disposition_display,
    String(r.duration_display), String(r.billsec_display)
  ].join(' ').toLowerCase();

  return hay.includes(q);
}

function sortRows(rows) {
  const key = state.sortKey;
  const dir = state.sortDir === 'asc' ? 1 : -1;
  rows.sort((a,b) => {
    const av = a[key], bv = b[key];
    const na = Number(av), nb = Number(bv);
    const bothNum = !Number.isNaN(na) && !Number.isNaN(nb) && String(av).trim() !== '' && String(bv).trim() !== '';
    if (bothNum) return (na - nb) * dir;
    return String(av).localeCompare(String(bv), undefined, {numeric:true}) * dir;
  });
}

let currentRows = [];

function updateSortIndicators() {
  document.querySelectorAll('thead th .sort').forEach(el => el.textContent = '');
  const el = document.getElementById('s_' + state.sortKey);
  if (el) el.textContent = state.sortDir === 'asc' ? '▲' : '▼';
}

function renderTable() {
  const rows = REPORT.records.filter(matches);
  sortRows(rows);
  currentRows = rows;
  document.getElementById('tbody').innerHTML = rows.map(r => `
    <tr>
      <td class="mono">${escapeHtml(r.calldate_pst_display)}</td>
      <td>${escapeHtml(r.caller_name || 'Unknown')}</td>
      <td class="mono">${escapeHtml(r.src)}</td>
      <td class="mono">${escapeHtml(r.dst)}</td>
      <td class="mono">${escapeHtml(r.did || '')}</td>
      <td>${dispositionTag(r.disposition_display)}</td>
      <td class="mono">${escapeHtml(r.duration_display)}</td>
      <td class="mono">${escapeHtml(r.billsec_display)}</td>
    </tr>
  `).join('');
  updateSortIndicators();
}

function bindFilters() {
  const dispEl = document.getElementById('disp');
  const dstEl = document.getElementById('dstSel');

  uniqueSorted(REPORT.records.map(r => String(r.disposition_display || '').toUpperCase())).forEach(v => {
    const opt = document.createElement('option');
    opt.value = v; opt.textContent = `Disposition: ${v}`;
    dispEl.appendChild(opt);
  });
  uniqueSorted(REPORT.records.map(r => String(r.dst))).slice(0,250).forEach(v => {
    const opt = document.createElement('option');
    opt.value = v; opt.textContent = `Dst: ${v}`;
    dstEl.appendChild(opt);
  });

  document.getElementById('q').addEventListener('input', e => { state.q = e.target.value; renderTable(); });
  dispEl.addEventListener('change', e => { state.disp = e.target.value; renderTable(); });
  dstEl.addEventListener('change', e => { state.dst = e.target.value; renderTable(); });

  document.getElementById('reset').addEventListener('click', () => {
    state.q=''; state.disp=''; state.dst='';
    document.getElementById('q').value='';
    dispEl.value=''; dstEl.value='';
    renderTable();
  });

  document.getElementById('exportCsv').addEventListener('click', () => {
    const headers = ['Time(PST)','Caller','Src','Dst','DID','Disposition','Dur','Talk'];
    const lines = [headers.join(',')];
    currentRows.forEach(r => {
      const row = [
        r.calldate_pst_display, r.caller_name, r.src, r.dst, r.did,
        r.disposition_display, r.duration_display, r.billsec_display
      ].map(x => `"${String(x ?? '').replaceAll('"','""')}"`);
      lines.push(row.join(','));
    });
    const blob = new Blob([lines.join('\n')], {type:'text/csv;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = 'cdr_clean_filtered.csv';
    document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(url);
  });

  document.querySelectorAll('thead th[data-k]').forEach(th => {
    th.addEventListener('click', () => {
      const key = th.getAttribute('data-k');
      if (state.sortKey === key) state.sortDir = (state.sortDir === 'asc') ? 'desc' : 'asc';
      else { state.sortKey = key; state.sortDir = (key === 'calldate_pst_display') ? 'desc' : 'asc'; }
      renderTable();
    });
  });
}

function initCharts() {
  const labels = REPORT.busy_hours.map(h => String(h).padStart(2,'0'));
  svgBarChartWithAxisAndLabels('chartHour', labels, REPORT.hour_counts_busy);
}
window.addEventListener('resize', initCharts);

renderKpis();
renderTopLists();
bindFilters();
initCharts();
renderTable();
</script>
</body>
</html>
'''

html = (HTML_TEMPLATE
        .replace("__TITLE__", payload["meta"]["title"])
        .replace("__TIME_RANGE__", payload["meta"]["time_range"])
        .replace("__SEAM_NOTE__", payload["meta"]["seam_note"])
        .replace("__BUSY_WINDOW__", payload["meta"]["busy_window"])
        .replace("__GENERATED__", payload["meta"]["generated"])
        .replace("__SOURCE__", payload["meta"]["source_file"])
        .replace("__RAW_ROWS__", str(payload["meta"]["raw_rows"]))
        .replace("__CALLS__", str(payload["meta"]["deduped_calls"]))
        .replace("__TABLE_ROWS__", str(payload["meta"]["table_rows"]))
        .replace("__PAYLOAD_JSON__", json.dumps(payload, ensure_ascii=False))
)

with open(OUT, "w", encoding="utf-8") as f:
    f.write(html)

print("Loaded:", os.path.basename(SRC))
print("Wrote:", OUT)
