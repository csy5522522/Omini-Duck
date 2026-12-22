"""Prepare verified standalone media tools for Windows x64."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys

import requests

ROOT = Path(__file__).resolve().parents[1]
ENGINE = "2026.12.12"
HASHES = {
    "yt-dlp.exe": "4ecf269cf8d492df9a1e5c8b52658a2b531bb18cb7739045229707fa3d8c76b6",
    "ffmpeg.exe": "2ce797a0f88d7f067180338fb227f7b1928ea727bd9a4d7a1d022f7c52af71a3",
}


def verified(path):
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == HASHES[path.name]


def prepare(destination):
    cache = ROOT / ".cache/media"
    cache.mkdir(parents=True, exist_ok=True)
    engine = cache / "yt-dlp.exe"
    if not verified(engine):
        response = requests.get(f"https://github.com/yt-dlp/yt-dlp/releases/download/{ENGINE}/yt-dlp.exe",
                                timeout=(15, 120))
        response.raise_for_status()
        engine.write_bytes(response.content)
    ffmpeg = cache / "ffmpeg.exe"
    if not verified(ffmpeg):
        deps = ROOT / ".cache/pro-deps"
        binary = deps / "imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v7.1.exe"
        if not binary.is_file():
            subprocess.run([sys.executable, "-m", "pip", "install", "--target", str(deps), "--no-deps",
                            "--only-binary=:all:", "imageio-ffmpeg==0.6.0"], check=True)
        shutil.copyfile(binary, ffmpeg)
    destination.mkdir(parents=True, exist_ok=True)
    for path in (engine, ffmpeg):
        if not verified(path):
            raise ValueError(f"SHA-256 mismatch for {path.name}")
        if destination.resolve() != cache.resolve():
            shutil.copy2(path, destination / path.name)
    shutil.copy2(ROOT / "docs/media-notice.md", destination / "NOTICE.md")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / ".cache/media")
