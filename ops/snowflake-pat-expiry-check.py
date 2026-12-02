#!/usr/bin/env python3
"""Fail (exit 1) when the shared Snowflake PAT is within WARN_DAYS of expiry.

The PAT is a JWT; its `exp` claim is read locally, no Snowflake call needed.
It checks every VPS app .env that carries SNOWFLAKE_PAT, because the four apps
share one account and one token (see CLAUDE.md "Snowflake — warehouse + shared
account"). The first PAT expired 2026-09-24 10:36 IST with no warning and
stopped every sync on all four apps. A non-zero exit fires
OnFailure=voc-ct-alert@%n.service, which emails the last 30 journal lines.

WARN_DAYS defaults to 7; override with the env var for a test run.
"""
import base64, datetime as dt, glob, json, os, sys

WARN_DAYS = int(os.environ.get("WARN_DAYS", "7"))
ENV_GLOB = os.environ.get("ENV_GLOB", "/opt/*/.env")


def pat_from(path):
    for line in open(path, encoding="utf-8"):
        if line.startswith("SNOWFLAKE_PAT="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def expiry(pat):
    seg = pat.split(".")[1]
    seg += "=" * (-len(seg) % 4)
    return dt.datetime.fromtimestamp(json.loads(base64.urlsafe_b64decode(seg))["exp"], dt.timezone.utc)


def main():
    now = dt.datetime.now(dt.timezone.utc)
    bad, seen = [], 0
    for path in sorted(glob.glob(ENV_GLOB)):
        pat = pat_from(path)
        if pat is None:
            continue
        seen += 1
        try:
            exp = expiry(pat)
        except Exception as exc:  # unreadable token is as bad as an expiring one
            bad.append(f"{path}: cannot read PAT expiry ({exc})")
            continue
        days = (exp - now).total_seconds() / 86400
        print(f"{path}: expires {exp:%Y-%m-%d %H:%M} UTC, {days:.1f} days left")
        if days < WARN_DAYS:
            bad.append(f"{path}: Snowflake PAT expires {exp:%Y-%m-%d %H:%M} UTC ({days:.1f} days)")
    if seen == 0:
        bad.append(f"no SNOWFLAKE_PAT found under {ENV_GLOB}")
    for b in bad:
        print("ACTION NEEDED:", b)
    if bad:
        print("Renew: Snowsight > profile > Programmatic access tokens; store in LastPass "
              "secret/snowflake-pat; update all /opt/*/.env; recreate voc-ct containers.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
