"""Create a desktop delta from two clean, publisher-built distributions."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from delta_package import build_delta


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--old", type=Path, required=True)
    parser.add_argument("--new", type=Path, required=True)
    parser.add_argument("--from-version", required=True)
    parser.add_argument("--to-version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    name = f"Omini-Toolbox-{args.from_version}-to-{args.to_version}-Delta.zip"
    if args.output.name != name:
        parser.error(f"expected release asset name {name}")
    manifest = build_delta(args.old, args.new, args.from_version, args.to_version, args.output)
    changed = sum(row["before"] != row["after"] for row in manifest["files"])
    print(f"{args.output.name}: {changed} changed files, {args.output.stat().st_size} bytes")


if __name__ == "__main__":
    main()
