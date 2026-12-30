#!/usr/bin/env python3
"""Merge the CSV logs exported from every phone and compute field-test metrics.

Usage:
    python tools/analyze_field_logs.py field_logs/*.csv
    python tools/analyze_field_logs.py field_logs/ --since 2026-10-10T14:00 --until 2026-10-10T14:30
    python tools/analyze_field_logs.py field_logs/ --since 2026-10-10 --until 2026-10-10   (the whole day)

Prints a Markdown summary per routing mode:
  - messages originated / delivered (a message counts once, whichever copy arrived)
  - packet delivery ratio (PDR), SOS PDR
  - delivery-confirmation RTT measured on the *source* phone (no clock sync needed)
  - hops, data frames and all frames (incl. ACKs/HELLOs) per delivered message, bytes on air
  - per-phone battery drop over the window
  - sinkhole: packets swallowed, who quarantined whom and how long after sinkhole mode was switched on
"""

from __future__ import annotations

import argparse
import csv
import os
import statistics as st
import sys
from collections import defaultdict
from datetime import datetime, timedelta


def load(paths):
    rows = []
    for p in paths:
        # A mistyped path (or a shell glob that matched nothing and was passed through as the
        # literal "field_logs/*.csv") used to end the run with a FileNotFoundError traceback,
        # throwing away the logs that did exist. Say which one is missing and carry on.
        if not os.path.exists(p):
            print(f"warning: {p} does not exist, skipped", file=sys.stderr)
            continue
        # Any case of .csv: phones and Windows copies can name a log "node_A.CSV", which the
        # old "*.csv" glob skipped without a word on Linux and macOS.
        files = sorted(os.path.join(p, f) for f in os.listdir(p) if f.lower().endswith(".csv")) \
            if os.path.isdir(p) else [p]
        if os.path.isdir(p) and not files:
            print(f"warning: no .csv files in {p}", file=sys.stderr)
        for f in files:
            # utf-8-sig: a log opened and re-saved in Excel starts with a byte-order mark, which
            # glued itself to the first header ("\ufeffts_ms"), so every row was skipped in silence.
            kept = 0
            with open(f, newline="", encoding="utf-8-sig") as fh:
                for r in csv.DictReader(fh):
                    try:
                        r["ts"] = int(r["ts_ms"])
                    except (KeyError, ValueError, TypeError):
                        continue
                    for k in ("node", "event", "mode", "msg", "src", "dst", "peer", "rssi", "hops", "bytes", "value", "battery"):
                        r[k] = r.get(k) or ""
                    rows.append(r)
                    kept += 1
            if not kept:
                print(f"warning: no usable rows in {f} (is it a field log with a ts_ms column?)", file=sys.stderr)
    # the same phone's log may be exported twice: dedupe exact rows
    seen, out = set(), []
    for r in rows:
        k = (r["ts_ms"], r["node"], r["event"], r["msg"], r["peer"], r["value"])
        if k not in seen:
            seen.add(k)
            out.append(r)
    return sorted(out, key=lambda r: r["ts"])


def parse_time(s):
    return int(datetime.fromisoformat(s).timestamp() * 1000) if s else None


def cli_time(s):
    """--since/--until: a clean usage error for a time that isn't ISO format ("14:00" alone, or
    "10/10/2026"), instead of a ValueError traceback from deep inside main()."""
    try:
        return parse_time(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{s}' is not a date and time like 2026-10-10T14:00") from None


def cli_until(s):
    """--until: a bare date ("2026-10-10") means the end of that day. It used to mean its first
    millisecond (midnight), so "--until 2026-10-10" dropped the whole test day and printed
    "No rows in range." --since keeps the start of the day, so the pair covers the day."""
    t = cli_time(s)
    if t is not None and len(s.strip()) == 10:
        day = datetime.fromisoformat(s.strip())
        t = int((day + timedelta(days=1)).timestamp() * 1000) - 1
    return t


def fmt(xs, unit=""):
    xs = [x for x in xs if x is not None]
    if not xs:
        return "–"
    m = st.mean(xs)
    return f"{m:.1f}{unit}" + (f" (median {st.median(xs):.1f}{unit})" if len(xs) > 2 else "")


def sinkhole_starts(rows):
    """node -> every time (ms) its sinkhole mode was switched on, oldest first."""
    starts = defaultdict(list)
    for r in rows:
        if r["event"] == "SINKHOLE_MODE" and r["value"] == "true":
            starts[r["node"]].append(r["ts"])
    return dict(starts)


def attack_age_s(starts, node, ts):
    """Seconds since node's latest sinkhole switch-on at or before ts; None if it hadn't attacked yet.
    Only the start that came before the quarantine counts: with the mode toggled on, off and on
    again, measuring from the last start gave negative delays, and a quarantine before any attack
    was counted as a true positive."""
    before = [t for t in starts.get(node, []) if t <= ts]
    return (ts - before[-1]) / 1000 if before else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--since", type=cli_time)
    ap.add_argument("--until", type=cli_until)
    a = ap.parse_args()
    lo, hi = a.since, a.until
    if lo is not None and hi is not None and lo > hi:
        ap.error("--since is later than --until, so no rows can be in range")
    rows = load(a.paths)
    rows = [r for r in rows if (lo is None or r["ts"] >= lo) and (hi is None or r["ts"] <= hi)]
    if not rows:
        print("No rows in range.")
        return

    nodes = sorted({r["node"] for r in rows})
    nick = {}
    for r in rows:
        if r["event"] == "START" and r["value"].startswith("nick="):
            nick[r["node"]] = r["value"][5:]

    orig = {}  # msg -> row
    for r in rows:
        if r["event"] == "ORIG":
            orig[r["msg"]] = r
    msg_mode = {m: r["mode"] for m, r in orig.items()}
    delivered = {}  # msg -> first DELIVER row
    for r in rows:
        if r["event"] == "DELIVER" and r["msg"] in orig and r["msg"] not in delivered:
            delivered[r["msg"]] = r
    rtt = {}
    for r in rows:
        if r["event"] == "DELACK_RX" and r["msg"] not in rtt:
            try:
                rtt[r["msg"]] = int(r["value"])
            except ValueError:
                pass

    frames = defaultdict(lambda: {"data": 0, "all": 0, "bytes": 0, "fail": 0})
    hello = {"all": 0, "bytes": 0}
    for r in rows:
        if r["event"] not in ("TX_OK", "TX_FAIL"):
            continue
        b = int(r["bytes"]) if r["bytes"].isdigit() else 0
        if r["value"] == "Hello":
            hello["all"] += 1
            hello["bytes"] += b
            continue
        mode = r["mode"] or msg_mode.get(r["msg"], "?")
        f = frames[mode]
        f["all"] += 1
        f["bytes"] += b
        if r["value"] == "Data":
            f["data"] += 1
        if r["event"] == "TX_FAIL":
            f["fail"] += 1

    print(f"# Field test summary\n\nPhones: {', '.join(nick.get(n, n) + f' ({n})' for n in nodes)}")
    t0, t1 = rows[0]["ts"], rows[-1]["ts"]
    print(f"Window: {datetime.fromtimestamp(t0 / 1000):%Y-%m-%d %H:%M:%S} → {datetime.fromtimestamp(t1 / 1000):%H:%M:%S} ({(t1 - t0) / 60000:.1f} min)\n")

    print("| Mode | Sent | Delivered | PDR | SOS PDR | RTT at source (ms) | Hops | Data frames / delivered | All frames / delivered | Bytes / delivered | Failed writes |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for mode, label in (("M", "MARL"), ("F", "Flooding")):
        ms = [m for m, md in msg_mode.items() if md == mode]
        if not ms:
            continue
        d = [m for m in ms if m in delivered]
        sos = [m for m in ms if orig[m]["value"].startswith("EMERGENCY_SOS")]
        sos_d = [m for m in sos if m in delivered]
        f = frames[mode]
        nd = max(1, len(d))
        hops = [int(delivered[m]["hops"]) for m in d if delivered[m]["hops"].isdigit()]
        print(f"| {label} | {len(ms)} | {len(d)} | {len(d) / len(ms):.0%} | "
              f"{(f'{len(sos_d) / len(sos):.0%}' if sos else '–')} | {fmt([rtt.get(m) for m in ms])} | {fmt(hops)} | "
              f"{f['data'] / nd:.1f} | {f['all'] / nd:.1f} | {f['bytes'] / nd:.0f} | {f['fail']} |")
    print(f"\nHELLO/encounter traffic (shared by both modes): {hello['all']} frames, {hello['bytes']} bytes.")

    print("\n## Battery\n")
    for n in nodes:
        bs = [int(r["battery"]) for r in rows if r["node"] == n and r["battery"].isdigit()]
        if bs:
            print(f"- {nick.get(n, n)}: {bs[0]}% → {bs[-1]}% (Δ {bs[0] - bs[-1]} pts)")

    sink_on = sinkhole_starts(rows)
    drops = [r for r in rows if r["event"] == "SINK_DROP"]
    quar = [r for r in rows if r["event"] == "QUARANTINE"]
    if sink_on or drops or quar:
        print("\n## Sinkhole\n")
        for n, starts in sink_on.items():
            for ts in starts:
                print(f"- {nick.get(n, n)} switched sinkhole mode on at {datetime.fromtimestamp(ts / 1000):%H:%M:%S}")
        print(f"- Packets swallowed: {len(drops)}")
        for q in quar:
            target = q["peer"]
            dt = attack_age_s(sink_on, target, q["ts"])
            kind = "true positive" if dt is not None else "FALSE POSITIVE"
            when = f", {dt:.0f}s after the attack started" if dt is not None else ""
            print(f"- {nick.get(q['node'], q['node'])} quarantined {nick.get(target, target)} ({kind}{when})")

    fl = [r for r in rows if r["event"] == "FL_MERGE"]
    print(f"\nFederated averaging rounds: {len(fl)}")


if __name__ == "__main__":
    main()
