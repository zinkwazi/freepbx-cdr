#!/usr/bin/env python3
import argparse, csv, subprocess, sys
from datetime import datetime, timedelta

COLUMNS = [
  "calldate","clid","src","dst","dcontext","channel","dstchannel",
  "lastapp","lastdata","duration","billsec","disposition","amaflags",
  "accountcode","uniqueid","userfield","did","cnum","cnam",
  "outbound_cnum","outbound_cnam","dst_cnam","recordingfile",
  "linkedid","peeraccount","sequence"
]

def parse_ymd(s):
  return datetime.strptime(s, "%Y-%m-%d")

def day_bounds(dt_day):
  start = dt_day.replace(hour=0, minute=0, second=0)
  end   = dt_day.replace(hour=23, minute=59, second=59)
  return start, end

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
    description="Export FreePBX CDRs to CSV. Defaults to yesterday (00:00:00–23:59:59)."
  )
  ap.add_argument("--host", default="127.0.0.1")
  ap.add_argument("--port", type=int, default=3306)
  ap.add_argument("--user", required=True)
  ap.add_argument("--password", required=True)

  ap.add_argument("--date", default=None, help="YYYY-MM-DD (exports that day)")
  ap.add_argument("--ytd", action="store_true", help="Year-to-date: Jan 1 00:00:00 through today 23:59:59")

  ap.add_argument("--out", default=None, help="Output CSV filename (optional)")
  args = ap.parse_args()

  now = datetime.now()

  if args.ytd:
    start_dt = now.replace(month=1, day=1, hour=0, minute=0, second=0)
    end_dt   = now.replace(hour=23, minute=59, second=59)
    default_out = "cdr_ytd_{}.csv".format(now.strftime("%Y-%m-%d"))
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

  p = run_mysql_tsv(args.user, args.password, args.host, args.port, where_sql)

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
