# -*- coding: utf-8 -*-
"""GitHub Actions job: auto-repair dead live channels from an up-to-date backup pool.

Design (restored auto-swap 2026-12-12 per user requirement):
  1. Refresh backup pool from upstream Guovin/iptv-api gd branch (latest lines).
  2. Probe every line of live_simple.m3u (3 retries to cut false negatives).
  3. If a line fails, swap in a working backup line of the SAME channel name.
  4. If no working backup exists, KEEP the original line (never delete channels).
  5. Write CHECK_REPORT.md; only rewrite the m3u if something actually changed.

Note: Actions runs in the US, so China-only lines may false-negative. Mitigations:
3-retry probing + only swap to a line that PASSED probing + never delete.
Line changes are recorded in the report for review. Set AUTO_REPAIR=0 to
disable swapping (monitor only).
"""
import os
import re
import urllib.request
import ssl
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
ACTIVE = os.path.join(BASE, "live_simple.m3u")
SOURCE = os.path.join(BASE, "live_result.m3u")
REPORT = os.path.join(BASE, "CHECK_REPORT.md")
AUTO_REPAIR = os.environ.get("AUTO_REPAIR", "1") != "0"

UPSTREAM_URL = "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/result.m3u"
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


def parse_text(text):
    lines = text.splitlines()
    out = []
    for i, l in enumerate(lines):
        if l.startswith("#EXTINF"):
            m = re.search(r'group-title="([^"]*)"', l)
            grp = m.group(1) if m else ""
            name = l.rsplit(",", 1)[-1].strip()
            url = lines[i + 1] if i + 1 < len(lines) and not lines[i + 1].startswith("#") else ""
            out.append({"ext": l, "name": name, "group": grp, "url": url.strip()})
    return out


def parse(path):
    return parse_text(open(path, encoding="utf-8").read())


def probe_once(url, timeout=8):
    if not url.startswith("http"):
        return False
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}, method="GET")
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            head = r.read(4096).decode("utf-8", "ignore")
            return "#EXTM3U" in head[:64] or "#EXTINF" in head
    except Exception:
        return False


def probe(url, timeout=8, retries=3):
    for _ in range(retries):
        if probe_once(url, timeout):
            return True
    return False


def refresh_pool():
    """Fetch the latest upstream full source, merge into local pool. Returns (pool, note)."""
    local = parse(SOURCE)
    merged = {c["url"]: c for c in local if c["url"]}
    note = "上游刷新失败（用现有备源池）"
    upstream_text = ""
    for attempt in range(3):
        try:
            req = urllib.request.Request(UPSTREAM_URL, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
                upstream_text = r.read().decode("utf-8", "ignore")
            if len(upstream_text) > 100000:   # sanity: full source ~396KB
                break
        except Exception:
            upstream_text = ""
    if not upstream_text:
        raise TimeoutError("upstream unreachable after 3 attempts")
    try:
        up = parse_text(upstream_text)
        added = 0
        for c in up:
            if c["url"] and c["url"] not in merged:
                merged[c["url"]] = c
                added += 1
        # persist refreshed pool
        if added:
            header = upstream_text.splitlines()[0] if upstream_text.splitlines() else "#EXTM3U"
            out = [header]
            for c in merged.values():
                out.extend([c["ext"], c["url"]])
            open(SOURCE, "w", encoding="utf-8").write("\n".join(out) + "\n")
        note = "上游刷新成功：新增 %d 条（池共 %d 条）" % (added, len(merged))
    except Exception as e:
        note = "上游刷新失败（%s），用现有池 %d 条" % (type(e).__name__, len(merged))
    return list(merged.values()), note


def main():
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S CST")
    header = open(ACTIVE, encoding="utf-8").read().splitlines()[0]
    active = parse(ACTIVE)
    print("channels=%d auto_repair=%s" % (len(active), AUTO_REPAIR))

    # 1. refresh backup pool
    pool, pool_note = refresh_pool()
    print(pool_note)

    # 2. probe all active lines
    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(probe, c["url"]): c for c in active}
        for f in as_completed(futs):
            futs[f]["_ok"] = f.result()

    ok = [c for c in active if c.get("_ok")]
    unreachable = [c for c in active if not c.get("_ok")]
    fixed, fixes_detail, dead = [], [], []

    # 3. swap dead lines from same-channel backups
    if AUTO_REPAIR and unreachable:
        backups = defaultdict(list)
        for c in pool:
            if c["url"] and c["url"] not in backups[c["name"]]:
                backups[c["name"]].append(c["url"])

        def pick_replacement(c):
            alts = [u for u in backups.get(c["name"], []) if u != c["url"]][:16]
            if not alts:
                return None
            with ThreadPoolExecutor(max_workers=8) as ex:
                f2 = {ex.submit(probe, u): u for u in alts}
                for f in as_completed(f2):
                    if f.result():          # only swap to a line that PASSED probing
                        return f2[f]
            return None

        with ThreadPoolExecutor(max_workers=8) as ex:
            rf = {ex.submit(pick_replacement, c): c for c in unreachable}
            for f in as_completed(rf):
                c = rf[f]
                rp = f.result()
                if rp:
                    fixes_detail.append((c["name"], c["url"], rp))
                    c["url"] = rp
                    fixed.append(c["name"])

    dead = [c["name"] for c in unreachable if c["name"] not in fixed]

    # 4. rewrite m3u only when something changed
    if fixed:
        out = [header]
        for c in active:
            out.extend([c["ext"], c["url"]])
        open(ACTIVE, "w", encoding="utf-8").write("\n".join(out) + "\n")

    report = [
        "# 直播源自动检查报告", "",
        "- 检查时间：%s" % now,
        "- 频道总数：%d" % len(active),
        "- 可达：%d" % len(ok),
        "- 探测失败：%d" % len(unreachable),
        "- 自动换线：%s" % ("开启" if AUTO_REPAIR else "关闭（仅监控）"),
        "- 备源池：%s" % pool_note,
        "", "## 本次换线", "",
    ]
    report += ["- %s\n  - 旧: %s\n  - 新: %s" % (n, old, new) for n, old, new in fixes_detail] or ["- 无"]
    report += ["", "## 仍失效（无可用备源，保留原线路未删）", ""]
    report += ["- %s" % n for n in dead] or ["- 无"]
    report += [
        "", "> 探测在 GitHub Actions（美国）执行，中国专属线路可能误判；已用3次重试降低误判，",
        "> 且只换到探测通过的线路、无备源则保留原线路，不会误删频道。",
    ]
    open(REPORT, "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("ok=%d unreachable=%d fixed=%d dead=%d" % (len(ok), len(unreachable), len(fixed), len(dead)))


if __name__ == "__main__":
    main()
