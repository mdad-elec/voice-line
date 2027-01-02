"""Draw the README's number tiles, chart and architecture diagram as static SVG, one light and one dark file each.

    python docs/assets/make_readme_charts.py          (writes docs/assets/*.svg)

The numbers are the benchmark's own (benchmarks/README.md, "Latest results"): same harness, same stand-in brain, same
recogniser and voice for all three stacks. GitHub shows a README's SVG as an image, so the charts carry their values as
direct labels instead of a hover layer; benchmarks/README.md holds the same numbers as tables."""
import pathlib

OUT = pathlib.Path(__file__).resolve().parent
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"

# Palette: three categorical slots validated (adjacent and all pairs, CVD and normal vision) on a white surface and on
# GitHub's dark surface #0d1117. Text never takes a series colour.
THEMES = {
    "light": {"surface": "#ffffff", "ink": "#191919", "ink2": "#666666", "grid": "#e7e7e7", "axis": "#c2c2c2",
              "series": ["#257de0", "#f47230", "#00b894"], "box": "#f6f8fa", "boxline": "#d0d7de"},
    "dark": {"surface": "#0d1117", "ink": "#efefef", "ink2": "#9c9c9c", "grid": "#303030", "axis": "#474747",
             "series": ["#338ced", "#e76624", "#00a888"], "box": "#161b22", "boxline": "#30363d"},
}
STACKS = ["voice-line", "LiveKit Agents", "Pipecat"]

# The headline numbers as tiles: (value, label, comparison; rivals = LiveKit Agents and Pipecat). Echo: replies stopped or cut short by the agent's own voice
# leaking back, of 10, in every run of the 4 Dec build (rivals 10 of 10); talk-over and short-turn medians as in TIMES;
# cost: the line's own call records on 5 Dec 2026, per spoken answer.
TILES = [("0 of 10", "Replies cut by own echo", "Rivals: 10 of 10"),
         ("0.47 s", "To stop when talked over", "Rivals: 0.66 s and 0.48 s"),
         ("1.90 s", "Answer gap, short turns", "Rivals: 1.92 s"),
         ("~$0.04", "Per spoken answer", "97 % of context from cache")]
# Seconds, median, lower is better. Answer gaps: end of the caller's speech to the first sound of the answer, stand-in
# brain at 0.3 s; voice-line 4 Dec build, rivals 3 Dec. Talk-over: caller starts speaking to the agent silent, 3 Dec.
TIMES = [("Answer gap, short turns", [1.90, 1.92, 1.92]), ("Answer gap, long turns", [2.10, 2.21, 1.88]),
         ("Stops when talked over", [0.47, 0.66, 0.48])]


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def text(x, y, s, fill, size=13, anchor="start", weight="400"):
    return (f'<text x="{x:.1f}" y="{y:.1f}" fill="{fill}" font-size="{size}" font-weight="{weight}" '
            f'text-anchor="{anchor}" font-family="{FONT}">{esc(s)}</text>')


def bar(x, y, w, h, fill, r=4):
    """A horizontal bar from the baseline at x: square at the baseline, 4 px rounded at the data end."""
    if w <= 0:
        return ""
    r = min(r, w, h / 2)
    return (f'<path d="M{x:.1f},{y:.1f} h{w - r:.1f} a{r},{r} 0 0 1 {r},{r} v{h - 2 * r:.1f} a{r},{r} 0 0 1 -{r},{r} '
            f'h-{w - r:.1f} z" fill="{fill}"/>')


def legend(t, x, y):
    out = []
    for i, name in enumerate(STACKS):
        out.append(f'<rect x="{x:.1f}" y="{y - 9:.1f}" width="10" height="10" rx="2" fill="{t["series"][i]}"/>')
        out.append(text(x + 15, y, name, t["ink2"], 12))
        x += 15 + 7.2 * len(name) + 22
    return "".join(out)


def grouped(t, title, subtitle, groups, vmax, ticks, fmt):
    W, left, right, top = 760, 190, 70, 84
    bh, gap, group_gap = 14, 2, 22
    gh = len(STACKS) * bh + (len(STACKS) - 1) * gap
    H = top + len(groups) * gh + (len(groups) - 1) * group_gap + 46
    pw = W - left - right
    sx = lambda v: left + pw * v / vmax  # noqa: E731
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" '
         f'aria-label="{esc(title)}">', f'<title>{esc(title)}</title>',
         f'<rect width="{W}" height="{H}" rx="8" fill="{t["surface"]}"/>',
         text(20, 30, title, t["ink"], 16, weight="600"), text(20, 50, subtitle, t["ink2"], 12.5), legend(t, 20, 72)]
    bottom = H - 34
    for v in ticks:
        o.append(f'<line x1="{sx(v):.1f}" y1="{top - 6}" x2="{sx(v):.1f}" y2="{bottom}" stroke="{t["grid"]}" stroke-width="1"/>')
        o.append(text(sx(v), bottom + 16, fmt(v), t["ink2"], 11.5, "middle"))
    o.append(f'<line x1="{left}" y1="{top - 6}" x2="{left}" y2="{bottom}" stroke="{t["axis"]}" stroke-width="1"/>')
    y = top
    for label, vals in groups:
        o.append(text(left - 12, y + gh / 2 + 4.5, label, t["ink"], 12.5, "end"))
        for i, v in enumerate(vals):
            if v == 0:          # (a zero still shows whose row it is: a dot on the baseline, ringed in the surface)
                o.append(f'<circle cx="{left + 5}" cy="{y + bh / 2:.1f}" r="5" fill="{t["series"][i]}" '
                         f'stroke="{t["surface"]}" stroke-width="2"/>')
                o.append(text(left + 16, y + bh - 3, fmt(v, True), t["ink"], 11.5, weight="600"))
                y += bh + gap
                continue
            o.append(bar(left, y, sx(v) - left, bh, t["series"][i]))
            o.append(text(sx(v) + 6, y + bh - 3, fmt(v, True), t["ink"], 11.5, weight="600" if i == 0 else "400"))
            y += bh + gap
        y += group_gap - gap
    o.append("</svg>")
    return "\n".join(o) + "\n"


def tiles(t):
    """A row of stat tiles: label, value (semibold, primary ink), a comparison line in the secondary ink. No colour
    carries meaning: the numbers are the message."""
    W, gap, H = 800, 12, 112
    w = (W - gap * (len(TILES) - 1)) / len(TILES)
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" '
         f'aria-label="{esc("; ".join(f"{lab}: {v} ({c})" for v, lab, c in TILES))}">',
         "<title>voice-line in numbers</title>"]
    for i, (value, label, comp) in enumerate(TILES):
        x = i * (w + gap)
        o.append(f'<rect x="{x + 0.5:.1f}" y="0.5" width="{w - 1:.1f}" height="{H - 1}" rx="8" fill="{t["box"]}" '
                 f'stroke="{t["boxline"]}"/>')
        o.append(text(x + 16, 30, label, t["ink2"], 12.5))
        o.append(text(x + 16, 68, value, t["ink"], 30, weight="600"))
        o.append(text(x + 16, 94, comp, t["ink2"], 11.5))
    o.append("</svg>")
    return "\n".join(o) + "\n"


def architecture(t):
    W, H = 800, 300
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" '
         'aria-label="How voice-line works">', "<title>How voice-line works</title>",
         f'<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
         f'<path d="M0,0 L10,5 L0,10 z" fill="{t["ink2"]}"/></marker></defs>',
         f'<rect width="{W}" height="{H}" rx="8" fill="{t["surface"]}"/>']

    def box(x, y, w, h, title, lines, accent=None):
        o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{t["box"]}" stroke="{t["boxline"]}"/>')
        if accent:
            o.append(f'<rect x="{x}" y="{y + 10}" width="3" height="{h - 20}" rx="1.5" fill="{accent}"/>')
        o.append(text(x + 14, y + 24, title, t["ink"], 13.5, weight="600"))
        for i, s in enumerate(lines):
            o.append(text(x + 14, y + 44 + 17 * i, s, t["ink2"], 12))

    def arrow(x1, y1, x2, y2, label=None, lx=None, ly=None, both=True):
        start = ' marker-start="url(#a)"' if both else ""
        o.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{t["ink2"]}" stroke-width="1.5"{start} marker-end="url(#a)"/>')
        if label:
            o.append(text(lx, ly, label, t["ink2"], 11.5, "middle"))

    o.append(text(232, 30, "Your machine", t["ink2"], 12, weight="600"))
    o.append(f'<rect x="220" y="40" width="566" height="240" rx="10" fill="none" stroke="{t["boxline"]}" stroke-dasharray="0"/>')
    box(10, 102, 160, 96, "Phone or browser", ["the call page", "live Voice & Tasks", "pickers, mic, speaker"])
    box(236, 56, 250, 208, "voice-line", ["echo gate (own voice ignored)", "Silero VAD + Smart Turn",
                                           "Parakeet TDT (STT) + vocab", "Pocket TTS · state sounds",
                                           "optional speaker verification", "all on the CPU, on-device"],
        accent=t["series"][0])
    box(536, 56, 234, 96, "The talker", ["Claude · Codex · Antigravity", "orchestrates by tool calls",
                                          "pick-up news, cards, memory"],
        accent=t["series"][1])
    box(536, 168, 234, 96, "Your CLI sessions", ["Claude · Codex · Antigravity", "OpenCode · Gemini CLI",
                                                  "read, start, steer, stop, approve"],
        accent=t["series"][2])
    arrow(172, 150, 234, 150, "WebRTC", 203, 140)
    arrow(488, 104, 534, 104, "text", 511, 94)
    arrow(653, 154, 653, 166)
    o.append(text(10, 215, "audio never leaves", t["ink2"], 11.5))
    o.append(text(10, 231, "the machine; only text", t["ink2"], 11.5))
    o.append(text(10, 247, "reaches the CLI's model", t["ink2"], 11.5))
    o.append("</svg>")
    return "\n".join(o) + "\n"


def main():
    for mode, t in THEMES.items():
        sfx = "" if mode == "light" else "-dark"
        (OUT / f"tiles{sfx}.svg").write_text(tiles(t))
        (OUT / f"timing{sfx}.svg").write_text(grouped(
            t, "Answer and stop times", "Median seconds, lower is better; same recogniser, voice and stand-in brain for all three",
            TIMES, 2.5, [0, 0.5, 1.0, 1.5, 2.0, 2.5], lambda v, lab=False: f"{v:.2f} s" if lab else f"{v:g}",
))
        (OUT / f"architecture{sfx}.svg").write_text(architecture(t))
    print("wrote", ", ".join(sorted(p.name for p in OUT.glob("*.svg"))))


if __name__ == "__main__":
    main()
