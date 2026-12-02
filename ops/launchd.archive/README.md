# Legacy launchd Scheduler (Reference Only)

This folder contains the original macOS launchd `.plist` files used for local Mac development.

**Status:** Reference only. Not deployed to production.

**Production Scheduler:** All prod cron jobs run via systemd on the VPS. See `ops/systemd/` and `docs/OPERATIONS.md`.

**Local Dev:** If you need to run workers locally on Mac:
1. Load a plist: `launchctl load in.NorthstarOps.voc-ct.JOBNAME.plist`
2. Unload: `launchctl unload in.NorthstarOps.voc-ct.JOBNAME.plist`
3. Check logs: `log stream --predicate 'process == "python"'`

Keep this folder for historical reference. All edits should target `ops/systemd/`.
