"""Take the noise clips the caller sessions use out of a downloaded ESC-50 archive (Piczak 2015, CC BY-NC 3.0).

Download the archive yourself (https://github.com/karolpiczak/ESC-50, "Download ZIP", about 650 MB), then:

    python3 benchmarks/harness/fetch_noise.py <ESC-50 zip>

It writes the 160 clips of four categories (coughing, keyboard_typing, engine, car_horn; 40 each) to
benchmarks/assets/esc50/<category>__<file>.wav with the dataset's LICENSE beside them. assets/ is ignored by git: ESC-50 is
non-commercial and must not be committed or redistributed with this repository. The archive can be deleted afterwards.
Stdlib only.
"""
from __future__ import annotations

import csv
import io
import pathlib
import sys
import zipfile

KINDS = ("coughing", "keyboard_typing", "engine", "car_horn")
OUT = pathlib.Path(__file__).resolve().parents[1] / "assets" / "esc50"


def main(zip_path):
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        meta = next(n for n in names if n.endswith("meta/esc50.csv"))
        root = meta[:-len("meta/esc50.csv")]
        rows = list(csv.DictReader(io.TextIOWrapper(z.open(meta), encoding="utf-8")))
        OUT.mkdir(parents=True, exist_ok=True)
        n = 0
        for r in rows:
            if r["category"] in KINDS:
                (OUT / f"{r['category']}__{r['filename']}").write_bytes(z.read(f"{root}audio/{r['filename']}"))
                n += 1
        lic = next((x for x in names if x == f"{root}LICENSE"), None)
        if lic:
            (OUT / "LICENSE").write_bytes(z.read(lic))
    print(f"{n} clips in {OUT}")
    return 0 if n == 40 * len(KINDS) else 1


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    raise SystemExit(main(sys.argv[1]))
