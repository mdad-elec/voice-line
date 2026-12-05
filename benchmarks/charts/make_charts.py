"""Draw the benchmark charts from the summary CSVs (results/summary/*.csv): plain SVG, standard library only.

    python3 benchmarks/charts/make_charts.py

Writes <name>.svg (light) and <name>-dark.svg (dark) beside this script, for each chart below. Every chart that compares
stacks shows all three on one scale, rows labelled with the stack and its count. Colours: the first three slots of a
validated categorical palette (checked for colour-vision deficiency separation in both modes); every row also carries
its stack's name, so colour is never the only key. The numbers are the CSVs' own; nothing is smoothed or rescaled.
"""
from __future__ import annotations

import csv
import pathlib
from xml.sax.saxutils import escape

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE.parent / "results" / "summary"

STACKS = ["N (ours)", "LiveKit Agents", "Pipecat"]
LABEL = {"N (ours)": "This line", "LiveKit Agents": "LiveKit Agents", "Pipecat": "Pipecat"}
THEMES = {
    "light": {"surface": "#fcfcfb", "ink": "#0b0b0b", "ink2": "#52514e", "muted": "#898781", "grid": "#e1e0d9",
              "axis": "#c3c2b7", "series": ["#2a78d6", "#eb6834", "#1baf7a"], "neutral": "#898781"},
    "dark": {"surface": "#1a1a19", "ink": "#f0efec", "ink2": "#c3c2b7", "muted": "#898781", "grid": "#2c2c2a",
             "axis": "#383835", "series": ["#3987e5", "#d95926", "#199e70"], "neutral": "#898781"},
}
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'
W = 760
LEFT = 210              # row labels
RIGHT = 90              # room for value labels past the longest mark
ROW = 22
BAR = 12


def load(name):
    with open(DATA / f"{name}.csv", newline="") as f:
        return list(csv.DictReader(f))


def pick(rows, stack, cond):
    return next(r for r in rows if r["stack"] == stack and r["condition"] == cond)


def fnum(v):
    return float(v) if v not in ("", None) else None


def nice_max(v):
    for step in (0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100):
        top = step * 5
        if v <= top:
            return top, step
    return v, v / 5


def fmt(v, unit):
    if unit == "%":
        return f"{v:.0f}%"
    if unit == "GB":
        return f"{v:.1f} GB"
    if unit == "cores":
        return f"{v:.2f}"
    return f"{v:.2f} s"


class Chart:
    """A row chart: groups of rows, one row per stack (or model), a bar from zero to the value, an optional thin line
    from the value to a second value (the slowest) ending in a dot. One x scale for the whole chart."""

    def __init__(self, title, subtitle, unit, xmax=None, key=None, notes=()):
        self.title, self.subtitle, self.unit, self.xmax, self.key, self.notes = title, subtitle, unit, xmax, key, notes
        self.groups = []

    def group(self, label, rows):
        """rows: [(series index, row label, value, second value or None, text after the mark)]"""
        self.groups.append((label, rows))

    def svg(self, theme):
        T = THEMES[theme]
        vals = [v for _, rows in self.groups for _, _, a, b, _ in rows for v in (a, b) if v is not None]
        top, step = (self.xmax, self.xmax / 5) if self.xmax else nice_max(max(vals) * 1.02)
        plot_w = W - LEFT - RIGHT
        # widen the scale (whole ticks) until every row's text fits right of its mark (about 6.4 px a character)
        while not self.xmax:
            need = max(LEFT + (W - LEFT - 16) * max(a, b or 0) / top + 12 + 6.4 * len(t)
                       for _, rows in self.groups for _, _, a, b, t in rows)
            if need <= W - 16:
                plot_w = W - LEFT - 16
                break
            top += step
        x = lambda v: LEFT + plot_w * v / top                                              # noqa: E731
        out, y = [], 0
        y_title = 26
        out.append(f'<text x="16" y="{y_title}" font-size="16" font-weight="600" fill="{T["ink"]}">{escape(self.title)}</text>')
        y = y_title + 20
        for line in self.subtitle:
            out.append(f'<text x="16" y="{y}" font-size="12.5" fill="{T["ink2"]}">{escape(line)}</text>')
            y += 17
        # legend: the series that appear, in fixed order, swatch beside a text-ink name
        used = sorted({s for _, rows in self.groups for s, *_ in rows})
        lx = 16
        y += 6
        for s in (used if len(used) > 1 else []):      # (one series: the title names it, no legend)
            name = self.series_names[s]
            out.append(f'<rect x="{lx}" y="{y - 9}" width="10" height="10" rx="2" fill="{T["series"][s]}"/>')
            out.append(f'<text x="{lx + 15}" y="{y}" font-size="12" fill="{T["ink2"]}">{escape(name)}</text>')
            lx += 15 + 6.6 * len(name) + 16
        if self.key:
            out.append(f'<text x="{lx + 6}" y="{y}" font-size="12" fill="{T["muted"]}">{escape(self.key)}</text>')
        y += 18
        plot_top = y
        body = []
        for label, rows in self.groups:
            body.append(f'<text x="16" y="{y + 13}" font-size="12.5" font-weight="600" fill="{T["ink"]}">{escape(label)}</text>')
            y += 20
            for s, rlabel, a, b, text in rows:
                cy = y + ROW / 2
                body.append(f'<text x="{LEFT - 10}" y="{cy + 4}" font-size="12" text-anchor="end" fill="{T["ink2"]}">'
                            f'{escape(rlabel)}</text>')
                end = x(a)
                if a > 0:
                    w = max(end - LEFT, 0.5)
                    r = min(4, w / 2)
                    # 4px rounded data end, square at the baseline
                    body.append(f'<path d="M{LEFT},{cy - BAR / 2} h{w - r:.2f} a{r},{r} 0 0 1 {r},{r} v{BAR - 2 * r} '
                                f'a{r},{r} 0 0 1 -{r},{r} h-{w - r:.2f} z" fill="{T["series"][s]}"/>')
                tx = end
                if b is not None:
                    bx = x(b)
                    body.append(f'<line x1="{end:.2f}" y1="{cy}" x2="{bx:.2f}" y2="{cy}" stroke="{T["series"][s]}" '
                                f'stroke-width="2" stroke-linecap="round"/>')
                    body.append(f'<circle cx="{bx:.2f}" cy="{cy}" r="4.5" fill="{T["series"][s]}" stroke="{T["surface"]}" '
                                f'stroke-width="2"/>')
                    tx = max(tx, bx + 4)
                body.append(f'<text x="{tx + 6:.2f}" y="{cy + 4}" font-size="11.5" fill="{T["ink2"]}">{escape(text)}</text>')
                y += ROW
            y += 8
        plot_bottom = y
        grid = []
        v = 0.0
        while v <= top + 1e-9:
            gx = x(v)
            grid.append(f'<line x1="{gx:.2f}" y1="{plot_top}" x2="{gx:.2f}" y2="{plot_bottom}" '
                        f'stroke="{T["axis"] if v == 0 else T["grid"]}" stroke-width="1"/>')
            lab = fmt(v, self.unit) if self.unit != "s" else (f"{v:g} s")
            grid.append(f'<text x="{gx:.2f}" y="{plot_bottom + 16}" font-size="11" text-anchor="middle" '
                        f'fill="{T["muted"]}">{escape(lab)}</text>')
            v += step
        y = plot_bottom + 34
        for n in self.notes:
            out_n = f'<text x="16" y="{y}" font-size="11.5" fill="{T["muted"]}">{escape(n)}</text>'
            body.append(out_n)
            y += 16
        h = y + 6
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{h}" viewBox="0 0 {W} {h}" '
                f'font-family=\'{FONT}\' role="img" aria-label="{escape(self.title)}">\n'
                f'<rect width="{W}" height="{h}" rx="8" fill="{T["surface"]}"/>\n'
                + "\n".join(out + grid + body) + "\n</svg>\n")

    series_names = [LABEL[s] for s in STACKS]

    def write(self, name):
        for theme in THEMES:
            (HERE / (f"{name}.svg" if theme == "light" else f"{name}-{theme}.svg")).write_text(self.svg(theme))


def stack_rows(rows, cond, text):
    out = []
    for i, s in enumerate(STACKS):
        r = pick(rows, s, cond)
        out.append((i, LABEL[s], *text(r)))
    return out


def chart_answer_gap():
    rows = load("answer_gap")
    c = Chart("Answer gap: caller's last word to the agent's first sound",
              ["Stand-in brain (first word 0.3 s after the request), same recogniser and voice in every stack.",
               "Lower is better."], "s", key="bar = median, dot = slowest")
    for cond, label in (("short turns", "Short turns (one sentence)"), ("long turns 22-38 s", "Long turns (22-38 s)")):
        c.group(label, stack_rows(rows, cond, lambda r: (fnum(r["median"]), fnum(r["worst"]),
                                                          f'{float(r["median"]):.2f} / {float(r["worst"]):.2f} s (n={r["n"]})')))
    c.write("answer_gap")


def chart_barge():
    rows, nh = load("barge_in_time_to_silence"), load("barge_in_not_honoured")
    cond = "caller talks over the agent"

    def text(r):
        h = pick(nh, r["stack"], cond)
        return (fnum(r["median"]), fnum(r["worst"]),
                f'{float(r["median"]):.2f} / {float(r["worst"]):.2f} s (n={r["n"]}; not honoured {round(float(h["median"]) * int(h["n"]))} of {h["n"]})')
    c = Chart("Talked over: caller's first word to the agent's silence",
              ["The caller starts a new sentence while the agent speaks. Silence = the start of a 0.7 s gap.",
               "Lower is better."], "s", key="bar = median, dot = slowest")
    c.group("Caller talks over the agent", stack_rows(rows, cond, text))
    c.write("barge_in")


def share_text(r):
    n = int(r["n"])
    k = round(float(r["median"]) * n)
    return 100 * float(r["median"]), None, f"{k} of {n}"


def chart_echo():
    rows = load("self_interruption")
    c = Chart("The agent's own voice leaking back into the caller's microphone",
              ["Share of replies the agent stopped or cut short (a silence of 1.5 s or more inside it, or ending 1.5 s",
               "early). Echo added in the browser after its own echo canceller, 150 ms delay. Lower is better."], "%",
              xmax=100, notes=["At -25 dB this line held about 0.7 s between its first and second sentence in 9 of 10 replies (shorter than",
                               "1.5 s, so not counted as a stop; normally about 0.3 s). Model of what a phone's echo canceller leaves,",
                               "not a measured phone. LiveKit and Pipecat rely on the caller's device for echo cancelling in this set-up;",
                               "the line runs its own canceller on the server."])
    for cond, label in (("own voice back at -25 dB", "Own voice back at -25 dB"), ("own voice back at -10 dB", "Own voice back at -10 dB")):
        c.group(label, stack_rows(rows, cond, share_text))
    c.write("echo")


def chart_pauses():
    rows = load("false_cut_by_pause")
    c = Chart("Mid-sentence pauses: did the agent start talking before the caller finished?",
              ["One sentence broken by a silence, then finished. Share of trials where the agent started inside the",
               "pause or before the end. Bands are the measured pause length. Lower is better."], "%", xmax=100)
    for band in ("0.5-0.8", "0.8-1.2", "1.2-1.6", "1.6-2.2", "2.2-2.8"):
        c.group(f"Pause {band.replace('-', ' to ')} s", stack_rows(rows, f"pause {band} s", share_text))
    c.write("pauses")


def chart_resources():
    mem, cpu = load("memory_pss"), load("cpu_cores")
    c1 = Chart("Memory in a call (proportional set size of the stack's processes)",
               ["Mean over the speaking window of one call per stack, the same models loaded. Lower is better."], "GB",
               notes=["LiveKit's figure includes one warm spare process (its default for a self-hosted worker).",
                      "One measured call per stack (n=1)."])
    c1.group("While the agent speaks", stack_rows(mem, "speaking", lambda r: (fnum(r["median"]), None, f'{float(r["median"]):.2f} GB (n={r["n"]} call)')))
    c1.write("memory")
    c2 = Chart("CPU in a call (cores, whole process tree)",
               ["One call per stack; CPU only, no GPU. Lower is better."], "cores",
               notes=["One measured call per stack (n=1)."])
    for cond, label in (("silent in a call", "Call open, nobody speaking"), ("speaking", "While the agent speaks")):
        c2.group(label, stack_rows(cpu, cond, lambda r: (fnum(r["median"]), None, f'{float(r["median"]):.2f} cores (n={r["n"]} call)')))
    c2.write("cpu")


def chart_real_models():
    rows = load("provider_answer_gap")
    names = [("N (ours) + claude-opus-5-5", "Claude Code: claude-opus-5-5"), ("N (ours) + gpt-6-luna", "Codex: gpt-6-luna"),
             ("N (ours) + gpt-6.2-sol", "Codex: gpt-6.2-sol")]
    c = Chart("This line with real models: answer gap by model",
              ["Caller's last word to the agent's first sound, through the line's own Claude Code and Codex copies on",
               "throwaway sessions. THIS LINE ONLY: LiveKit and Pipecat were not run with real models. Lower is better."],
              "s", key="bar = median, dot = slowest")
    rs = []
    for k, n in names:
        r = pick(rows, k, "12-turn calls, small session")
        rs.append((0, n, fnum(r["median"]), fnum(r["worst"]), f'{float(r["median"]):.1f} / {float(r["worst"]):.1f} s (n={r["n"]} turns)'))
    c.group("12-turn calls, small session", rs)
    c.notes = ["Claude sonnet's 12-turn call is not scored: the account hit its usage limit and no turn got a reply.",
               "One gpt-6.2-sol turn got no answer before the caller's next sentence 25 s later (not in n)."]
    c.write("real_models")


if __name__ == "__main__":
    chart_answer_gap()
    chart_barge()
    chart_echo()
    chart_pauses()
    chart_resources()
    chart_real_models()
    print(sorted(p.name for p in HERE.glob("*.svg")))
