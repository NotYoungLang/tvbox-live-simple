"""Build and verify a multi-source live playlist. Run beside live_simple.m3u."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime
import os
from pathlib import Path
import re
import threading

from live_probe import FFMPEG, Result, host, probe
from playlist import CST, bad, core, group_by_name, guide_for, key, parse, pool_for, render

ROOT = Path(__file__).resolve().parent
MAX_LINES = 4


def target(name):
    return 3 if core(name) else 2


def verified(name, result):
    return result.fhd if name.startswith("CCTV") else bool(result.size)


def order(name, result):
    if verified(name, result):
        return 4 if result.label == "4K" else 3 if result.fhd else 2
    return int(result.manifest)


def measure(jobs, workers=10):
    # Probe a canonical URL only once even if it is listed under multiple names.
    locks = defaultdict(lambda: threading.BoundedSemaphore(2))

    def check(url):
        with locks[host(url)]:
            return probe(url, measure="音乐" not in jobs[url])

    results = {}
    with ThreadPoolExecutor(workers) as executor:
        tasks = {executor.submit(check, url): url for url in jobs if not bad(url)}
        for task in as_completed(tasks):
            results[tasks[task]] = task.result()
    return results


def candidates(groups, pool, fresh, results):
    indexed = defaultdict(list)
    for row in pool:
        indexed[key(row.name)].append(row.url)
    chosen = {}
    for name, lines in groups.items():
        good_hosts = {host(x.url) for x in lines if verified(name, results.get(x.url, Result()))}
        enough = len(good_hosts) >= target(name)
        if enough and len(good_hosts) == len(lines):
            continue
        existing = {x.url for x in lines}
        options = list(dict.fromkeys(fresh.get(name, []) + indexed[key(name)]))
        ranked = sorted(options, key=lambda url: host(url) in good_hosts)
        counts = Counter()
        batch = []
        for url in ranked:
            if url in existing or bad(url) or counts[host(url)] >= 2:
                continue
            batch.append(url)
            counts[host(url)] += 1
            if len(batch) >= (10 if core(name) else 5):
                break
        chosen[name] = batch
    return chosen


def choose(name, lines, extras, results):
    """Admit only measured replacements. Keep unconfirmed originals as last resort."""
    original = {x.url: x for x in lines}
    valid, unconfirmed, low = [], [], []
    for url in dict.fromkeys([*original, *extras]):
        if bad(url):
            continue
        result = results.get(url, Result())
        if verified(name, result):
            valid.append(url)
        elif url in original:
            if result.size and name.startswith("CCTV"):
                low.append(url)
            else:
                unconfirmed.append(url)

    # Best measured line per host. A backup on the same host is not redundancy.
    selected = []
    seen = set()
    limit = min(MAX_LINES, max(target(name), len(original)))
    for batch in (valid, unconfirmed):
        for url in sorted(batch, key=lambda u: -order(name, results.get(u, Result()))):
            if host(url) not in seen and len(selected) < limit:
                selected.append(url)
                seen.add(host(url))
    if not selected and low:
        # Never silently certify the last, substandard line or drop the channel.
        selected.append(max(low, key=lambda u: results[u].size))
    if not selected:
        raise ValueError(f"{name} 没有安全的可保留线路，取消发布")
    return [replace(lines[0], url=url) for url in selected]


def assemble(groups, options, results):
    rows = []
    for name, lines in groups.items():
        rows.extend(choose(name, lines, options.get(name, []), results))
    # A shared URL can be an alias. Remove it only where a verified, distinct
    # alternative exists. Never drop the last entry or silently merge channels.
    owners = defaultdict(set)
    for x in rows:
        owners[x.url].add(x.name)
    independent = {x.name for x in rows if len(owners[x.url]) == 1
                   and verified(x.name, results.get(x.url, Result()))}
    return [x for x in rows if len(owners[x.url]) == 1 or x.name not in independent]


def summarize(rows, results):
    groups = group_by_name(rows)
    by_name = {}
    for name, lines in groups.items():
        states = [results.get(x.url, Result()) for x in lines]
        by_name[name] = (len(lines), sum(r.manifest for r in states),
                         sum(bool(r.size) for r in states),
                         len({host(x.url) for x, r in zip(lines, states) if verified(name, r)}))
    return by_name


def report(old, final, results, notes, now, apply, epg):
    groups, output = group_by_name(old), group_by_name(final)
    stats = summarize(final, results)
    cctv = [r for r in final if r.name.startswith("CCTV")]
    passed = sum(results.get(r.url, Result()).fhd for r in cctv)
    lines = ["# 直播源检查报告", "", now.strftime("%Y-%m-%d %H:%M 北京时间") +
             (" · 自动修复" if apply else " · 仅监控，未改写任何列表"), "",
             f"- {len(stats)} 个频道，{len(final)} 条线路。清单通过 {sum(v[1] for v in stats.values())} 条，"
             f"视频解码通过 {sum(v[2] for v in stats.values())} 条。",
             f"- 央视实测达到 1920×1080 或更高的线路为 {passed} / {len(cctv)} 条。",
             f"- 未读到有效清单的频道为 {sum(v[1] == 0 for v in stats.values())} 个。",
             f"- 节目单使用 {epg}", ""]
    for is_core, title, need in [(True, "核心", 3), (False, "普通", 2)]:
        subset = [v for name, v in stats.items() if core(name) == is_core]
        lines.append(f"- {title}频道中有 {sum(v[3] >= need for v in subset)} / {len(subset)} 个"
                     f"达到 {need} 个通过验证的不同主机。")
    unresolved = [n for n in stats if not stats[n][1]]
    if unresolved:
        lines += ["", "未取得有效媒体清单的频道有 " + "、".join(unresolved) + "。原线路保留待复测。"]
    lines.extend(["", "## 数据源", ""] + ["- " + n for n in notes])
    lines += ["", "## 列表变更", ""]
    start = len(lines)
    for name, prev in groups.items():
        before, after = [x.url for x in prev], [x.url for x in output[name]]
        if before == after:
            continue
        added = set(after) - set(before)
        removed = len(before) - len(set(after) & set(before))
        if not added and not removed:
            lines.append(f"- {name} 调整顺序")
        else:
            lines.append(f"- {name} 新增 {len(added)} 条，移出 {removed} 条")
    if len(lines) == start:
        lines.append("- 无线路变更")
    lines += ["", "## 逐频道结果", "",
              "按发布列表的顺序记录。核心频道需 3 个不同主机，普通频道需 2 个。"
              "央视仅统计达到 1920×1080 的视频，其他频道按视频解码成功统计。"
              "清单通过只代表读到了媒体条目。未测或失败的旧线路可能因地区差异保留，不标画质。"
              "分辨率来自一次视频采样，未自动核验台标或节目内容。", "",
              "| 频道 | 线路 | 清单通过 | 解码 | 达标主机 | 各线路实测 |",
              "|---|---:|---:|---:|---:|---|"]
    for name in sorted(stats, key=lambda n: (stats[n][3] >= target(n), stats[n][3])):
        values = []
        for row in output[name]:
            result = results.get(row.url, Result())
            if result.size:
                label = "%d×%d" % result.size
                if name.startswith("CCTV") and not result.fhd:
                    label += "（低于门槛）"
            else:
                label = ("清单通过，" if result.manifest else "") + (result.reason or "未通过")
            values.append(label)
        lines.append("| " + " | ".join([name, *map(str, stats[name]), "、".join(values)]) + " |")
    return "\n".join(lines) + "\n"


def save(root, name, text):
    tmp = root / (name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(root / name)


def publish(root, old, pool, options, results, notes, epg, ids, now, apply):
    groups = group_by_name(old)
    final = assemble(groups, options, results) if apply else old
    labels = {url: r.label for url, r in results.items() if r.label}
    active = render(final, epg, ids, labels)
    parsed = parse(active, strict=True)
    if group_by_name(parsed).keys() != groups.keys() or len(parsed) != len(final):
        raise ValueError("输出缺少频道或线路")
    if apply:
        if sum(bool(results.get(row.url, Result()).size) for row in final) < len(groups) // 2:
            raise ValueError("解码大面积失败，保留上次发布版本")
        if render(parsed, epg, ids, labels) != active:
            raise ValueError("播放列表重复生成不一致")
        saved = {(x.name, x.url): x for x in pool if not bad(x.url)}
        previous = root / "CHECK_REPORT.md"
        prior_text = previous.read_text(encoding="utf-8") if previous.exists() else ""
        streak = re.search(r"连续 (\d+) 次未补充", prior_text)
        prior_count = int(streak[1]) if streak else 0
        initial = len(saved)
        for name, urls in options.items():
            for u in urls:
                if not bad(u) and verified(name, results.get(u, Result())):
                    saved.setdefault((name, u), replace(groups[name][0], url=u))
        for x in final:
            saved.setdefault((x.name, x.url), x)
        added = len(saved) - initial
        if added:
            notes.append(f"备源池新增 {added} 条经解码验证的线路。")
        else:
            count = prior_count + 1
            warning = "请复核上游是否仍有更新。" if count >= 6 else ""
            notes.append(f"备源池连续 {count} 次未补充新线路。{warning}")
        backup = render(saved.values(), epg, ids)
        parse(backup, strict=True)
        save(root, "live_result.m3u", backup)
        save(root, "live_simple.m3u", active)
    content = report(old, final, results, notes, now, apply, epg)
    save(root, "CHECK_REPORT.md", content)
    print("\n".join(content.splitlines()[:11]))


def main(root=ROOT, apply=None):
    if apply is None:
        apply = os.environ.get("AUTO_REPAIR", "1") != "0"
    if not FFMPEG:
        raise RuntimeError("需要 FFmpeg，请安装或设置 FFMPEG 环境变量")
    text = (root / "live_simple.m3u").read_text(encoding="utf-8-sig")
    old = parse(text, strict=True)
    groups = group_by_name(old)
    stored = parse((root / "live_result.m3u").read_text(encoding="utf-8-sig"))
    prev = re.search(r'x-tvg-url="([^"]+)"', text.splitlines()[0])
    previous = prev[1] if prev else ""
    now = datetime.now(CST)
    pool, fresh, notes = pool_for(old, stored, now)
    epg, ids, guide_notes = guide_for(old, now, previous)
    jobs = {r.url: r.name for r in old}
    results = measure(jobs)
    retry = {u: n for u, n in jobs.items() if not bad(u) and
             (not results[u].manifest or (core(n) and not results[u].size))}
    for url, result in measure(retry, 5).items():
        if result.manifest or not results[url].manifest:
            results[url] = result
    options = candidates(groups, pool, fresh, results) if apply else {}
    jobs = {u: n for n, urls in options.items() for u in urls if u not in results}
    results.update(measure(jobs))
    if not apply:
        epg = previous
    publish(root, old, pool, options, results, notes + guide_notes, epg, ids, now, apply)


if __name__ == "__main__":
    main()
