import csv
import gzip
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import history_archive as history


def make_row(timestamp, base=0):
    row = {"ts_iso": timestamp}
    for index, column in enumerate(history.CURRENT_COLUMNS):
        row[column] = base + index + 1
    return row


def write_rows(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=history.ARCHIVE_HEADER)
        writer.writeheader()
        writer.writerows(rows)


class HistoryArchiveTests(unittest.TestCase):
    def test_compaction_averages_valid_values_and_preserves_missing_data(self):
        first = make_row("2026-01-01T00:00:00Z")
        second = make_row("2026-01-01T00:00:30Z", base=20)
        second["intro_l2"] = ""
        third = make_row("2026-01-01T00:01:00Z", base=40)
        third["intro_l2"] = ""
        rows = list(history.compact_rows([first, second, third], 60))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["ts_iso"], "2026-01-01T00:00:00Z")
        self.assertEqual(rows[0]["intro_l1"], 11.0)
        self.assertEqual(rows[0]["intro_l2"], 2.0)
        self.assertEqual(rows[0]["intro_l3"], 13.0)
        self.assertEqual(rows[1]["intro_l1"], 41.0)
        self.assertEqual(rows[1]["intro_l2"], "")

    def test_compaction_writes_compressed_archive_without_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "trace.csv")
            output = os.path.join(directory, "history_20260105.csv.gz")
            write_rows(source, [
                make_row("2026-01-05T00:00:00Z"),
                make_row("2026-01-05T00:01:00Z", base=10),
            ])
            result = history.compact_files([source], output)
            self.assertEqual(result["rows"], 2)
            with gzip.open(output, "rt", encoding="utf-8") as handle:
                archived = list(csv.DictReader(handle))
            self.assertEqual(len(archived), 2)
            with open(output, "rb") as handle:
                original = handle.read()
            with self.assertRaises(FileExistsError):
                history.compact_files([source], output)
            with open(output, "rb") as handle:
                self.assertEqual(handle.read(), original)

    def test_query_limits_points_and_selects_requested_source(self):
        with tempfile.TemporaryDirectory() as directory:
            start = datetime(2026, 1, 5, tzinfo=timezone.utc)
            rows = []
            for index in range(180):
                timestamp = start + timedelta(minutes=index)
                row = make_row(timestamp.isoformat().replace("+00:00", "Z"), base=index * 10)
                row["appt_a_l1"] = 100 + index
                row["appt_a_l2"] = 200 + index
                row["appt_a_l3"] = 300 + index
                rows.append(row)
            source = os.path.join(directory, "trace.csv")
            write_rows(source, rows)
            output = history.archive_path(directory, start)
            history.compact_files([source], output)
            result = history.query_history(
                directory,
                source="appt_a",
                start=start,
                end=start + timedelta(hours=2),
                max_points=10,
                bucket_seconds=60,
            )
            self.assertEqual(result["source"], "appt_a")
            self.assertEqual(result["columns"], ["L1", "L2", "L3"])
            self.assertLessEqual(len(result["series"]), 10)
            self.assertTrue(result["truncated"])
            self.assertEqual(len(result["series"][0]["values"]), 3)
            self.assertGreaterEqual(result["series"][0]["values"][0], 100)
            with self.assertRaises(ValueError):
                history.query_history(directory, start=start, end=start + timedelta(days=8))

    def test_pruning_removes_only_expired_weekly_segments(self):
        with tempfile.TemporaryDirectory() as directory:
            old = os.path.join(directory, "history_20250101.csv.gz")
            recent = os.path.join(directory, "history_20260105.csv.gz")
            unrelated = os.path.join(directory, "trace_20250101.csv.gz")
            for path in (old, recent, unrelated):
                with open(path, "wb"):
                    pass
            deleted = history.prune_archives(
                directory,
                retention_weeks=2,
                now=datetime(2026, 1, 15, tzinfo=timezone.utc),
            )
            self.assertEqual(deleted, ["history_20250101.csv.gz"])
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(recent))
            self.assertTrue(os.path.exists(unrelated))
    def test_controller_and_deployment_do_not_load_history_module(self):
        root = os.path.dirname(__file__)
        for filename in ("delestage_bonvillars.py", "Deploy-Delestage.ps1"):
            with open(os.path.join(root, filename), encoding="utf-8") as handle:
                self.assertNotIn("history_archive", handle.read())


if __name__ == "__main__":
    unittest.main()
