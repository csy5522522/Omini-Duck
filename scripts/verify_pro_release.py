"""Check Pro release identity and write the local release manifest after installer QA."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from app_version import APP_VERSION
from pro_media import HASHES, verified
from updater import local_installer


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def main():
    version = APP_VERSION
    tag = "pro-v" + version
    output = ROOT / "artifacts/installers" / version
    setup = output / f"Omini-Duck-Pro-{version}-Setup.exe"
    reports = ROOT / "artifacts/verification"
    app = ROOT / "artifacts/releases" / version / "Omini工具箱"
    if git("status", "--porcelain") or git("branch", "--show-current") != "pro":
        raise ValueError("Commit the Pro source on pro before generating the manifest")
    commit = git("rev-parse", "HEAD")
    if git("tag", "--list", tag) and git("rev-parse", tag + "^{commit}") != commit:
        raise ValueError(f"{tag} does not match HEAD")
    installer = local_installer(setup, version)
    if installer.version != version or any(not verified(app / "tools/media" / name) for name in HASHES):
        raise ValueError("Wrong media tools or setup version")
    service = json.loads((ROOT / "server/pro/www/version.json").read_text(encoding="utf-8"))
    if service["version"] != version or service["channel"] != "pro":
        raise ValueError("Update the server version metadata")
    compact = json.loads((reports / f"pro-compact-{version}.json").read_text(encoding="utf-8"))
    report_path = reports / f"pro-{version}/installer-report.json"
    qa = json.loads(report_path.read_text(encoding="utf-8"))
    if not (compact["ok"] and compact["app_version"] == version and Path(qa["installer"]) == setup
            and report_path.stat().st_mtime_ns >= setup.stat().st_mtime_ns
            and qa.get("existing_installation_preserved") and qa.get("installed_program_version_matches_setup")
            and all(value is True for key, value in qa.items() if key != "installer")):
        raise ValueError("Run compact release and isolated installer verification for this build")
    manifest = {"edition": "Omini Duck Pro", "version": version, "tag": tag, "commit": commit,
                "installer": setup.name, "bytes": setup.stat().st_size, "sha256": installer.sha256,
                "media_sha256": HASHES, "verification_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest()}
    (output / "release-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest))


if __name__ == "__main__":
    main()
