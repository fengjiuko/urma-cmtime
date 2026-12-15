#!/usr/bin/env python3
"""Normalize native URMA, RDMA/TCP and RDMA/CM timing blocks."""

import argparse
from collections import defaultdict
import csv
from pathlib import Path
import sys

from cmtime_matrix import case_name, write_pairs
from cmtime_report import (WINDOWS, distribution, phase_names, phase_count, segment_settings,
                           validate_windows)


# A phase groups related work. A metric names one measured boundary within it.
METRICS = {
    "create_id": ("addressing", "identity_create"),
    "bind_addr": ("addressing", "source_bind"),
    "resolve_addr": ("addressing", "address_resolve"),
    "resolve_route": ("addressing", "route_resolve"),
    "create_qp": ("endpoint", "endpoint_create"),
    "create_jetty": ("endpoint", "endpoint_create"),
    "init_qp_attr": ("endpoint", "init_attr"),
    "init_qp": ("endpoint", "init_state"),
    "rtr_qp_attr": ("endpoint", "rtr_attr"),
    "rtr_qp": ("endpoint", "rtr_state"),
    "rts_qp_attr": ("endpoint", "rts_attr"),
    "rts_qp": ("endpoint", "rts_state"),
    "alloc_seg_buffer": ("memory", "buffer_alloc"),
    "init_seg_buffer": ("memory", "buffer_init"),
    "alloc_token_id": ("memory", "token_alloc"),
    "alloc_token_id_api": ("memory", "token_api"),
    "alloc_token_id_gap": ("memory", "token_boundary_gap"),
    "register_seg": ("memory", "memory_register"),
    "register_mr": ("memory", "memory_register"),
    "import_seg": ("memory", "memory_import"),
    "exchange_segments": ("peer_exchange", "memory_exchange"),
    "exchange_ids": ("peer_exchange", "endpoint_exchange"),
    "exchange_qp": ("peer_exchange", "endpoint_exchange"),
    "get_tp": ("transport", "tp_get"),
    "exchange_tps": ("peer_exchange", "tp_exchange"),
    "import_jetty": ("transport", "endpoint_import"),
    "bind_jetty": ("transport", "transport_bind"),
    "cm_connect": ("transport", "cm_connect"),
    "cm_connect_call": ("transport", "cm_connect_call"),
    "cm_accept_call": ("transport", "cm_accept_call"),
    "cm_request_queue": ("scheduling", "cm_request_queue"),
    "cm_response_queue": ("scheduling", "cm_response_queue"),
    "establish": ("transport", "establish"),
    "peer_ready": ("synchronization", "ready_sync"),
    "sync_bind_jetty": ("synchronization", "ready_sync"),
    "sync_init": ("synchronization", "init_sync"),
    "sync_create": ("synchronization", "create_sync"),
    "sync_register_seg": ("synchronization", "register_sync"),
    "sync_import_seg": ("synchronization", "memory_import_sync"),
    "sync_get_tp": ("synchronization", "tp_sync"),
    "sync_import_jetty": ("synchronization", "endpoint_import_sync"),
    "batch_ready": ("overall", "batch_ready"),
    "startup_to_ready": ("overall", "startup_to_ready"),
    "create_path": ("endpoint", "create_path"),
    "segment_path": ("memory", "segment_path"),
    "tp_path": ("transport", "tp_path"),
    "tp_pre_confirm": ("transport", "tp_pre_confirm"),
    "jetty_local": ("endpoint", "jetty_local"),
    "segment_local": ("memory", "segment_local"),
    "setup_local": ("overall", "setup_local"),
    "full_connect": ("overall", "full_connect"),
    "local_setup": ("overall", "local_api_sum"),
    "disconnect": ("teardown", "disconnect"),
    "unbind_jetty": ("teardown", "transport_unbind"),
    "unimport_jetty": ("teardown", "endpoint_unimport"),
    "unimport_seg": ("teardown", "memory_unimport"),
    "unregister_seg": ("teardown", "memory_unregister"),
    "deregister_mr": ("teardown", "memory_unregister"),
    "free_token_id": ("teardown", "token_free"),
    "free_seg_buffer": ("teardown", "buffer_free"),
    "destroy_qp": ("teardown", "endpoint_destroy"),
    "delete_jetty": ("teardown", "endpoint_destroy"),
    "destroy_id": ("teardown", "identity_destroy"),
}
CONFIG = ("stack", "mode", "role", "group", "connections", "tp_aware", "segment_bytes",
          "shared_receive", "threads", "seg_pre_jetty", "token_id_mode")
LEGACY_CONFIG = CONFIG[:-2]
OUTPUT_CONFIG = (*CONFIG, "version", "verify", "live_metrics", "compact_sync", "cold_start")
DETAIL = ("phase", "metric", "operation", "scope", "relation", "parent")
EXPECTED = ("endpoint_create", "init_attr", "init_state", "rtr_attr", "rtr_state",
            "rts_attr", "rts_state", "memory_register", "memory_import", "endpoint_exchange",
            "tp_get", "tp_exchange", "endpoint_import", "transport_bind", "cm_connect",
            "ready_sync", "batch_ready", "address_resolve", "route_resolve")


def read_blocks(path):
    current = None
    matrix = None
    pending = None
    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        fields = line.split()
        if not fields:
            continue
        if fields[0] == "matrix_round":
            if current or matrix or len(fields) != 4:
                raise ValueError("Invalid matrix round")
            matrix = {"run": fields[1], "repeat": int(fields[2]), "case": fields[3]}
        elif fields[0] == "matrix_ok":
            if not pending or current:
                raise ValueError("Missing matrix timing block")
            yield pending
            pending = matrix = None
        elif fields[0] == "timing_begin":
            if current is not None:
                raise ValueError(f"{path}:{line_number} has nested timing blocks")
            config = dict(field.split("=", 1) for field in fields[1:])
            version = config.pop("version", None)
            if version not in ("1", "2") or (version == "2" and config.get("stack") != "urma"):
                raise ValueError(f"{path}:{line_number} has an unsupported timing schema")
            flags = {}
            if version == "2":
                for flag in ("verify", "live_metrics", "compact_sync", "cold_start"):
                    flags[flag] = int(config.pop(flag, "-1"))
                    if flags[flag] not in (0, 1):
                        raise ValueError(f"Invalid {flag}")
            if set(config) != set(CONFIG) and (version == "2" or set(config) != set(LEGACY_CONFIG)):
                raise ValueError(f"{path}:{line_number} has an invalid timing configuration")
            for name in ("connections", "tp_aware", "segment_bytes", "shared_receive", "threads"):
                config[name] = int(config[name])
                if config[name] < 0:
                    raise ValueError(f"Negative {name}")
            if config["stack"] not in ("urma", "rdma") or config["role"] not in ("client", "server"):
                raise ValueError(f"{path}:{line_number} has an invalid stack/role")
            valid_modes = ("tcp", "ub") if config["stack"] == "urma" else ("tcp", "cm", "socket")
            if config["mode"] not in valid_modes:
                raise ValueError(f"{path}:{line_number} has an invalid mode")
            valid_groups = ("rc_rtp",) if config["stack"] == "urma" else ("qp_conn", "cm_conn", "socket")
            if config["group"] not in valid_groups:
                raise ValueError(f"{path}:{line_number} has an invalid result group")
            if config["tp_aware"] not in (0, 1):
                raise ValueError("tp_aware must be 0 or 1")
            if config["shared_receive"] not in (0, 1) or config["threads"] < 1:
                raise ValueError("Invalid shared_receive/threads configuration")
            if config["stack"] == "urma":
                config.update(segment_settings(config))
            else:
                config["seg_pre_jetty"] = int(config.get("seg_pre_jetty", int(config["segment_bytes"] > 0)))
                if config["seg_pre_jetty"] not in (0, 1) or (not config["segment_bytes"] and config["seg_pre_jetty"]):
                    raise ValueError("Invalid RDMA segment layout")
                if config.get("token_id_mode", "none") != "none":
                    raise ValueError("RDMA does not use a URMA token allocation mode")
                config["token_id_mode"] = "none"
            if config["stack"] == "urma" and not config["connections"]:
                raise ValueError("Empty URMA batch")
            config.update(version=int(version), verify=flags.get("verify"), live_metrics=flags.get("live_metrics"),
                          compact_sync=flags.get("compact_sync", 0), cold_start=flags.get("cold_start", 0))
            current = {"config": config, "samples": {}, "batch": {},
                       "source": str(path.resolve()), "line": line_number}
        elif current is not None and fields[0] == "verification_passed":
            config = current["config"]
            method = "read" if config["segment_bytes"] else "send_recv"
            if (not config["verify"] or current.get("verified") or
                    fields[1:] != [f"method={method}", f"connections={config['connections']}"]):
                raise ValueError("Invalid verification record")
            current["verified"] = True
        elif fields[0] == "timing_end":
            if current is None or fields[1:] != ["status=ok"]:
                raise ValueError(f"{path}:{line_number} has a failed or unmatched timing block")
            required = ("create_qp", "init_qp_attr", "init_qp", "rtr_qp_attr",
                        "rtr_qp", "rts_qp_attr", "rts_qp")
            required_batches = ("batch_ready",)
            config = current["config"]
            if config["stack"] == "urma":
                if config["verify"] and not current.get("verified"):
                    raise ValueError("Measured batch verification missing")
                setup, teardown = phase_names(config)
                required = (*setup, *teardown, "local_setup")
                samples = current["samples"]
                if "alloc_token_id_api" in samples:
                    outer = samples.get("alloc_token_id", [])
                    inner = samples["alloc_token_id_api"]
                    if not config["segment_bytes"] or len(outer) != len(inner) or any(
                            a < b for a, b in zip(outer, inner)):
                        raise ValueError(f"{path}:{line_number} invalid token API timing pairs")
            elif config["mode"] == "tcp" and config["segment_bytes"]:
                required += ("alloc_seg_buffer", "init_seg_buffer", "register_mr",
                             "deregister_mr", "free_seg_buffer")
                required_batches += ("sync_register_seg", "exchange_segments")
            if config["group"] in ("qp_conn", "rc_rtp"):
                for name, samples in current["samples"].items():
                    if len(samples) != phase_count(config, name, config["connections"]):
                        raise ValueError(f"{path}:{line_number} has an incomplete {name} series")
                for name in required:
                    if len(current["samples"].get(name, ())) != phase_count(config, name, config["connections"]):
                        raise ValueError(f"{path}:{line_number} has an incomplete {name} series")
                for name in required_batches:
                    if name not in current["batch"]:
                        raise ValueError(f"{path}:{line_number} is missing {name}")
            if config["stack"] == "urma":
                samples = current["samples"]
                if set(samples) - {*required, "alloc_token_id_api"}:
                    raise ValueError("Unexpected URMA call for TP/segment settings")
                validate_windows(config, samples, current["batch"], config["version"])
                included = [samples[k] for k in setup if phase_count(config, k, 2) == 2]
                if samples["local_setup"] != list(map(sum, zip(*included))):
                    raise ValueError("Inconsistent local_setup")
            if matrix:
                if (pending or config["version"] != 2 or config["stack"] != "urma" or
                        case_name(config) != matrix["case"]):
                    raise ValueError("Matrix case and timing block disagree")
                pending = {**current, **matrix}
            else:
                yield current
            current = None
        elif current is not None and fields[0] in ("stage_samples_ns", "stage_batch_ns"):
            if len(fields) < 3 or fields[1] not in METRICS:
                raise ValueError(f"{path}:{line_number} has an unknown timing metric")
            if fields[1] == "alloc_token_id_gap" or (fields[1] == "alloc_token_id_api" and
                    (current["config"]["stack"] != "urma" or fields[0] != "stage_samples_ns")):
                raise ValueError(f"{path}:{line_number} invalid token diagnostic metric")
            values = [int(value) for value in fields[2:]]
            if any(value < 0 for value in values):
                raise ValueError(f"{path}:{line_number} has a negative duration")
            if fields[0] == "stage_samples_ns":
                current["samples"].setdefault(fields[1], []).extend(values)
            else:
                if len(values) != 1 or fields[1] in current["batch"]:
                    raise ValueError(f"{path}:{line_number} has a duplicate or malformed batch metric")
                current["batch"][fields[1]] = values[0]
    if current is not None or matrix:
        raise ValueError(f"{path} ends inside a timing block or incomplete matrix round")


def describe(config, operation, scope):
    phase, metric = METRICS[operation]
    parent = "batch_ready"
    relation = "leaf"
    if scope == "call" and phase_count(config, operation, 2) == 1:
        scope = "batch_call"
    if phase == "teardown":
        parent = "none"
    if operation in ("batch_ready", "full_connect", "local_setup", "startup_to_ready"):
        relation, parent = "inclusive", "none"
    if operation in WINDOWS:
        relation = "inclusive"
        if operation == "tp_pre_confirm":
            parent = "tp_path"
        elif operation.endswith("_local"):
            relation = "derived"
            parent = "none" if operation == "setup_local" else "setup_local"
    if operation in ("alloc_token_id_api", "alloc_token_id_gap"):
        parent = "alloc_token_id"
        if operation == "alloc_token_id_gap":
            relation = "derived"
    if config["mode"] == "cm":
        if operation == "full_connect" and scope != "batch":
            scope = "async"
        elif operation in ("resolve_addr", "resolve_route"):
            scope, relation, parent = "batch" if scope == "batch" else "async", "inclusive", "full_connect"
        elif operation in ("create_id", "bind_addr"):
            parent = "full_connect"
        elif operation == "cm_connect":
            scope, relation, parent = "batch" if scope == "batch" else "async", "inclusive", "none"
        elif operation in ("cm_connect_call", "cm_accept_call", "cm_request_queue", "cm_response_queue"):
            parent = "cm_connect"
            if operation.endswith("_queue"):
                scope = "queue_wait"
        elif operation in ("rtr_qp_attr", "rtr_qp", "rts_qp_attr", "rts_qp", "establish"):
            parent = "cm_connect"
        elif config["role"] == "server" and operation in ("create_qp", "init_qp_attr", "init_qp"):
            parent = "cm_connect"
        elif config["role"] == "server" and operation == "sync_init":
            parent = "none"
    return dict(zip(DETAIL, (phase, metric, operation, scope, relation, parent)))


def absent_status(config, metric):
    if metric in ("memory_register", "memory_import"):
        if config["stack"] == "rdma" and config["mode"] == "tcp":
            return "disabled" if metric == "memory_register" and not config["segment_bytes"] else "not_applicable"
        return "disabled" if config["stack"] == "urma" else "not_measured"
    if metric == "endpoint_exchange" and config["mode"] == "cm":
        return "included_in_cm_connect"
    if metric in ("tp_get", "tp_exchange") and config["stack"] == "urma" and not config["tp_aware"]:
        return "provider_managed"
    return "not_applicable"


def normalize(blocks):
    raw = []
    groups = defaultdict(list)
    runs = defaultdict(int)
    profiled = {}
    for block_number, block in enumerate(blocks, 1):
        config = block["config"]
        config_key = tuple(config[name] for name in OUTPUT_CONFIG)
        runs[config_key] += 1
        samples = dict(block["samples"])
        inner = samples.get("alloc_token_id_api")
        if profiled.setdefault(config_key, inner is not None) != (inner is not None):
            raise ValueError("Keep token API diagnostics and uninstrumented runs separate")
        if inner is not None:
            samples["alloc_token_id_gap"] = [a - b for a, b in zip(samples["alloc_token_id"], inner)]
        for kind, series in (("call", samples), ("batch", block["batch"])):
            for operation, values in series.items():
                details = describe(config, operation, kind)
                if kind == "batch":
                    values = [values]
                for index, duration in enumerate(values, 1):
                    raw.append({**config, **details, "source": block["source"], "block": block_number,
                                "sample": index, "duration_ns": duration})
                    groups[(*config_key, *(details[name] for name in DETAIL))].append(duration)
    summary = []
    present = defaultdict(set)
    for key, samples in sorted(groups.items()):
        config_key, detail_key = key[:len(OUTPUT_CONFIG)], key[len(OUTPUT_CONFIG):]
        row = {**dict(zip(OUTPUT_CONFIG, config_key)), **dict(zip(DETAIL, detail_key))}
        present[config_key].add(row["metric"])
        mean = sum(samples) / len(samples) / 1000
        # Upstream avg/iter (now avg/conn) divides the batch wall time only.
        amortized = mean / row["connections"] if row["scope"] == "batch" and row["connections"] else None
        summary.append({**row, "status": "measured", "runs": runs[config_key],
                        **distribution(samples, 1000), "avg_us": mean, "batch_amortized_us": amortized,
                        "min_us": min(samples) / 1000,
                        "max_us": max(samples) / 1000})
    for config_key, count in sorted(runs.items()):
        config = dict(zip(OUTPUT_CONFIG, config_key))
        for metric in EXPECTED:
            if metric not in present[config_key]:
                phase = next(phase for phase, name in METRICS.values() if name == metric)
                summary.append({**config, "phase": phase, "metric": metric,
                                "status": absent_status(config, metric), "runs": count,
                                "percentile_samples": 0})
    return raw, summary


def write_csv(path, rows, columns):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path, help="Raw process logs with timing_begin/end blocks")
    parser.add_argument("--out", required=True, type=Path, help="Output directory for samples and summary CSV")
    args = parser.parse_args()
    try:
        paths = dict.fromkeys(path.resolve() for path in args.logs)
        blocks = [block for path in paths for block in read_blocks(path)]
        if not blocks:
            raise ValueError("No versioned timing blocks found. Rebuild the benchmark executables.")
        raw, summary = normalize(blocks)
        args.out.mkdir(parents=True, exist_ok=True)
        write_csv(args.out / "samples.csv", raw,
                  (*OUTPUT_CONFIG, *DETAIL, "source", "block", "sample", "duration_ns"))
        write_csv(args.out / "summary.csv", summary,
                  (*OUTPUT_CONFIG, *DETAIL, "status", "runs", "percentile_samples", "p50_us", "p99_us",
                   "p99_tail_samples", "avg_us", "min_us", "max_us", "batch_amortized_us"))
        write_pairs(args.out, ({"run": block["run"], "scenario": "matrix",
                                "cold_start": block["config"]["cold_start"], "compact_sync": block["config"]["compact_sync"],
                                "mode": block["config"]["mode"], "connections": block["config"]["connections"],
                                "process_pairs": 1, "pair": 1, "role": block["config"]["role"],
                                "repeat": block["repeat"], "case": block["case"], "batch": block["batch"]}
                               for block in blocks if "run" in block))
        print(f"{len(blocks)} blocks, {len(raw)} samples: {args.out}")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
