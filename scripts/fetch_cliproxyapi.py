"""Bundle the same pinned, verified CLIProxyAPI engine used by the desktop UI."""
import argparse
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from ai_assistants import ENGINE_VERSION, install_engine

# Hash of cli-proxy-api.exe from the pinned official Windows amd64 archive.
_WINDOWS_AMD64_BINARY = {
    "8.1.11": "c0d16c0a67b675dfd7640161b943d6c6eed52605a3087b4ea73bc25348811764",
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, help="Verify the extracted Windows x64 engine")
    args = parser.parse_args()
    if args.verify is None:
        print(install_engine(Path(__file__).resolve().parents[1] / "tools", progress=print))
        return
    expected = _WINDOWS_AMD64_BINARY.get(ENGINE_VERSION)
    if expected is None:
        parser.error(f"No Windows x64 binary digest is pinned for CLIProxyAPI {ENGINE_VERSION}")
    with args.verify.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        parser.error(f"CLIProxyAPI {ENGINE_VERSION} SHA-256 mismatch: {args.verify}")
    print(f"Verified CLIProxyAPI {ENGINE_VERSION} x64 SHA-256: {actual}")


if __name__ == "__main__":
    main()
