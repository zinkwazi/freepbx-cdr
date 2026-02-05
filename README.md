# FreePBX CDR Automation (MySQL Export + Busy-Hours Report)

This repo is a small toolkit for FreePBX admins to:
- Export CDRs directly from the FreePBX MySQL/MariaDB database into a CSV **matching the FreePBX GUI export column order**
- Generate a friendly, end-user HTML report (search + filters + export filtered CSV) with a **busy-hours chart (07:00–19:59)**

This setup works on a FreePBX host that still runs **Python 3.6** on the PBX.

---

## Folder layout

```
freepbx-cdr/
  export_cdr.py
  make_cdr_report.py
  freepbx-export/           # CSV exports land here (you created this)
    cdr_YYYY-MM-DD.csv
    cdr_ytd_YYYY-MM-DD.csv
  call-details.html         # HTML report output (generated)
```

---

## Create a read-only MySQL user for CDR export

On the PBX:

```bash
mysql -u root -p
# or: sudo mysql
```

Create a least-privilege user (export runs on the PBX → localhost):

```sql
CREATE USER 'cdrreadonly'@'localhost' IDENTIFIED BY 'STRONG_PASSWORD_HERE';
GRANT SELECT ON asteriskcdrdb.cdr TO 'cdrreadonly'@'localhost';
FLUSH PRIVILEGES;
```

Verify:

```sql
SHOW GRANTS FOR 'cdrreadonly'@'localhost';
```

Quick test:

```bash
mysql -u cdrreadonly -p -D asteriskcdrdb -e "SELECT COUNT(*) FROM cdr;"
```

---

## Export CDRs to CSV (FreePBX-style)

### First: ensure the export folder exists

```bash
mkdir -p /root/freepbx-cdr/freepbx-export
```

### Export script: `export_cdr.py`

The exporter writes proper CSV with quoting (important because fields like `lastdata` can contain commas/quotes).

It supports:
- **default**: yesterday (00:00:00–23:59:59)
- `--date YYYY-MM-DD`
- `--ytd` (Jan 1 → today, 23:59:59)

#### Yesterday (default)

```bash
python3.6 /root/freepbx-cdr/export_cdr.py \
  --user cdrreadonly --password 'YOURPASS' \
  --out /root/freepbx-cdr/freepbx-export/cdr_$(date -d yesterday '+%Y-%m-%d').csv
```

#### Specific day

```bash
python3.6 /root/freepbx-cdr/export_cdr.py \
  --user cdrreadonly --password 'YOURPASS' \
  --date 2026-02-04 \
  --out /root/freepbx-cdr/freepbx-export/cdr_2026-02-04.csv
```

#### Year-to-date (Jan 1 → today)

```bash
python3.6 /root/freepbx-cdr/export_cdr.py \
  --user cdrreadonly --password 'YOURPASS' \
  --ytd \
  --out /root/freepbx-cdr/freepbx-export/cdr_ytd_$(date '+%Y-%m-%d').csv
```

> Tip: In an interactive shell you do **not** escape `%` in `date` format strings.
> In **cron**, `%` must be escaped (see below), or just use a wrapper shell script.

---

## Automate exports with cron (recommended: wrapper script)

### Why a wrapper script?
Cron treats `%` specially (it becomes a newline), which can break `$(date '+%Y-%m-%d')` unless you escape it.
A wrapper script avoids that pain and keeps your crontab readable.

Create `/root/freepbx-cdr/run_export_ytd.sh`:

```bash
cat >/root/freepbx-cdr/run_export_ytd.sh <<'EOF'
#!/bin/bash
set -euo pipefail

BASE="/root/freepbx-cdr"
OUTDIR="$BASE/freepbx-export"
mkdir -p "$OUTDIR"

TODAY="$(date '+%Y-%m-%d')"

python3.6 "$BASE/export_cdr.py" \
  --user cdrreadonly --password 'YOURPASS' \
  --ytd \
  --out "$OUTDIR/cdr_ytd_${TODAY}.csv"
EOF

chmod +x /root/freepbx-cdr/run_export_ytd.sh
```

Add to root’s crontab (example: 06:00 daily):

```bash
crontab -e
```

Add:

```
0 6 * * * /root/freepbx-cdr/run_export_ytd.sh >/var/log/freepbx-cdr-export.log 2>&1
```

### Security note about passwords
Putting a DB password in cron is convenient but not ideal.
Better options:
- Use a `~/.my.cnf` for the user running the job (permissions `0600`)
- Or `mysql_config_editor` (encrypted login path)

---

## Generate the HTML report from exported CSVs

### Report generator: `make_cdr_report.py`

This script:
- Looks in `freepbx-export/` for the newest CSV
- Dedupes ring-group fanout into one call per `uniqueid`/`linkedid`
- Normalizes timestamps to PST across a known timezone seam (configurable)
- Generates `call-details.html`
- Chart focuses on **07:00–19:59**
- Table includes most recent **2000** calls for performance and exports filtered CSV from the browser

### IMPORTANT: set the export folder

In `make_cdr_report.py`, ensure this matches your folder name:

```python
EXPORT_DIR = os.path.join(HERE, "freepbx-export")
```

(If your script currently uses `"export"`, change it to `"freepbx-export"`.)

### Dependencies (run report on a machine with pandas/numpy)

On your workstation (or any host running the report):

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install pandas numpy
```

Run the report:

```bash
source .venv/bin/activate
python3 make_cdr_report.py
open call-details.html
```

---

## PST timezone seam handling (optional but supported)

If the PBX timezone was changed mid-day, historical `calldate` values may need normalization.
This repo’s report generator supports a simple “seam” correction:

- Pre-seam timestamps are shifted by a fixed amount (example: **-2 hours**)
- Post-seam timestamps are left as-is

Configure in `make_cdr_report.py`:

```python
SEAM = pd.Timestamp("2026-02-04 16:20:00")     # buffer included
PRE_SEAM_SHIFT_HOURS = 2                       # subtract 2 hours pre-seam
```

If you don’t need seam correction, set `PRE_SEAM_SHIFT_HOURS = 0`.

---

## Troubleshooting

### My exported filename has backslashes
That happens when you escape `%` in an interactive shell (e.g., `+\%Y-\%m-\%d`).
Use plain `+%Y-%m-%d` interactively.
In cron: use a wrapper script (recommended).

### `ModuleNotFoundError: No module named 'pandas'`
Install dependencies in the venv you’re actually using:

```bash
source .venv/bin/activate
python -m pip install pandas numpy
```

### Report is slow with large CSVs
Limit the HTML table to the most recent 2000 calls to save system resources.

```python
MAX_ROWS = 2000
```

Increase/decrease as needed.

---

## Notes on CSV format

The header row matches the FreePBX GUI CDR export column order.
Example:

```csv
calldate,clid,src,dst,dcontext,channel,dstchannel,lastapp,lastdata,duration,billsec,disposition,amaflags,accountcode,uniqueid,userfield,did,cnum,cnam,outbound_cnum,outbound_cnam,dst_cnam,recordingfile,linkedid,peeraccount,sequence
```
