"""Resolve Git refs for uv and unpack editable sources into this environment."""

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

VENV = Path(sys.argv[1])
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "onadata/git"
OFFLINE = os.environ.get("UV_OFFLINE", "").lower() in ("1", "true", "yes")
REFRESH = os.environ.get("REFRESH_GIT") == "1"
GIT = re.compile(
    r"(-e |[\w.-]+ @ )git\+(\S+)@([^@#\s]+)(?:#egg=[\w.-]+)?"
)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def resolve(match):
    prefix, url, ref = match.groups()
    editable = prefix == "-e "
    if not editable and re.fullmatch("[a-fA-F0-9]{40}", ref):
        return match[0]

    key = hashlib.sha256(f"{url}@{ref}".encode()).hexdigest()
    repo = CACHE / key
    cached = "refs/onadata/cached"
    if not (repo / "HEAD").exists() and not OFFLINE:
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "--bare", "-q")
    if REFRESH or not repo.exists() or subprocess.run(
        ["git", "-C", repo, "show-ref", "--verify", "--quiet", cached]
    ).returncode:
        if OFFLINE:
            sys.exit(f"Cannot fetch {url}@{ref} offline. Run make test-setup online.")
        git(repo, "fetch", "--quiet", "--depth=1", "--no-tags", "--", url,
            f"+{ref}:{cached}")

    commit = git(repo, "rev-parse", cached + "^{commit}")
    if not editable:
        return f"{prefix}git+{url}@{commit}"

    # uv accepts editable directories, but not editable Git URLs.
    source = VENV / "src" / commit
    if not source.exists():
        source.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=source.parent) as tmp:
            archive = Path(tmp).resolve() / "source.tar"
            git(repo, "archive", "-o", archive, commit)
            subprocess.run(["tar", "-xf", archive, "-C", tmp], check=True)
            archive.unlink()
            Path(tmp).rename(source)
    return f"-e {source.absolute().as_uri()}"


resolved = {}
for filename in sys.argv[2:]:
    path = Path(filename)
    lines = []
    for line in path.read_text().splitlines():
        match = GIT.fullmatch(line)
        if match and line not in resolved:
            resolved[line] = resolve(match)
        lines.append(resolved.get(line, line))
    (VENV / path.name).write_text("\n".join(lines) + "\n")
