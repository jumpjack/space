# NEO Watch

A scheduled, open-data image-screening prototype for moving-source candidates in public ZTF difference images.

## What it does

- Runs on GitHub Actions on a daily schedule (and manually via **Actions → NEO Watch → Run workflow**).
- Rotates through a deterministic set of sky tiles, querying the public NASA/IPAC IRSA ZTF image API.
- Retrieves a small, bounded sample of public ZTF science difference images.
- Detects statistically significant positive/negative residuals in FITS images.
- Looks for plausible motion between exposures of the same field/CCD/quadrant.
- Publishes a JSON report and a small static dashboard.

## Important scientific limits

This is **candidate triage**, not an asteroid discovery or impact-warning system.

- It does not continuously observe the sky and does not cover the whole sky in one run. Tiles rotate over successive daily runs; weather, survey footprint, daylight, and public-data release delays limit coverage.
- ZTF's public archive is not a real-time feed. The scanner only sees images that IRSA has made publicly accessible.
- A residual in a difference image can be an artifact, cosmic ray, variable star, subtraction defect, or known solar-system object.
- Candidate pairs are not yet orbit determinations and are **not automatically confirmed as uncatalogued objects**. They require independent image review, astrometric validation, and cross-checking with MPC/NEOCP and other ephemeris services before any scientific claim.
- The prototype intentionally reports evidence and provenance rather than assigning a collision probability.

## Data source

NASA/IPAC Infrared Science Archive (IRSA), Zwicky Transient Facility (ZTF) public image products:
https://irsa.ipac.caltech.edu/docs/program_interface/ztf_api.html

The script uses the documented ZTF IBE search interface and difference-image product naming convention. It respects a bounded query/download budget per run.

## Deployment

The workflow is `.github/workflows/neo-watch.yml`. It runs daily at 06:17 UTC and can also be started manually.

The workflow commits `neo-watch/reports/latest.json` back to the default branch. The dashboard is available through GitHub Pages at:

https://jumpjack.github.io/space/neo-watch/

If GitHub Pages is not enabled for this repository, the JSON report remains available directly in the repository.

## Local run

Python 3.11+:

```bash
python -m pip install -r neo-watch/requirements.txt
python neo-watch/neo_watch.py
```

Optional environment variables:

- `NEOWATCH_TILES_PER_RUN` (default 12; max 24)
- `NEOWATCH_IMAGES_PER_TILE` (default 4; max 8)
- `NEOWATCH_LOOKBACK_DAYS` (default 180; max 365)
- `NEOWATCH_OUTPUT` (default `neo-watch/reports/latest.json`)

## Interpreting a report

A report with zero candidates does not prove that no uncatalogued objects exist. It means this limited sample did not produce a pair of residual detections that passed the prototype's conservative motion filter.

A report with candidates is a request for follow-up, not an alert of danger.
