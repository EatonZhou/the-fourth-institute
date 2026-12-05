"""Read Paper's natural reconciliation timings from the ResourceService user journal."""
import argparse
from datetime import datetime, timezone
import json
import statistics
import subprocess

PERIODIC = "paper index periodic refresh: "
SLOW = "slow resource index refresh: "


def summarize(entries):
    periodic, slow = [], []
    for entry in entries:
        message = entry["MESSAGE"]
        if PERIODIC in message:
            data = json.loads(message.partition(PERIODIC)[2])
            target = periodic
        elif SLOW in message:
            data = json.loads(message.partition(SLOW)[2])
            if data["adapter"] != "paper" or data["paths"] != 0:
                continue
            target = slow
        else:
            continue
        when = int(entry["__REALTIME_TIMESTAMP"]) / 1_000_000
        target.append({"at": datetime.fromtimestamp(when, timezone.utc).isoformat(),
                       "pid": entry.get("_PID"), **data})
    samples = periodic or slow
    durations = [sample["ran"] for sample in samples if sample.get("ok", True)]
    return {
        "population": "periodic" if periodic else "slow pathless paper refreshes",
        "count": len(samples), "timed_samples": len(durations),
        "median_run_seconds": statistics.median(durations) if durations else None,
        "samples": samples,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unit", required=True, help="ResourceService user unit")
    parser.add_argument("--since", default="30 minutes ago")
    parser.add_argument("--until", default="now")
    args = parser.parse_args()
    command = ["journalctl", "--user", "--no-pager", "--output=json", "--unit", args.unit,
               "--since", args.since, "--until", args.until, "--grep",
               'paper index periodic refresh: |slow resource index refresh: .*"adapter":"paper"']
    rows = subprocess.run(command, capture_output=True, text=True)
    # journalctl --grep exits 1 when no entries match. Other failures are errors.
    if rows.returncode and (rows.returncode != 1 or rows.stderr.strip()):
        raise SystemExit(rows.stderr or f"journalctl exited {rows.returncode}")
    result = summarize(json.loads(line) for line in rows.stdout.splitlines() if line.strip())
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["timed_samples"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
