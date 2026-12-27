"""Bounded, public HTTP reads and HLS video measurements. Standard library + FFmpeg."""
import http.client
import ipaddress
import os
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

TLS = ssl.create_default_context()
DECODERS = threading.BoundedSemaphore(3)
FFMPEG = os.environ.get("FFMPEG") or shutil.which("ffmpeg")


def canonical(url):
    p = urlsplit(url.strip())
    if (p.scheme not in ("http", "https") or not p.hostname or p.username is not None
            or ":" in p.hostname or "\\" in p.netloc or any(c.isspace() for c in url)):
        raise ValueError("unsupported URL")
    host = p.hostname.lower().rstrip(".").encode("idna").decode("ascii")
    if p.port is not None and p.port != (443 if p.scheme == "https" else 80):
        host += f":{p.port}"
    return urlunsplit((p.scheme, host, p.path or "/", p.query, ""))


def host(url):
    return urlsplit(url).hostname


def read_url(url, limit, timeout=7, *, sample=False, secure=False):
    """Pin each connection to a validated public IPv4, including every redirect."""
    end = time.monotonic() + timeout
    for _ in range(5):
        url = canonical(url)
        p = urlsplit(url)
        https = p.scheme == "https"
        if secure and not https:
            raise ValueError("HTTPS required")
        port = p.port or (443 if https else 80)
        addresses = socket.getaddrinfo(p.hostname, port, socket.AF_INET, socket.SOCK_STREAM)
        ip = ipaddress.ip_address(addresses[0][4][0])
        if not ip.is_global or ip.is_multicast:
            raise ValueError("non-public destination")
        remain = end - time.monotonic()
        if remain <= 0:
            raise TimeoutError()
        conn = http.client.HTTPConnection(p.hostname, port, timeout=remain)
        try:
            conn.sock = socket.create_connection((str(ip), port), remain)
            if https:
                conn.sock = TLS.wrap_socket(conn.sock, server_hostname=p.hostname)
            path = quote(urlunsplit(("", "", p.path, p.query, "")), safe="/%?&=+,:;!@*'()$~-_")
            conn.request("GET", path, headers={"User-Agent": "Mozilla/5.0", "Host": p.netloc,
                                               "Connection": "close", "Accept-Encoding": "identity"})
            with conn.getresponse() as r:
                if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                    url = urljoin(url, r.getheader("Location"))
                    continue
                if r.status not in (200, 206):
                    raise ValueError(f"HTTP {r.status}")
                data = bytearray()
                size = limit if sample else limit + 1
                while len(data) < size:
                    try:
                        if time.monotonic() >= end:
                            raise TimeoutError()
                        part = r.read1(min(65536, size - len(data)))
                    except (OSError, http.client.HTTPException):
                        if sample and data:
                            break
                        raise
                    if not part:
                        break
                    data.extend(part)
                if len(data) > limit:
                    raise ValueError("response too large")
                return bytes(data), url
        finally:
            conn.close()
    raise ValueError("redirect limit")


def parse_hls(data, base):
    """Return the best advertised variant or a recent complete media segment."""
    lines = [s.strip() for s in data.decode("utf-8-sig").splitlines() if s.strip()]
    if not lines or lines[0] != "#EXTM3U" or "#EXT-X-ENDLIST" in lines:
        raise ValueError("not live HLS")
    variants, parts = [], []
    pending = None
    for line in lines[1:]:
        if line.startswith("#EXT-X-STREAM-INF:"):
            bw = re.search(r"\bBANDWIDTH=(\d+)", line)
            size = re.search(r"RESOLUTION=(\d+)x(\d+)", line)
            pending = ("variant", int(size[2]) if size else 0, int(bw[1]) if bw else 0)
        elif line.startswith("#EXTINF:"):
            pending = ("part",) if re.match(r"#EXTINF:\s*\d+(?:\.\d+)?(?:,|$)", line) else None
        elif not line.startswith("#") and pending:
            target = canonical(urljoin(base, line))
            if pending[0] == "variant":
                variants.append((*pending[1:], target))
            else:
                parts.append(target)
            pending = None
    if variants:
        return "variant", max(variants)[-1]
    if parts and any(x.startswith(("#EXT-X-TARGETDURATION:", "#EXT-X-MEDIA-SEQUENCE:"))
                     for x in lines):
        return "part", parts[-2] if len(parts) > 1 else parts[0]
    raise ValueError("missing HLS entries")


def video_size(data):
    """Only inspect a bounded TS sample from stdin. FFmpeg never opens a remote URL."""
    if not FFMPEG or not data:
        return None
    cmd = [FFMPEG, "-nostdin", "-hide_banner", "-loglevel", "error",
           "-protocol_whitelist", "pipe", "-threads", "1", "-f", "mpegts",
           "-i", "pipe:0", "-map", "0:v:0", "-an", "-sn", "-dn", "-frames:v", "1",
           "-threads", "1", "-f", "framecrc", "pipe:1"]
    with DECODERS:
        r = subprocess.run(cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=7, check=False)
    match = re.search(rb"#dimensions\s+0:\s*(\d+)x(\d+)", r.stdout)
    if match and re.search(rb"(?m)^0,\s*", r.stdout):
        return tuple(map(int, match.groups()))
    return None


@dataclass(frozen=True)
class Result:
    manifest: bool = False
    size: tuple = ()
    reason: str = ""

    @property
    def fhd(self):
        return bool(self.size and self.size[0] >= 1920 and self.size[1] >= 1080)

    @property
    def label(self):
        if self.fhd and self.size[0] >= 3840 and self.size[1] >= 2160:
            return "4K"
        return "FHD" if self.fhd else ""


def probe(url, measure=True):
    manifest = False
    try:
        for _ in range(3):
            data, base = read_url(url, 256 * 1024)
            kind, url = parse_hls(data, base)
            if kind == "part":
                manifest = True
                if not measure:
                    return Result(True, (), "未测视频")
                sample, _ = read_url(url, 512 * 1024, sample=True)
                size = video_size(sample)
                return Result(True, size or (), "" if size else "未解码")
        return Result(reason="多层清单")
    except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError) as exc:
        why = str(exc) if type(exc) is ValueError and re.fullmatch(r"HTTP \d+", str(exc)) else type(exc).__name__
        return Result(manifest, (), why)
