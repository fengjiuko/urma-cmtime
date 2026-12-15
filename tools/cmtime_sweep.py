#!/usr/bin/env python3
"""Run a configured matrix of two-ended urma_cmtime measurements."""

import argparse
import itertools
import json
import math
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import subprocess
import sys
import time

from cmtime_matrix import cases


def integer(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")
    return value


def options(values, name, low, high, allow_empty=False):
    if not isinstance(values, list) or (not values and not allow_empty):
        raise ValueError(f"{name} must be a non-empty list")
    result = [integer(value, name, low, high) for value in values]
    if len(result) != len(set(result)):
        raise ValueError(f"{name} contains duplicate values")
    return result


def text(value, name):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def object_fields(value, name, allowed):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    if unknown := set(value) - set(allowed.split()):
        raise ValueError(f"{name} contains unknown fields: {', '.join(sorted(unknown))}")
    return value


def read_config(path):
    raw = object_fields(json.loads(path.read_text(encoding="utf-8-sig")), "config",
                        "server client mgmt_proto base_port base_jetty_id startup_timeout_s process_timeout_s cmtime_timeout_ms verify live_metrics tp_aware segment_bytes seg_pre_jetty token_id_mode tp_matrix compact_sync cold_start scenarios")
    protocol = raw.get("mgmt_proto", "tcp")
    if protocol not in ("tcp", "ub"):
        raise ValueError("mgmt_proto must be tcp or ub")
    cfg = {"mgmt_proto": protocol}
    for role in ("server", "client"):
        allowed = "ssh binary device eid_index cpus mgmt_addr"
        if role == "server":
            allowed += " address bind"
        host = object_fields(raw.get(role), role, allowed)
        normalized = {
            "binary": text(host.get("binary", "./build/urma_cmtime"), f"{role}.binary"),
            "device": text(host.get("device"), f"{role}.device"),
            "eid_index": integer(host.get("eid_index", 0), f"{role}.eid_index", 0, 2**32 - 1),
            "cpus": options(host.get("cpus", []), f"{role}.cpus", 0, 2**20, allow_empty=True),
        }
        if protocol == "ub" and host.get("mgmt_addr") is not None:
            normalized["mgmt_addr"] = text(host.get("mgmt_addr"), f"{role}.mgmt_addr")
        if host.get("ssh") is not None:
            destination = text(host["ssh"], f"{role}.ssh")
            if destination.startswith("-") or any(c.isspace() for c in destination):
                raise ValueError(f"{role}.ssh must be an SSH alias or user@host")
            normalized["ssh"] = destination
        if role == "server":
            normalized["address"] = text(host.get("address"), "server.address")
            normalized["bind"] = text(host.get("bind", normalized["address"]), "server.bind")
        cfg[role] = normalized

    for name, default, low, high in (
        ("base_port", 18515, 1, 65535),
        ("base_jetty_id", 21115, 1, 2**32 - 1),
        ("startup_timeout_s", 15, 1, 3600),
        ("process_timeout_s", 120, 1, 86400),
        ("cmtime_timeout_ms", 30000, 1, 3600000),
        ("segment_bytes", 0, 0, 2**32 - 1),
    ):
        cfg[name] = integer(raw.get(name, default), name, low, high)
    for flag in ("verify", "live_metrics", "tp_aware", "seg_pre_jetty", "tp_matrix", "compact_sync", "cold_start"):
        cfg[flag] = raw.get(flag, False)
        if type(cfg[flag]) is not bool:
            raise ValueError(f"{flag} must be true or false")
    cfg["token_id_mode"] = raw.get("token_id_mode", "table")
    if cfg["token_id_mode"] not in ("table", "entry"):
        raise ValueError("token_id_mode must be table or entry")
    if not cfg["segment_bytes"] and (cfg["seg_pre_jetty"] or cfg["token_id_mode"] == "entry"):
        raise ValueError("Segment layout and entry token mode require segment_bytes > 0")
    if cfg["tp_matrix"] and (cfg["tp_aware"] or cfg["segment_bytes"] or cfg["live_metrics"]):
        raise ValueError("tp_matrix sets TP and segment options and requires live_metrics=false")
    if cfg["startup_timeout_s"] * 1000 >= cfg["cmtime_timeout_ms"]:
        raise ValueError("startup_timeout_s must be shorter than the cmtime accept timeout")
    if cfg["process_timeout_s"] * 1000 <= cfg["cmtime_timeout_ms"]:
        raise ValueError("process_timeout_s must exceed the cmtime timeout")

    raw_scenarios = raw.get("scenarios")
    if not isinstance(raw_scenarios, list) or not raw_scenarios:
        raise ValueError("scenarios must be a non-empty list")
    cfg["scenarios"] = []
    names = set()
    for scenario in raw_scenarios:
        row = object_fields(scenario, "scenario",
                            "name connections process_pairs repeats start stop settle_s hook_timeout_s")
        name = text(row.get("name"), "scenario.name")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name) or name.casefold() in names:
            raise ValueError(f"Invalid or duplicate scenario name: {name}")
        names.add(name.casefold())
        normalized = {
            "name": name,
            "connections": options(row.get("connections"), f"{name}.connections", 1, 1000000),
            "process_pairs": options(row.get("process_pairs", [1]), f"{name}.process_pairs", 1, 512),
            "repeats": integer(row.get("repeats", 3), f"{name}.repeats", 1, 1000),
            "hook_timeout_s": integer(row.get("hook_timeout_s", 60), f"{name}.hook_timeout_s", 1, 3600),
        }
        settle = row.get("settle_s", 0)
        if type(settle) not in (int, float) or not 0 <= settle <= 3600 or not math.isfinite(settle):
            raise ValueError(f"{name}.settle_s must be in [0, 3600]")
        normalized["settle_s"] = settle
        if ("start" in row) != ("stop" in row):
            raise ValueError(f"{name} must specify both start and stop commands")
        for hook in ("start", "stop"):
            if hook in row:
                argv = row[hook]
                if not isinstance(argv, list) or not argv:
                    raise ValueError(f"{name}.{hook} must be a non-empty argv list")
                normalized[hook] = [text(arg, f"{name}.{hook} argument") for arg in argv]
        for role in ("server", "client"):
            cpus = cfg[role]["cpus"]
            if cpus and len(cpus) < max(normalized["process_pairs"]):
                raise ValueError(f"{role}.cpus must provide one CPU per process in {name}")
        cfg["scenarios"].append(normalized)

    needed = sum(len(s["connections"]) * sum(s["process_pairs"]) * s["repeats"]
                 for s in cfg["scenarios"])
    if cfg["tp_matrix"]:
        needed *= 6
    if protocol == "tcp" and cfg["base_port"] + needed - 1 > 65535:
        raise ValueError(f"The matrix needs {needed} TCP ports starting at {cfg['base_port']}")
    if protocol == "ub" and cfg["base_jetty_id"] + needed - 1 > 2**32 - 1:
        raise ValueError("The matrix exceeds the management Jetty ID range")
    return cfg


def schedule(cfg):
    port = cfg["base_port"]
    jetty_id = cfg["base_jetty_id"]
    sequence = 0
    for scenario in cfg["scenarios"]:
        for count, pairs, repeat in itertools.product(
                scenario["connections"], scenario["process_pairs"], range(1, scenario["repeats"] + 1)):
            variants = cases(repeat) if cfg.get("tp_matrix") else [{
                "tp_aware": cfg["tp_aware"], "segment_bytes": cfg["segment_bytes"],
                "seg_pre_jetty": int(cfg["seg_pre_jetty"]) if cfg["segment_bytes"] else 0,
                "token_id_mode": cfg["token_id_mode"] if cfg["segment_bytes"] else "none"}]
            for settings in variants:
                sequence += 1
                yield {"round": sequence, "scenario": scenario["name"], "connections": count,
                       "process_pairs": pairs, "repeat": repeat, "first_port": port,
                       "mgmt_proto": cfg["mgmt_proto"], "first_jetty_id": jetty_id,
                       "cold_start": cfg.get("cold_start", False), "compact_sync": cfg.get("compact_sync", False),
                       "tp_matrix": cfg.get("tp_matrix", False), **settings,
                       "verify": cfg["verify"], "live_metrics": cfg["live_metrics"]}
                port += pairs
                jetty_id += pairs


def host_command(host, argv):
    if destination := host.get("ssh"):
        return ["ssh", "-n", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                "--", destination, shlex.join(argv)]
    return argv


def test_command(cfg, role, job, index):
    host = cfg[role]
    port = job["first_port"] + index
    argv = ["timeout", "-k", "3s", f"{cfg['process_timeout_s']}s"]
    if host["cpus"]:
        argv += ["taskset", "-c", str(host["cpus"][index])]
    argv += [host["binary"], "--device", host["device"], "--eid-index", str(host["eid_index"]),
             "--connections", str(job["connections"]),
             "--timeout-ms", str(cfg["cmtime_timeout_ms"])]
    if cfg["mgmt_proto"] == "ub":
        argv += ["--mgmt-proto", "ub", "--jetty-id", str(job["first_jetty_id"] + index)]
        if "mgmt_addr" in host:
            argv += ["--mgmt-addr", host["mgmt_addr"]]
    else:
        argv += ["--port", str(port)]
    if role == "server":
        argv += ["--server"]
        if cfg["mgmt_proto"] == "tcp":
            argv += ["--bind", host["bind"]]
    else:
        argv += ["--client", cfg["server"]["address"]]
    if job.get("compact_sync"):
        argv.append("--compact-sync")
    if job.get("cold_start"):
        argv.append("--cold-start")
    if cfg["verify"]:
        argv.append("--verify")
    if cfg["live_metrics"]:
        argv.append("--live-metrics")
    if job["tp_aware"]:
        argv.append("--tp-aware")
    if job["segment_bytes"]:
        argv += ["--segment-bytes", str(job["segment_bytes"])]
        if job["seg_pre_jetty"]:
            argv.append("--seg_pre_jetty")
        argv += ["--token-id-mode", job["token_id_mode"]]
    return host_command(host, argv)


def listening_ports(host, ports, timeout):
    # Inspect the listen sockets without consuming the single TCP accept in urma_cmtime.
    filters = ["(", *" or ".join(f"sport = :{port}" for port in sorted(ports)).split(), ")"]
    snapshot = subprocess.run(host_command(host, ["ss", "-H", "-ltn", *filters]),
                              capture_output=True, text=True, errors="replace", timeout=timeout)
    if snapshot.returncode != 0:
        raise RuntimeError(f"Server listen check failed: {snapshot.stderr.strip()}")
    found = set()
    for line in snapshot.stdout.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[0] == "LISTEN":
            port = fields[3].rpartition(":")[2]
            if port.isascii() and port.isdigit():
                found.add(int(port))
    return found


def launch(command, logfile, processes, role, index, output):
    stream = logfile.open("wb")
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        processes[(role, index)] = process
        os.set_blocking(process.stdout.fileno(), False)
        output.register(process.stdout, selectors.EVENT_READ, (f"{role}-{index+1:03d}", stream, bytearray()))
    except BaseException:
        stream.close()
        if (role, index) in processes:
            processes[(role, index)].stdout.close()
        raise


def print_output(label, line):
    if line.startswith(b"stage_samples_ns "):
        return
    text = line.rstrip(b"\r").decode("utf-8", errors="replace")
    print(f"[{label}] {text}", flush=True)


def close_output(output, key):
    output.unregister(key.fileobj)
    key.fileobj.close()
    _, stream, _ = key.data
    stream.close()


def forward_output(output, timeout=0):
    for key, _ in output.select(timeout):
        label, stream, pending = key.data
        try:
            block = os.read(key.fd, 65536)
            if not block:
                if pending:
                    print_output(label, pending)
                close_output(output, key)
                continue

            # Save the original bytes. Add role prefixes only to the console.
            stream.write(block)
            stream.flush()
            pending.extend(block)
            *lines, tail = pending.split(b"\n")
            pending[:] = tail
            for line in lines:
                print_output(label, line)
        except OSError:
            if key.fd in output.get_map():
                close_output(output, key)
            raise


def finish_output(output):
    deadline = time.monotonic() + 2
    try:
        while output.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Timed out draining process output")
            forward_output(output, remaining)
    finally:
        for key in list(output.get_map().values()):
            close_output(output, key)
        output.close()


def stop_processes(processes):
    active = [p for p in processes.values() if p.poll() is None]
    for process in active:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 4
    for process in active:
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def run_round(cfg, job, directory):
    folder = directory / f"round-{job['round']:05d}"
    folder.mkdir()
    ports = set(range(job["first_port"], job["first_port"] + job["process_pairs"]))
    procs = {}
    output = selectors.DefaultSelector()
    error = None
    try:
        if cfg["mgmt_proto"] == "tcp":
            if busy := listening_ports(cfg["server"], ports, cfg["startup_timeout_s"]):
                raise RuntimeError(f"TCP ports already in use: {sorted(busy)}")
        started = time.monotonic()
        for idx in range(job["process_pairs"]):
            launch(test_command(cfg, "server", job, idx), folder / f"server-{idx+1:03d}.log",
                   procs, "server", idx, output)
        deadline = started + cfg["startup_timeout_s"]
        while True:
            forward_output(output)
            if any(proc.poll() is not None for proc in procs.values()):
                raise RuntimeError("A server exited before all listeners were ready")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Timed out waiting for server listeners")
            if server_ready(cfg, job, folder, ports, remaining):
                break
            forward_output(output, min(0.10, remaining))

        for idx in range(job["process_pairs"]):
            launch(test_command(cfg, "client", job, idx), folder / f"client-{idx+1:03d}.log",
                   procs, "client", idx, output)
        deadline = time.monotonic() + cfg["process_timeout_s"] + 5
        while output.get_map() or any(proc.poll() is None for proc in procs.values()):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Timed out waiting for benchmark processes")
            forward_output(output, min(0.10, remaining))
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        error = str(exc)
    except KeyboardInterrupt:
        error = "Interrupted"
        raise
    finally:
        try:
            stop_processes(procs)
        finally:
            try:
                finish_output(output)
            except (OSError, RuntimeError) as exc:
                error = f"{error}; {exc}" if error else str(exc)
        records = []
        for idx in range(job["process_pairs"]):
            for role in ("server", "client"):
                process = procs.get((role, idx))
                logfile = folder / f"{role}-{idx+1:03d}.log"
                records.append({
                    "role": role, "pair": idx + 1,
                    "port": job["first_port"] + idx if cfg["mgmt_proto"] == "tcp" else None,
                    "jetty_id": job["first_jetty_id"] + idx if cfg["mgmt_proto"] == "ub" else None,
                    "exit_code": process.returncode if process else None,
                    "log": logfile.relative_to(directory).as_posix() if logfile.exists() else None,
                })
        result = {**job, "error": error, "processes": records}
        with (directory / "runs.jsonl").open("a", encoding="utf-8") as index:
            index.write(json.dumps(result) + "\n")

    ok = error is None and all(record["exit_code"] == 0 for record in records)
    if not ok:
        print(f"Round {job['round']} failed: {error or 'see process logs'}", file=sys.stderr)
    return ok


def server_ready(cfg, job, folder, ports, timeout):
    if cfg["mgmt_proto"] == "tcp":
        return listening_ports(cfg["server"], ports, timeout) == ports
    for idx in range(job["process_pairs"]):
        log = folder / f"server-{idx+1:03d}.log"
        expected = rf"Listening on UB control \S+ jetty {job['first_jetty_id'] + idx}"
        if not any(re.fullmatch(expected, line)
                   for line in log.read_text(encoding="utf-8", errors="replace").splitlines()):
            return False
    return True


def hook(scenario, action, directory):
    if action not in scenario:
        return
    command = ["timeout", "-k", "3s", f"{scenario['hook_timeout_s']}s", *scenario[action]]
    logfile = directory / f"{scenario['name']}.{action}.log"
    with logfile.open("wb") as stream:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stream,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        try:
            status = process.wait(timeout=scenario["hook_timeout_s"] + 5)
        finally:
            stop_processes({action: process})
    if status:
        raise RuntimeError(f"{scenario['name']} {action} exited {status}; see {logfile}")


def run(cfg, jobs, out, keep_going):
    out.mkdir(parents=True, exist_ok=False)
    (out / "config.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    (out / "schedule.json").write_text(json.dumps(jobs, indent=2) + "\n", encoding="utf-8")
    (out / "runs.jsonl").touch()

    ok = True
    for name, group in itertools.groupby(jobs, lambda job: job["scenario"]):
        scenario = next(item for item in cfg["scenarios"] if item["name"] == name)
        try:
            hook(scenario, "start", out)
            for index, job in enumerate(group):
                if index == 0 or job["tp_matrix"]:
                    time.sleep(scenario["settle_s"])
                print(f"Round {job['round']}: {name}, {job['process_pairs']} process pairs x "
                      f"{job['connections']} Jetty pairs, repetition {job['repeat']}", flush=True)
                if not run_round(cfg, job, out):
                    ok = False
                    if not keep_going:
                        return False
        finally:
            hook(scenario, "stop", out)
    return ok


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--out", type=Path, help="New result directory")
    parser.add_argument("--scenario", help="Run one named scenario from the config")
    parser.add_argument("--dry-run", action="store_true", help="Show management address allocation without starting tests")
    parser.add_argument("--keep-going", action="store_true", help="Continue after failed measurement rounds")
    args = parser.parse_args()
    if not args.dry_run and args.out is None:
        parser.error("--out is required for live measurements")
    try:
        cfg = read_config(args.config)
        jobs = [job for job in schedule(cfg) if args.scenario in (None, job["scenario"])]
        if not jobs:
            raise ValueError(f"Unknown scenario: {args.scenario}")
        if args.dry_run:
            for job in jobs:
                first = job["first_port"] if cfg["mgmt_proto"] == "tcp" else job["first_jetty_id"]
                last = first + job["process_pairs"] - 1
                print(f"{job['round']:5} {job['scenario']:20} connections={job['connections']} "
                      f"pairs={job['process_pairs']} repeat={job['repeat']} "
                      f"tp={int(job['tp_aware'])} bytes={job['segment_bytes']} per_jetty={job['seg_pre_jetty']} "
                      f"{cfg['mgmt_proto']}_ids={first}-{last}")
            return 0
        if not sys.platform.startswith("linux"):
            raise ValueError("Run live measurements from a Linux coordinator")
        return 0 if run(cfg, jobs, args.out, args.keep_going) else 1
    except KeyboardInterrupt:
        print("Measurement interrupted", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
