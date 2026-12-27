#!/usr/bin/env python3
"""Bounded ZTF difference-image screening for moving-source candidates.

This is a research triage tool, not an operational planetary-defence system.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import numpy as np
import pandas as pd
import requests
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
from scipy.ndimage import maximum_filter

BASE = "https://irsa.ipac.caltech.edu/ibe/search/ztf/products/sci"
DATA_BASE = "https://irsa.ipac.caltech.edu/ibe/data/ztf/products/sci"
USER_AGENT = "NEOWatch-research-prototype/0.1 (public archival data)"
TIMEOUT = (15, 90)
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": USER_AGENT})


@dataclass
class Detection:
    ra: float
    dec: float
    jd: float
    snr: float
    flux_proxy: float
    image: str
    field: str
    ccd: str
    qid: str
    filtercode: str


def env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(low, min(high, value))


def make_tiles(day_number: int, count: int) -> list[tuple[float, float]]:
    """Rotate a coarse deterministic grid; this is sampling, not full-sky coverage."""
    ras = list(range(0, 360, 30))
    decs = [-20, 0, 20, 40, 60, 75]
    grid = [(float(ra), float(dec)) for dec in decs for ra in ras]
    start = (day_number * count) % len(grid)
    return [grid[(start + i) % len(grid)] for i in range(count)]


def query_images(ra: float, dec: float, min_jd: float) -> pd.DataFrame:
    params = {
        "POS": f"{ra:.3f},{dec:.3f}",
        "SIZE": "1.5",
        "WHERE": f"obsjd > {min_jd:.5f}",
        "CT": "csv",
    }
    response = SESSION.get(BASE, params=params, timeout=TIMEOUT)
    response.raise_for_status()
    text = response.text.strip()
    if not text or text.startswith("<"):
        return pd.DataFrame()
    # IRSA CSV responses can include comment/metadata lines; let pandas
    # skip those, but retain the full archive metadata schema.
    try:
        frame = pd.read_csv(io.StringIO(text), comment="#", skipinitialspace=True)
    except Exception as exc:
        raise RuntimeError(f"Could not parse IRSA CSV response: {exc}; body={text[:300]!r}") from exc
    if frame.empty:
        return frame
    frame.columns = [str(c).strip().lower() for c in frame.columns]
    required = {"filefracday", "paddedfield", "filtercode", "paddedccdid", "qid", "obsjd"}
    if not required.issubset(frame.columns):
        raise RuntimeError(f"IRSA response missing required columns {sorted(required - set(frame.columns))}; received {list(frame.columns)}")
    frame["obsjd"] = pd.to_numeric(frame["obsjd"], errors="coerce")
    frame = frame.dropna(subset=["obsjd"]).sort_values("obsjd", ascending=False)
    return frame


def difference_image_url(row: pd.Series) -> str:
    frac = str(row["filefracday"]).split(".")[0]
    field = str(row["paddedfield"]).zfill(6)
    filt = str(row["filtercode"])
    ccd = str(row["paddedccdid"]).zfill(2)
    qid = str(row["qid"]).replace(".0", "")
    if len(frac) < 14:
        raise ValueError(f"Unexpected filefracday: {frac}")
    year, monthday, fracday = frac[:4], frac[4:8], frac[8:14]
    filename = f"ztf_{frac}_{field}_{filt}_c{ccd}_o_q{qid}_scimrefdiffimg.fits.fz"
    return f"{DATA_BASE}/{year}/{monthday}/{fracday}/{filename}"


def image_detections(url: str, row: pd.Series) -> list[Detection]:
    response = SESSION.get(url, timeout=TIMEOUT)
    if response.status_code == 404:
        return []
    response.raise_for_status()
    found: list[Detection] = []
    with fits.open(io.BytesIO(response.content), memmap=False) as hdul:
        hdu = next((h for h in hdul if getattr(h, "data", None) is not None and np.ndim(h.data) == 2), None)
        if hdu is None:
            return found
        data = np.asarray(hdu.data, dtype=np.float32)
        header = hdu.header
        wcs = WCS(header).celestial
        if not wcs.has_celestial:
            return found

        finite = np.isfinite(data)
        if finite.sum() < 1000:
            return found
        sample = data[finite]
        median = float(np.median(sample))
        mad = float(np.median(np.abs(sample - median)))
        sigma = max(1.4826 * mad, float(np.std(sample)) * 0.25, 1e-6)
        residual = np.where(finite, data - median, -np.inf)
        # Both signs are retained: moving sources can leave positive/negative residuals.
        for sign in (1.0, -1.0):
            signal = residual * sign
            peaks = (signal == maximum_filter(signal, size=5)) & (signal > 7.5 * sigma)
            yy, xx = np.where(peaks)
            if len(xx) == 0:
                continue
            strengths = signal[yy, xx] / sigma
            order = np.argsort(strengths)[::-1][:80]
            for idx in order:
                x, y = int(xx[idx]), int(yy[idx])
                if x < 8 or y < 8 or x >= data.shape[1] - 8 or y >= data.shape[0] - 8:
                    continue
                try:
                    sky = wcs.pixel_to_world(x, y)
                    ra_deg = float(sky.ra.deg) % 360.0
                    dec_deg = float(sky.dec.deg)
                except Exception:
                    continue
                found.append(Detection(
                    ra=ra_deg, dec=dec_deg, jd=float(row["obsjd"]),
                    snr=float(strengths[idx]), flux_proxy=float(data[y, x]),
                    image=url, field=str(row["paddedfield"]),
                    ccd=str(row["paddedccdid"]), qid=str(row["qid"]),
                    filtercode=str(row["filtercode"]),
                ))
    return found


def angular_separation_arcsec(a: Detection, b: Detection) -> float:
    ra1, dec1, ra2, dec2 = map(math.radians, (a.ra, a.dec, b.ra, b.dec))
    dra = (ra2 - ra1 + math.pi) % (2 * math.pi) - math.pi
    cosang = (math.sin(dec1) * math.sin(dec2)
              + math.cos(dec1) * math.cos(dec2) * math.cos(dra))
    return math.degrees(math.acos(max(-1.0, min(1.0, cosang)))) * 3600.0


def pair_candidates(detections: list[Detection]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    by_key: dict[tuple[str, str, str, str], list[Detection]] = {}
    for d in detections:
        by_key.setdefault((d.field, d.ccd, d.qid, d.filtercode), []).append(d)

    for key, group in by_key.items():
        group.sort(key=lambda d: d.jd)
        for i, first in enumerate(group):
            for second in group[i + 1:]:
                dt_minutes = (second.jd - first.jd) * 1440.0
                if dt_minutes < 2 or dt_minutes > 48 * 60:
                    continue
                sep = angular_separation_arcsec(first, second)
                # Conservative broad motion window; not an orbit fit.
                if 1.5 <= sep <= 900.0:
                    rate = sep / (dt_minutes / 60.0)
                    candidates.append({
                        "classification": "unverified_moving_residual_pair",
                        "status": "requires_image_review_and_MPC_crossmatch",
                        "field_ccd_qid_filter": list(key),
                        "first": asdict(first),
                        "second": asdict(second),
                        "separation_arcsec": round(sep, 3),
                        "elapsed_minutes": round(dt_minutes, 2),
                        "apparent_rate_arcsec_per_hour": round(rate, 3),
                        "warning": "Not a confirmed asteroid; artifacts, known objects and variables remain possible.",
                    })
    # Keep report bounded and avoid repeated near-identical pairings.
    candidates.sort(key=lambda c: (c["first"]["jd"], -min(c["first"]["snr"], c["second"]["snr"])), reverse=True)
    return candidates[:200]


def main() -> int:
    now = datetime.now(timezone.utc)
    # A new deterministic sky segment is selected every six-hour slot.
    slot_number = int(now.timestamp() // (6 * 60 * 60))
    tiles_per_run = env_int("NEOWATCH_TILES_PER_RUN", 8, 1, 24)
    images_per_tile = env_int("NEOWATCH_IMAGES_PER_TILE", 4, 1, 8)
    # Public ZTF releases lag observations; a six-month window can be entirely
    # proprietary and therefore legitimately return no public images.
    lookback_days = env_int("NEOWATCH_LOOKBACK_DAYS", 1200, 30, 2500)
    min_jd = float(Time(now).jd) - lookback_days

    tiles = make_tiles(slot_number, tiles_per_run)
    detections: list[Detection] = []
    exposures_seen = 0
    images_downloaded = 0
    errors: list[str] = []
    tile_results: list[dict[str, Any]] = []

    for tile_index, (ra, dec) in enumerate(tiles, start=1):
        try:
            rows = query_images(ra, dec, min_jd)
            tile_results.append({"ra_deg": ra, "dec_deg": dec, "metadata_rows": int(len(rows))})
            if rows.empty:
                continue
            # Bound traffic; prioritize temporally distinct observations.
            selected = rows.drop_duplicates(subset=["filefracday", "paddedfield", "paddedccdid", "qid"]).head(images_per_tile)
            exposures_seen += len(selected)
            for _, row in selected.iterrows():
                try:
                    url = difference_image_url(row)
                    new_detections = image_detections(url, row)
                    images_downloaded += 1
                    detections.extend(new_detections)
                except requests.HTTPError as exc:
                    if getattr(exc.response, "status_code", None) not in (404, 403):
                        errors.append(f"image {url}: {exc}")
                except Exception as exc:
                    errors.append(f"image processing: {type(exc).__name__}: {exc}")
                time.sleep(0.15)
        except Exception as exc:
            errors.append(f"tile {ra:.1f},{dec:.1f}: {type(exc).__name__}: {exc}")
        time.sleep(0.2)

    candidates = pair_candidates(detections)
    report = {
        "generated_utc": now.isoformat(),
        "scanner_version": "0.1.0",
        "source": "NASA/IPAC IRSA public ZTF difference-image archive",
        "coverage": {
            "tiles_this_run": [{"ra_deg": ra, "dec_deg": dec} for ra, dec in tiles],
            "lookback_days": lookback_days,
            "note": "Rotating sparse sample only; not full-sky or continuous real-time surveillance.",
        },
        "tile_query_results": tile_results,
        "statistics": {
            "image_metadata_rows_returned": int(sum(x["metadata_rows"] for x in tile_results)),
            "image_metadata_rows_selected": exposures_seen,
            "images_downloaded_and_processed": images_downloaded,
            "residual_detections": len(detections),
            "moving_pair_candidates": len(candidates),
            "processing_errors": len(errors),
        },
        "candidates": candidates,
        "errors": errors[:50],
        "diagnostic": (
            "No public image metadata returned. Check the per-tile counts, archive availability, "
            "and IRSA response before interpreting zero detections."
            if not exposures_seen else None
        ),
        "scientific_caveat": (
            "Candidates are unverified residual pairs, not confirmed uncatalogued asteroids. "
            "They require independent astrometric review, image inspection and MPC/NEOCP cross-match. "
            "This report is not an impact warning."
        ),
    }

    output = Path(os.getenv("NEOWATCH_OUTPUT", "neo-watch/reports/latest.json"))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report["statistics"], indent=2))
    print(f"Report written to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
