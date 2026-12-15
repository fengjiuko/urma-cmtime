import csv
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from cmtime_compare import normalize, read_blocks
from cmtime_matrix import case_name, cases, write_pairs, METRICS
from cmtime_report import parse_output, validate
from cmtime_sweep import read_config, schedule, test_command as build_command
from test_segment_reporting import measurement


def timing(per_jetty=0):
    text = measurement(per_jetty, "table").replace("version=1", "version=2")
    text = text.replace("threads=1", "threads=1 verify=0 live_metrics=0 compact_sync=0 cold_start=0")
    segment = 20000 if per_jetty else 5000
    windows = dict(create_path=6000, segment_path=27000, tp_path=16000, tp_pre_confirm=15000,
                   segment_local=segment, jetty_local=12000, setup_local=12000 + segment)
    lines = "".join(f"stage_batch_ns {k} {v}\n" for k, v in windows.items())
    return text.replace("timing_end", lines + "timing_end")


class TimingWindowsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)

    def blocks(self, text):
        path = self.out / "run.log"
        path.write_text(text, encoding="utf8")
        return list(read_blocks(path))

    def test_windows_and_local_denominators(self):
        for layout in (0, 1):
            data = timing(layout)
            self.assertEqual(validate(parse_output(data), 4, False, "tcp"), [])
            _, summary = normalize(self.blocks(data))
            rows = {row.get("operation"): row for row in summary}
            self.assertEqual(rows["tp_path"]["p50_us"], 16)
            self.assertEqual(rows["batch_ready"]["batch_amortized_us"], 12.5)
            self.assertEqual(rows["segment_local"]["avg_us"], 20 if layout else 5)
            self.assertEqual(rows["setup_local"]["avg_us"], 32 if layout else 17)
            self.assertEqual(rows["segment_path"]["percentile_samples"], 1)

    def test_corrupt_or_missing_windows_fail_both_readers(self):
        for old, new in (("batch_ready 50000", "batch_ready 50001"),
                         ("segment_local 5000", "segment_local 6000"),
                         ("tp_pre_confirm 15000", "tp_pre_confirm 15001"),
                         ("sync_create 1000", "sync_create 9900"),
                         ("stage_batch_ns exchange_segments", "missing"),
                         ("stage_batch_ns tp_path", "missing"),
                         ("timing_end status=ok", "timing_end status=failed")):
            with self.subTest(old=old):
                broken = timing().replace(old, new)
                with self.assertRaises(ValueError):
                    self.blocks(broken)
                self.assertTrue(validate(parse_output(broken), 4, False, "tcp"))

    def test_v1_must_include_enabled_exchanges(self):
        data = measurement(0, "table").replace("stage_batch_ns exchange_segments", "missing")
        with self.assertRaisesRegex(ValueError, "exchange_segments"):
            self.blocks(data)

    def test_matrix_order_and_commands(self):
        path = self.out / "plan.json"
        for protocol in ("tcp", "ub"):
            path.write_text(json.dumps(dict(server=dict(address="test", device="udma0"),
                                            client=dict(device="udma0"), mgmt_proto=protocol, tp_matrix=True,
                                            scenarios=[dict(name="idle", connections=[1], repeats=2)])))
            cfg = read_config(path)
            jobs = list(schedule(cfg))
            self.assertEqual(len(jobs), 12)
            self.assertEqual(len({job["first_port"] for job in jobs}), 12)
            self.assertEqual(len({job["first_jetty_id"] for job in jobs}), 12)
            self.assertEqual(len({case_name(j) for j in jobs}), 6)
            self.assertEqual([case_name(j) for j in jobs[:2]], ["none_tp0", "none_tp1"])
            self.assertEqual([case_name(j) for j in jobs[6:8]], ["shared_tp1", "shared_tp0"])
            for job in jobs:
                for role in ("server", "client"):
                    args = build_command(cfg, role, job, 0)
                    self.assertEqual("--tp-aware" in args, job["tp_aware"])
                    self.assertEqual("--segment-bytes" in args, bool(job["segment_bytes"]))
                    self.assertEqual("--seg_pre_jetty" in args, bool(job["seg_pre_jetty"]))

    def test_max_before_difference_and_incomplete_pairs(self):
        records = []
        for role, durations in (("server", (10000, 3000)), ("client", (6000, 8000))):
            for case, duration in zip(cases(1), durations):
                records.append(dict(run="r", scenario="idle", mode="tcp", connections=1,
                                    process_pairs=1, pair=1, compact_sync=0, cold_start=0, role=role, repeat=1, case=case_name(case),
                                    batch=dict.fromkeys(METRICS, duration)))
        write_pairs(self.out, reversed(records))
        with (self.out / "paired.csv").open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        valid = {r["role"]: float(r["delta_us"]) for r in rows if r["status"] == "ok"}
        self.assertEqual(valid, {"client": 2, "server": -7, "slower_endpoint": -2})
        self.assertTrue(any(r["status"] == "incomplete" and not r["delta_us"] for r in rows))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            write_pairs(self.out, records + records)
