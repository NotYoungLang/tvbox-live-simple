"""Legacy entry point. Preview a full rebuild without changing published files."""
from pathlib import Path
import shutil
import tempfile

from check_channels import ROOT, main


def preview():
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for name in ("live_simple.m3u", "live_result.m3u"):
            shutil.copyfile(ROOT / name, directory / name)
        main(directory, apply=True)
        for name in ("live_simple.m3u", "CHECK_REPORT.md"):
            shutil.copyfile(directory / name, ROOT / ("preview_" + name))
    print("Preview only: preview_live_simple.m3u and preview_CHECK_REPORT.md")


if __name__ == "__main__":
    preview()
