from __future__ import annotations

import time
from pathlib import Path

PALETTE = ["#7aa2f7", "#9ece6a", "#e0af68", "#f7768e", "#bb9af7", "#7dcfff", "#ff9e64", "#c0caf5"]
BG = "#1a1b26"
FG = "#c0caf5"
GRID = "#2f334d"


def _setup():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update(
        {
            "figure.facecolor": BG,
            "axes.facecolor": BG,
            "savefig.facecolor": BG,
            "text.color": FG,
            "axes.labelcolor": FG,
            "xtick.color": FG,
            "ytick.color": FG,
            "axes.edgecolor": GRID,
            "grid.color": GRID,
            "font.size": 11,
        }
    )
    return plt


def euros(value: float) -> str:
    return f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") + " \u20ac"


def bar_chart(
    labels: list[str],
    values: list[float],
    title: str = "",
    ylabel: str = "",
    horizontal: bool = True,
    target: str | None = None,
) -> str:
    plt = _setup()
    fig, ax = plt.subplots(figsize=(7, max(2.6, 0.42 * len(labels) + 1.2)), dpi=140)
    order = sorted(range(len(values)), key=lambda i: values[i], reverse=horizontal)
    ordered_labels = [labels[i] for i in order]
    ordered_values = [values[i] for i in order]
    colors = [PALETTE[i % len(PALETTE)] for i in range(len(ordered_values))]
    if horizontal:
        ax.barh(ordered_labels, ordered_values, color=colors)
        ax.invert_yaxis()
        ax.set_xlabel(ylabel)
        for i, value in enumerate(ordered_values):
            label = f" {value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            ax.text(value, i, label, va="center", fontsize=9, color=FG)
    else:
        ax.bar(ordered_labels, ordered_values, color=colors)
        ax.set_ylabel(ylabel)
        plt.setp(ax.get_xticklabels(), rotation=35, ha="right")
    ax.set_title(title, fontsize=13, pad=12)
    ax.grid(axis="x" if horizontal else "y", alpha=0.35, linewidth=0.6)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    fig.tight_layout()
    return _save(fig, plt, target)


def line_chart(labels: list[str], series: dict[str, list[float]], title: str = "", target: str | None = None) -> str:
    plt = _setup()
    fig, ax = plt.subplots(figsize=(7.5, 3.6), dpi=140)
    for index, (name, values) in enumerate(series.items()):
        color = PALETTE[index % len(PALETTE)]
        ax.plot(labels, values, marker="o", linewidth=2, markersize=4, label=name, color=color)
        ax.fill_between(range(len(values)), values, alpha=0.12, color=color)
    ax.set_title(title, fontsize=13, pad=12)
    ax.grid(alpha=0.3, linewidth=0.6)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    if len(series) > 1:
        ax.legend(frameon=False)
    fig.tight_layout()
    return _save(fig, plt, target)


def gauge(pct: float, title: str, target: str | None = None) -> str:
    plt = _setup()
    fig, ax = plt.subplots(figsize=(4.6, 2.8), dpi=140)
    clamped = max(0.0, min(100.0, pct))
    color = PALETTE[1] if clamped < 70 else PALETTE[2] if clamped < 85 else PALETTE[3]
    ax.barh([""], [100], color=GRID, height=0.5)
    ax.barh([""], [clamped], color=color, height=0.5)
    ax.text(clamped / 2, 0, f"{clamped:.0f}%", ha="center", va="center", fontsize=18, fontweight="bold")
    ax.set_xlim(0, 100)
    ax.axis("off")
    ax.set_title(title, fontsize=13, pad=8)
    fig.tight_layout()
    return _save(fig, plt, target)


def _save(fig, plt, target: str | None) -> str:
    directory = Path(target or "/data/charts")
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"chart-{int(time.time() * 1000)}.png"
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return str(path)
