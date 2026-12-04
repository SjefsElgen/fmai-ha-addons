#!/usr/bin/env python3
"""Create an immutable source bundle and provenance record from a Git commit."""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zlib


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/SjefsElgen/fmai-ha-addons"
SLUG = re.compile(r"[a-z0-9][a-z0-9_]{0,63}")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")


def git(*args):
    return subprocess.check_output(("git", "-C", str(ROOT), *args))


def package(slug, ref, output):
    if not SLUG.fullmatch(slug):
        raise ValueError("Invalid app slug")
    commit = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    config = json.loads(git("show", f"{commit}:{slug}/config.json"))
    version = config.get("version")
    if config.get("slug") != slug or not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("App slug or version does not match Supervisor configuration")
    git("cat-file", "-e", f"{commit}:{slug}/Dockerfile")
    release = output / f"{slug}-{version}"
    filename = f"{slug}-{version}.tar.gz"
    with tempfile.TemporaryDirectory(prefix=".app-package-", dir=output) as staging:
        stage = Path(staging)
        artifact = stage / filename
        with artifact.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
            with subprocess.Popen(
                ("git", "-C", str(ROOT), "archive", "--format=tar", commit, "--", slug),
                stdout=subprocess.PIPE,
            ) as archive:
                shutil.copyfileobj(archive.stdout, compressed)
                if archive.wait():
                    raise ValueError("Git could not archive the app source")
        with artifact.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        manifest = {
            "schema": 1,
            "repository": REPOSITORY,
            "commit": commit,
            "path": slug,
            "slug": slug,
            "version": version,
            "artifact": filename,
            "sha256": digest,
            "python_version": ".".join(str(part) for part in sys.version_info[:3]),
            "git_version": git("--version").decode().strip(),
            "zlib_version": zlib.ZLIB_RUNTIME_VERSION,
        }
        (stage / "provenance.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        release.mkdir()
        try:
            artifact.rename(release / filename)
            (stage / "provenance.json").rename(release / "provenance.json")
        except OSError:
            shutil.rmtree(release)
            raise
    return release


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slug")
    parser.add_argument("--ref", required=True, help="Reviewed app commit, tag, or Git ref")
    parser.add_argument("--out", required=True, type=Path, help="Existing output directory outside the app source")
    args = parser.parse_args()
    try:
        print(package(args.slug, args.ref, args.out))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Could not package app: {error}\n")


if __name__ == "__main__":
    main()
