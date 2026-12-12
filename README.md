# tvbox-live-simple

Multi-source TVBox live playlist for MiTV-ASTP0 (Xiaomi TV, Android 9).

## Files
- `live_simple.m3u` - 141 channels / 381 lines (avg 2.7 lines per channel). Same-name channels have multiple
  lines that TVBox shows as "线路1/2/3..." with automatic failover. Quality tags (`· 4K` / `· FHD`) in group-title.
- `live_result.m3u` - backup pool (1551 unique lines from Guovin latest + fanmingming + imDazui).
- `make_live_simple.py` - original single-source generator (legacy).
- `check_channels.py` - multi-source guardian: refresh pool -> probe -> swap/add lines -> keep >=2 per channel.
- `CHECK_REPORT.md` / `MULTISOURCE_REPORT.md` - latest reports.
- `验证报告.md` - manual logo verification report (2026-11-21).

## TVBox config address (live source)
`https://gh-proxy.com/https://raw.githubusercontent.com/NotYoungLang/tvbox-live-simple/main/live_simple.m3u?v=3`

(raw.githubusercontent.com direct times out on this TV; gh-proxy prefix required. Bump the `?v=` query to bypass CDN cache.)

## Multi-source design
Per requirement: **every channel keeps >=2 working lines, preferring 4K/FHD**.
- Line priority: 4K/2160p > FHD/1080p > 50FPS > standard; domestic stable hosts get a bonus.
- Same-host dedup so the multiple lines come from different providers (real redundancy).
- 101/141 channels have >=2 lines; the remaining 40 are district-level local channels with no equivalents
  in any upstream source (kept with their single line rather than removed).

## Auto check (multi-source guardian, enabled)
GitHub Actions runs `check_channels.py` daily at 00:00 and 12:00 UTC (08:00 / 20:00 Beijing). Each run:
1. Refresh backup pool from upstream Guovin gd branch (3 retries).
2. Probe all active lines concurrently (2-stage parallel, short timeout).
3. For each channel: keep lines that pass; for dead lines, swap in a working backup; if <2 lines, add more
   from same-channel backups. **Never delete a channel** — if a line can't be replaced it is kept (protects
   against US-probe false negatives on China-only lines).
4. Write CHECK_REPORT.md with every change (swap/add).

Set `AUTO_REPAIR=0` for monitor-only. Manual trigger: Actions -> "Auto check live channels" -> Run workflow.

## Maintenance log
- 2026-11-21: initial 198 channels -> 188 after ad/placeholder removal and logo checks.
- 2026-12-12 (morning): full China-network re-verification; 47 dead removed, 11 core CCTV rescued; 141 channels.
- 2026-12-12 (this update): multi-source build — 381 lines from 4 high-star sources (Guovin 26k, fanmingming 29k,
  imDazui 30k), 101 channels with >=2 lines, 4K/FHD prioritized; check_channels.py upgraded to two-stage
  concurrent multi-source guardian.
