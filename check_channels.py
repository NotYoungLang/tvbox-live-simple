# -*- coding: utf-8 -*-
"""GitHub Actions job: monitor live channel reachability.

IMPORTANT (2026-12-12 root fix): GitHub Actions runs in the US. Probing
China-oriented IPTV lines from there has a HIGH false-negative rate. The old
version auto-swapped lines based on those probes, which could silently break
lines verified working from mainland China.

New policy:
  - Monitor only. NEVER auto-rewrite live_simple.m3u by default.
  - 3 retries per line to reduce transient false negatives.
  - Report lists unreachable channels for human review; line changes must be
    verified from mainland-China network first.
  - Set env AUTO_REPAIR=1 to opt back into auto-swap (not recommended).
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
AUTO_REPAIR = os.environ.get("AUTO_REPAIR", "") == "1"

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


def parse(path):
    lines = open(path, encoding="utf-8").read().splitlines()
    out = []
    for i, l in enumerate(lines):
        if l.startswith("#EXTINF"):
            m = re.search(r'group-title="([^"]*)"', l)
            grp = m.group(1) if m else ""
            name = l.rsplit(",", 1)[-1].strip()
            url = lines[i + 1] if i + 1 < len(lines) and not lines[i + 1].startswith("#") else ""
            out.append({"ext": l, "name": name, "group": grp, "url": url})
    return out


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


def main():
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S CST")
    lines0 = open(ACTIVE, encoding="utf-8").read().splitlines()
    header = lines0[0] if lines0 else "#EXTM3U"
    active = parse(ACTIVE)
    print("channels=%d auto_repair=%s" % (len(active), AUTO_REPAIR))

    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(probe, c["url"]): c for c in active}
        for f in as_completed(futs):
            futs[f]["_ok"] = f.result()

    ok = [c for c in active if c.get("_ok")]
    unreachable = [c for c in active if not c.get("_ok")]
    fixed = []

    if AUTO_REPAIR:
        # Opt-in only: try same-channel backups (verified from US only).
        source = parse(SOURCE)
        backups = defaultdict(list)
        for c in source:
            if c["url"] and c["url"] not in backups[c["name"]]:
                backups[c["name"]].append(c["url"])
        for c in unreachable:
            alts = [u for u in backups.get(c["name"], []) if u != c["url"]][:8]
            if not alts:
                continue
            rp = None
            with ThreadPoolExecutor(max_workers=8) as ex:
                f2 = {ex.submit(probe, u): u for u in alts}
                for f in as_completed(f2):
                    if f.result():
                        rp = f2[f]
                        break
            if rp:
                c["url"] = rp
                fixed.append(c["name"])
        if fixed:
            out = [header]
            for c in active:
                out.extend([c["ext"], c["url"]])
            open(ACTIVE, "w", encoding="utf-8").write("\n".join(out) + "\n")

    report = [
        "# 直播源监控报告", "",
        "- 检查时间：%s" % now,
        "- 频道总数：%d" % len(active),
        "- 可达：%d" % len(ok),
        "- 探测失败：%d" % len(unreachable),
        "- 自动换线：%s" % ("开启（不推荐）" if AUTO_REPAIR else "关闭（仅监控，保护已验证线路）"),
        "", "## 本次动作", "",
    ]
    report += ["- 换线：%s" % n for n in fixed] or ["- 无（监控模式，不修改播放列表）"]
    report += ["", "## 探测失败频道（仅供参考）", ""]
    report += ["- %s" % c["name"] for c in unreachable] or ["- 无"]
    report += [
        "", "> ⚠️ Actions 运行在美国，探测中国 IPTV 线路误判率高（2026-12-12 实测：45个报失效中3个在中国可用）。",
        "> 本报告仅作监控参考；线路变更必须经中国大陆网络实测验证后进行，勿据此自动剔除或替换。",
    ]
    open(REPORT, "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("ok=%d unreachable=%d fixed=%d" % (len(ok), len(unreachable), len(fixed)))


if __name__ == "__main__":
    main()
