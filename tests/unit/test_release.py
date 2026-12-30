"""The script that cuts a release when master is pushed. On a repository of its own."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / ".github" / "release.py"
if not SCRIPT.exists():
    pytest.skip("the image has no .github", allow_module_level=True)
spec = importlib.util.spec_from_file_location("release_script", SCRIPT)
release = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = release  # its dataclass looks itself up there
spec.loader.exec_module(release)

CHANGELOG = "# Changelog\n\n## [Unreleased]\n{}\n## [0.1.0] - 2026-12-29\n\n### Added\n\n- All.\n"


def commits(*messages):
    return [release.parse("abc1234", message) for message in messages]


@pytest.mark.parametrize("last, messages, wanted", [
    ("0.1.0", ["fix: a"], "0.1.1"),
    ("0.1.4", ["perf(db): a"], "0.1.5"),
    ("0.1.0", ["revert: a"], "0.1.1"),
    ("0.1.4", ["fix: a", "feat(desktop): b", "docs: c"], "0.2.0"),
    ("0.1.0", ["feat(config)!: a"], "0.2.0"),
    ("0.1.0", ["fix: a\n\nWhy.\n\nBREAKING CHANGE: a key is gone"], "0.2.0"),
    ("1.2.3", ["refactor!: a"], "2.0.0"),
    ("1.2.3", ["feat: a"], "1.3.0"),
    ("0.1.0", ["docs: a", "chore: b", "ci: c", "refactor: d", "test: e", "style: f"], None),
    ("0.1.0", ["docs: how to write BREAKING CHANGE: in a body"], None),
    ("0.1.0", [], None),
])
def test_the_strongest_commit_decides(last, messages, wanted):
    assert release.next_version(last, commits(*messages)) == wanted


@pytest.mark.parametrize("message", ["Update file", "feat:no space", "Feat: a", ""])
def test_what_is_not_a_conventional_commit(message):
    assert release.parse("abc1234", message) is None


def test_the_commits_are_sorted_into_the_sections():
    found = commits("feat(api): one", "fix: two", "docs: three", "chore: four", "ci!: five",
                    "revert: six")
    text, body = release.in_changelog(CHANGELOG.format(""), "0.2.0", "2027-01-02", found)
    assert body == ("### Added\n\n- **api:** one (abc1234)\n\n"
                    "### Changed\n\n- three (abc1234)\n- **Breaking.** five (abc1234)\n\n"
                    "### Fixed\n\n- two (abc1234)\n\n### Removed\n\n- six (abc1234)\n")
    assert text == ("# Changelog\n\n## [Unreleased]\n\n## [0.2.0] - 2027-01-02\n\n" + body
                    + "\n## [0.1.0] - 2026-12-29\n\n### Added\n\n- All.\n")


def test_what_somebody_wrote_comes_first():
    by_hand = "\n### Added\n\n- In my words.\n"
    _, body = release.in_changelog(CHANGELOG.format(by_hand), "0.2.0", "2027-01-02",
                                   commits("feat: one", "chore: two"))
    assert body == "### Added\n\n- In my words.\n\n### Commits\n\n- one (abc1234)\n"


def test_a_changelog_without_a_place_for_it():
    without = CHANGELOG.format("").replace("## [Unreleased]\n\n", "")
    text, _ = release.in_changelog(without, "0.1.1", "2027-01-02", commits("fix: a"))
    assert text.index("[Unreleased]") < text.index("[0.1.1]") < text.index("[0.1.0]")
    for changelog, version in [(CHANGELOG.format(""), "0.1.0"), ("# Changelog\n", "0.1.1")]:
        with pytest.raises(release.Stop):
            release.in_changelog(changelog, version, "2027-01-02", commits("fix: a"))


def test_a_subject_is_text():
    [one] = commits(r"fix: keep `a_b` and <b>_x_</b> $(rm) \1 [link](x)")
    assert one.line() == (r"- keep `a_b` and \<b\>\_x\_\</b\> $(rm) \\1 \[link\](x) (abc1234)")


def test_a_file_without_the_version_is_an_error():
    with pytest.raises(release.Stop, match="pyproject.toml"):
        release.with_version("pyproject.toml", "name = 'x'\n", "0.2.0")


# -- on a repository -------------------------------------------------------------


@pytest.fixture
def git(tmp_path, monkeypatch):
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    for name, value in {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(tmp_path)

    def git(*command):
        return subprocess.run(["git", *command], check=True, text=True,
                              capture_output=True).stdout.strip()

    def commit(message, **files):
        for name, text in files.items():
            Path(name).write_text(text)
        git("add", "-A")
        git("commit", "--allow-empty", "-m", message)
        return git("rev-parse", "HEAD")

    git.commit = commit
    git("init", "-b", "master")
    lock = '[[package]]\nname = "{}"\nversion = "{}"\n'
    for name, text in {
        "pyproject.toml": 'name = "x"\nversion = "0.1.0"\n[tool.mypy]\npython_version = "3.12"\n',
        "src/mela_company_desk/__init__.py": '__version__ = "0.1.0"\n',
        "desktop/src-tauri/Cargo.toml": 'version = "0.1.0"\nrust-version = "1.94"\n',
        "desktop/src-tauri/Cargo.lock": lock.format("a", "0.1.0")
            + lock.format("mela-company-desk", "0.1.0") + lock.format("z", "0.1.0"),
        "CHANGELOG.md": CHANGELOG.format(""),
    }.items():
        Path(name).parent.mkdir(parents=True, exist_ok=True)
        Path(name).write_text(text)
    commit("chore(release): 0.1.0")
    git("tag", "-a", "v0.1.0", "-m", "v0.1.0")
    return git


def test_a_release_writes_every_file(git, capsys):
    git.commit("feat: a thing\n\nWith a body.")
    git.commit("Not conventional")
    assert release.main(["cut", "--dry-run"]) == 0
    assert git("status", "--short") == ""
    assert capsys.readouterr().out == "version=0.2.0\n"
    assert release.main(["cut", "--notes", "../notes.md"]) == 0
    said = capsys.readouterr()
    assert said.out == "version=0.2.0\n"
    assert "Not conventional" in said.err
    assert len(git("status", "--short").splitlines()) == 5
    for name in ("pyproject.toml", "src/mela_company_desk/__init__.py",
                 "desktop/src-tauri/Cargo.toml"):
        assert '"0.2.0"' in Path(name).read_text() and '"0.1.0"' not in Path(name).read_text()
    lock = Path("desktop/src-tauri/Cargo.lock").read_text()
    assert 'name = "mela-company-desk"\nversion = "0.2.0"' in lock and lock.count('"0.1.0"') == 2
    assert "a thing" in Path("../notes.md").read_text()
    # What it did is not a reason to do it again.
    git.commit("chore(release): 0.2.0")
    git("tag", "v0.2.0")
    assert release.main(["cut"]) == 0
    assert capsys.readouterr().out == "version=\n"


def test_nothing_is_written_if_a_file_is_not_as_expected(git, capsys):
    git.commit("fix: a", **{"pyproject.toml": "name = 'x'\n"})
    assert release.main(["cut"]) == 1
    assert "pyproject.toml" in capsys.readouterr().err
    assert git("status", "--short") == ""


def test_the_same_files_are_not_tested_twice(git):
    first = git("rev-parse", "HEAD")
    git("checkout", "-b", "develop")
    done = git.commit("feat: a", a="1")
    git("update-ref", "refs/remotes/origin/develop", done)
    git("checkout", "master")
    # A fast-forward, a merge commit, and a squash.
    for how in (["--ff-only"], ["--no-ff", "-m", "Merge"], ["--squash"]):
        git("reset", "--hard", first)
        git("merge", *how, "develop")
        if how == ["--squash"]:
            git.commit("feat: all of it")
        assert release.tested(lambda sha: sha == done) == done
        # The run failed, has not ended or was never there.
        assert release.tested(lambda sha: False) is None
    # Something else came in with the merge.
    git("reset", "--hard", first)
    git.commit("fix: on master", b="1")
    git("merge", "--no-ff", "-m", "Merge", "develop")
    assert release.tested(lambda sha: True) == git("rev-parse", "HEAD")
    assert release.tested(lambda sha: sha == done) is None


def test_without_a_develop_branch(git):
    assert release.tested(lambda sha: False) is None
