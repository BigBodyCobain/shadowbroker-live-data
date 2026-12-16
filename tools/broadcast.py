#!/usr/bin/env python3
"""Fetch the live TV and radio station lists once, for publishing.

The public map has no server of its own, so its TV and radio pickers read these files. They
hold lists only: names, places and the broadcasters' own public stream addresses. The streams
themselves play straight from the broadcaster in the viewer's browser.

TV: news channels from the iptv-org open database. Radio: the most listened-to stations of each
country from the Radio Browser community directory. One request per list per collector run.
Each TV feed is then tried once (playlist and the first 2 KB of video), so that channels that
play come first and those no browser may play are left out.

Writes, under --out:
  tv.json               {"countries": [...]}
  radio/countries.json  {"countries": [{"code", "name", "count"}]}
  radio/<CC>.json       {"country", "stations": [...]}
  radio/map.json        {"stations": [...]}  (the top stations that have coordinates)

The filtering matches backend/services/fetchers/broadcast.py in the ShadowBroker app.
Standard library only.
"""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CHANNELS_URL = "https://iptv-org.github.io/api/channels.json"
STREAMS_URL = "https://iptv-org.github.io/api/streams.json"
STATIONS_URL = "https://all.api.radio-browser.info/json/stations/search"
USER_AGENT = "ShadowBroker-public-collector/1 (+https://github.com/BigBodyCobain/shadowbroker-live-data)"
# Some broadcasters turn away anything that is not a browser; the check asks as one would.
BROWSER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0 Safari/537.36"
MAX_DOWNLOAD = 120 * 1024 * 1024

STATIONS_ASKED = 25_000
STATIONS_PER_COUNTRY = 60
STATIONS_ON_MAP = 1_500
STREAMS_PER_CHANNEL = 3
# Dynamic-DNS and throwaway hosts are mostly unofficial re-broadcasts.
DENY_HOSTS = (
    "duckdns.org", "ddns.net", "no-ip.org", "no-ip.biz", "hopto.org", "zapto.org", "protokolldns.xyz",
    # Redirector that hands out Pluto TV sessions minted for other people's IPs.
    "jmp2.uk",
)
QUALITY = {"2160p": 6, "1440p": 5, "1080p": 4, "720p": 3, "576p": 2, "480p": 1}
# iptv-org uses a few codes that are not ISO 3166-1 alpha-2.
COUNTRY_ALIASES = {"UK": "GB"}


# Addresses that carry somebody's key or a signed, expiring session are not ours to publish.
CREDENTIAL = re.compile(r"(?i)[?&;/][a-z0-9_.-]*(?:key|token|secret|passw(?:or)?d|pwd|signature|hmac|hdnea|hdnts|credential|auth|jwt)[a-z0-9_.-]*=|[?&;](?:sig|pass)=")


def public_https(url: object) -> str | None:
    """The address if it is a plain https one on a named public host, else None."""
    text = str(url or "").strip()
    if CREDENTIAL.search(text) or len(text) > 600 or any(c.isspace() or c in "\"'<>\\" for c in text):
        return None
    try:
        parts = urllib.parse.urlsplit(text)
        host = (parts.hostname or "").lower()
        if parts.scheme.lower() != "https" or parts.username or parts.password or "." not in host:
            return None
    except ValueError:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    if host.endswith((".local", ".internal", ".localhost", ".lan")):
        return None
    return None if any(host == d or host.endswith("." + d) for d in DENY_HOSTS) else text


def read(url: str, limit: int, part: bool = False) -> tuple[int, str, bytes, str]:
    """(status, allowed origin, start of the body, final address), as a browser page elsewhere sees it."""
    headers = {"User-Agent": BROWSER_AGENT, "Origin": "null", "Accept": "*/*"}
    if part:
        headers["Range"] = f"bytes=0-{limit - 1}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=8) as r:
            return r.status, r.headers.get("Access-Control-Allow-Origin") or "", r.read(limit), r.geturl()
    except urllib.error.HTTPError as exc:
        return exc.code, "", b"", url


def feed_verdict(url: str) -> str:
    """Would a browser play this feed? Reads the playlist, one variant and the first bytes of one segment.

    "yes"; "never" when it answers but a web page may not use it (no cross-origin permission,
    or parts over plain http); "unsure" for anything else: off air, or limited to a country."""
    try:
        for _ in range(3):
            status, origin, body, final = read(url, 400_000)
            if status != 200 or not body.lstrip(b"\xef\xbb\xbf \r\n").startswith(b"#EXTM3U"):
                return "unsure"
            if origin not in ("*", "null") or not final.lower().startswith("https://"):
                return "never"
            lines = [x.strip() for x in body.decode("utf-8", "replace").splitlines() if x.strip()]
            entry = next((x for x in lines if not x.startswith("#")), None)
            if not entry:
                return "unsure"
            url = urllib.parse.urljoin(final, entry)
            if not url.lower().startswith("https://"):
                return "never"
            if any(x.startswith("#EXTINF") for x in lines):
                status, origin, body, final = read(url, 2_000, part=True)
                if status not in (200, 206) or not body:
                    return "unsure"
                return "yes" if origin in ("*", "null") else "never"
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return "unsure"


def check_channels(countries: list[dict], verdict=feed_verdict, budget_s: float = 360) -> list[dict]:
    """Tries every feed once; drops those no browser can play and puts what works first."""
    feeds = list({s["url"] for c in countries for ch in c["channels"] for s in ch["streams"]})
    results: dict[str, str] = {}
    deadline = time.monotonic() + budget_s

    def run(url: str) -> None:
        results[url] = verdict(url) if time.monotonic() < deadline else "unsure"

    with ThreadPoolExecutor(max_workers=24) as pool:
        list(pool.map(run, feeds))
    out = []
    for country in countries:
        channels = []
        for ch in country["channels"]:
            kept = [s for s in ch["streams"] if results[s["url"]] != "never"]
            kept.sort(key=lambda s: results[s["url"]] != "yes")  # stable: quality order within each
            if kept:
                channels.append({**ch, "streams": kept, "works": results[kept[0]["url"]] == "yes"})
        if channels:
            channels.sort(key=lambda ch: not ch["works"])
            out.append({**country, "channels": channels, "channel_count": len(channels)})
    tally = {k: sum(v == k for v in results.values()) for k in ("yes", "unsure", "never")}
    print(f"broadcast: feeds that play {tally['yes']}, unsure {tally['unsure']}, never in a browser {tally['never']}")
    return sorted(out, key=lambda e: -e["channel_count"])


def text(value: object, limit: int) -> str | None:
    out = " ".join(str(value or "").split())[:limit]
    return out or None


def build_tv(channels: list, streams: list, centers: dict) -> list[dict]:
    news = {}
    for ch in channels:
        if isinstance(ch, dict) and "news" in (ch.get("categories") or []) and not ch.get("is_nsfw") and not ch.get("closed") and ch.get("id"):
            news[str(ch["id"])] = ch
    by_channel: dict[str, list[dict]] = {}
    for st in streams:
        if not isinstance(st, dict) or str(st.get("channel")) not in news:
            continue
        if st.get("user_agent") or st.get("referrer"):
            continue  # needs headers a browser cannot send
        url = public_https(st.get("url"))
        if not url:
            continue
        labels = [str(x) for x in (st.get("labels") or [])]
        by_channel.setdefault(str(st["channel"]), []).append({
            "url": url,
            "quality": text(st.get("quality"), 8),
            "geo_blocked": any("geo" in x.lower() for x in labels),
            "not_24_7": any("24/7" in x for x in labels),
        })
    countries: dict[str, dict] = {}
    for cid, found in by_channel.items():
        ch = news[cid]
        code = str(ch.get("country") or "").upper()
        code = COUNTRY_ALIASES.get(code, code)
        center = centers.get(code)
        if not center:
            continue
        found.sort(key=lambda s: (s["geo_blocked"], -QUALITY.get(s["quality"] or "", 0)))
        entry = countries.setdefault(code, {
            "id": f"tv-{code}", "country": code, "name": center["name"], "lat": center["lat"], "lng": center["lng"], "channels": [],
        })
        entry["channels"].append((len(found), {
            "id": cid[:80], "name": text(ch.get("name"), 80) or cid[:80], "network": text(ch.get("network"), 80),
            "website": public_https(ch.get("website")), "streams": found[:STREAMS_PER_CHANNEL],
        }))
    out = []
    for entry in countries.values():
        # Big broadcasters are carried by many relays: the count stands in for popularity.
        entry["channels"] = [c for _, c in sorted(entry["channels"], key=lambda x: (-x[0], x[1]["name"].lower()))]
        entry["channel_count"] = len(entry["channels"])
        out.append(entry)
    return sorted(out, key=lambda e: -e["channel_count"])


def build_radio(rows: list, centers: dict) -> tuple[dict[str, list[dict]], list[dict]]:
    """Stations per country and those for the map, both most listened-to first."""
    by_country: dict[str, list[dict]] = {}
    on_map: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("hls"):
            continue  # HLS radio needs the TV player; plain streams play anywhere
        sid = str(row.get("stationuuid") or "")[:40]
        code = str(row.get("countrycode") or "").upper()
        url = public_https(row.get("url_resolved")) or public_https(row.get("url"))
        if not sid or sid in seen or not url or code not in centers or urllib.parse.urlsplit(url).path.lower().endswith((".m3u8", ".m3u", ".pls")):
            continue
        seen.add(sid)
        try:
            lat, lng = float(row.get("geo_lat")), float(row.get("geo_long"))
            if not (-90 <= lat <= 90 and -180 <= lng <= 180) or (lat == 0 and lng == 0):
                raise ValueError
            lat, lng = round(lat, 4), round(lng, 4)
        except (TypeError, ValueError):
            lat = lng = None
        bitrate = row.get("bitrate")
        station = {
            "id": sid, "name": text(row.get("name"), 80) or "Radio station", "url": url, "lat": lat, "lng": lng, "country": code,
            "state": text(row.get("state"), 60), "codec": text(row.get("codec"), 12),
            "bitrate": bitrate if isinstance(bitrate, int) and 0 < bitrate < 10_000 else None, "hls": False,
            "tags": [t for t in (text(x, 30) for x in str(row.get("tags") or "").split(",")) if t][:3],
            "language": text(row.get("language"), 40), "favicon": public_https(row.get("favicon")), "homepage": public_https(row.get("homepage")),
        }
        listed = by_country.setdefault(code, [])
        if len(listed) < STATIONS_PER_COUNTRY:
            listed.append(station)
        if lat is not None and len(on_map) < STATIONS_ON_MAP:
            on_map.append(station)
    return by_country, on_map


def get_json(url: str, timeout: int) -> list:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(MAX_DOWNLOAD + 1)
    if len(body) > MAX_DOWNLOAD:
        raise ValueError("too large")
    data = json.loads(body)
    if not isinstance(data, list):
        raise ValueError("not a list")
    return data


def write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, help="folder to write")
    out = Path(parser.parse_args(argv).out)
    centers = json.loads((Path(__file__).parent / "country_centers.json").read_text(encoding="utf-8"))["countries"]

    # A list that fails is left out of this run; the other is still published.
    try:
        tv = build_tv(get_json(CHANNELS_URL, 90), get_json(STREAMS_URL, 90), centers)
        tv = check_channels(tv)
        if tv:
            write(out / "tv.json", {"countries": tv})
        print(f"broadcast: {sum(c['channel_count'] for c in tv)} TV channels in {len(tv)} countries")
    except (OSError, ValueError) as exc:
        print(f"broadcast: TV skipped ({type(exc).__name__})")
    try:
        query = urllib.parse.urlencode({"hidebroken": "true", "is_https": "true", "order": "clickcount", "reverse": "true", "limit": STATIONS_ASKED})
        by_country, on_map = build_radio(get_json(f"{STATIONS_URL}?{query}", 180), centers)
        if by_country:
            for code, stations in by_country.items():
                write(out / "radio" / f"{code}.json", {"country": code, "stations": stations})
            names = [{"code": c, "name": centers[c]["name"], "count": len(s)} for c, s in by_country.items()]
            write(out / "radio" / "countries.json", {"countries": sorted(names, key=lambda e: e["name"].lower())})
            write(out / "radio" / "map.json", {"stations": on_map})
        print(f"broadcast: {sum(map(len, by_country.values()))} radio stations in {len(by_country)} countries, {len(on_map)} on the map")
    except (OSError, ValueError) as exc:
        print(f"broadcast: radio skipped ({type(exc).__name__})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
