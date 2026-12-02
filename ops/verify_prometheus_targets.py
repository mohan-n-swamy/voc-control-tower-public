#!/usr/bin/env python3
"""Fail-closed verification of required Prometheus scrape targets."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import yaml


def _required_targets(config_path: str) -> set[tuple[str, str]]:
    with Path(config_path).open(encoding="utf-8") as stream:
        config = yaml.safe_load(stream)
    if not isinstance(config, dict) or not isinstance(config.get("scrape_configs"), list):
        raise ValueError("Prometheus config has no scrape_configs list")

    required: set[tuple[str, str]] = set()
    for scrape in config["scrape_configs"]:
        if not isinstance(scrape, dict) or not isinstance(scrape.get("job_name"), str):
            raise ValueError("Prometheus scrape config has no job_name")
        static_configs = scrape.get("static_configs", [])
        if not isinstance(static_configs, list):
            raise ValueError(f"job {scrape['job_name']} has malformed static_configs")
        for static in static_configs:
            if not isinstance(static, dict) or not isinstance(static.get("targets"), list):
                raise ValueError(f"job {scrape['job_name']} has malformed targets")
            for address in static["targets"]:
                if not isinstance(address, str) or not address:
                    raise ValueError(f"job {scrape['job_name']} has invalid target")
                required.add((scrape["job_name"], address))
    if not required:
        raise ValueError("Prometheus config has no required static targets")
    return required


def _active_targets(api_url: str) -> dict[tuple[str, str], str]:
    endpoint = f"{api_url.rstrip('/')}/api/v1/targets?state=active"
    with urllib.request.urlopen(endpoint, timeout=5) as response:  # noqa: S310
        payload = json.loads(response.read())
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise ValueError("Prometheus targets API did not return success")
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("activeTargets"), list):
        raise ValueError("Prometheus targets API has malformed activeTargets")

    active: dict[tuple[str, str], str] = {}
    for target in data["activeTargets"]:
        if not isinstance(target, dict):
            raise ValueError("Prometheus targets API contains malformed target")
        labels = target.get("labels")
        discovered = target.get("discoveredLabels")
        if not isinstance(labels, dict) or not isinstance(discovered, dict):
            raise ValueError("Prometheus target lacks labels")
        job = labels.get("job")
        address = discovered.get("__address__")
        if not isinstance(address, str) or not address:
            scrape_url = target.get("scrapeUrl")
            if not isinstance(scrape_url, str):
                raise ValueError("Prometheus target lacks deterministic address")
            address = urlsplit(scrape_url).netloc
        health = target.get("health")
        if not isinstance(job, str) or not job or health not in {"up", "down", "unknown"}:
            raise ValueError("Prometheus target has invalid job or health")
        key = (job, address)
        if key in active:
            raise ValueError(f"Prometheus targets API has duplicate target {job}/{address}")
        active[key] = health
    return active


def verify(config_path: str, api_url: str) -> tuple[list[str], list[str]]:
    """Return (up_required_targets, down_or_missing_required_targets)."""
    required = _required_targets(config_path)
    active = _active_targets(api_url)
    up = sorted(f"{job}/{address}" for job, address in required if active.get((job, address)) == "up")
    failed = sorted(
        f"{job}/{address} ({active.get((job, address), 'missing')})"
        for job, address in required
        if active.get((job, address)) != "up"
    )
    return up, failed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="ops/prometheus.yml")
    parser.add_argument("--api-url", default="http://localhost:9090")
    args = parser.parse_args()
    try:
        up, failed = verify(args.config, args.api_url)
    except Exception as exc:
        print(f"Prometheus target verification malformed: {exc}", file=sys.stderr)
        return 1
    print(f"Prometheus required targets: {len(up) + len(failed)}; up: {len(up)}; failed: {len(failed)}")
    if failed:
        print("Prometheus targets down or missing: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
