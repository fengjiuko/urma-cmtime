"""Render latency line charts with pyplot's noninteractive backend."""

import math

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import ScalarFormatter

COLORS = {
    "create_jetty": "#0072B2", "import_jetty": "#009E73", "bind_jetty": "#D55E00",
    "unbind_jetty": "#CC79A7", "unimport_jetty": "#56B4E9", "delete_jetty": "#895200",
    "slowest_batch_ready_us": "#404552",
}
PANELS = (
    ("Setup / per connection", "Mean latency (µs)", ("create_jetty", "import_jetty", "bind_jetty")),
    ("Teardown / per connection", "Mean latency (µs)", ("unbind_jetty", "unimport_jetty", "delete_jetty")),
    ("Batch ready / slowest process", "Mean elapsed (ms)", ("slowest_batch_ready_us",)),
)
STYLE = (("-", "o"), ("--", "s"), ("-.", "^"), (":", "D"), ("-", "x"), ("--", "v"))


def draw(path, rows, horizontal, fixed, value, xvalues):
    scenarios = sorted({(r["mgmt_proto"], r["scenario"]) for r in rows})
    samples = {((r["mgmt_proto"], r["scenario"]), r["role"], r["metric"], r[horizontal]): r["avg_us"]
               for r in rows}
    fig, axes = plt.subplots(3, 2, sharex=True, sharey="row", figsize=(11.6, 8))
    xlabel = {"connections": "Jetty pairs per process", "process_pairs": "Concurrent process pairs"}

    for column, role in enumerate(("server", "client")):
        for row, (panel, ylabel, metrics) in enumerate(PANELS):
            ax = axes[row, column]
            ax.set_title(f"{role.capitalize()} · {panel}", fontsize=10, loc="left")
            if row < 2:
                ax.set_yscale("symlog", linthresh=1)
            for index, scenario in enumerate(scenarios):
                style, marker = STYLE[index % len(STYLE)]
                for metric in metrics:
                    scale = 1000 if row == 2 else 1
                    ys = [samples.get((scenario, role, metric, x), math.nan) / scale for x in xvalues]
                    ax.plot(xvalues, ys, marker=marker, linestyle=style, color=COLORS[metric],
                            linewidth=1.6, markersize=5, markerfacecolor="white")
                    if len(xvalues) == 1 and len(scenarios) == 1 and math.isfinite(ys[0]):
                        ax.annotate(f"{ys[0]:.3f}", (xvalues[0], ys[0]), xytext=(9, 1),
                                    textcoords="offset points", va="center", color=COLORS[metric],
                                    fontsize=9)
            ax.grid(axis="y", alpha=0.21)
            ax.spines[["top", "right"]].set_visible(False)
            if column == 0:
                ax.set_ylabel(ylabel)
            if row == 2:
                ax.set_ylim(bottom=0)
                ax.ticklabel_format(axis="y", style="plain", useOffset=False)
                ax.set_xlabel(xlabel[horizontal])
                if len(xvalues) > 1 and xvalues[-1] / xvalues[0] >= 8:
                    ax.set_xscale("log")
                if len(xvalues) <= 12:
                    ax.set_xticks(xvalues, [str(x) for x in xvalues])
                else:
                    ax.xaxis.set_major_formatter(ScalarFormatter())
                if len(xvalues) == 1:
                    ax.set_xlim(xvalues[0] * 0.9, xvalues[0] * 1.1)

    phase_legend = [Line2D([], [], color=COLORS[metric], label=metric.removesuffix("_jetty"))
                    for metric in list(COLORS)[:6]]
    scenario_legend = [Line2D([], [], color="#404552", ls=STYLE[i % len(STYLE)][0],
                              marker=STYLE[i % len(STYLE)][1], label=f"{name[1]} ({name[0]})")
                       for i, name in enumerate(scenarios)]
    fig.suptitle(f"URMA connection latency · {xlabel[fixed]} = {value}", y=0.98, fontsize=15)
    fig.legend(handles=phase_legend, loc="upper center", bbox_to_anchor=(0.5, 0.933),
               ncol=6, frameon=False, fontsize=9)
    fig.legend(handles=scenario_legend, loc="upper center", bbox_to_anchor=(0.5, 0.898),
               ncol=min(4, len(scenario_legend)), frameon=False, fontsize=9)
    fig.subplots_adjust(left=0.085, right=0.97, top=0.85 - 0.035 * ((len(scenarios)-1)//4),
                        bottom=0.08, hspace=0.37, wspace=0.14)
    fig.savefig(path, dpi=160, facecolor="white")
    plt.close(fig)


def write_plots(out, summary, rounds):
    directory = out / "plots"
    directory.mkdir(exist_ok=True)
    wrote = False
    for horizontal, fixed in (("connections", "process_pairs"), ("process_pairs", "connections")):
        for value in sorted({row[fixed] for row in summary}):
            rows = [row for row in summary if row[fixed] == value]
            xvalues = sorted({row[horizontal] for row in rounds if row[fixed] == value})
            if len(xvalues) > 1:
                draw(directory / f"by_{horizontal}_{fixed}_{value}.png",
                     rows, horizontal, fixed, value, xvalues)
                wrote = True
    if not wrote:
        for value in sorted({row["process_pairs"] for row in summary}):
            rows = [row for row in summary if row["process_pairs"] == value]
            xvalues = sorted({row["connections"] for row in rows})
            draw(directory / f"points_process_pairs_{value}.png",
                 rows, "connections", "process_pairs", value, xvalues)
