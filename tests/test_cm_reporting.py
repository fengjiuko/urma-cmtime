import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from cmtime_compare import normalize, read_blocks


def trace(mode="cm", layout=None):
    settings = ""
    if layout is not None:
        settings = f" seg_pre_jetty={layout} token_id_mode=none"
    size = 4096 if mode == "tcp" else 0
    lines = ["timing_begin version=1 stack=rdma "
             f"mode={mode} role=client group=qp_conn connections=2 tp_aware=0 "
             f"segment_bytes={size} shared_receive=1 threads=1{settings}"]
    for stage in ("create_qp", "init_qp_attr", "init_qp", "rtr_qp_attr",
                  "rtr_qp", "rts_qp_attr", "rts_qp"):
        lines.append(f"stage_samples_ns {stage} 1000 1000")
    if mode == "cm":
        lines += ["stage_samples_ns cm_connect 10000000 30000000",
                  "stage_samples_ns cm_connect_call 2000 2000",
                  "stage_samples_ns cm_response_queue 5000 5000",
                  "stage_batch_ns cm_connect 35000000"]
    else:
        for stage in ("alloc_seg_buffer", "init_seg_buffer", "register_mr",
                      "deregister_mr", "free_seg_buffer"):
            samples = "1000" if layout == 0 else "1000 1000"
            lines.append(f"stage_samples_ns {stage} {samples}")
        lines += ["stage_batch_ns sync_register_seg 1000",
                  "stage_batch_ns exchange_segments 1000"]
    return "\n".join(lines + ["stage_batch_ns batch_ready 40000000", "timing_end status=ok"])


class CmReportingTest(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "run.log"
            path.write_text(text, encoding="utf-8")
            return list(read_blocks(path))

    def test_cm_latency_and_wall_time_are_separate_distributions(self):
        _, rows = normalize(self.read(trace()))
        rows = [r for r in rows if r.get("operation") == "cm_connect"]
        self.assertEqual({r["scope"] for r in rows}, {"async", "batch"})
        by_scope = {r["scope"]: r for r in rows}
        self.assertEqual(by_scope["async"]["avg_us"], 20000)
        self.assertEqual(by_scope["batch"]["avg_us"], 35000)
        self.assertEqual(by_scope["async"]["percentile_samples"], 2)
        self.assertEqual(by_scope["batch"]["percentile_samples"], 1)

    def test_api_call_and_queue_wait_have_correct_parent(self):
        _, rows = normalize(self.read(trace()))
        rows = {r.get("operation"): r for r in rows}
        self.assertEqual(rows["cm_connect_call"]["avg_us"], 2)
        self.assertEqual(rows["cm_connect_call"]["scope"], "call")
        self.assertEqual(rows["cm_response_queue"]["scope"], "queue_wait")
        self.assertEqual(rows["cm_response_queue"]["parent"], "cm_connect")

    def test_overlapping_full_connect_windows_are_not_amortized(self):
        lines = ("stage_samples_ns full_connect 31000000 39000000\n"
                 "stage_batch_ns full_connect 40000000\n")
        block = self.read(trace().replace("timing_end", lines + "timing_end"))
        _, summary = normalize(block)
        rows = {(r["operation"], r["scope"]): r for r in summary if "operation" in r}
        self.assertEqual(rows["full_connect", "async"]["avg_us"], 35000)
        self.assertIsNone(rows["full_connect", "async"]["batch_amortized_us"])
        self.assertEqual(rows["full_connect", "batch"]["avg_us"], 40000)
        self.assertEqual(rows["full_connect", "batch"]["batch_amortized_us"], 20000)
        self.assertEqual(rows["cm_connect", "batch"]["batch_amortized_us"], 17500)
        self.assertIsNone(rows["cm_connect_call", "call"]["batch_amortized_us"])

    def test_missing_batch_not_inferred_from_async_samples(self):
        text = trace().replace("stage_batch_ns cm_connect 35000000", "")
        _, summary = normalize(self.read(text))
        rows = [r for r in summary if r.get("operation") == "cm_connect"]
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["batch_amortized_us"])

    def test_rdma_shared_and_legacy_mr_layouts(self):
        for layout in (0, 1, None):
            with self.subTest(layout=layout):
                _, rows = normalize(self.read(trace("tcp", layout)))
                row = next(r for r in rows if r.get("operation") == "register_mr")
                self.assertEqual(row["percentile_samples"], 1 if layout == 0 else 2)
                self.assertEqual(row["scope"], "batch_call" if layout == 0 else "call")
                self.assertEqual(row["seg_pre_jetty"], 0 if layout == 0 else 1)

    def test_wrong_shared_mr_sample_count_rejected(self):
        text = trace("tcp", 0).replace("stage_samples_ns register_mr 1000",
                                        "stage_samples_ns register_mr 1000 1000")
        with self.assertRaisesRegex(ValueError, "incomplete register_mr"):
            self.read(text)

    def test_rdma_token_mode_rejected(self):
        with self.assertRaisesRegex(ValueError, "RDMA does not use"):
            self.read(trace("tcp", 0).replace("token_id_mode=none", "token_id_mode=table"))


if __name__ == "__main__":
    unittest.main()
