"""Download the UCI ElectricityLoadDiagrams20112014 dataset (opt-in; ~249 MB zip, ~678 MB text).

    python scripts/fetch_uci_electricity.py            # -> data/external/uci-electricity/LD2011_2014.txt

Licence: CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). Attribution:
Trindade, A. (2015). ElectricityLoadDiagrams20112014 [Dataset]. UCI Machine Learning Repository.
https://doi.org/10.24432/C58C86. The data is downloaded to data/ (gitignored) and never committed.

The script checks what it got: a zip holding LD2011_2014.txt whose header is ';'-separated, starts
with an empty first cell followed by "MT_001", and has 370 client columns. It writes
fetch.json with the source URL, sizes and SHA-256 of both files. If anything does not match, it
stops with an error. There is no fallback to other or synthetic data.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
URL = "https://archive.ics.uci.edu/static/public/321/electricityloaddiagrams20112014.zip"
DEST = ROOT / "data" / "external" / "uci-electricity"
TXT = "LD2011_2014.txt"
N_CLIENTS = 370


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, out: Path) -> None:
    tmp = out.with_suffix(".part")
    req = urllib.request.Request(url, headers={"user-agent": "sentinelml-fetch/0.1"})
    with urllib.request.urlopen(req, timeout=60) as r, tmp.open("wb") as f:
        total = int(r.headers.get("content-length") or 0)
        done = 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done / 1e6:7.1f} / {total / 1e6:.1f} MB", end="", flush=True)
    print()
    tmp.replace(out)


def check_header(txt: Path) -> list[str]:
    with txt.open("r", encoding="utf-8", newline="") as f:
        header = f.readline().rstrip("\r\n").split(";")
        first = f.readline().rstrip("\r\n").split(";")
    cols = [c.strip('"') for c in header]
    if cols[0] != "" or cols[1] != "MT_001" or len(cols) - 1 != N_CLIENTS:
        raise SystemExit(f"unexpected header: {cols[:3]}... ({len(cols) - 1} client columns)")
    if len(first) != len(header) or not first[0].strip('"').startswith("2011-01-01"):
        raise SystemExit(f"unexpected first row: {first[:2]}")
    return cols[1:]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dest", type=Path, default=DEST)
    ap.add_argument("--keep-zip", action="store_true")
    a = ap.parse_args()
    a.dest.mkdir(parents=True, exist_ok=True)
    txt = a.dest / TXT
    meta_path = a.dest / "fetch.json"
    if txt.exists() and meta_path.exists():
        meta = json.loads(meta_path.read_text())
        if sha256(txt) == meta["sha256"][TXT]:
            print(f"already present and unchanged: {txt}")
            return 0
        print("existing file does not match fetch.json; downloading again")
    zpath = a.dest / "electricityloaddiagrams20112014.zip"
    print(f"downloading {URL}")
    download(URL, zpath)
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        member = next((n for n in names if Path(n).name == TXT), None)
        if member is None:
            raise SystemExit(f"{TXT} not in archive: {names}")
        with z.open(member) as src, txt.open("wb") as dst:
            while chunk := src.read(1 << 20):
                dst.write(chunk)
    clients = check_header(txt)
    meta = {
        "source": URL,
        "licence": "CC BY 4.0",
        "citation": "Trindade, A. (2015). ElectricityLoadDiagrams20112014 [Dataset]. UCI Machine Learning "
        "Repository. https://doi.org/10.24432/C58C86",
        "fetched_at": datetime.now(UTC).isoformat(),
        "bytes": {zpath.name: zpath.stat().st_size, TXT: txt.stat().st_size},
        "sha256": {zpath.name: sha256(zpath), TXT: sha256(txt)},
        "clients": len(clients),
    }
    meta_path.write_text(json.dumps(meta, indent=2))
    if not a.keep_zip:
        zpath.unlink()
    print(f"ok: {txt} ({meta['bytes'][TXT] / 1e6:.0f} MB, {len(clients)} clients); metadata in {meta_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
