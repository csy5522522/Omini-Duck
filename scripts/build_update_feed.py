"""Generate the public update feed from the exact staged Release attachments."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from public_update_feed import FEED_NAME, inventory


def build(assets, version):
    rows = []
    for path in sorted(assets.iterdir()):
        if path.name == FEED_NAME or path.name.endswith(".sha256"):
            continue
        if not path.is_file():
            raise ValueError(f"发布附件目录中存在非文件项 {path.name}")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if (assets / (path.name + ".sha256")).read_text(encoding="utf-8-sig").strip() != f"{digest}  {path.name}":
            raise ValueError(f"发布附件与校验文件不匹配 {path.name}")
        rows.append({"name": path.name, "size": path.stat().st_size, "sha256": digest})
    feed = {"schema": 1, "version": version, "assets": rows}
    inventory(feed)
    (assets / FEED_NAME).write_text(json.dumps(feed, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    build(args.assets, args.version)
