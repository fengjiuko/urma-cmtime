import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from cmtime_compare import normalize, read_blocks
from cmtime_report import (
    SEGMENT_SETUP, SEGMENT_TEARDOWN, parse_output, phase_count, phase_names,
    segment_settings, validate,
)


def measurement(per_jetty, token_mode, legacy=False):
    config = {"tp_aware": 0, "segment_bytes": 4096,
              "seg_pre_jetty": per_jetty, "token_id_mode": token_mode}
    settings = "tp_aware=0 segment_bytes=4096"
    if not legacy:
        settings += f" seg_pre_jetty={per_jetty} token_id_mode={token_mode}"
    lines = [
        "Measuring 4 connections", f"benchmark_config {settings}",
        "endpoint_setup_us 1.000",
        "timing_begin version=1 stack=urma mode=tcp role=client group=rc_rtp "
        f"connections=4 {settings} shared_receive=1 threads=1",
    ]
    setup, teardown = phase_names(config)
    for phase in (*setup, *teardown):
        count = phase_count(config, phase, 4)
        lines += [
            f"{phase} {count} 0 0 1.000 1.000 1.000 {count}.000 {count}.000",
            f"stage_samples_ns {phase} " + " ".join(["1000"] * count),
        ]
    local_phases = [p for p in setup if p not in SEGMENT_SETUP or per_jetty]
    lines.append("stage_samples_ns local_setup " + " ".join([str(1000 * len(local_phases))] * 4))
    for phase in ("sync_create", "sync_register_seg", "sync_import_seg",
                  "exchange_segments", "sync_import_jetty", "sync_bind_jetty"):
        lines.append(f"stage_batch_ns {phase} 1000")
    lines += ["stage_batch_ns batch_ready 50000", "stage_batch_ns exchange_ids 1000",
              "batch_ready_us 50.000", "exchange_ids_us 1.000", "connections/s 80000",
              "timing_end status=ok"]
    return "\n".join(lines) + "\n"


class SegmentReportingTest(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "measurement.log"
            path.write_text(text, encoding="utf-8")
            return list(read_blocks(path))

    def test_shared_and_per_jetty_samples_keep_distinct_groups(self):
        blocks = []
        for layout in (0, 1):
            for mode in ("table", "entry"):
                with self.subTest(layout=layout, mode=mode):
                    text = measurement(layout, mode)
                    result = parse_output(text)
                    self.assertEqual(validate(result, 4, False), [])
                    blocks.extend(self.read(text))
        _, summary = normalize(blocks)
        token = [r for r in summary if r.get("operation") == "alloc_token_id"]
        self.assertEqual(len(token), 4)
        for row in token:
            expected = 4 if row["seg_pre_jetty"] else 1
            self.assertEqual(row["percentile_samples"], expected)
            self.assertEqual(row["scope"], "call" if expected == 4 else "batch_call")
            self.assertEqual(row["p50_us"], 1)

    def test_old_logs_remain_per_jetty_table_mode(self):
        text = measurement(1, "table", legacy=True)
        block = self.read(text)[0]
        self.assertEqual(block["config"]["seg_pre_jetty"], 1)
        self.assertEqual(block["config"]["token_id_mode"], "table")
        self.assertEqual(validate(parse_output(text), 4, False), [])

    def test_wrong_shared_cardinality_is_rejected(self):
        text = measurement(0, "entry").replace(
            "stage_samples_ns alloc_token_id 1000",
            "stage_samples_ns alloc_token_id 1000 1000 1000 1000")
        with self.assertRaisesRegex(ValueError, "incomplete alloc_token_id"):
            self.read(text)
        self.assertIn("Incomplete sample series for alloc_token_id",
                      validate(parse_output(text), 4, False))

    def test_shared_phase_cardinality(self):
        for phase in (*SEGMENT_SETUP, *SEGMENT_TEARDOWN):
            self.assertEqual(phase_count({"seg_pre_jetty": 0}, phase, 130), 1)
        self.assertEqual(phase_count({"seg_pre_jetty": 0}, "local_setup", 130), 130)

    def test_paired_api_gap_preserves_order_and_cardinality(self):
        for layout in (0, 1):
            inner = "900 800 700 600" if layout else "900"
            text = measurement(layout, "table").replace(
                "timing_end", f"stage_samples_ns alloc_token_id_api {inner}\ntiming_end")
            self.assertEqual(validate(parse_output(text), 4, False), [])
            raw, _ = normalize(self.read(text))
            gaps = [r["duration_ns"] for r in raw if r["operation"] == "alloc_token_id_gap"]
            self.assertEqual(gaps, [100, 200, 300, 400] if layout else [100])
            with self.assertRaisesRegex(ValueError, "separate"):
                normalize(self.read(text) + self.read(measurement(layout, "table")))
            with self.assertRaisesRegex(ValueError, "timing pairs"):
                self.read(text.replace("alloc_token_id_api 900", "alloc_token_id_api 1001"))

    def test_invalid_layout_or_token_mode_is_rejected(self):
        for settings in (
            {"segment_bytes": 0, "seg_pre_jetty": 1, "token_id_mode": "none"},
            {"segment_bytes": 4096, "seg_pre_jetty": 0, "token_id_mode": "none"},
            {"segment_bytes": 4096, "seg_pre_jetty": 2, "token_id_mode": "table"},
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                segment_settings(settings)


if __name__ == "__main__":
    unittest.main()
