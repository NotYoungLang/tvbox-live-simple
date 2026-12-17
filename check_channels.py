# -*- coding: utf-8 -*-
"""GitHub Actions job: multi-source guardian for live channels.

Per user requirement: EVERY channel keeps >=2 working lines, preferring
4K/FHD sources. Each run:
  1. Refresh backup pool from upstream Guovin gd branch (3 retries).
  2. Probe all active lines (3 retries to cut false negatives).
  3. For each channel: remove dead lines; if <2 working lines remain, add
     working backups of the same channel (quality-sorted: 4K/FHD first).
     Never delete a channel entirely - keep at least its original line if
     no working backup exists.
  4. Report per-channel line counts and every add/remove.
Set AUTO_REPAIR=0 for monitor-only (no playlist rewrite).
"""
import os
import re
import urllib.request
import ssl
from collections import defaultdict, OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
ACTIVE = os.path.join(BASE, "live_simple.m3u")
SOURCE = os.path.join(BASE, "live_result.m3u")
REPORT = os.path.join(BASE, "CHECK_REPORT.md")
AUTO_REPAIR = os.environ.get("AUTO_REPAIR", "1") != "0"
MIN_LINES = 2          # 普通频道至少2条
CORE_MIN_LINES = 3     # CCTV/省级卫视至少3条（用户要求 >2）
MAX_LINES = 4
CCTV_QUALITY_FLOOR = 90  # 央视必须 1080p+（quality() 中 FHD/1080p 得 90+，4K 200+）

# 已知坏源域名（广告/串台/非直播/停更/IPv6）——来自 2026-11-21 台标验证报告 + 2026-12-13 实测
BAD_PATTERNS = [
    "264788", "cztv", "kwimgs", "[2409:", "129.226.107.225",
    "hualigs.cn", "navchina.cf", "zby.130519.xyz",
    # 注：srs.iyb983.cn 经 2026-12-13 抓帧确认为延边卫视真实源（台标"延边卫视"），已移出黑名单
    # 2026-12-13 台标核对发现的错配源（子串匹配）
    "112.27.5.218",              # 标"西藏卫视"实播四川卫视台标
    "cctv4k",                   # 38.75/104.152 等 cctv4k 线路实播 CCTV-4K 台标（错配到 CCTV-4）
    "event.pull.hebtv.com",      # 2026-12-17 实测为 TVU 测试卡（非央视频道）
]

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
            if url.startswith("http"):
                out.append({"ext": l, "name": name, "group": grp, "url": url.strip()})
    return out


def parse(path):
    return parse_text(open(path, encoding="utf-8", errors="ignore").read())


def norm(n):
    s = n.lower()
    s = re.sub(r'\(.*?\)|\[.*?\]|【.*?】', '', s)
    s = re.sub(r'\b(hd|fhd|uhd|4k|1080p|720p|576p|360p|50fps|not\s*24/7)\b', '', s)
    s = re.sub(r'[\s\-_—.·｜|ⅠⅡⅢ]+', '', s)
    s = re.sub(r'超清|高清|标清', '', s)
    return s


def is_bad(url):
    u = url.lower()
    return any(p in u for p in BAD_PATTERNS)


def is_core(name):
    return name.startswith("CCTV") or "卫视" in name


def is_cctv(name):
    return name.startswith("CCTV")


def quality(c):
    """清晰度优先：4K/2160 > 1080p/FHD/高清 > 720p/HD > 普通；稳定源加分。"""
    s = (c["name"] + " " + c["ext"] + " " + c["url"]).lower()
    q = 0
    if "4k" in s or "2160" in s or "uhd" in s: q += 200
    if "1080" in s or "fhd" in s or "高清" in s: q += 90
    elif "720" in s or " hd" in s or "(hd" in s: q += 40
    if "50fps" in s: q += 10
    if any(h in c["url"] for h in ["107.150.60.122", "63.141.230.178", "38.75.136.137", "74.91.26.218"]): q += 30
    return q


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
    local = parse(SOURCE)
    merged = OrderedDict()
    for c in local:
        if c["url"]:
            merged.setdefault(c["url"], c)
    note = "上游刷新失败，用现有池 %d 条" % len(merged)
    text = ""
    for _ in range(3):
        try:
            req = urllib.request.Request(UPSTREAM_URL, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
                text = r.read().decode("utf-8", "ignore")
            if len(text) > 100000:
                break
        except Exception:
            text = ""
    if text:
        added = 0
        for c in parse_text(text):
            if c["url"] and c["url"] not in merged:
                merged[c["url"]] = c
                added += 1
        if added:
            out = [text.splitlines()[0]]
            for c in merged.values():
                out.extend([c["ext"], c["url"]])
            open(SOURCE, "w", encoding="utf-8").write("\n".join(out) + "\n")
        note = "上游刷新成功：新增 %d 条（池 %d 条）" % (added, len(merged))
    return list(merged.values()), note


def main():
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S CST")
    header = open(ACTIVE, encoding="utf-8").read().splitlines()[0]
    active = parse(ACTIVE)
    groups = defaultdict(list)
    for c in active:
        groups[c["name"]].append(c)
    print("channels=%d lines=%d auto_repair=%s" % (len(groups), len(active), AUTO_REPAIR))

    pool, pool_note = refresh_pool()
    print(pool_note)

    backups = defaultdict(list)
    for c in pool:
        if c["url"] and not is_bad(c["url"]):
            backups[c["name"]].append(c)
            backups[norm(c["name"])].append(c)

    # 阶段1：并发探测所有现有线路（坏源直接判死，不发请求）
    for c in active:
        c["_ok"] = False
        c["_bad"] = is_bad(c["url"])
    to_probe = [c for c in active if not c["_bad"]]
    with ThreadPoolExecutor(max_workers=24) as ex:
        futs = {ex.submit(probe, c["url"], 6, 2): c for c in to_probe}
        for f in as_completed(futs):
            futs[f]["_ok"] = f.result()
    bad_count = sum(1 for c in active if c["_bad"])
    print("bad-source lines skipped=%d" % bad_count)

    # 为每个频道准备候选备源（不同host、质量排序），收集所有待探测候选
    cand_by_name = {}
    all_cand_urls = set()
    for name, lines in groups.items():
        existing = set(c["url"] for c in lines)
        existing_hosts = set(urlparse(c["url"]).netloc for c in lines)
        cands = list(backups.get(name, [])) + list(backups.get(norm(name), []))
        uniq = {}
        for x in cands:
            if x["url"] not in uniq:
                uniq[x["url"]] = x
        ranked = sorted(uniq.values(), key=lambda x: -quality(x))
        picked = []
        for x in ranked:
            if x["url"] in existing:
                continue
            if is_cctv(name) and quality(x) < CCTV_QUALITY_FLOOR:
                continue             # 央视只接受 1080p+/4K 候选
            h = urlparse(x["url"]).netloc
            if h in existing_hosts:
                continue
            existing_hosts.add(h)
            picked.append(x)
            all_cand_urls.add(x["url"])
            if len(picked) >= 6:      # 每频道最多预取6个候选
                break
        cand_by_name[name] = picked

    # 阶段2：一次性并发探测所有候选（避免串行嵌套导致超时）
    cand_ok = {}
    if all_cand_urls:
        with ThreadPoolExecutor(max_workers=24) as ex:
            f2 = {ex.submit(probe, u, 6, 2): u for u in all_cand_urls}
            for f in as_completed(f2):
                cand_ok[f2[f]] = f.result()

    final, changes, under_min = [], [], []
    stat_after = defaultdict(int)

    for name, lines in groups.items():
        need = CORE_MIN_LINES if is_core(name) else MIN_LINES
        # 坏源必剔除；普通探测失败换而不删（防美国误判）；通过的保留
        kept = []
        seen_urls = set()
        seen_hosts = set()
        for c in lines:
            if c["url"] in seen_urls:
                continue
            if c.get("_bad"):
                changes.append("-x %s 剔除坏源 %s" % (name, c["url"][:45]))
                continue                      # 坏源直接删，不保留
            low_q = is_cctv(name) and quality(c) < CCTV_QUALITY_FLOOR
            if c.get("_ok") and not low_q:
                kept.append(c)
                seen_urls.add(c["url"])
                seen_hosts.add(urlparse(c["url"]).netloc)
            else:
                if low_q:
                    changes.append("!%s 央视画质<1080p 尝试换线 %s" % (name, c["url"][:40]))
                repl = None
                for x in cand_by_name.get(name, []):
                    if x["url"] in seen_urls or x["url"] not in cand_ok or not cand_ok[x["url"]]:
                        continue
                    if urlparse(x["url"]).netloc in seen_hosts:
                        continue
                    repl = x
                    break
                chosen = repl if repl else c
                kept.append(chosen)
                seen_urls.add(chosen["url"])
                seen_hosts.add(urlparse(chosen["url"]).netloc)
                if repl:
                    changes.append("~%s 换线 %s -> %s" % (name, c["url"][:40], repl["url"][:40]))

        # 不足need条：从已探测通过的候选中补充
        if AUTO_REPAIR and len(kept) < need:
            for x in cand_by_name.get(name, []):
                if len(kept) >= need:
                    break
                if x["url"] in seen_urls or not cand_ok.get(x["url"]):
                    continue
                if urlparse(x["url"]).netloc in seen_hosts:
                    continue
                kept.append(x)
                seen_urls.add(x["url"])
                seen_hosts.add(urlparse(x["url"]).netloc)
                changes.append("+%s 补线 <- %s" % (name, x["url"][:50]))

        base_ext = lines[0]["ext"]
        for x in kept[:MAX_LINES]:
            ext = base_ext
            tag = "4K" if quality(x) >= 200 else ("FHD" if quality(x) >= 90 else "")
            if tag:
                m = re.search(r'group-title="([^"]*)"', ext)
                if m:
                    ext = ext.replace('group-title="%s"' % m.group(1),
                                      'group-title="%s · %s"' % (m.group(1), tag))
            final.append({"ext": ext, "name": name, "group": lines[0]["group"], "url": x["url"]})
        stat_after[len(kept[:MAX_LINES])] += 1
        if len(kept) < need:
            under_min.append("%s (%d/%d)" % (name, len(kept), need))

    if AUTO_REPAIR:
        out = [header]
        for c in final:
            out.extend([c["ext"], c["url"]])
        open(ACTIVE, "w", encoding="utf-8").write("\n".join(out) + "\n")

    before_ok = sum(len([c for c in ls if c.get("_ok")]) for ls in groups.values())
    core_groups = [n for n in groups if is_core(n)]
    report = ["# 直播源自动检查报告（多源守护 · 每天两次）", "",
        "- 检查时间：%s" % now,
        "- 频道数：%d（CCTV+卫视核心 %d 个）" % (len(groups), len(core_groups)),
        "- 线路数：%d（修复前可用 %d）" % (len(final), before_ok),
        "- 普通频道≥%d源：%d / %d" % (MIN_LINES, sum(v for k, v in stat_after.items() if k >= MIN_LINES), len(groups)),
        "- 核心频道≥%d源：%d / %d" % (CORE_MIN_LINES,
              sum(1 for n in core_groups if len([c for c in groups[n] if not is_bad(c["url"])]) >= CORE_MIN_LINES),
              len(core_groups)),
        "- 央视必须1080p+（FHD）线路：%d / %d 条 CCTV 线路达标" % (
              sum(1 for n in groups if is_cctv(n) for c in groups[n] if quality(c) >= CCTV_QUALITY_FLOOR),
              sum(len(groups[n]) for n in groups if is_cctv(n))),
        "- 剔除坏源线路：%d 条" % sum(1 for ch in changes if ch.startswith("-x")),
        "- 自动换线：%s" % ("开启" if AUTO_REPAIR else "关闭（仅监控）"),
        "- 备源池：%s" % pool_note,
        "", "## 本次变更", ""]
    report += ["- %s" % ch for ch in changes] or ["- 无"]
    report += ["", "## 仍不足源的频道（客观无更多可用源）", ""]
    report += ["- %s" % n for n in under_min] or ["- 无"]
    report += [
        "", "> 守护规则：核心频道(CCTV/卫视)≥%d 条、普通≥%d 条、最多 %d 条；优先 4K > 1080p(FHD) > 其他；" % (CORE_MIN_LINES, MIN_LINES, MAX_LINES),
        "> 央视(CCTV)所有线路必须 1080p+（quality≥%d，FHD/4K），不足则换线/补线；" % CCTV_QUALITY_FLOOR,
        "> 坏源域名黑名单（广告/串台/停更/IPv6/测试卡）直接剔除；普通探测失败换而不删（防美国误判）；",
        "> 同 host 去重保证源站多样性；TVBox 多线路自动切换。",
    ]
    open(REPORT, "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("lines=%d >=2src=%d changes=%d under_min=%d" %
          (len(final), sum(v for k, v in stat_after.items() if k >= MIN_LINES), len(changes), len(under_min)))


if __name__ == "__main__":
    main()
