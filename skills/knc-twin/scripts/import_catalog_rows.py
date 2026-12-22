#!/usr/bin/env python3
"""Summarize characterization-catalog sample rows from a card_run .out file."""
import argparse
import json
import statistics
import sys


def summarize(path):
    groups = {}
    with open(path, encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.startswith("sample "):
                continue
            fields = line.split()
            if len(fields) != 9:
                raise ValueError("line %d: expected eight fields after sample" % line_no)
            _, test, threads, ctx, rep, index, n, wall_ns, ticks = fields
            del ctx, rep, index, wall_ns
            executions = int(n)
            if executions <= 0:
                raise ValueError("line %d: execution count must be positive" % line_no)
            groups.setdefault((test, int(threads)), []).append(int(ticks) / executions)
    if not groups:
        raise ValueError("no sample rows found")
    return [{"test": test, "threads": threads, "samples": len(values),
             "median_ticks_per_execution": statistics.median(values),
             "min_ticks_per_execution": min(values), "max_ticks_per_execution": max(values)}
            for (test, threads), values in sorted(groups.items())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="card_run .out file")
    parser.add_argument("--out", help="write JSON summary (default: stdout)")
    args = parser.parse_args()
    try:
        result = {"schema": "knc-twin.catalog-rows/1", "rows": summarize(args.input)}
        encoded = json.dumps(result, indent=2, sort_keys=True) + "\n"
        if args.out:
            with open(args.out, "w", encoding="utf-8") as stream:
                stream.write(encoded)
        else:
            sys.stdout.write(encoded)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
