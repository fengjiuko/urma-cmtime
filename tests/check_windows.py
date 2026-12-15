#!/usr/bin/env python3
"""Run against the loopback binary built by check_token_api.sh."""

import csv
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from cmtime_compare import read_blocks
from cmtime_report import parse_output, validate


def read_csv(path):
    with path.open(encoding="utf-8-sig") as stream:
        return list(csv.DictReader(stream))


def free_range(length):
    for _ in range(100):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            first = listener.getsockname()[1]
        try:
            for port in range(first, first + length):
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", port))
            return first
        except (OSError, OverflowError):
            pass
    raise RuntimeError("Could not allocate test port range")


def exercise(binary, folder):
    host = {"address": "127.0.0.1", "binary": binary, "device": "mock"}
    config = {"server": host, "client": {"binary": binary, "device": "mock"},
              "base_port": free_range(24), "verify": True, "tp_matrix": True,
              "scenarios": [{"name": "loopback", "connections": [1, 3], "repeats": 2}]}
    path = folder / "config.json"
    path.write_text(json.dumps(config))
    results = folder / "data"
    tools = ROOT / "tools"

    def run(tool, *args, success=True, **env):
        completed = subprocess.run([sys.executable, tools / tool, *args], env={**os.environ, **env},
                                   text=True, capture_output=True, timeout=30)
        assert (completed.returncode == 0) == success, completed.stdout[-1500:] + completed.stderr
        return completed.stdout + completed.stderr

    run("cmtime_sweep.py", path, "--out", results)
    run("cmtime_report.py", results, "--out", folder / "report", "--no-plot")
    processes = read_csv(folder / "report/processes.csv")
    assert len(processes) == 48
    for row in processes:
        assert row["valid_round"] == row["verified"] == "True"
        calls = int(row["connections"]) if int(row["seg_pre_jetty"]) else 1
        if int(row["segment_bytes"]):
            assert int(row["segment_path_ns"]) >= int(row["segment_local_ns"]) >= 2000000 * calls
        else:
            assert int(row["segment_path_ns"]) == int(row["segment_local_ns"]) == 0
        if row["tp_aware"] == "True":
            assert int(row["tp_path_ns"]) >= int(row["connections"]) * 1000000
    pairs = read_csv(folder / "report/paired.csv")
    assert len(pairs) == 2 * 2 * 3 * 7 * 4 and all(r["status"] == "ok" for r in pairs)
    print("24 loopback rounds, 48 verified blocks, 336 paired window comparisons")

    # Test the independent, two-shell runner and its raw log parser as well.
    base = free_range(8)
    env = dict(os.environ, BIN=binary, COUNT_MIN="1", COUNT_MAX="1", REPEAT="1",
               TP_MATRIX="1", VERIFY="1", SETTLE="0", LOGDIR=str(folder),
               SYNC_BIND_ADDR="127.0.0.1", SYNC_PEER_IP="127.0.0.1", SYNC_MODE="tcp",
               PEER_IP="127.0.0.1", LISTEN_IP="127.0.0.1", BASE_PORT=str(base),
               SYNC_PORT=str(base+7), SYNC_TIMEOUT_S="5")
    command = [sys.executable, tools / "cmtime_pair_sweep.py", "urma-tcp"]
    with subprocess.Popen([*command, "server"], env=dict(env, LOGFILE="server.log"),
                          stdout=subprocess.DEVNULL) as server:
        subprocess.run([*command, "client"], env=dict(env, LOGFILE="client.log"),
                       check=True, stdout=subprocess.DEVNULL, timeout=20)
        assert server.wait(timeout=10) == 0
    run("cmtime_compare.py", folder / "client.log", folder / "server.log", "--out", folder / "raw")
    assert len(read_csv(folder / "raw/paired.csv")) == 3 * 7 * 4
    assert len(list(read_blocks(folder / "server.log"))) == 6

    # The same missing exchange must invalidate both readers.
    original = (results / "round-00004/client-001.log").read_text()
    for name in ("exchange_tps", "exchange_segments", "tp_path", "sync_bind_jetty"):
        broken = original.replace(f"stage_batch_ns {name} ", "omitted ")
        assert validate(parse_output(broken), 1, True, "tcp")
        bad = folder / "bad.log"
        bad.write_text(broken)
        run("cmtime_compare.py", bad, "--out", folder / "invalid", success=False)

    config.update(compact_sync=True, cold_start=True, base_port=free_range(6))
    config["scenarios"][0].update(connections=[2], repeats=1)
    path.write_text(json.dumps(config))
    compact = folder / "compact"
    run("cmtime_sweep.py", path, "--out", compact)
    run("cmtime_report.py", compact, "--out", folder / "cold-report", "--no-plot")
    rows = read_csv(folder / "cold-report/processes.csv")
    assert len(rows) == 12 and all(r["valid_round"] == "True" for r in rows)
    for entry in compact.glob("round-*/client-*.log"):
        batch = list(read_blocks(entry))[0]["batch"]
        assert not {"sync_register_seg", "sync_get_tp"}.intersection(batch)
        assert batch["startup_to_ready"] >= batch["batch_ready"]
    print("6 compact cold-start rounds verified")

    config.update(tp_matrix=False, tp_aware=True, segment_bytes=4096)
    for fault, message in (("TEST_CORRUPT", "Verification failed"), ("TEST_EEXIST", "bind_jetty failed"),
                           ("TEST_REGISTER_FAIL", "register_seg failed"), ("TEST_GET_TP_FAIL", "get_tp failed")):
        config["base_port"] = free_range(1)
        path.write_text(json.dumps(config))
        output = run("cmtime_sweep.py", path, "--out", folder / fault, success=False, **{fault: "1"})
        assert message in output and "timing_end status=failed" in output
    print("Paired runner, missing timing fields, corrupted READ and compact failure checks passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        exercise(str(Path(sys.argv[1]).resolve()), Path(directory))
