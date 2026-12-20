#!/usr/bin/env python3
"""Verify an annotated bare SemVer release tag and publish notes from its accepted source."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_env


RELEASE_TAG = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:alpha|beta|rc)\.[1-9][0-9]*)?"
)

_SWIFT_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.S)
_PACKAGE_START = re.compile(r"\.package\s*\(")
_UNVERSIONED_DEP = re.compile(r"\b(branch|revision|path)\s*:")


def _strip_swift_comments_and_strings(text):
    return _SWIFT_TOKEN.sub(lambda m: '""' if m.group(0).startswith('"') else "", text)


def _package_calls(text):
    for match in _PACKAGE_START.finditer(text):
        depth, start, index = 1, match.end(), match.end()
        while index < len(text) and depth > 0:
            if text[index] == "(":
                depth += 1
            elif text[index] == ")":
                depth -= 1
            index += 1
        if depth == 0:
            yield text[start : index - 1]


def check_release_dependencies(root):
    manifest = root / "Package.swift"
    if not manifest.is_file():
        return
    stripped = _strip_swift_comments_and_strings(manifest.read_text(encoding="utf-8"))
    for args_text in _package_calls(stripped):
        bad = _UNVERSIONED_DEP.search(args_text)
        if bad:
            raise ValueError(
                f"Release Package.swift must not contain {bad.group(1)}-based dependencies"
            )


def api(path):
    return json.loads(
        subprocess.check_output(
            ["gh", "api", "--method", "GET", path],
            text=True,
            env=github_env.gh_env(),
        )
    )


def authenticate(root, repository, tag, accepted, scratch):
    if not re.fullmatch(r"[0-9a-f]{40}", accepted):
        raise ValueError("accepted_commit must be a full commit SHA")
    if not RELEASE_TAG.fullmatch(tag):
        raise ValueError("Expected a bare SemVer release tag")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    if git("rev-parse", "HEAD") != accepted:
        raise ValueError("Checkout does not match accepted_commit")
    ref = "refs/tags/" + tag
    if git("cat-file", "-t", ref) != "tag" or git("rev-parse", ref + "^{commit}") != accepted:
        raise ValueError("Annotated release tag must resolve to accepted_commit")
    record = api(f"repos/{repository}/git/tags/" + git("rev-parse", ref))
    if record["object"]["type"] != "commit" or record["object"]["sha"] != accepted:
        raise ValueError("GitHub tag identity differs from the accepted commit")
    scratch.mkdir(parents=True, exist_ok=True)
    declaration = json.loads((root / ".github/release.json").read_text())
    if declaration["repository"] != repository:
        raise ValueError("Release declaration does not identify the caller repository")
    check_release_dependencies(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--accepted-commit", required=True)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()
    root, scratch = args.root.resolve(), args.scratch.resolve()
    authenticate(root, args.repository, args.tag, args.accepted_commit, scratch)
    notes = scratch / "notes.md"
    subprocess.run(
        [
            os.sys.executable,
            str(Path(__file__).with_name("validate-version")),
            "--root",
            str(root),
            "--tag",
            args.tag,
            "--require-clean",
            "--notes",
            str(notes),
        ],
        check=True,
    )
    if args.publish:
        env = github_env.gh_env()
        existing = subprocess.run(
            ["gh", "release", "view", args.tag, "--repo", args.repository, "--json", "body,isDraft,assets"],
            capture_output=True,
            text=True,
            env=env,
        )
        if existing.returncode == 0:
            release = json.loads(existing.stdout)
            if release["body"].strip() != notes.read_text().strip() or release["assets"]:
                raise ValueError("Existing release differs from the accepted notes or has assets")
            if release["isDraft"]:
                subprocess.run(
                    ["gh", "release", "edit", args.tag, "--repo", args.repository, "--draft=false"],
                    check=True,
                    env=env,
                )
        else:
            subprocess.run(
                [
                    "gh",
                    "release",
                    "create",
                    args.tag,
                    "--repo",
                    args.repository,
                    "--verify-tag",
                    "--title",
                    args.tag,
                    "--notes-file",
                    str(notes),
                    *(["--prerelease"] if "-" in args.tag else []),
                ],
                check=True,
                env=env,
            )


if __name__ == "__main__":
    main()
