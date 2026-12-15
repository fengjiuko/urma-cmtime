"""The six matched RC/RTP cases and their within-repetition comparisons."""

from collections import defaultdict
import csv
import statistics


def cases(repeat):
    layouts = [(0, 0), (4096, 0), (4096, 1)]
    offset = (repeat - 1) % len(layouts)
    for size, per_jetty in layouts[offset:] + layouts[:offset]:
        for aware in ((False, True) if repeat % 2 else (True, False)):
            yield dict(tp_aware=aware, segment_bytes=size, seg_pre_jetty=per_jetty,
                       token_id_mode="table" if size else "none")


def case_name(config):
    size = config["segment_bytes"]
    if size not in (0, 4096) or config["token_id_mode"] != ("table" if size else "none"):
        raise ValueError("Unexpected memory settings in TP matrix")
    layout = ("independent" if config["seg_pre_jetty"] else "shared") if size else "none"
    return f"{layout}_tp{int(config['tp_aware'])}"


CONTRASTS = [(f"{layout}_tp0", f"{layout}_tp1") for layout in ("none", "shared", "independent")]
CONTRASTS += [(f"none_tp{tp}", f"{layout}_tp{tp}") for layout in ("shared", "independent") for tp in (0, 1)]
METRICS = ("batch_ready", "tp_path", "segment_path", "setup_local")
KEYS = ("run", "scenario", "mode", "compact_sync", "cold_start", "connections", "process_pairs", "pair", "role")
DETAIL = ("baseline", "variant", "metric")


def write_pairs(out, records):
    """Pair by explicit repetition and process, never by file order or marginal percentiles."""
    groups = defaultdict(dict)
    for row in records:
        key = tuple(row[k] for k in KEYS)
        case = row["case"]
        group = groups[key, row["repeat"]]
        if case in group:
            raise ValueError(f"Duplicate matrix case {case} in {key}, repeat {row['repeat']}")
        group[case] = row["batch"]
    if not groups:
        return
    # A slow endpoint is selected separately per metric, before computing differences.
    for (key, repeat), server in list(groups.items()):
        if key[-1] != "server":
            continue
        client = groups.get(((*key[:-1], "client"), repeat))
        if client is None:
            continue
        slow = groups[(*key[:-1], "slower_endpoint"), repeat]
        for case in server.keys() & client.keys():
            if server[case] and client[case]:
                slow[case] = {k: max(server[case][k], client[case][k]) for k in METRICS}
    totals = defaultdict(list)
    with (out / "paired.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow((*KEYS, "repeat", *DETAIL, "baseline_ns", "variant_ns", "delta_us", "status"))
        for (key, repeat), group in sorted(groups.items()):
            for base, variant in CONTRASTS:
                for metric in METRICS:
                    prefix = (*key, repeat, base, variant, metric)
                    values = totals[(*key, base, variant, metric)]
                    if not group.get(base) or not group.get(variant):
                        writer.writerow((*prefix, "", "", "", "incomplete"))
                        values.append(None)
                        continue
                    a, b = group[base][metric], group[variant][metric]
                    values.append(b - a)
                    writer.writerow((*prefix, a, b, (b - a) / 1000, "ok"))
    with (out / "paired_summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow((*KEYS, *DETAIL, "scheduled", "valid", "mean_delta_us", "p50_delta_us", "p99_delta_us"))
        for key, values in sorted(totals.items()):
            valid = sorted(v for v in values if v is not None)
            n = len(valid)
            stats = (statistics.fmean(valid) / 1000, valid[(n-1)//2] / 1000,
                     valid[n-1-n//100] / 1000) if n else ("", "", "")
            writer.writerow((*key, len(values), n, *stats))
