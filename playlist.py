"""Channel identity, serialization, backup feeds and current XMLTV coverage."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import gzip
import io
import re
import urllib.request
from xml.etree import ElementTree as ET

from live_probe import canonical, read_url

CST = timezone(timedelta(hours=8))
RAW = "https://raw.githubusercontent.com/"
FEEDS = {
    "best-fan": RAW + "best-fan/iptv-sources/main/cn_all_status.m3u8",
    "iptv-org": RAW + "iptv-org/iptv/master/streams/cn.m3u",
    "ChinaIPTV": RAW + "hujingguang/ChinaIPTV/main/cnTV_AutoUpdate.m3u8",
    "suxuang": RAW + "suxuang/myIPTV/main/ipv4.m3u",
}
GUIDES = ["https://epg.112114.xyz/pp.xml.gz", "https://live.fanmingming.com/e.xml"]
BAD = ("264788", "cztv", "kwimgs", "129.226.107.225", "hualigs.cn", "navchina.cf",
       "zby.130519.xyz", "112.27.5.218", "cctv4k", "event.pull.hebtv.com")
TAG = re.compile(r"(?:\s*·\s*(?:8K/4K|FHD|4K|8K|HD|1080P|720P))+\s*$", re.I)
ATTR = re.compile(r'([\w-]+)="([^"]*)"')


@dataclass(frozen=True)
class Entry:
    name: str
    group: str
    logo: str
    tvg: str
    url: str


def bad(url):
    return any(s in url.lower() for s in BAD)


def core(name):
    return name.startswith("CCTV") or "卫视" in name


def key(name):
    # Keep CCTV-5+ separate from 5, and CCTV-4K separate from CCTV-4.
    name = re.sub(r"\s*(?:\[(?:not 24/7|HD|FHD|\d{3,4}p?)\]|\(\d{3,4}p\)|高清|超清|HD|FHD)\s*$",
                  "", name.strip(), flags=re.I)
    name = re.sub(r"\s*\(\d{3,4}p\)$", "", name, flags=re.I)
    name = name.upper().replace("＋", "+")
    m = re.fullmatch(r"(CCTV|CETV)[ -]?(\d{1,2}\+?)(?:\s+(?:综合|财经|体育赛事|教育服务|少儿))?", name)
    return "".join(m.groups()) if m else name


def parse(text, strict=False):
    rows, pending = [], None
    for raw in text.lstrip("\ufeff").splitlines():
        line = raw.strip()
        if line.startswith("#EXTINF:"):
            if pending is not None and strict:
                raise ValueError("missing channel URL")
            attrs, sep, name = line.rpartition(",")
            pending = (name.strip() if sep else "", dict(ATTR.findall(attrs)))
        elif line and not line.startswith("#") and pending is not None:
            name, attrs = pending
            pending = None
            try:
                url = canonical(line)
                if not name or '"' in name:
                    raise ValueError("bad channel")
            except ValueError:
                if strict:
                    raise
                continue
            rows.append(Entry(name, TAG.sub("", attrs.get("group-title", "")).strip(),
                              attrs.get("tvg-logo", ""), attrs.get("tvg-id", name), url))
    if strict and (pending is not None or not rows or not text.lstrip("\ufeff").startswith("#EXTM3U")):
        raise ValueError("incomplete playlist")
    return rows


def group_by_name(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row.name].append(row)
    return groups


def render(rows, epg, ids=None, labels=None):
    ids, labels = ids or {}, labels or {}
    out = [f'#EXTM3U x-tvg-url="{epg}"']
    for row in rows:
        label = labels.get(row.url, "")
        group = TAG.sub("", row.group) + (" · " + label if label else "")
        ident = ids.get(key(row.name), row.tvg)
        out += [f'#EXTINF:-1 tvg-id="{ident}" tvg-name="{row.name}" tvg-logo="{row.logo}" '
                f'group-title="{group}",{row.name}', row.url]
    return "\n".join(out) + "\n"


def read_feed(data, now):
    text = data.decode("utf-8-sig")
    if not text.lstrip().startswith("#EXTM3U"):
        raise ValueError("无效格式")
    stamp = re.search(r"(?m)^#DATE:\s*(\d{4}-\d\d-\d\d)", text)
    if stamp and abs((now.date() - datetime.fromisoformat(stamp[1]).date()).days) > 7:
        raise ValueError("清单已过期")
    rows = parse(text)
    if len(rows) < 20:
        raise ValueError("条目过少")
    return rows


def pool_for(active, stored, now):
    """The existing curated pool remains available even if all upstream sites fail."""
    mapping = {key(x.name): x.name for x in active}
    pool, new, notes = {}, defaultdict(list), []
    for row in stored + active:
        if not bad(row.url):
            pool.setdefault((row.name, row.url), row)
    for source, url in FEEDS.items():
        try:
            raw, _ = read_url(url, 3_000_000, 18, secure=True)
            rows = read_feed(raw, now)
        except Exception as e:
            notes.append(f"{source} 读取或校验失败（{type(e).__name__}）")
            continue
        added = matched = 0
        for row in rows:
            name = mapping.get(key(row.name))
            if not name or bad(row.url):
                continue
            matched += 1
            if (name, row.url) not in pool:
                new[name].append(row.url)
                added += 1
        notes.append(f"{source} 匹配 {matched} 条，发现 {added} 条候选" if matched
                     else f"{source} 未匹配，未采纳")
    return list(pool.values()), new, notes


def read_guide(data, now, names):
    if data.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as gz:
            data = gz.read(15_000_001)
    if len(data) > 15_000_000 or b"<!ENTITY" in data.upper():
        raise ValueError("invalid XMLTV")
    root = ET.fromstring(data)
    today = now.strftime("%Y%m%d")
    ids, dates = set(), set()
    for elem in root.iter("programme"):
        day = elem.get("start", "")[:8]
        if day == today:
            ids.add(elem.get("channel"))
        if re.fullmatch(r"\d{8}", day):
            dates.add(day)
    matched = {}
    for channel in root.iter("channel"):
        ident = channel.get("id", "")
        if not ident or ident not in ids or re.search(r'["\r\n]', ident):
            continue
        for alias in [ident] + [x.text or "" for x in channel.findall("display-name")]:
            if key(alias) in names:
                matched[key(alias)] = ident
    if len(matched) < min(20, len(names)) or not matched:
        raise ValueError("insufficient programmes for today")
    return matched, max(dates)


def guide_data(url):
    # The two XMLTV endpoints are fixed here, never taken from a downloaded list.
    # Windows often uses an OS proxy. Do not forward through redirects.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    if urllib.request.getproxies().get("https") and url in GUIDES:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.build_opener(NoRedirect).open(req, timeout=20) as response:
            return response.read(15_000_001)
    return read_url(url, 15_000_000, 20, secure=True)[0]


def guide_for(active, now, previous):
    names = {key(row.name) for row in active}
    options, notes = [], []
    for url in GUIDES:
        try:
            data = guide_data(url)
            ids, end = read_guide(data, now, names)
            coverage = sum(key(n) in ids for n in {row.name for row in active if core(row.name)})
            cctv = sum(k in ids for k in names if k.startswith("CCTV"))
            options.append(((cctv, coverage, end, len(ids)), url, ids))
            notes.append(f"{url} 当日匹配 {len(ids)} 个频道，含核心 {coverage} 个，节目至 {end}")
        except Exception as e:
            notes.append(f"{url} 不可用或节目过期（{type(e).__name__}）")
    if options:
        _, url, ids = max(options, key=lambda item: item[0])
        return url, ids, notes
    return previous, {}, notes + ["警告：未找到当天有效节目单，保留原地址"]
