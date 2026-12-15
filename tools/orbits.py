#!/usr/bin/env python3
"""Fetch the orbits of amateur and small satellites once, for publishing.

ShadowBroker installs and the public map compute where these satellites are
from their orbits, so they never need to ask CelesTrak or TinyGS themselves:
one request per collector run here replaces a request per install.

Writes ``{"schema": 1, "generated_at", "source", "sats": [{"norad", "name",
"tle1", "tle2"}]}``. A group that fails is skipped; if every group fails, no
file is written and the publish step leaves the orbits out of that round.

CelesTrak asks for the same data no more than once every two hours; a
collector run lasts about five and a half hours and fetches once.

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

CELESTRAK = "https://celestrak.org/NORAD/elements/gp.php"
GROUPS = ("amateur", "cubesat")
USER_AGENT = "ShadowBroker-public-collector/1 (+https://github.com/BigBodyCobain/shadowbroker-live-data)"
LINE1 = re.compile(r"1 [0-9A-Z ]{5}[A-Z ] .{59}\d")
LINE2 = re.compile(r"2 [0-9A-Z ]{5} .{60}\d")


def checksum_ok(line: str) -> bool:
    total = sum(int(c) if c.isdigit() else 1 if c == "-" else 0 for c in line[:68])
    return total % 10 == int(line[68])


def parse_tle(text: str) -> list[dict]:
    """Three-line sets (name, line 1, line 2) to records. Bad sets are skipped."""
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    out = []
    for i in range(len(lines) - 2):
        name, l1, l2 = lines[i], lines[i + 1], lines[i + 2]
        if not (LINE1.fullmatch(l1) and LINE2.fullmatch(l2)) or LINE1.fullmatch(name) or LINE2.fullmatch(name):
            continue
        if not (checksum_ok(l1) and checksum_ok(l2)) or l1[2:7] != l2[2:7]:
            continue
        out.append({"norad": l1[2:7].strip(), "name": name.strip()[:80], "tle1": l1, "tle2": l2})
    return out


def fetch_group(group: str) -> list[dict]:
    url = f"{CELESTRAK}?{urllib.parse.urlencode({'GROUP': group, 'FORMAT': 'tle'})}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return parse_tle(response.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, help="file to write")
    options = parser.parse_args(argv)

    by_norad: dict[str, dict] = {}
    for group in GROUPS:
        try:
            sats = fetch_group(group)
        except (OSError, ValueError) as exc:
            print(f"orbits: {group} skipped ({type(exc).__name__})")
            continue
        print(f"orbits: {group} {len(sats)}")
        for sat in sats:
            by_norad.setdefault(sat["norad"], sat)

    if not by_norad:
        print("orbits: nothing fetched; no file this run")
        return 0
    doc = {
        "schema": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "CelesTrak (celestrak.org), groups: " + ", ".join(GROUPS),
        "sats": sorted(by_norad.values(), key=lambda s: s["name"]),
    }
    out = Path(options.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
    print(f"orbits: wrote {len(by_norad)} satellites")
    return 0


if __name__ == "__main__":
    sys.exit(main())
