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

ROLES = ("server", "client")
SETUP = ("create_jetty", "import_jetty", "bind_jetty")
TEARDOWN = ("unbind_jetty", "unimport_jetty", "delete_jetty")
PHASES = SETUP + TEARDOWN
COUNTS = ("ok", "failed", "skipped")
TIMES = ("min_us", "avg_us", "max_us", "sum_us", "total_us")
SCALARS = {"endpoint_setup_us": "endpoint_setup_us", "exchange_ids_us": "exchange_ids_us",
           "batch_ready_us": "batch_ready_us", "connections/s": "connections_per_s"}
AXES = ("mgmt_proto", "scenario", "connections", "process_pairs")


def measurement(token):
    if token == "-":
        return None
    value = float(token)
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"Invalid measurement: {token}")
    return value


def parse_output(text):
    result = {"phases": {}, "verified": False, "connections": None, "errors": []}
    for line in text.splitlines():
        fields = line.split()
        if not fields:
            continue
        key = fields[0]
        try:
            if key in PHASES and fields[1:3] != ["failed", "at"]:
                if len(fields) != 9 or key in result["phases"]:
                    raise ValueError(f"Malformed or duplicate {key} row")
                counts = [int(field) for field in fields[1:4]]
                if any(value < 0 for value in counts):
                    raise ValueError(f"Invalid counts in {key} row")
                times = [measurement(field) for field in fields[4:]]
                result["phases"][key] = dict(zip(COUNTS + TIMES, counts + times))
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
        except ValueError as exc:
            result["errors"].append(str(exc))
    return result


def validate(result, count, verify):
    errors = result["errors"].copy()
    if result["connections"] != count:
        errors.append("Measuring connection count is missing or mismatched")
    for phase in PHASES:
        stage = result["phases"].get(phase)
        if stage is None or (stage["ok"], stage["failed"], stage["skipped"]) != (count, 0, 0):
            errors.append(f"Incomplete counts for {phase}")
        elif any(stage[key] is None for key in TIMES):
            errors.append(f"Incomplete timing for {phase}")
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
        yield {**job, "mgmt_proto": job.get("mgmt_proto", "tcp"), "source": source, "processes": processes}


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
    verify = False
    for i, (mark, role) in enumerate(zip(starts, roles)):
        block = text[mark.start():starts[i+1].start() if i+1 < len(starts) else len(text)]
        parsed = parse_output(block)
        counts.add(parsed["connections"])
        verify |= parsed["verified"]
        fields = mark[0].split()
        port = int(fields[-1]) if fields[-1].isdigit() else None
        processes.append({"role": role, "pair": 1, "port": port if protocol == "tcp" else None,
                          "jetty_id": port if protocol == "ub" else None, "exit_code": None,
                          "log": str(path), "text": block, "error": None})
    if len(counts) != 1 or None in counts or next(iter(counts)) <= 0:
        raise ValueError("Transcript connection count is missing or differs between roles")
    return {"source": str(path), "round": 1, "scenario": name, "connections": counts.pop(),
            "mgmt_proto": protocol,
            "process_pairs": 1, "repeat": 1, "verify": verify, "error": None,
            "transcript": True, "processes": processes}


def evaluate(job):
    expected = {(role, pair) for role in ROLES for pair in range(1, job["process_pairs"] + 1)}
    seen = set()
    processes = []
    errors = [job["error"]] if job["error"] else []
    for process in job["processes"]:
        result = parse_output(process["text"])
        problems = validate(result, job["connections"], job["verify"])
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
    if expected - seen:
        errors.append("Missing process records")
    return processes, errors


def summarize(jobs):
    process_rows = []
    stage_rows = []
    round_rows = []
    grouped = defaultdict(list)
    planned = defaultdict(int)
    for job in jobs:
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
                                 "verified": result["verified"], "error": " | ".join(problems)})
            for phase, stage in result["phases"].items():
                stage_rows.append({**record, "phase": phase, **stage})
            if valid:
                ready[role].append(result)
        for role, samples in ready.items():
            grouped[(*axes, role)].append(samples)

    summary = []
    for (*axes, role), repeats in sorted(grouped.items()):
        ident = dict(zip(AXES, axes))
        processes = list(itertools.chain.from_iterable(repeats))
        info = {**ident, "role": role, "valid_rounds": len(repeats),
                "scheduled_rounds": planned[tuple(axes)], "process_samples": len(processes)}
        for phase in PHASES:
            samples = [item["phases"][phase] for item in processes]
            ok = sum(stage["ok"] for stage in samples)
            duration = math.fsum(stage["sum_us"] for stage in samples)
            summary.append({**info, "metric": phase, "connection_samples": ok,
                            "avg_us": duration / ok,
                            "min_us": min(stage["min_us"] for stage in samples),
                            "max_us": max(stage["max_us"] for stage in samples),
                            "sum_us": duration,
                            "mean_process_total_us": statistics.fmean(stage["total_us"] for stage in samples)})
        for metric in ("endpoint_setup_us", "exchange_ids_us", "batch_ready_us", "slowest_batch_ready_us"):
            if metric == "slowest_batch_ready_us":
                samples = [max(item["batch_ready_us"] for item in batch) for batch in repeats]
            else:
                samples = [item[metric] for item in processes]
            summary.append({**info, "metric": metric, "avg_us": statistics.fmean(samples),
                            "min_us": min(samples), "max_us": max(samples)})

    return round_rows, process_rows, stage_rows, summary


def write_csv(path, rows, columns):
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(rows)


def write_tables(out, jobs):
    rounds, processes, stages, summary = summarize(jobs)
    ident = ("source", "round", *AXES, "repeat")
    process_keys = ident + ("role", "pair", "port", "jetty_id", "exit_code", "log", "valid_round")
    write_csv(out / "rounds.csv", rounds, ident + ("valid", "error"))
    write_csv(out / "processes.csv", processes, process_keys + tuple(SCALARS.values()) + ("verified", "error"))
    write_csv(out / "stages.csv", stages, process_keys + ("phase",) + COUNTS + TIMES)
    write_csv(out / "summary.csv", summary, (*AXES, "role", "valid_rounds", "scheduled_rounds",
              "process_samples", "metric", "connection_samples", "avg_us", "min_us", "max_us",
              "sum_us", "mean_process_total_us"))
    return rounds, summary


def write_bottlenecks(path, rounds, summary):
    grouped = defaultdict(dict)
    for row in summary:
        grouped[tuple(row[key] for key in (*AXES, "role"))][row["metric"]] = row
    lines = [
        "# URMA 建连时延分析", "",
        f"完整成功轮次 {sum(row['valid'] for row in rounds)} / {len(rounds)}。",
        "图表使用完整成功轮次。原始数据及异常原因见 stages.csv 和 rounds.csv。", "",
        "| 管理通道 | 场景 | 每进程连接对 | 并发进程对 | 端 | 有效轮 | 最慢建连步骤 | 最慢拆连步骤 | 最慢进程就绪均值（ms） |",
        "| --- | --- | ---: | ---: | --- | ---: | --- | --- | ---: |",
    ]
    for (protocol, scenario, connections, pairs, role), metrics in sorted(grouped.items()):
        setup = max((metrics[phase] for phase in SETUP), key=lambda row: row["avg_us"])
        teardown = max((metrics[phase] for phase in TEARDOWN), key=lambda row: row["avg_us"])
        ready = metrics["slowest_batch_ready_us"]
        label = scenario.replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {protocol} | {label} | {connections} | {pairs} | {role} | {ready['valid_rounds']} | "
                     f"{setup['metric']} {setup['avg_us']:.3f} µs | "
                     f"{teardown['metric']} {teardown['avg_us']:.3f} µs | {ready['avg_us']/1000:.3f} |")
    if grouped:
        lines += ["", "阶段平均值按成功调用次数加权。每轮对同一端取各进程 batch_ready_us 的最大值，再对各轮求均值。"]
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
