#!/usr/bin/env python3
#
# export_cdr.py - Export FreePBX CDRs to CSV
#
# Usage:
#   Yesterday (default):
#     ./export_cdr.py
#   Specific day:
#     ./export_cdr.py --date 2026-07-15
#   Date range (inclusive):
#     ./export_cdr.py --start 2026-04-01 --end 2026-06-30
#   Year to date:
#     ./export_cdr.py --ytd
#   Custom output file:
#     ./export_cdr.py --date 2026-07-15 --out july15.csv
#
# Credentials:
#   Pass --user and --password on the command line, or create ~/.cdr-pbx
#   with key=value pairs (chmod 600 recommended):
#
#     user=cdruser
#     password=secret
#
#   Command line arguments override values from ~/.cdr-pbx.
#   host and port are optional in the file (defaults: 127.0.0.1, 3306).
#
import argparse
import csv
import os
import subprocess
import sys
from datetime import datetime, timedelta

COLUMNS = [
  "calldate","clid","src","dst","dcontext","channel","dstchannel",
  "lastapp","lastdata","duration","billsec","disposition","amaflags",
  "accountcode","uniqueid","userfield","did","cnum","cnam",
  "outbound_cnum","outbound_cnam","dst_cnam","recordingfile",
  "linkedid","peeraccount","sequence"
]

CRED_FILE = os.path.expanduser("~/.cdr-pbx")


def parse_ymd(s):
  return datetime.strptime(s, "%Y-%m-%d")


def day_bounds(dt_day):
  start = dt_day.replace(hour=0, minute=0, second=0)
  end   = dt_day.replace(hour=23, minute=59, second=59)
  return start, end


def load_cred_file(path):
  creds = {}
  if not os.path.isfile(path):
    return creds
  with open(path) as f:
    for line in f:
      line = line.strip()
      if not line or line.startswith("#") or "=" not in line:
        continue
      key, _, value = line.partition("=")
      creds[key.strip()] = value.strip()
  return creds


def run_mysql_tsv(user, password, host, port, where_sql):
  cols_sql = ", ".join(COLUMNS)
  sql = "SELECT {} FROM asteriskcdrdb.cdr {} ;".format(cols_sql, where_sql)
  cmd = [
    "mysql",
    "-h", host, "-P", str(port),
    "-u", user, "-p{}".format(password),
    "--batch", "--raw", "--skip-column-names",
    "-e", sql
  ]
  return subprocess.Popen(
    cmd,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    universal_newlines=True  # Python 3.6+
  )


def main():
  ap = argparse.ArgumentParser(
    description="Export FreePBX CDRs to CSV. Defaults to yesterday (00:00:00-23:59:59)."
  )
  ap.add_argument("--host", default=None)
  ap.add_argument("--port", type=int, default=None)
  ap.add_argument("--user", default=None)
  ap.add_argument("--password", default=None)
  ap.add_argument("--date", default=None, help="YYYY-MM-DD (exports that day)")
  ap.add_argument("--start", default=None, help="YYYY-MM-DD range start")
  ap.add_argument("--end", default=None, help="YYYY-MM-DD range end (inclusive)")
  ap.add_argument("--ytd", action="store_true", help="Year-to-date: Jan 1 00:00:00 through today 23:59:59")
  ap.add_argument("--out", default=None, help="Output CSV filename (optional)")
  args = ap.parse_args()

  # Credentials: command line wins, then ~/.cdr-pbx, then defaults for host/port
  file_creds = load_cred_file(CRED_FILE)
  user     = args.user     or file_creds.get("user")
  password = args.password or file_creds.get("password")
  host     = args.host     or file_creds.get("host", "127.0.0.1")
  port     = args.port     or int(file_creds.get("port", 3306))

  if not user or not password:
    print("Error: no credentials. Pass --user/--password or create {} with:".format(CRED_FILE), file=sys.stderr)
    print("  user=cdruser", file=sys.stderr)
    print("  password=secret", file=sys.stderr)
    sys.exit(1)

  if (args.start and not args.end) or (args.end and not args.start):
    print("Error: --start and --end must be used together.", file=sys.stderr)
    sys.exit(1)

  now = datetime.now()
  if args.ytd:
    start_dt = now.replace(month=1, day=1, hour=0, minute=0, second=0)
    end_dt   = now.replace(hour=23, minute=59, second=59)
    default_out = "cdr_ytd_{}.csv".format(now.strftime("%Y-%m-%d"))
  elif args.start and args.end:
    start_dt, _ = day_bounds(parse_ymd(args.start))
    _, end_dt   = day_bounds(parse_ymd(args.end))
    if end_dt < start_dt:
      print("Error: --end is before --start.", file=sys.stderr)
      sys.exit(1)
    default_out = "cdr_{}_to_{}.csv".format(args.start, args.end)
  elif args.date:
    day = parse_ymd(args.date)
    start_dt, end_dt = day_bounds(day)
    default_out = "cdr_{}.csv".format(day.strftime("%Y-%m-%d"))
  else:
    day = now - timedelta(days=1)
    start_dt, end_dt = day_bounds(day)
    default_out = "cdr_{}.csv".format(day.strftime("%Y-%m-%d"))

  out_file = args.out if args.out else default_out

  where_sql = "WHERE calldate >= '{}' AND calldate <= '{}' ORDER BY calldate".format(
    start_dt.strftime("%Y-%m-%d %H:%M:%S"),
    end_dt.strftime("%Y-%m-%d %H:%M:%S"),
  )

  p = run_mysql_tsv(user, password, host, port, where_sql)

  with open(out_file, "w", newline="", encoding="utf-8") as out_f:
    w = csv.writer(out_f, quoting=csv.QUOTE_MINIMAL)
    w.writerow(COLUMNS)
    for line in p.stdout:
      line = line.rstrip("\n")
      fields = line.split("\t")
      w.writerow(fields)

  err = p.stderr.read()
  rc = p.wait()
  if rc != 0:
    print(err, file=sys.stderr)
    sys.exit(rc)

  print("Wrote:", out_file)
  print("Range:", start_dt.strftime("%Y-%m-%d %H:%M:%S"), "to", end_dt.strftime("%Y-%m-%d %H:%M:%S"))


if __name__ == "__main__":
  main()
