#!/usr/bin/env python3
import argparse
import csv
import gzip
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone

BUCKET_SECONDS = 60
MAX_RANGE_SECONDS = 7 * 24 * 3600
DEFAULT_MAX_POINTS = 2000
RETENTION_WEEKS = 260
SOURCE_COLUMNS = {
    "intro": ("intro_l1", "intro_l2", "intro_l3"),
    "appt_a": ("appt_a_l1", "appt_a_l2", "appt_a_l3"),
    "appt_b": ("appt_b_l1", "appt_b_l2", "appt_b_l3"),
}
CURRENT_COLUMNS = tuple(column for columns in SOURCE_COLUMNS.values() for column in columns)
ARCHIVE_HEADER = ["ts_iso"] + list(CURRENT_COLUMNS)


def parse_datetime(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), timezone.utc)
    text = str(value or "").strip()
    if not text:
        raise ValueError("timestamp vide")
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(timezone.utc)


def parse_timestamp(value):
    return parse_datetime(value).timestamp()


def format_timestamp(value):
    return datetime.fromtimestamp(float(value), timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def week_start(value):
    parsed = parse_datetime(value)
    return (parsed - timedelta(days=parsed.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def archive_path(directory, value, compressed=True):
    suffix = ".csv.gz" if compressed else ".csv"
    return os.path.join(directory, "history_%s%s" % (week_start(value).strftime("%Y%m%d"), suffix))


def open_text(path, mode="rt"):
    if path.endswith(".gz") or path.endswith(".gz.tmp"):
        return gzip.open(path, mode, encoding="utf-8", newline="")
    return open(path, mode, encoding="utf-8", newline="")


def iter_rows(paths):
    for path in paths:
        with open_text(path) as handle:
            for row in csv.DictReader(handle):
                yield row


def numeric(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def archive_row(bucket, sums, counts):
    row = {"ts_iso": format_timestamp(bucket)}
    for column in CURRENT_COLUMNS:
        row[column] = round(sums[column] / counts[column], 3) if counts[column] else ""
    return row


def compact_rows(rows, bucket_seconds=BUCKET_SECONDS):
    bucket_seconds = int(bucket_seconds)
    if bucket_seconds <= 0:
        raise ValueError("la largeur de tranche doit être positive")
    current_bucket = None
    sums = {column: 0.0 for column in CURRENT_COLUMNS}
    counts = {column: 0 for column in CURRENT_COLUMNS}
    for row in rows:
        timestamp = parse_timestamp(row.get("ts_iso"))
        bucket = int(timestamp // bucket_seconds) * bucket_seconds
        if current_bucket is not None and bucket < current_bucket:
            raise ValueError("les lignes doivent être triées chronologiquement")
        if bucket != current_bucket:
            if current_bucket is not None:
                yield archive_row(current_bucket, sums, counts)
            current_bucket = bucket
            sums = {column: 0.0 for column in CURRENT_COLUMNS}
            counts = {column: 0 for column in CURRENT_COLUMNS}
        for column in CURRENT_COLUMNS:
            value = numeric(row.get(column))
            if value is not None:
                sums[column] += value
                counts[column] += 1
    if current_bucket is not None:
        yield archive_row(current_bucket, sums, counts)


def compact_files(input_paths, output_path, bucket_seconds=BUCKET_SECONDS):
    input_paths = list(input_paths)
    if not input_paths:
        raise ValueError("au moins une trace source est requise")
    if os.path.exists(output_path):
        raise FileExistsError(output_path)
    parent = os.path.dirname(os.path.abspath(output_path))
    os.makedirs(parent, exist_ok=True)
    temporary = output_path + ".tmp"
    count = 0
    try:
        with open_text(temporary, "wt") as handle:
            writer = csv.DictWriter(handle, fieldnames=ARCHIVE_HEADER)
            writer.writeheader()
            for row in compact_rows(iter_rows(input_paths), bucket_seconds):
                writer.writerow(row)
                count += 1
        os.replace(temporary, output_path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return {"output": output_path, "rows": count}


def archive_paths_for_range(directory, start, end):
    current = week_start(start)
    last = week_start(end)
    while current <= last:
        for compressed in (True, False):
            path = archive_path(directory, current, compressed=compressed)
            if os.path.isfile(path):
                yield path
                break
        current += timedelta(days=7)


def prune_archives(directory, retention_weeks=RETENTION_WEEKS, now=None):
    if not os.path.isdir(directory):
        return []
    retention_weeks = int(retention_weeks)
    if retention_weeks <= 0:
        raise ValueError("la rétention doit être positive")
    cutoff = week_start(time.time() if now is None else now) - timedelta(weeks=retention_weeks - 1)
    deleted = []
    for name in sorted(os.listdir(directory)):
        if not name.startswith("history_") or not (name.endswith(".csv") or name.endswith(".csv.gz")):
            continue
        try:
            stamp = datetime.strptime(name[len("history_"):].split(".", 1)[0], "%Y%m%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if stamp < cutoff:
            path = os.path.join(directory, name)
            try:
                os.unlink(path)
            except OSError:
                continue
            deleted.append(name)
    return deleted


def limit_series(series, max_points):
    if len(series) <= max_points:
        return series, False
    if max_points == 1:
        return [series[-1]], True
    indexes = [round(index * (len(series) - 1) / (max_points - 1)) for index in range(max_points)]
    return [series[index] for index in indexes], True


def query_history(directory, source="intro", start=None, end=None, max_points=DEFAULT_MAX_POINTS, bucket_seconds=None):
    if source not in SOURCE_COLUMNS:
        raise ValueError("source inconnue")
    end_timestamp = parse_timestamp(end) if end is not None else time.time()
    start_timestamp = parse_timestamp(start) if start is not None else end_timestamp - MAX_RANGE_SECONDS
    if end_timestamp < start_timestamp:
        raise ValueError("la période est invalide")
    if end_timestamp - start_timestamp > MAX_RANGE_SECONDS:
        raise ValueError("la période maximale est de 7 jours")
    max_points = int(max_points)
    if max_points <= 0 or max_points > 10000:
        raise ValueError("le nombre de points doit être entre 1 et 10000")
    if bucket_seconds is None:
        bucket_seconds = max(BUCKET_SECONDS, int(math.ceil((end_timestamp - start_timestamp) / max_points)))
    bucket_seconds = int(bucket_seconds)
    if bucket_seconds <= 0:
        raise ValueError("la largeur de tranche doit être positive")
    paths = list(archive_paths_for_range(directory, start_timestamp, end_timestamp))

    def selected_rows():
        for row in iter_rows(paths):
            timestamp = parse_timestamp(row.get("ts_iso"))
            if start_timestamp <= timestamp <= end_timestamp:
                yield row

    series = []
    for row in compact_rows(selected_rows(), bucket_seconds):
        bucket = parse_timestamp(row["ts_iso"])
        if bucket + bucket_seconds < start_timestamp or bucket > end_timestamp:
            continue
        series.append({
            "ts": row["ts_iso"],
            "values": [numeric(row[column]) for column in SOURCE_COLUMNS[source]],
        })
    series, truncated = limit_series(series, max_points)
    return {
        "source": source,
        "start": format_timestamp(start_timestamp),
        "end": format_timestamp(end_timestamp),
        "bucket_seconds": bucket_seconds,
        "columns": ["L1", "L2", "L3"],
        "series": series,
        "truncated": truncated,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Archivage hors contrôle temps réel")
    commands = parser.add_subparsers(dest="command", required=True)
    compact = commands.add_parser("compact")
    compact.add_argument("--input", nargs="+", required=True)
    compact.add_argument("--output", required=True)
    compact.add_argument("--bucket-seconds", type=int, default=BUCKET_SECONDS)
    query = commands.add_parser("query")
    query.add_argument("--directory", required=True)
    query.add_argument("--source", choices=sorted(SOURCE_COLUMNS), default="intro")
    query.add_argument("--start")
    query.add_argument("--end")
    query.add_argument("--max-points", type=int, default=DEFAULT_MAX_POINTS)
    prune = commands.add_parser("prune")
    prune.add_argument("--directory", required=True)
    prune.add_argument("--retention-weeks", type=int, default=RETENTION_WEEKS)
    prune.add_argument("--now")
    args = parser.parse_args(argv)
    if args.command == "compact":
        result = compact_files(args.input, args.output, args.bucket_seconds)
    elif args.command == "query":
        result = query_history(args.directory, args.source, args.start, args.end, args.max_points)
    else:
        result = {"deleted": prune_archives(args.directory, args.retention_weeks, args.now)}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
