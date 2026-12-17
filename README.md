# tvbox-live-simple

Multi-source TVBox live playlist for MiTV-ASTP0 (Xiaomi TV, Android 9).

## Files
- `live_simple.m3u` - 122 channels / 325 lines. Same-name channels have multiple lines that TVBox shows
  as "线路1/2/3..." with automatic failover. **All 67 CCTV lines are verified 1080p+ (tagged `· FHD`/`· 4K`)**.
- `live_result.m3u` - backup pool (1683 unique lines; includes 79 verified-1080p CCTV lines, refreshed daily).
- `check_channels.py` - daily guardian: refresh pool -> probe -> drop bad sources -> swap/add lines; enforces
  CCTV 1080p+ floor (quality>=90) and quality-priority sorting.
- `CHECK_REPORT.md` / `REBUILD_REPORT.md` / `MULTISOURCE_REPORT.md` / `台标核对报告-2026-12-13.md` - reports.
- `验证报告.md` - manual logo/content verification report (2026-11-21).

## TVBox config address (live source)
`https://gh-proxy.com/https://raw.githubusercontent.com/NotYoungLang/tvbox-live-simple/main/live_simple.m3u?v=3`

(raw.githubusercontent.com direct times out on this TV; gh-proxy prefix required. Bump `?v=` to bypass CDN cache.)

## Design (per user requirements)
1. **All channels: quality priority 4K > 1080p > other.** Line order and group-title tags (`· 4K` / `· FHD`).
   4K verified: 湖南卫视 (mgtv 4K 超高清), 欢笑剧场, 苏州4k.
2. **CCTV must be 1080p+** (2026-12-17): all 67 CCTV lines are ffmpeg-verified 1920x1080 or better.
   Low-quality CCTV lines are replaced or kept-never-downgraded; `check_channels.py` enforces floor quality>=90.
3. **CCTV + provincial satellite channels: >=3 lines each** (普通频道 >=2). 51/53 core channels meet this:
   - CCTV-14 少儿: 2 lines (only 2 public 1080p sources exist)
   - 海南卫视: 2 lines (no stable 3rd public source)
4. **Correctness / no ads** - bad-source domain blacklist removes known ad/relay/stale/test-card sources:
   `264788`, `cztv`, `kwimgs`, IPv6 `[2409:`, `129.226.107.225`, `hualigs.cn`, `navchina.cf`,
   `zby.130519.xyz`, `112.27.5.218` (wrong channel), `cctv4k` (mislabeled), `event.pull.hebtv.com` (TVU test card).
   (Source of truth: `验证报告.md` + `台标核对报告-2026-12-13.md` frame-by-frame logo checks.)
   Note: normal channels DO insert shopping ads at certain times ("时段轮播") - unavoidable and not a
   bad source; what is removed are sources that are inherently ads / wrong channel / dead.
5. **Daily check** - GitHub Actions runs twice daily at 08:00 and 20:00 Beijing (UTC 00:00/12:00), cron `0 0,12 * * *`.

## Upstream sources (active, for reference / direct link)
These are actively maintained by others; you may add them as a second live source in TVBox:
- **iptv-org/iptv** (146k, daily) `https://raw.githubusercontent.com/iptv-org/iptv/master/streams/cn.m3u`
  (via gh-proxy; has CCTV-4K/8K but many streams are geo/CDN restricted from CN).
- **fanmingming/live** (29k, daily) `https://raw.githubusercontent.com/fanmingming/live/main/tv/m3u/itv.m3u`
  (China Mobile IPTV multicast; IPv6 variant unusable on this no-IPv6 network).
- **Guovin/iptv-api** (26k) gd branch - our primary backup pool source.
Notes on direct-linking: TVBox accepts ONE live URL per config slot, so this repo stays self-maintained as the
primary; the above are listed as alternative/backup subscriptions. imDazui/Tvlist (30k) is stale since
2025-11 and its 4K streams are all dead - not recommended.

## Auto check (daily guardian, enabled)
`check_channels.py` each run:
1. Refresh backup pool from Guovin gd branch (3 retries).
2. Drop lines matching the bad-source blacklist; probe the rest (2-stage parallel, short timeout).
3. Per channel: keep passing lines; replace dead ones; if CCTV/卫星 <3 (normal <2), add quality-sorted backups.
   **CCTV lines below 1080p (quality<90) are treated as needing replacement** (candidates filtered to FHD/4K).
   Never delete a channel; a failed probe on a non-blacklisted line is kept (guards against US-probe false negatives).
4. Write CHECK_REPORT.md with every change.

Set `AUTO_REPAIR=0` for monitor-only. Manual trigger: Actions -> "Auto check live channels" -> Run workflow.

## Maintenance log
- 2026-11-21: 198 -> 188 channels (ad/placeholder removal + logo checks).
- 2026-12-12: 141 channels (47 dead removed, 11 core CCTV rescued); multi-source build 381 lines.
- 2026-12-13: bad-source blacklist removes 59 ad/relay/dead lines -> 122 channels / 322 lines;
  CCTV+卫星 >=3 lines; weekly check cadence; active upstream sources documented.
- 2026-12-13 (logo check): frame-grabbed all 191 core lines, 84 frames captured; found & fixed 2 logo
  mismatches (CCTV-4 -> CCTV-4K; 西藏卫视 -> 四川卫视 relay). Final 321 lines. See 台标核对报告.
- 2026-12-17: quality upgrade (ffmpeg resolution measurement). All 67 CCTV lines rebuilt as verified 1080p+
  (from best-fan 1190★ daily source + others); removed 720p/test-card/mislabeled CCTV lines; 湖南卫视 4K
  tagged & promoted; overall 122 channels / 325 lines. Only CCTV-14 (2) and 海南卫视 (2) below 3 lines.
  See 画质升级报告-2026-12-17.md.
