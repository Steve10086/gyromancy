"""Plot the current raster-matcher learning and final-evaluation diagnostics."""

from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "build/topo_raster_eval"
OUT = EVAL


def read_curve():
    rows = list(csv.DictReader((EVAL / "curve.tsv").open(encoding="utf-8"),
                               delimiter="\t"))
    return {
        "step": np.array([int(row["step"]) for row in rows]),
        "loss": np.array([float(row["train_loss"]) for row in rows]),
        "pair": np.array([float(row["train_pair_acc"]) for row in rows]),
        "top1": np.array([float(row["val_top1"]) for row in rows]),
        "top3": np.array([float(row["val_top3"]) for row in rows]),
    }


def read_report():
    values = {}
    for line in (EVAL / "report.txt").read_text(encoding="utf-8").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            values[parts[0]] = parts[1:]
    return values


def read_synthetic_structures():
    rows = list(csv.DictReader((EVAL / "synthetic_cases.tsv").open(encoding="utf-8"),
                               delimiter="\t"))
    per = defaultdict(lambda: [0, 0])
    for row in rows:
        per[row["structure"]][0] += 1
        per[row["structure"]][1] += int(row["correct"])
    return {name: hits / total for name, (total, hits) in sorted(per.items())}


def read_per_class():
    rows = list(csv.DictReader((EVAL / "per_class.tsv").open(encoding="utf-8"),
                               delimiter="\t"))
    rows.sort(key=lambda row: row["label"])
    return rows


def training_figure():
    curve = read_curve()
    fig, axes = plt.subplots(1, 2, figsize=(14, 5))
    axes[0].plot(curve["step"], curve["loss"], marker="o", color="#1f77b4")
    axes[0].set_title("Training loss")
    axes[0].set_xlabel("step")
    axes[0].set_ylabel("pairwise BCE")
    axes[0].grid(alpha=0.25)

    axes[1].plot(curve["step"], curve["pair"], marker="o", label="train pair acc")
    axes[1].plot(curve["step"], curve["top1"], marker="o", label="val top1")
    axes[1].plot(curve["step"], curve["top3"], marker="o", label="val top3")
    axes[1].axhline(1 / 20, color="#999999", linestyle=":", label="val top1 chance")
    axes[1].axhline(3 / 20, color="#cccccc", linestyle=":", label="val top3 chance")
    axes[1].set_ylim(0, 1)
    axes[1].set_title("Training and validation accuracy")
    axes[1].set_xlabel("step")
    axes[1].set_ylabel("accuracy")
    axes[1].grid(alpha=0.25)
    axes[1].legend(fontsize=8, loc="best")
    fig.suptitle(f"Current raster matcher: {curve['step'][-1]}-step diagnostic run")
    fig.tight_layout()
    path = OUT / "curves_training.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def test_figure():
    report = read_report()
    def ratio(key):
        return int(report[key][0]) / int(report[key][1])
    def counts(key):
        return int(report[key][0]), int(report[key][1])
    metrics = [
        ("synthetic top1", *counts("synthetic_cases_top1")),
        ("synthetic top3", *counts("synthetic_cases_top3")),
        ("synthetic structure all", *counts("synthetic_structure_all_correct")),
        ("real top1", *counts("real_positive_top1")),
        ("real top3", *counts("real_positive_top3")),
        ("shape top1", *counts("shape_top1")),
        ("none false accept", *counts("real_none_false_accept")),
    ]
    labels = [item[0] for item in metrics]
    values = [100 * hits / total if total else 0 for _, hits, total in metrics]
    colors = ["#1f77b4", "#1f77b4", "#1f77b4",
              "#ff7f0e", "#ff7f0e", "#9467bd", "#2ca02c"]
    fig, ax = plt.subplots(figsize=(11, 5))
    bars = ax.bar(labels, values, color=colors)
    for bar, (_, hits, total) in zip(bars, metrics):
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.8,
                f"{hits}/{total}", ha="center", va="bottom", fontsize=9)
    ax.set_ylim(0, 105)
    ax.set_ylabel("percent")
    ax.set_title("Final evaluation at the current checkpoint (higher is better except none FA)")
    ax.tick_params(axis="x", rotation=25)
    ax.grid(axis="y", alpha=0.25)
    fig.tight_layout()
    path = OUT / "curves_test.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def per_class_figure():
    rows = read_per_class()
    labels = [row["label"].replace("gyromancy:", "") for row in rows]
    top1 = [100 * int(row["top1"]) / int(row["total"]) if int(row["total"]) else 0
            for row in rows]
    top3 = [100 * int(row["top3"]) / int(row["total"]) if int(row["total"]) else 0
            for row in rows]
    index = np.arange(len(rows))
    fig, ax = plt.subplots(figsize=(15, 5))
    width = 0.38
    ax.bar(index - width / 2, top1, width, label="top1", color="#1f77b4")
    ax.bar(index + width / 2, top3, width, label="top3", color="#ff7f0e")
    ax.set_xticks(index)
    ax.set_xticklabels(labels, rotation=70, ha="right", fontsize=8)
    ax.set_ylim(0, 105)
    ax.set_ylabel("percent")
    ax.set_title("Real per-rune accuracy (deduplicated, single session; shape has 2 samples)")
    ax.grid(axis="y", alpha=0.25)
    ax.legend()
    fig.tight_layout()
    path = OUT / "curves_real_per_class.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def synthetic_structure_figure():
    per = read_synthetic_structures()
    names = list(per)
    values = [100 * per[name] for name in names]
    fig, ax = plt.subplots(figsize=(13, 4))
    ax.bar(names, values, color="#1f77b4")
    ax.axhline(5, color="#999999", linestyle=":", label="top1 chance")
    ax.set_ylim(0, 105)
    ax.set_ylabel("percent")
    ax.set_xlabel("held-out synthetic structure")
    ax.set_title("Synthetic validation accuracy by structure (24 cases each)")
    ax.tick_params(axis="x", rotation=70, labelsize=8)
    ax.grid(axis="y", alpha=0.25)
    ax.legend()
    fig.tight_layout()
    path = OUT / "curves_synthetic_structures.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def dashboard():
    curve = read_curve()
    report = read_report()
    def ratio(key):
        return int(report[key][0]) / int(report[key][1])
    fig, axes = plt.subplots(2, 2, figsize=(15, 10))
    axes[0, 0].plot(curve["step"], curve["loss"], marker="o")
    axes[0, 0].set_title("Training loss")
    axes[0, 0].set_xlabel("step")
    axes[0, 0].grid(alpha=0.25)
    axes[0, 1].plot(curve["step"], curve["top1"], marker="o", label="val top1")
    axes[0, 1].plot(curve["step"], curve["top3"], marker="o", label="val top3")
    axes[0, 1].axhline(0.05, color="#999999", linestyle=":")
    axes[0, 1].axhline(0.15, color="#cccccc", linestyle=":")
    axes[0, 1].set_ylim(0, 1)
    axes[0, 1].set_title("Validation accuracy (40 cases)")
    axes[0, 1].set_xlabel("step")
    axes[0, 1].legend()
    axes[0, 1].grid(alpha=0.25)
    labels = ["synth top1", "synth top3", "real top1", "real top3", "shape"]
    keys = ["synthetic_cases_top1", "synthetic_cases_top3",
            "real_positive_top1", "real_positive_top3", "shape_top1"]
    values = [100 * ratio(key) for key in keys]
    axes[1, 0].bar(labels, values, color=["#1f77b4", "#1f77b4", "#ff7f0e", "#ff7f0e", "#9467bd"])
    axes[1, 0].set_ylim(0, 100)
    axes[1, 0].set_ylabel("percent")
    axes[1, 0].set_title("Final held-out metrics")
    axes[1, 1].axis("off")
    axes[1, 1].text(0.0, 0.9, "Important", fontsize=13, weight="bold")
    def counts(key):
        return int(report[key][0]), int(report[key][1])
    synth1 = counts("synthetic_cases_top1")
    synth3 = counts("synthetic_cases_top3")
    real1 = counts("real_positive_top1")
    real3 = counts("real_positive_top3")
    shape = counts("shape_top1")
    none = counts("real_none_false_accept")
    axes[1, 1].text(0.0, 0.78,
                    "Only the final checkpoint has a test evaluation.\n"
                    "Validation curve uses 2 cases per structure.\n"
                    f"Final synthetic: {synth1[0]}/{synth1[1]} top1, "
                    f"{synth3[0]}/{synth3[1]} top3.\n"
                    f"Final real: {real1[0]}/{real1[1]} top1, "
                    f"{real3[0]}/{real3[1]} top3.\n"
                    f"Shape: {shape[0]}/{shape[1]}. "
                    f"None false accept: {none[0]}/{none[1]}.",
                    fontsize=10, va="top")
    fig.suptitle("Raster matcher diagnostics: current 16+ corpus")
    fig.tight_layout()
    path = OUT / "curves_dashboard.png"
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    paths = [training_figure(), test_figure(), per_class_figure(),
             synthetic_structure_figure(), dashboard()]
    for path in paths:
        print(path)


if __name__ == "__main__":
    main()
