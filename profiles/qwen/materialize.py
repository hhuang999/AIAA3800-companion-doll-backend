"""Export the tested Qwen backend from two committed Git trees into a new directory."""

import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile

BASE = "79a008eef99537e92240bf3c85d63c0eb6cab10c"
REPO = Path(__file__).resolve().parents[2]


def export_tree(tree, destination, archive, *paths):
    subprocess.run(
        ["git", "archive", "--format=zip", f"--output={archive}", tree, *paths],
        cwd=REPO,
        check=True,
    )
    with ZipFile(archive) as source:
        source.extractall(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New directory outside the source checkout")
    target = parser.parse_args().destination.expanduser().resolve()
    if target.exists() or target.is_relative_to(REPO):
        parser.error("Choose a new directory outside the source checkout")
    if subprocess.run(["git", "cat-file", "-e", BASE], cwd=REPO, capture_output=True).returncode:
        parser.error(f"The pinned public base is missing. Fetch it with: git fetch origin {BASE}")

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".qwen-export-", dir=target.parent) as tmp:
        temp = Path(tmp)
        runtime = temp / "runtime"
        profile = temp / "profile"
        archive = temp / "tree.zip"
        export_tree(BASE, runtime, archive)
        export_tree("HEAD:profiles/qwen", profile, archive, "runtime.patch", "files", "README.md")
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", str(profile / "runtime.patch")],
            cwd=runtime,
            env={**os.environ, "GIT_CEILING_DIRECTORIES": str(temp)},
            check=True,
        )
        shutil.copytree(profile / "files", runtime, dirs_exist_ok=True)
        shutil.copyfile(profile / "README.md", runtime / "README.md")
        runtime.rename(target)
    print(f"Qwen backend exported to {target}")


if __name__ == "__main__":
    main()
