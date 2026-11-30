"""Generate a private short-lived CA and localhost certificate for the device journey."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess


def generate(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=False)

    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], cwd=folder, timeout=30, check=True)

    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-keyout", "ca-key.pem", "-out", "ca.pem", "-subj", "/CN=amail-device-fixture-root",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign")
    openssl("req", "-new", "-newkey", "rsa:2048", "-nodes",
            "-keyout", "key.pem", "-out", "request.csr", "-subj", "/CN=localhost")
    (folder / "leaf.ext").write_text(
        "subjectAltName=DNS:localhost,IP:127.0.0.1\n"
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n", encoding="ascii")
    openssl("x509", "-req", "-in", "request.csr", "-CA", "ca.pem", "-CAkey", "ca-key.pem",
            "-CAcreateserial", "-out", "certificate.pem", "-days", "1", "-extfile", "leaf.ext")
    openssl("verify", "-CAfile", "ca.pem", "certificate.pem")
    (folder / "key.pem").chmod(0o600)
    (folder / "ca-key.pem").unlink()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    generate(parser.parse_args().output)


if __name__ == "__main__":
    main()
