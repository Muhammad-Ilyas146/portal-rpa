"""portal-rpa command line.

portal-rpa validate invoices.json
PORTAL_USERNAME=... PORTAL_PASSWORD=... portal-rpa run invoices.json --portal-url URL
"""

import argparse
import os
import sys
from pathlib import Path

from portal_rpa.records import load_records
from portal_rpa.runner import Settings, run_batch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="portal-rpa")
    sub = parser.add_subparsers(dest="command", required=True)

    v = sub.add_parser("validate", help="check records without opening the portal")
    v.add_argument("records")

    r = sub.add_parser("run", help="submit records to the portal")
    r.add_argument("records")
    r.add_argument("--portal-url", default=os.environ.get("PORTAL_URL", "http://127.0.0.1:8000"))
    r.add_argument("--out", default="runs/latest", help="report, ledger and evidence folder")
    r.add_argument("--max-attempts", type=int, default=4)
    r.add_argument("--headed", action="store_true", help="show the browser")
    r.add_argument("--no-trace", action="store_true", help="don't record traces of failures")
    r.add_argument("--video", action="store_true", help="record a video of the run into --out")
    r.add_argument("--slow-mo", type=int, default=0, help="milliseconds between actions")
    args = parser.parse_args(argv)

    items = load_records(args.records)
    if args.command == "validate":
        bad = [i for i in items if i.errors]
        for i in bad:
            print(f"{i.key}: {'; '.join(i.errors)}")
        print(f"{len(items) - len(bad)} of {len(items)} records ready to submit")
        return 1 if bad else 0

    username, password = os.environ.get("PORTAL_USERNAME"), os.environ.get("PORTAL_PASSWORD")
    if not username or not password:
        print(
            "Set PORTAL_USERNAME and PORTAL_PASSWORD (credentials never go in files).",
            file=sys.stderr,
        )
        return 2
    report = run_batch(
        items,
        Settings(
            base_url=args.portal_url,
            username=username,
            password=password,
            out_dir=Path(args.out),
            max_attempts=args.max_attempts,
            headless=not args.headed,
            trace_failures=not args.no_trace,
            video_dir=Path(args.out) / "video" if args.video else None,
            slow_mo_ms=args.slow_mo,
        ),
        base_dir=Path(args.records).parent,
    )
    print(f"\n{report['counts']} in {report['seconds']} s. Report: {args.out}/report.md")
    return 0 if not report["counts"].get("failed") else 1


if __name__ == "__main__":
    sys.exit(main())
