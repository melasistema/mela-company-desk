"""What the CI needs to know before it releases, and the release itself.

    python .github/release.py tested            # did exactly these files pass the CI already?
    python .github/release.py cut --dry-run     # what the next release would be; changes nothing
    python .github/release.py cut --notes FILE  # writes the version and the CHANGELOG

The version follows from the Conventional Commits since the last tag. `cut` only writes files: the
workflow commits them, sets the tag and publishes. Standard library only, so that the one job that
may write to the repository installs nothing.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

#: Type → how much of the version it raises, and its section in the CHANGELOG. As in the hook.
BUMP = {"feat": "minor", "fix": "patch", "perf": "patch", "revert": "patch"}
SECTION = {"feat": "Added", "refactor": "Changed", "perf": "Changed", "style": "Changed",
           "docs": "Changed", "fix": "Fixed", "revert": "Removed"}
SECTIONS = ("Added", "Changed", "Fixed", "Removed")

SUBJECT = re.compile(r"(?P<type>[a-z]+)(?:\((?P<scope>[^)]+)\))?(?P<breaking>!)?: (?P<text>.+)")
BREAKING = re.compile(r"^BREAKING[ -]CHANGE: ", re.MULTILINE)

#: Where the version is written. Each pattern has to be there exactly once.
VERSIONS = {
    "pyproject.toml": r'(?m)^(version = ")[^"]+(")',
    "src/mela_company_desk/__init__.py": r'(?m)^(__version__ = ")[^"]+(")',
    "desktop/src-tauri/Cargo.toml": r'(?m)^(version = ")[^"]+(")',
    "desktop/src-tauri/Cargo.lock": r'(name = "mela-company-desk"\nversion = ")[^"]+(")',
}


class Stop(Exception):
    """Something is not as it has to be, so there is no release."""


@dataclass(frozen=True)
class Commit:
    sha: str
    type: str
    scope: str | None
    text: str
    breaking: bool

    def line(self) -> str:
        scope = f"**{self.scope}:** " if self.scope else ""
        breaking = "**Breaking.** " if self.breaking else ""
        return f"- {breaking}{scope}{plain(self.text)} ({self.sha})"


def plain(text: str) -> str:
    """A subject is text. Only what is between backticks may look like code."""
    parts = re.split(r"(`[^`]+`)", text)
    return "".join(part if i % 2 else re.sub(r"([\\`*_\[\]<>])", r"\\\1", part)
                   for i, part in enumerate(parts))


def parse(sha: str, message: str) -> Commit | None:
    """None: not a conventional commit. The hook refuses those, but not everybody has it."""
    found = SUBJECT.fullmatch(message.split("\n", 1)[0].strip())
    if not found:
        return None
    return Commit(sha, found["type"], found["scope"], found["text"],
                  bool(found["breaking"]) or bool(BREAKING.search(message)))


def next_version(last: str, commits: Iterable[Commit]) -> str | None:
    """None: nothing in these commits is worth a release."""
    major, minor, patch = (int(part) for part in last.split("."))
    bumps = {"major" if commit.breaking else BUMP.get(commit.type) for commit in commits}
    # Below 1.0.0 a breaking change is a minor bump: that 1.0.0 is reached is for a person to say.
    if "major" in bumps and major:
        return f"{major + 1}.0.0"
    if bumps & {"major", "minor"}:
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}" if "patch" in bumps else None


def notes(by_hand: str, commits: Iterable[Commit]) -> str:
    """What somebody wrote comes first, and the commits after it as one list. Without it, the
    commits are sorted into the sections."""
    # A breaking change is always listed, whatever its type.
    listed = [(SECTION.get(commit.type, "Changed" if commit.breaking else ""), commit)
              for commit in commits]
    if by_hand.strip():
        lines = [commit.line() for section, commit in listed if section]
        return f"{by_hand.strip()}\n\n### Commits\n\n" + "\n".join(lines) + "\n"
    parts = [f"### {name}\n\n" + "\n".join(commit.line() for section, commit in listed
                                           if section == name)
             for name in SECTIONS if any(section == name for section, _ in listed)]
    return "\n\n".join(parts) + "\n"


def in_changelog(changelog: str, version: str, day: str,
                 commits: Iterable[Commit]) -> tuple[str, str]:
    """The CHANGELOG with the new section under an empty "Unreleased", and that section alone."""
    if f"\n## [{version}]" in changelog:
        raise Stop(f"CHANGELOG.md has a section for {version} already")
    first = re.search(r"(?m)^## \[", changelog)
    if not first:
        raise Stop("CHANGELOG.md has no section to put the new one above")
    head, rest = changelog[:first.start()], changelog[first.start():]
    by_hand = ""
    if waiting := re.match(r"## \[Unreleased\][^\n]*\n(.*?)(?=^## \[|\Z)", rest, re.S | re.M):
        by_hand, rest = waiting[1], rest[waiting.end():]
    body = notes(by_hand, commits)
    text = f"{head}## [Unreleased]\n\n## [{version}] - {day}\n\n{body}\n{rest}"
    return text.rstrip() + "\n", body


def with_version(name: str, text: str, version: str) -> str:
    text, count = re.subn(VERSIONS[name], rf"\g<1>{version}\g<2>", text)
    if count != 1:
        raise Stop(f"{name} has {count} places for the version, and it should have one")
    return text


# -- git and GitHub --------------------------------------------------------------


def run(*command: str) -> str:
    return subprocess.run(command, check=True, text=True, capture_output=True).stdout.strip()


def commits_since(tag: str) -> list[Commit]:
    """Newest first. Merges say nothing that the commits in them do not."""
    found = run("git", "log", "--no-merges", "-z", "--format=%h%n%B", f"{tag}..HEAD")
    commits = []
    for one in filter(None, found.split("\0")):
        sha, message = one.split("\n", 1)
        commit = parse(sha, message)
        if commit is None:
            print(f"left out, not a conventional commit: {sha} {message.splitlines()[0]}",
                  file=sys.stderr)
        elif commit.scope != "release":
            commits.append(commit)
    return commits


def cut(dry_run: bool, notes_to: Path | None) -> str | None:
    """The new version, once its files are written. None: there is nothing to release."""
    tag = run("git", "describe", "--tags", "--abbrev=0", "--match", "v[0-9]*")
    commits = commits_since(tag)
    version = next_version(tag.removeprefix("v"), commits)
    if version is None:
        return None
    today = datetime.datetime.now(datetime.UTC).date().isoformat()
    # All of it is worked out before anything is written.
    changelog, body = in_changelog(Path("CHANGELOG.md").read_text("utf-8"), version, today, commits)
    files = {name: with_version(name, Path(name).read_text("utf-8"), version) for name in VERSIONS}
    if dry_run:
        print(f"{tag} -> v{version}\n\n{body}", file=sys.stderr)
        return version
    for name, text in {**files, "CHANGELOG.md": changelog}.items():
        Path(name).write_text(text, "utf-8")
    if notes_to:
        notes_to.write_text(body, "utf-8")
    return version


def passed(sha: str) -> bool:
    """Whether the CI went through for a push of this commit. A run that was started by a pull
    request tested the merge and not the commit, so it does not count."""
    found = json.loads(run("gh", "api", "--method", "GET",
                           f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/workflows/ci.yml/runs",
                           "-f", f"head_sha={sha}", "-f", "event=push", "-f", "status=success"))
    return bool(found["total_count"])


def tested(passed: Callable[[str], bool] = passed) -> str | None:
    """A commit with exactly the files of this one that went through the CI."""
    near = run("git", "rev-list", "--parents", "-n1", "HEAD").split()
    try:
        near.append(run("git", "rev-parse", "--verify", "--quiet", "origin/develop"))
    except subprocess.CalledProcessError:
        pass  # there is no such branch

    def files(sha: str) -> str:
        return run("git", "rev-parse", f"{sha}^{{tree}}")

    return next((sha for sha in dict.fromkeys(near)
                 if files(sha) == files("HEAD") and passed(sha)), None)


def main(given: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("tested")
    cutting = commands.add_parser("cut")
    cutting.add_argument("--dry-run", action="store_true")
    cutting.add_argument("--notes", type=Path)
    args = parser.parse_args(given)
    try:
        if args.command == "tested":
            sha = tested()
            print(f"these files passed as {sha}" if sha else "these files were not tested yet",
                  file=sys.stderr)
            print(f"same={'true' if sha else 'false'}")
        else:
            version = cut(args.dry_run, args.notes)
            if version is None:
                print("nothing to release", file=sys.stderr)
            print(f"version={version or ''}")
    except Stop as problem:
        print(f"::error::{problem}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as problem:
        print(f"::error::{' '.join(problem.cmd[:3])}: {problem.stderr.strip()}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
