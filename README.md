# ShadowBroker public data

This repository runs the collector for the [ShadowBroker](https://github.com/BigBodyCobain/Shadowbroker)
public map and publishes its data files to this repository's GitHub Pages site.
The map itself is at https://shadowbroker.dev/map/.

## How it works

`.github/workflows/collect.yml` starts a GitHub-hosted runner, checks out
ShadowBroker, and runs its public engine and bridge (`viewer/engine`,
`viewer/bridge`) on the runner's loopback. Every few minutes the bridge's
output folder is published as the Pages site. When a run nears GitHub's time
limit it starts the next one, after first committing `restart-marker.txt`.
Pages stops serving new files after a few hours of deploys from the same
commit, so each run gets a commit of its own. A run whose commit was already
used, such as a timer run that waited in the queue, makes a new commit and
starts again on it (`tools/check_commit.py`).

- Nothing listens for outside connections. The runner is discarded after
  each run.
- Only the files named in the bridge's `manifest.json` are published. The
  bridge decides what is public from ShadowBroker's `viewer/public-layers.json`
  and refuses to write a file that contains any of the feed keys.
- The collector's own log is never printed.
- Once per run it also fetches the amateur and cubesat satellite orbits from
  CelesTrak (`tools/orbits.py`) and publishes them as `orbits/amateur.json`.
  ShadowBroker installs and the map read that file and compute positions
  themselves, so they never need to ask CelesTrak or TinyGS directly.
- Once per run it also fetches two lists for the map's TV and radio pickers
  (`tools/broadcast.py`) and publishes them under `broadcast/`: news channels
  from [iptv-org](https://github.com/iptv-org/iptv) and stations from
  [Radio Browser](https://www.radio-browser.info). Streams play straight from
  the broadcaster in the viewer's browser. Country centre points
  (`tools/country_centers.json`) are from
  [mledoze/countries](https://github.com/mledoze/countries) (ODbL).
- The workflow only runs on a timer or when the owner starts it. It does not
  run for pull requests.

## Settings

Repository secrets (data-feed keys, all optional; a missing one only empties
its layers): `OPENSKY_CLIENT_ID`, `OPENSKY_CLIENT_SECRET`, `AIS_API_KEY`,
`FIRMS_MAP_KEY`, `GFW_API_TOKEN`. Optional extras: `OPENAQ_API_KEY` (air quality),
`ALERTS_IN_UA_TOKEN` (Ukraine air-raid alerts), `LTA_ACCOUNT_KEY` (Singapore
traffic cameras), `AISHUB_USERNAME` (backup ship source).

Repository variables (optional): `PUBLISH_EVERY_S` (seconds between
publishes, default 180) and `SOURCE_REF` (ShadowBroker branch, tag or commit
to run, default `main`).

After changing the number of publish slots or the workflow template, run
`python tools/make_workflow.py` and commit the result. Run the tests with
`python -m unittest discover tests`.

Everything published here is public by design.
