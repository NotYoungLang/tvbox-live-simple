import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import check_channels as job
import live_probe as probe
import playlist as pl

NOW = datetime(2026, 12, 27, tzinfo=pl.CST)
URL = "https://a.example/index.m3u8"
B = "https://b.example/item.m3u8"
C = "https://c.example/item.m3u8"
HD = probe.Result(True, (1280, 720))
FHD = probe.Result(True, (1920, 1080))
UHD = probe.Result(True, (3840, 2160))
DOWN = probe.Result()
GUIDE = "https://guide.example/epg.xml"


def entry(url=URL, name="CCTV-1"):
    return pl.Entry(name, "频道", "", name, url)


class Checks(unittest.TestCase):
    def test_empty_and_invalid(self):
        for data in [b"#EXTM3U\n", b"<html>#EXTINF</html>", b"#EXTM3U\n#EXTINF:5,\n",
                     b"#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,\na.ts\n#EXT-X-ENDLIST"]:
            with self.assertRaises(ValueError):
                probe.parse_hls(data, URL)

    def test_nested_hls(self):
        master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2,RESOLUTION=3840x2160\nsub/a.m3u8\n"
        media = b"#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:4.9,\na.ts\n"
        with patch("live_probe.read_url", side_effect=[
                (master, URL), (media, "https://a.example/sub/a.m3u8"), (b"sample", URL)]) as get:
            with patch("live_probe.video_size", return_value=(1280, 720)):
                self.assertEqual(probe.probe(URL), HD)
            self.assertEqual(get.call_args.args[0], "https://a.example/sub/a.ts")

    def test_empty_child(self):
        with patch("live_probe.read_url", side_effect=[
                (b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2\na.m3u8", URL), (b"#EXTM3U", URL)]):
            self.assertFalse(probe.probe(URL).manifest)

    def test_public_only(self):
        for url in ("http://127.0.0.1/a", "http://169.254.169.254/a", "file:///etc/hosts",
                    "https://u:p@a.example/a", "http://[::1]/a"):
            with self.assertRaises(ValueError):
                probe.read_url(url, 512)

    def test_name_and_url_identity(self):
        self.assertEqual(pl.key("CCTV 5+"), pl.key("CCTV-5+"))
        self.assertNotEqual(pl.key("CCTV-5"), pl.key("CCTV-5+"))
        self.assertNotEqual(pl.key("CCTV-4"), pl.key("CCTV-4K"))
        self.assertEqual(probe.canonical("https://A.example:443/index.m3u8"), URL)
        self.assertNotEqual(probe.canonical(URL + "?id=1"), probe.canonical(URL + "?id=2"))

    def test_idempotent_labels(self):
        src = pl.render([entry(), entry(B)], GUIDE).replace('频道"', '频道 · FHD · 4K · FHD"')
        rows = pl.parse(src, True)
        labels = {URL: "4K", B: "FHD"}
        rendered = pl.render(rows, GUIDE, labels=labels)
        self.assertEqual(rendered.count(" · 4K"), 1)
        self.assertEqual(rendered.count(" · FHD"), 1)
        self.assertEqual(pl.render(pl.parse(rendered), GUIDE, labels=labels), rendered)

    def test_floor_and_sort(self):
        rows = job.choose("CCTV-1", [entry(), entry(B)], [C], {URL: HD, B: FHD, C: UHD})
        self.assertEqual([r.url for r in rows], [C, B])
        self.assertFalse(probe.Result(True, (1440, 1080)).fhd)
        self.assertEqual(job.choose("CCTV-1", [entry()], [B], {URL: FHD, B: HD}), [entry()])

    def test_no_double_count(self):
        other = URL + "?id=2"
        rows = job.choose("CCTV-1", [entry(), entry(other)], [B],
                          {URL: FHD, other: UHD, B: FHD})
        self.assertEqual([r.url for r in rows], [other, B])

    def test_keep_unconfirmed_without_counting(self):
        rows = job.choose("CCTV-1", [entry()], [], {URL: DOWN})
        self.assertEqual(job.summarize(rows, {URL: DOWN})["CCTV-1"], (1, 0, 0, 0))
        with self.assertRaises(ValueError):
            job.choose("CCTV-1", [entry("https://cztv.example/a")], [], {})

    def test_stale_guides_and_feeds(self):
        xml = (b'<tv><channel id="CCTV1"/><programme channel="CCTV1" '
               b'start="20261227090000 +0800"/></tv>')
        self.assertEqual(pl.read_guide(xml, NOW, {"CCTV1"})[0], {"CCTV1": "CCTV1"})
        with self.assertRaises(ValueError):
            pl.read_guide(xml.replace(b"20261227", b"20260801"), NOW, {"CCTV1"})
        for source in (b"#EXTM3U\n", b"error", b"#EXTM3U\n#DATE: 2026-08-01\n"):
            with self.assertRaises(ValueError):
                pl.read_feed(source, NOW)

    def test_monitor_and_final_counts(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            root = Path(tmp)
            old = [entry(), entry(B)]
            results = {URL: FHD, B: FHD, C: FHD}
            for name in ("live_simple.m3u", "live_result.m3u"):
                (root / name).write_text("unchanged", encoding="utf8")
            args = (root, old, old, {"CCTV-1": [C]}, results, [], GUIDE, {}, NOW)
            job.publish(*args, False)
            for name in ("live_simple.m3u", "live_result.m3u"):
                self.assertEqual((root / name).read_text(encoding="utf8"), "unchanged")
            job.publish(*args, True)
            report = (root / "CHECK_REPORT.md").read_text(encoding="utf8")
            self.assertIn("3 / 3 条", report)
            self.assertIn("1 / 1 个", report)
            self.assertIn("0 / 0 个", report)
            self.assertEqual(len(pl.parse((root / "live_simple.m3u").read_text(encoding="utf8"))), 3)

    def test_reject_incomplete(self):
        with self.assertRaises(ValueError):
            pl.parse(pl.render([entry()], GUIDE) + "#EXTINF:-1,broken\n", strict=True)


if __name__ == "__main__":
    unittest.main()
