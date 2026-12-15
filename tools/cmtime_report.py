#!/usr/bin/env python3
"""Produce CSV summaries and latency line charts from urma_cmtime output."""

import argparse
import csv
import itertools
import json
import math
from pathlib import Path
import re
import statistics
import sys
from collections import defaultdict

from cmtime_matrix import case_name, write_pairs

ROLES = ("server", "client")
SETUP = ("create_jetty", "import_jetty", "bind_jetty")
TEARDOWN = ("unbind_jetty", "unimport_jetty", "delete_jetty")
PHASES = SETUP + TEARDOWN
SEGMENT_SETUP = ("alloc_seg_buffer", "init_seg_buffer", "alloc_token_id", "register_seg", "import_seg")
SEGMENT_TEARDOWN = ("unimport_seg", "unregister_seg", "free_token_id", "free_seg_buffer")
OPTIONAL_PHASES = (*SEGMENT_SETUP, *SEGMENT_TEARDOWN, "get_tp")
LOCAL_SETUP = "local_setup"
SAMPLE_PHASES = (*PHASES, *OPTIONAL_PHASES, LOCAL_SETUP, "alloc_token_id_api")
MEMORY_SCOPES = ("ub_control", "verify")
MEMORY_PHASES = ("buffer_alloc", "buffer_init", "segment_register", "segment_unregister", "buffer_free")
COUNTS = ("ok", "failed", "skipped")
TIMES = ("min_us", "avg_us", "max_us", "sum_us", "total_us")
PERCENTILES = ("percentile_samples", "p50_us", "p99_us", "p99_tail_samples")
SCALARS = {"endpoint_setup_us": "endpoint_setup_us", "exchange_ids_us": "exchange_ids_us",
           "batch_ready_us": "batch_ready_us", "connections/s": "connections_per_s"}
AXES = ("mgmt_proto", "scenario", "connections", "process_pairs", "tp_aware", "segment_bytes",
        "seg_pre_jetty", "token_id_mode", "compact_sync", "cold_start")
BATCH_PHASES = ("exchange_segments", "exchange_tps", "sync_create", "sync_register_seg",
                "sync_import_seg", "sync_get_tp", "sync_import_jetty", "sync_bind_jetty")
TRACE_BATCH_PHASES = ("exchange_ids", "batch_ready")
WINDOWS = ("create_path", "segment_path", "tp_path", "tp_pre_confirm",
           "jetty_local", "segment_local", "setup_local")


def validate_windows(config, samples, batch, version):
    expected = {"sync_create", "sync_import_jetty", "sync_bind_jetty"}
    if config["tp_aware"]:
        expected.update(("sync_get_tp", "exchange_tps"))
    if config["segment_bytes"]:
        expected.update(("sync_register_seg", "sync_import_seg", "exchange_segments"))
    if version:
        expected.update(TRACE_BATCH_PHASES)
    else:
        expected.update(set(batch) & set(TRACE_BATCH_PHASES))
    if version == 2:
        expected.update(WINDOWS)
        if config["compact_sync"]:
            expected.difference_update(("sync_get_tp", "sync_register_seg"))
        if config["cold_start"]:
            expected.add("startup_to_ready")
    if set(batch) != expected:
        raise ValueError(f"Batch timings do not match TP/segment settings: {sorted(set(batch) ^ expected)}")
    if version != 2:
        return
    if batch.get("startup_to_ready", batch["batch_ready"]) < batch["batch_ready"]:
        raise ValueError("startup_to_ready shorter than batch_ready")
    if batch["batch_ready"] != sum(batch[k] for k in ("create_path", "segment_path", "exchange_ids", "tp_path")):
        raise ValueError("batch_ready does not match its four adjacent windows")
    if batch["tp_path"] != batch["tp_pre_confirm"] + batch["sync_bind_jetty"]:
        raise ValueError("tp_path does not match the final confirmation boundary")
    if not config["segment_bytes"] and batch["segment_path"]:
        raise ValueError("Disabled segment_path must be zero")
    jetty = sum(sum(samples.get(k, ())) for k in (*SETUP, "get_tp"))
    segment = sum(sum(samples.get(k, ())) for k in SEGMENT_SETUP)
    if (batch["jetty_local"], batch["segment_local"], batch["setup_local"]) != (jetty, segment, jetty + segment):
        raise ValueError("Local batch sums differ from raw calls")
    create = sum(samples["create_jetty"])
    seg_control = sum(batch.get(k, 0) for k in ("sync_register_seg", "exchange_segments", "sync_import_seg"))
    tp_control = sum(batch.get(k, 0) for k in ("sync_get_tp", "exchange_tps", "sync_import_jetty"))
    if (batch["create_path"] < create + batch["sync_create"] or
            batch["segment_path"] < segment + seg_control or
            batch["tp_pre_confirm"] < jetty - create + tp_control):
        raise ValueError("A path is shorter than its disjoint child operations")


def segment_settings(settings):
    size = int(settings["segment_bytes"])
    layout = int(settings.get("seg_pre_jetty", int(size > 0)))
    token = settings.get("token_id_mode", "table" if size else "none")
    if layout not in (0, 1) or token not in ("none", "table", "entry"):
        raise ValueError("Invalid segment layout or token mode")
    if (size == 0 and (layout or token != "none")) or (size > 0 and token == "none"):
        raise ValueError("Segment layout/token mode does not match segment_bytes")
    return {"seg_pre_jetty": layout, "token_id_mode": token}


def phase_count(result, phase, count):
    if phase in (*SEGMENT_SETUP, *SEGMENT_TEARDOWN, "register_mr", "deregister_mr",
                 "alloc_token_id_api", "alloc_token_id_gap") and not result["seg_pre_jetty"]:
        return 1 if count else 0
    return count


def phase_scope(result, phase):
    return "batch_call" if phase_count(result, phase, 2) == 1 else "call"


def phase_names(result):
    setup = (*SETUP, *SEGMENT_SETUP) if result["segment_bytes"] else SETUP
    teardown = (*TEARDOWN, *SEGMENT_TEARDOWN) if result["segment_bytes"] else TEARDOWN
    if result["tp_aware"]:
        setup = (*setup, "get_tp")
    return setup, teardown


def distribution(samples, scale=1):
    values = sorted(samples)
    count = len(values)
    if not count:
        return {"percentile_samples": 0}
    return {"percentile_samples": count, "p50_us": values[(count + 1) // 2 - 1] / scale,
            "p99_us": values[count - count // 100 - 1] / scale, "p99_tail_samples": count // 100}


def measurement(token):
    if token == "-":
        return None
    value = float(token)
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"Invalid measurement: {token}")
    return value


def parse_output(text):
    result = {"phases": {}, "samples": {}, "memory": {}, "has_sample_stats": False, "verified": False,
              "connections": None, "errors": [], "tp_aware": False, "segment_bytes": 0, "batches": {},
              "version": 0, "ended": False, "detailed": False, "seg_pre_jetty": 0, "token_id_mode": "none"}
    result.update(compact_sync=0, cold_start=0)
    config_seen = False
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        key = fields[0]
        try:
            if key in (*PHASES, *OPTIONAL_PHASES) and fields[1:3] != ["failed", "at"]:
                if len(fields) != 9 or key in result["phases"]:
                    raise ValueError(f"Malformed or duplicate {key} row")
                counts = [int(field) for field in fields[1:4]]
                if any(value < 0 for value in counts):
                    raise ValueError(f"Invalid counts in {key} row")
                times = [measurement(field) for field in fields[4:]]
                result["phases"][key] = dict(zip(COUNTS + TIMES, counts + times))
            elif key == "timing_begin":
                header = dict(field.split("=", 1) for field in fields[1:])
                if result["version"] or header.get("version") not in ("1", "2"):
                    raise ValueError("Unexpected timing header")
                result["version"] = int(header["version"])
                result["header"] = header
                if result["version"] == 2:
                    for key in ("compact_sync", "cold_start"):
                        if header.get(key) not in ("0", "1"):
                            raise ValueError(f"Invalid {key} setting")
                        result[key] = int(header[key])
            elif key == "timing_end":
                if result["ended"] or not result["version"] or fields[1:] != ["status=ok"]:
                    raise ValueError("Failed or unmatched timing block")
                result["ended"] = True
            elif key == "verification_passed":
                result["verification"] = dict(field.split("=", 1) for field in fields[1:])
                result["verified"] = True
            elif key == "stage_samples_ns":
                if len(fields) < 3 or fields[1] not in SAMPLE_PHASES:
                    raise ValueError("Malformed stage_samples_ns row")
                samples = [int(value) for value in fields[2:]]
                if any(value < 0 for value in samples):
                    raise ValueError("Negative stage sample")
                result["samples"].setdefault(fields[1], []).extend(samples)
            elif key == "stage_percentiles":
                result["has_sample_stats"] = True
            elif key == "benchmark_config":
                if config_seen:
                    raise ValueError("Malformed or duplicate benchmark_config")
                settings = dict(field.split("=", 1) for field in fields[1:])
                if set(settings) not in ({"tp_aware", "segment_bytes"},
                                        {"tp_aware", "segment_bytes", "seg_pre_jetty", "token_id_mode"}):
                    raise ValueError("Malformed benchmark_config")
                aware, size = int(settings["tp_aware"]), int(settings["segment_bytes"])
                if aware not in (0, 1) or not 0 <= size <= 2**32 - 1:
                    raise ValueError("Invalid benchmark_config")
                result["tp_aware"], result["segment_bytes"] = bool(aware), size
                result.update(segment_settings(settings))
                result["detailed"] = True
                config_seen = True
            elif key == "stage_batch_ns":
                if (len(fields) != 3 or fields[1] not in (*BATCH_PHASES, *TRACE_BATCH_PHASES, *WINDOWS, "startup_to_ready") or
                        fields[1] in result["batches"]):
                    raise ValueError("Malformed or duplicate stage_batch_ns")
                duration = int(fields[2])
                if duration < 0:
                    raise ValueError("Negative batch duration")
                result["batches"][fields[1]] = duration
            elif key == "memory_sample_ns":
                if len(fields) != 6 or fields[1] not in MEMORY_SCOPES or fields[2] not in MEMORY_PHASES:
                    raise ValueError("Malformed memory_sample_ns row")
                scope, phase, size, status, duration = fields[1:]
                size, duration = int(size), int(duration)
                memory_key = (scope, phase)
                if size <= 0 or duration < 0 or status not in ("ok", "failed") or memory_key in result["memory"]:
                    raise ValueError("Invalid or duplicate memory sample")
                result["memory"][memory_key] = {"bytes": size, "status": status, "duration_ns": duration}
            elif key in SCALARS:
                name = SCALARS[key]
                if len(fields) != 2 or name in result:
                    raise ValueError(f"Malformed or duplicate {key} row")
                result[name] = measurement(fields[1])
            elif line.strip() == "URMA SEND/RECV verification passed":
                result["verified"] = True
            elif match := re.fullmatch(r"Measuring (\d+) connections", line.strip()):
                if result["connections"] is not None:
                    raise ValueError("Duplicate Measuring row")
                result["connections"] = int(match[1])
        except (ValueError, KeyError) as exc:
            result["errors"].append(str(exc))
    return result


def validate(result, count, verify, mgmt_proto=None):
    errors = result["errors"].copy()
    if result["connections"] != count:
        errors.append("Measuring connection count is missing or mismatched")
    setup, teardown = phase_names(result)
    required = (*setup, *teardown)
    if set(result["samples"]) - {*required, LOCAL_SETUP, "alloc_token_id_api"}:
        errors.append("Unexpected URMA call for TP/segment settings")
    if set(result["phases"]) - set(required):
        errors.append("Stage rows do not match TP/segment settings")
    if result["version"] and not result["detailed"]:
        errors.append("Missing benchmark_config")
    if result["detailed"]:
        if result["version"] and not result["ended"]:
            errors.append("Incomplete timing block")
        if result["version"] == 2:
            header = result["header"]
            keys = ("tp_aware", "segment_bytes", "seg_pre_jetty", "connections")
            if (any(header.get(k) != str(int(result[k])) for k in keys if result.get(k) is not None)
                    or header.get("token_id_mode") != result["token_id_mode"]
                    or header.get("stack") != "urma" or header.get("verify") != str(int(verify))
                    or (mgmt_proto and header.get("mode") != mgmt_proto)):
                errors.append("Timing header and run settings disagree")
            if header.get("live_metrics") not in ("0", "1") or header.get("role") not in ROLES:
                errors.append("Invalid timing flags or role")
            if verify and result.get("verification") != {
                    "method": "read" if result["segment_bytes"] else "send_recv", "connections": str(count)}:
                errors.append("Measured batch verification incomplete")
            for key in TRACE_BATCH_PHASES:
                if result["batches"].get(key, -1) / 1000 != result.get(key + "_us"):
                    errors.append(f"Inconsistent {key} scalar")
        try:
            validate_windows(result, result["samples"], result["batches"], result["version"])
        except (ValueError, KeyError) as exc:
            errors.append(str(exc))
        if not result["samples"]:
            errors.append("Detailed measurement is missing raw samples")
    for phase in required:
        stage = result["phases"].get(phase)
        expected = phase_count(result, phase, count)
        if stage is None or (stage["ok"], stage["failed"], stage["skipped"]) != (expected, 0, 0):
            errors.append(f"Incomplete counts for {phase}")
        elif any(stage[key] is None for key in TIMES):
            errors.append(f"Incomplete timing for {phase}")
    if result["has_sample_stats"] or result["samples"]:
        if "alloc_token_id_api" in result["samples"]:
            inner = result["samples"]["alloc_token_id_api"]
            outer = result["samples"].get("alloc_token_id", [])
            if not result["segment_bytes"] or len(inner) != len(outer) or any(
                    a < b for a, b in zip(outer, inner)):
                errors.append("Invalid token API timing pairs")
        for phase in (*required, LOCAL_SETUP):
            if len(result["samples"].get(phase, ())) != phase_count(result, phase, count):
                errors.append(f"Incomplete sample series for {phase}")
        if not errors:
            for phase, stage in result["phases"].items():
                raw = result["samples"][phase]
                if not math.isclose(sum(raw) / 1000, stage["sum_us"], abs_tol=0.0005):
                    errors.append(f"Sample sum does not match {phase} timing")
            local = result["samples"][LOCAL_SETUP]
            setup_samples = [result["samples"][phase] for phase in setup
                             if phase_count(result, phase, count) == count and
                             (phase not in SEGMENT_SETUP or result["seg_pre_jetty"])]
            if any(total != sum(stages) for total, stages in zip(local, zip(*setup_samples))):
                errors.append("Local setup sample does not match its phase samples")
        required_scopes = {"verify"} if verify else set()
        if mgmt_proto == "ub":
            required_scopes.add("ub_control")
        for scope in required_scopes:
            sizes = {result["memory"].get((scope, phase), {}).get("bytes") for phase in MEMORY_PHASES}
            if len(sizes) != 1 or None in sizes:
                errors.append(f"Incomplete or inconsistent {scope} memory timings")
    if any(sample["status"] != "ok" for sample in result["memory"].values()):
        errors.append("A memory operation failed")
    for key in SCALARS.values():
        if result.get(key) is None:
            errors.append(f"Missing {key}")
    if verify and not result["verified"]:
        errors.append("SEND/RECV verification missing")
    return errors


def input_rounds(directory, source):
    path = directory / "runs.jsonl"
    with path.open(encoding="utf-8") as index:
        recorded = {}
        for line in index:
            if not line.strip():
                continue
            job = json.loads(line)
            if job["round"] in recorded:
                raise ValueError(f"{path} contains duplicate round {job['round']}")
            recorded[job["round"]] = job
    schedule = directory / "schedule.json"
    if schedule.exists():
        for job in json.loads(schedule.read_text(encoding="utf-8")):
            recorded.setdefault(job["round"], {**job, "error": "Round was not executed", "processes": []})
    for job in sorted(recorded.values(), key=lambda job: job["round"]):
        processes = []
        for process in job["processes"]:
            log = process["log"]
            content = ""
            error = None
            if log is not None:
                log_path = (directory / log).resolve()
                if not log_path.is_relative_to(directory):
                    raise ValueError(f"Invalid log path outside {directory}: {log}")
                try:
                    content = log_path.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    error = str(exc)
            processes.append({**process, "log": str(directory / log) if log else "",
                              "text": content, "error": error})
        job = {"segment_bytes": 0, **job}
        yield {**job, **segment_settings(job), "mgmt_proto": job.get("mgmt_proto", "tcp"),
               "tp_aware": job.get("tp_aware", False), "source": source, "processes": processes}


def transcript_round(path, name):
    text = path.read_text(encoding="utf-8-sig")
    starts = list(re.finditer(r"(?m)^(Listening on|Connecting to) (TCP|UB) control .+$", text))
    roles = ["server" if match[1] == "Listening on" else "client" for match in starts]
    if sorted(roles) != sorted(ROLES):
        raise ValueError("Transcript must contain exactly one server and one client run")
    protocols = {mark[2].lower() for mark in starts}
    if len(protocols) != 1:
        raise ValueError("Transcript peers must use the same management protocol")
    protocol = protocols.pop()
    processes = []
    counts = set()
    configs = set()
    verify = False
    for i, (mark, role) in enumerate(zip(starts, roles)):
        block = text[mark.start():starts[i+1].start() if i+1 < len(starts) else len(text)]
        parsed = parse_output(block)
        configs.add(tuple(parsed[k] for k in ("tp_aware", "segment_bytes", "seg_pre_jetty", "token_id_mode",
                                             "compact_sync", "cold_start")))
        counts.add(parsed["connections"])
        verify |= parsed["verified"]
        fields = mark[0].split()
        port = int(fields[-1]) if fields[-1].isdigit() else None
        processes.append({"role": role, "pair": 1, "port": port if protocol == "tcp" else None,
                          "jetty_id": port if protocol == "ub" else None, "exit_code": None,
                          "log": str(path), "text": block, "error": None})
    if len(counts) != 1 or None in counts or next(iter(counts)) <= 0:
        raise ValueError("Transcript connection count is missing or differs between roles")
    if len(configs) != 1:
        raise ValueError("Transcript peers must use the same TP and segment settings")
    tp_aware, segment_bytes, seg_pre_jetty, token_id_mode, compact, cold = configs.pop()
    return {"source": str(path), "round": 1, "scenario": name, "connections": counts.pop(),
            "mgmt_proto": protocol,
            "tp_aware": tp_aware, "segment_bytes": segment_bytes,
            "seg_pre_jetty": seg_pre_jetty, "token_id_mode": token_id_mode,
            "process_pairs": 1, "repeat": 1, "verify": verify, "error": None,
            "live_metrics": parsed.get("header", {}).get("live_metrics") == "1",
            "compact_sync": compact, "cold_start": cold, "transcript": True, "processes": processes}


def evaluate(job):
    job = {"segment_bytes": 0, **job}
    job.update(segment_settings(job))
    expected = {(role, pair) for role in ROLES for pair in range(1, job["process_pairs"] + 1)}
    seen = set()
    processes = []
    errors = [job["error"]] if job["error"] else []
    for process in job["processes"]:
        result = parse_output(process["text"])
        problems = validate(result, job["connections"], job["verify"], job["mgmt_proto"])
        if (result["tp_aware"], result["segment_bytes"]) != (job.get("tp_aware", False), job.get("segment_bytes", 0)):
            problems.append("TP/segment settings differ from the scheduled configuration")
        if any(result[key] != job[key] for key in ("seg_pre_jetty", "token_id_mode")):
            problems.append("Segment layout/token mode differs from the scheduled configuration")
        if result["version"] == 2:
            header = result["header"]
            if any(result[k] != job.get(k, False) for k in ("compact_sync", "cold_start")):
                problems.append("Sync or warmup mode differs from schedule")
            if (header.get("role") != process["role"] or
                    header.get("live_metrics") != str(int(job.get("live_metrics", False)))):
                problems.append("Timing role or live output differs from schedule")
        elif job.get("tp_matrix"):
            problems.append("TP matrix requires timing version 2")
        key = process["role"], process["pair"]
        if key in seen or key not in expected:
            problems.append("Unexpected or duplicate process")
        seen.add(key)
        if not job.get("transcript") and process["exit_code"] != 0:
            problems.append(f"Process exit code {process['exit_code']}")
        if process["error"]:
            problems.append(process["error"])
        errors.extend(f"{key[0]}-{key[1]}: {problem}" for problem in problems)
        processes.append((process, result, problems))
    if len({r["version"] for _, r, _ in processes}) > 1:
        errors.append("Mixed timing versions in one round")
    if expected - seen:
        errors.append("Missing process records")
    return processes, errors


def summarize(jobs):
    process_rows = []
    stage_rows = []
    round_rows = []
    memory_rows = []
    grouped = defaultdict(list)
    planned = defaultdict(int)
    profiles = {}
    for job in jobs:
        job = {"tp_aware": False, "segment_bytes": 0, "compact_sync": 0, "cold_start": 0, **job}
        job.update(segment_settings(job))
        evaluated, errors = evaluate(job)
        axes = tuple(job[key] for key in AXES)
        planned[axes] += 1
        ident = {key: job[key] for key in ("source", "round", *AXES, "repeat")}
        valid = not errors
        round_rows.append({**ident, "valid": valid, "error": " | ".join(errors)})
        ready = defaultdict(list)
        for process, result, problems in evaluated:
            role = process["role"]
            record = {**ident, "role": role, "pair": process["pair"], "port": process["port"],
                      "jetty_id": process.get("jetty_id"),
                      "exit_code": process["exit_code"], "log": process["log"], "valid_round": valid}
            process_rows.append({**record, **{key: result.get(key) for key in SCALARS.values()},
                                 **{k + "_ns": result["batches"].get(k) for k in (*TRACE_BATCH_PHASES, *WINDOWS, "startup_to_ready")},
                                 "verified": result["verified"], "error": " | ".join(problems)})
            for phase, stage in result["phases"].items():
                raw = result["samples"].get(phase, ())
                values = distribution(raw, 1000) if len(raw) == stage["ok"] else {}
                scope = phase_scope(result, phase)
                stage_rows.append({**record, "phase": phase, "scope": scope, **stage, **values})
            local = result["samples"].get(LOCAL_SETUP)
            if local:
                stage_rows.append({**record, "phase": LOCAL_SETUP, "scope": "call", "ok": len(local),
                                   "failed": 0, "skipped": 0, "avg_us": statistics.fmean(local) / 1000,
                                   "min_us": min(local) / 1000, "max_us": max(local) / 1000,
                                   "sum_us": sum(local) / 1000, **distribution(local, 1000)})
            for (scope, phase), sample in result["memory"].items():
                memory_rows.append({**record, "scope": scope, "phase": phase, **sample})
            if valid:
                profile = (result["version"], result["header"].get("live_metrics") if result["version"] else None,
                           "alloc_token_id_api" in result["samples"], job["verify"])
                if profiles.setdefault(axes, profile) != profile:
                    raise ValueError("Separate different timing versions, live output, verification and token probes")
                ready[role].append(result)
        for role, samples in ready.items():
            grouped[(*axes, role)].append(samples)

    summary = []
    for (*axes, role), repeats in sorted(grouped.items()):
        ident = dict(zip(AXES, axes))
        processes = list(itertools.chain.from_iterable(repeats))
        info = {**ident, "role": role, "valid_rounds": len(repeats),
                "scheduled_rounds": planned[tuple(axes)], "process_samples": len(processes)}
        setup, teardown = phase_names(processes[0])
        for phase in (*setup, *teardown):
            samples = [item["phases"][phase] for item in processes]
            ok = sum(stage["ok"] for stage in samples)
            duration = math.fsum(stage["sum_us"] for stage in samples)
            raw = list(itertools.chain.from_iterable(item["samples"].get(phase, ()) for item in processes))
            pct = distribution(raw, 1000) if len(raw) == ok else {"percentile_samples": len(raw)}
            summary.append({**info, "metric": phase, "connection_samples": ok,
                            "scope": phase_scope(ident, phase),
                            "avg_us": duration / ok,
                            "min_us": min(stage["min_us"] for stage in samples),
                            "max_us": max(stage["max_us"] for stage in samples),
                            "sum_us": duration,
                            "mean_process_total_us": statistics.fmean(stage["total_us"] for stage in samples),
                            **pct})
        local = list(itertools.chain.from_iterable(item["samples"].get(LOCAL_SETUP, ()) for item in processes))
        expected = sum(item["connections"] for item in processes)
        if local and len(local) == expected:
            summary.append({**info, "metric": LOCAL_SETUP, "connection_samples": expected,
                            "scope": "call",
                            "avg_us": statistics.fmean(local) / 1000, "min_us": min(local) / 1000,
                            "max_us": max(local) / 1000, "sum_us": sum(local) / 1000,
                            **distribution(local, 1000)})
        for metric in ("endpoint_setup_us", "exchange_ids_us", "batch_ready_us", "slowest_batch_ready_us"):
            if metric == "slowest_batch_ready_us":
                samples = [max(item["batch_ready_us"] for item in batch) for batch in repeats]
            else:
                samples = [item[metric] for item in processes]
            summary.append({**info, "metric": metric, "avg_us": statistics.fmean(samples),
                            "scope": "batch",
                            "batch_amortized_us": statistics.fmean(samples) / ident["connections"],
                            "min_us": min(samples), "max_us": max(samples), **distribution(samples)})
        for metric in (*BATCH_PHASES, *WINDOWS, "startup_to_ready"):
            samples = [item["batches"][metric] for item in processes if metric in item["batches"]]
            if len(samples) == len(processes):
                summary.append({**info, "metric": metric, "avg_us": statistics.fmean(samples) / 1000,
                                "scope": "batch",
                                "batch_amortized_us": statistics.fmean(samples) / (1000 * ident["connections"]),
                                "min_us": min(samples) / 1000, "max_us": max(samples) / 1000,
                                **distribution(samples, 1000)})

    return round_rows, process_rows, stage_rows, summary, memory_rows


def write_csv(path, rows, columns):
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(rows)


def write_tables(out, jobs):
    rounds, processes, stages, summary, memory = summarize(jobs)
    ident = ("source", "round", *AXES, "repeat")
    process_keys = ident + ("role", "pair", "port", "jetty_id", "exit_code", "log", "valid_round")
    write_csv(out / "rounds.csv", rounds, ident + ("valid", "error"))
    windows = tuple(k + "_ns" for k in (*TRACE_BATCH_PHASES, *WINDOWS, "startup_to_ready"))
    write_csv(out / "processes.csv", processes,
              process_keys + tuple(SCALARS.values()) + windows + ("verified", "error"))
    write_csv(out / "stages.csv", stages, process_keys + ("phase", "scope") + COUNTS + TIMES + PERCENTILES)
    write_csv(out / "summary.csv", summary, (*AXES, "role", "valid_rounds", "scheduled_rounds",
              "process_samples", "metric", "scope", "connection_samples", "avg_us", "min_us", "max_us",
              "sum_us", "mean_process_total_us", "batch_amortized_us", *PERCENTILES))
    memory_keys = (*AXES, "role", "scope", "phase", "bytes")
    memory_groups = defaultdict(list)
    for row in memory:
        if row["valid_round"] and row["status"] == "ok":
            memory_groups[tuple(row[key] for key in memory_keys)].append(row["duration_ns"])
    write_csv(out / "memory.csv", memory, process_keys + ("scope", "phase", "bytes", "status", "duration_ns"))
    write_csv(out / "memory_summary.csv",
              [{**dict(zip(memory_keys, group)), **distribution(samples, 1000)}
               for group, samples in sorted(memory_groups.items())], memory_keys + PERCENTILES)
    matrix_jobs = {(job["source"], job["round"]) for job in jobs if job.get("tp_matrix")}
    write_pairs(out, ({"run": p["source"], "scenario": p["scenario"], "mode": p["mgmt_proto"],
                       "compact_sync": int(p["compact_sync"]), "cold_start": int(p["cold_start"]),
                       "connections": p["connections"], "process_pairs": p["process_pairs"],
                       "pair": p["pair"], "role": p["role"], "repeat": p["repeat"], "case": case_name(p),
                       "batch": {k: p[k + "_ns"] for k in ("batch_ready", *WINDOWS)} if p["valid_round"] else None}
                      for p in processes if (p["source"], p["round"]) in matrix_jobs))
    return rounds, summary


def format_phase(row, name=""):
    if "p50_us" in row:
        return f"{name}{row['p50_us']:.3f} / {row['p99_us']:.3f} µs (n={row['percentile_samples']})"
    return f"{name}均值 {row['avg_us']:.3f} µs"


def write_bottlenecks(path, rounds, summary):
    grouped = defaultdict(dict)
    for row in summary:
        grouped[tuple(row[key] for key in (*AXES, "role"))][row["metric"]] = row
    lines = [
        "# URMA 建连时延分析", "",
        f"完整成功轮次 {sum(row['valid'] for row in rounds)} / {len(rounds)}。",
        "统计使用完整成功轮次。阶段明细、内存样本和异常原因见 stages.csv、memory.csv 和 rounds.csv。", "",
        "| 管理通道 | 场景 | 每进程连接对 | 并发进程对 | TP aware | segment 字节 | 每 Jetty segment | token 模式 | 精简同步 | 冷启动 | 端 | 有效轮 | 逐 Jetty 调用和（共享段另计）p50 / p99 | 最慢建联步骤 | 最慢拆连步骤 | 最慢进程就绪 p50 / p99（ms） |",
        "| --- | --- | ---: | ---: | --- | ---: | --- | --- | --- | --- | --- | ---: | --- | --- | --- | ---: |",
    ]
    for (protocol, scenario, connections, pairs, aware, segment_bytes, per_jetty, token_mode, compact, cold, role), metrics in sorted(grouped.items()):
        setup_names = [phase for phase in (*SETUP, *SEGMENT_SETUP, "get_tp") if phase in metrics]
        teardown_names = [phase for phase in (*TEARDOWN, *SEGMENT_TEARDOWN) if phase in metrics]
        stat = "p50_us" if all("p50_us" in metrics[phase] for phase in (*setup_names, *teardown_names)) else "avg_us"
        setup = max((metrics[phase] for phase in setup_names), key=lambda row: row[stat])
        teardown = max((metrics[phase] for phase in teardown_names), key=lambda row: row[stat])
        ready = metrics["slowest_batch_ready_us"]
        label = scenario.replace("|", "\\|").replace("\n", " ")
        local = format_phase(metrics[LOCAL_SETUP]) if LOCAL_SETUP in metrics else "—"
        setup_label = setup["metric"] + (" [batch_call]" if setup["scope"] == "batch_call" else "")
        teardown_label = teardown["metric"] + (" [batch_call]" if teardown["scope"] == "batch_call" else "")
        lines.append(f"| {protocol} | {label} | {connections} | {pairs} | {aware} | {segment_bytes} | {per_jetty} | {token_mode} | {compact} | {cold} | {role} | {ready['valid_rounds']} | "
                     f"{local} | {format_phase(setup, setup_label + ' ')} | "
                     f"{format_phase(teardown, teardown_label + ' ')} | "
                     f"{ready['p50_us']/1000:.3f} / {ready['p99_us']/1000:.3f} (n={ready['percentile_samples']}) |")
    if any("tp_path" in metrics for metrics in grouped.values()):
        lines += ["", "## 建链窗口（整批 p50 / p99）", "",
                  "| 管理通道 | 场景 | N | 进程对 | TP | 段字节 | 独立段 | token | 精简同步 | 冷启动 | 端 | 总体 | TP 路径 | segment 全程 |",
                  "|---|---|---:|---:|---|---:|---|---|---|---|---|---:|---:|---:|"]
        for key, metrics in sorted(grouped.items()):
            if "tp_path" in metrics:
                cells = [str(v).replace("|", "&#124;") for v in key]
                cells.extend(format_phase(metrics[k]) for k in ("batch_ready_us", "tp_path", "segment_path"))
                lines.append("| " + " | ".join(cells) + " |")
    if grouped:
        lines += ["", "按阶段 p50 排序。只有汇总日志时，阶段列显示带标签的均值。"
                  "每轮对同一端取各进程 batch_ready_us 的最大值，再对这些轮次值取分位数。"
                  "分位数采用最近秩法。n < 100 时 p99 等于样本最大值。"]
        axes = {(key[2], key[3]) for key in grouped}
        if len(axes) == 1:
            lines.append("现有测量只有一个并发配置，图中显示实测点。增加并发配置后可观察变化趋势。")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="*", type=Path, help="Result directories from cmtime_sweep.py")
    parser.add_argument("--transcript", type=Path, help="Import one server/client console transcript")
    parser.add_argument("--label", default="recorded", help="Scenario label for the imported transcript")
    parser.add_argument("--out", type=Path, required=True, help="Directory for CSV, Markdown and PNG files")
    parser.add_argument("--no-plot", action="store_true", help="Generate text and CSV without matplotlib")
    args = parser.parse_args()
    if not args.runs and not args.transcript:
        parser.error("Pass at least one result directory or --transcript")
    try:
        jobs = []
        for directory in dict.fromkeys(path.resolve() for path in args.runs):
            jobs.extend(input_rounds(directory, str(directory)))
        if args.transcript:
            jobs.append(transcript_round(args.transcript.resolve(), args.label))
        if not jobs:
            raise ValueError("No rounds found")
        args.out.mkdir(parents=True, exist_ok=True)
        rounds, summary = write_tables(args.out, jobs)
        write_bottlenecks(args.out / "bottlenecks.md", rounds, summary)
        if not args.no_plot and summary:
            from cmtime_plot import write_plots
            write_plots(args.out, summary, rounds)
        valid = sum(row["valid"] for row in rounds)
        print(f"{valid}/{len(rounds)} complete rounds: {args.out}")
        return 0 if valid else 1
    except (OSError, KeyError, TypeError, ValueError, ImportError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
