"""Naive script vs robust bot, against the mock portal with and without faults.

Everything is counted from what the portal actually stored, not from what the bots report:
  filed once     valid invoices on the portal exactly once (the goal)
  duplicates     extra copies of an invoice (paid twice, in real life)
  missing        valid invoices not on the portal at all
  invalid filed  bad records that got onto the portal (should never happen)

    python -m bench.benchmark                 # writes bench/results.json and prints a table
"""

import argparse
import json
import tempfile
import time
from collections import Counter
from pathlib import Path

from bench.data import generate
from bench.naive import run_naive
from bench.server import PASSWORD, USERNAME, PortalServer
from portal_rpa.records import load_records
from portal_rpa.runner import Settings, run_batch

PROFILES = {
    "clean": {},
    "bad day": {
        "p_slow": 0.2,
        "slow_max_s": 0.8,
        "p_modal": 0.15,
        "p_500_before": 0.05,
        "p_500_after": 0.05,
        "session_max_requests": 40,
    },
    # Isolates the failure that causes duplicates: the portal saves, then shows an error.
    "error after save": {"p_500_after": 0.25},
}


def score(portal: PortalServer, records: list[dict]) -> dict:
    copies = Counter(s["invoice_number"] for s in portal.submissions())
    valid = [r["invoice_number"] for r in records if r["_kind"] == "valid"]
    invalid = [r["invoice_number"] for r in records if r["_kind"] != "valid"]
    return {
        "valid": len(valid),
        "filed_once": sum(copies[n] == 1 for n in valid),
        "duplicates": sum(max(0, copies[n] - 1) for n in valid),
        "missing": sum(copies[n] == 0 for n in valid),
        "invalid_filed": sum(copies[n] > 0 for n in invalid),
        "faults": portal.stats(),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--valid", type=int, default=32)
    parser.add_argument("--bad", type=int, default=4, help="records of each invalid kind")
    parser.add_argument("--seeds", type=int, nargs="+", default=[1, 2])
    parser.add_argument("--out", default="bench/results.json")
    parser.add_argument("--profiles", nargs="+", default=list(PROFILES), choices=list(PROFILES))
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="portal-bench-"))
    path = generate(work / "data", valid=args.valid, bad_total=args.bad, unknown_po=args.bad)
    raw = json.loads(path.read_text())
    items = load_records(path)
    rows = []
    with PortalServer() as portal:
        for profile in args.profiles:
            faults = PROFILES[profile]
            seeds = args.seeds if profile == "bad day" else args.seeds[:1]
            for seed in seeds if faults else [0]:
                for bot in ("naive", "robust"):
                    portal.reset(seed=seed, **faults)
                    print(f"== {profile} seed={seed} {bot}", flush=True)
                    t0 = time.perf_counter()
                    if bot == "naive":
                        run_naive(items, portal.url, USERNAME, PASSWORD, path.parent)
                    else:
                        run_batch(
                            items,
                            Settings(
                                base_url=portal.url,
                                username=USERNAME,
                                password=PASSWORD,
                                out_dir=work / f"{profile}-{seed}-{bot}",
                                backoff_s=0.5,
                            ),
                            path.parent,
                        )
                    result = score(portal, raw)
                    result.update(
                        profile=profile,
                        seed=seed,
                        bot=bot,
                        seconds=round(time.perf_counter() - t0, 1),
                    )
                    rows.append(result)
                    print({k: v for k, v in result.items() if k != "faults"}, flush=True)
    Path(args.out).write_text(json.dumps(rows, indent=2))
    print("\n" + to_markdown(rows))


def to_markdown(rows: list[dict]) -> str:
    out = [
        "| Portal | Script | Filed exactly once | Duplicates | Missing | Invalid filed | Time |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        label = r["profile"] + (f" (seed {r['seed']})" if r["profile"] == "bad day" else "")
        out.append(
            f"| {label} | {r['bot']} | {r['filed_once']}/{r['valid']} | {r['duplicates']} "
            f"| {r['missing']} | {r['invalid_filed']} | {r['seconds']:.0f} s |"
        )
    return "\n".join(out)


if __name__ == "__main__":
    main()
