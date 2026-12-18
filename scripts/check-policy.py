#!/usr/bin/env python3
"""Check event commit messages, PR titles and added source lines."""

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_env


TYPES = "build|chore|ci|docs|feat|fix|perf|refactor|revert|style|test"
SUBJECT = re.compile(rf"(?:{TYPES})(?:\([^()\r\n]+\))?!?: \S[^\r\n]*")
ATTRIBUTION = re.compile(
    r"^\s*(?:Co-authored-by|Signed-off-by|Generated-by|Generated-with|"
    r"Made-with|Assisted-by|Powered-by):", re.IGNORECASE | re.MULTILINE
)
CONFLICT = re.compile(r"^(?:<{7}(?: |$)|={7}$|>{7}(?: |$)|\|{7}(?: |$))")
ZERO = "0" * 40
PRIVATE_PATH = re.compile(r"/(?:Users|home)/[^/\s]+/|[.]workspace/")
PRODUCT = re.compile(r"\b(ChatGPT|Codex|Cursor|Claude)\b", re.I)
PRODUCT_TERMS = frozenset({"chatgpt", "codex", "cursor", "claude"})
TOOL_ATTRIBUTION = re.compile(r"Generated" r" with|cursor\.com|anthropic\.com|claude\.ai|openai\.com", re.I)
# The agents CLI's committed declaration and lock name agent IDs such as codex;
# instruction units under .agent/instructions/ are tracked repository guidance.
AGENT_STATE_FILES = {".agent/agents.yaml", ".agent/agents.resolved"}
AGENT_INSTRUCTIONS = ".agent/instructions/"
PRODUCT_TERM_EXEMPT_PREFIXES = (
    "skills/",
    "plugins/",
    ".agent/",
    ".agents/",
    ".claude-plugin/",
    ".codex/",
    ".cursor-plugin/",
)


def private_execution_file(file):
    name = file.as_posix()
    if name in AGENT_STATE_FILES:
        return False
    if name.startswith(AGENT_INSTRUCTIONS):
        # Private state nested under the units stays private.
        file = Path(name[len(AGENT_INSTRUCTIONS):])
    return (any(part in {".agent", ".workspace"} for part in file.parts)
            or file.name == "PLANS.md" or file.name.endswith(".plan.md"))


def allows_product_terms(file):
    """Documentation, skills and agent configuration may mention AI product names."""
    name = file.as_posix()
    if name in AGENT_STATE_FILES:
        return True
    if file.suffix.lower() in {".md", ".markdown"}:
        return True
    return any(name.startswith(prefix) for prefix in PRODUCT_TERM_EXEMPT_PREFIXES)


def parse_forbidden_hosts(raw):
    hosts = []
    for token in re.split(r"[\s,]+", raw or ""):
        cleaned = token.strip().lower()
        if cleaned:
            hosts.append(cleaned)
    return tuple(dict.fromkeys(hosts))


def content_findings(path, number, text, allow_terms, *, forbidden_hosts=()):
    reasons = []
    if TOOL_ATTRIBUTION.search(text):
        reasons.append("tool attribution")
    if PRIVATE_PATH.search(text):
        reasons.append("private execution path")
    lowered = text.lower()
    leaked = [host for host in forbidden_hosts if host in lowered]
    if leaked:
        reasons.append("forbidden host reference: " + ", ".join(leaked))
    terms = sorted({match.group() for match in PRODUCT.finditer(text)
                    if match.group().lower() not in allow_terms})
    if terms:
        reasons.append("unapproved product/tool term: " + ", ".join(terms))
    return [f"{path}:{number}: {reason}" for reason in reasons]


def commit_findings(sha, record):
    commit = record["commit"]
    findings = []
    if not commit.get("verification", {}).get("verified", False):
        findings.append(f"{sha}: commit is not Verified by GitHub")
    return findings


def api_commit(repository, sha):
    return json.loads(
        subprocess.check_output(
            ["gh", "api", f"repos/{repository}/commits/{sha}"],
            text=True,
            env=github_env.gh_env(),
        )
    )


def git(*arguments):
    return subprocess.check_output(
        ["git", *arguments], text=True, errors="replace", stdin=subprocess.DEVNULL
    )


def git_succeeds(*arguments):
    return subprocess.run(
        ["git", *arguments], stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0


def push_base(event):
    default = event["repository"]["default_branch"]
    if event["ref"] != "refs/heads/" + default:
        return git("rev-parse", "--verify", "refs/remotes/origin/" + default + "^{commit}").strip()

    before = event["before"]
    if not re.fullmatch(r"[0-9a-f]{40}", before):
        raise ValueError("policy requires a full before commit SHA")
    if before != ZERO:
        if not git_succeeds("cat-file", "-e", before + "^{commit}"):
            options = []
            if token := os.environ.get("GH_TOKEN"):
                # Checkout removes its credentials; scope authentication to
                # this fetch without persisting the token in Git config.
                credential = base64.b64encode(("x-access-token:" + token).encode()).decode("ascii")
                server = github_env.server_url()
                options = ["-c", f"http.{server}/.extraheader=AUTHORIZATION: basic " + credential]
            git_succeeds(*options, "fetch", "--no-tags", "origin", before)
        if git_succeeds("cat-file", "-e", before + "^{commit}"):
            # before..after excludes shared history even after a force push.
            return before
    return None


def message_findings(label, message, *, allow_terms=frozenset(), forbidden_hosts=(), check_content=False):
    subject = message.split("\n", 1)[0]
    findings = []
    if not SUBJECT.fullmatch(subject) or subject != subject.rstrip():
        findings.append(f"{label}: expected a Conventional Commit subject ({TYPES})")
    if any(ATTRIBUTION.search(line) for line in message.split("\n")):
        findings.append(f"{label}: forbidden attribution trailer")
    if check_content:
        findings.extend(content_findings(label, 1, subject, allow_terms, forbidden_hosts=forbidden_hosts))
    return findings


def added_findings(patch, *, trailing_blank_start=None, allow_terms=frozenset(), forbidden_hosts=()):
    """Inspect hunk additions, including additions whose text starts with '++'."""
    findings = []
    path = "diff"
    number = None
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            path, number = line, None
        elif line.startswith("+++ ") and number is None:
            path = line[4:]
        elif match := re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", line):
            number = int(match[1])
        elif number is not None and line.startswith("+"):
            content = line[1:]
            if content.rstrip(" \t\r") != content or re.match(r"^[ \t]* \t", content):
                findings.append(f"{path}:{number}: whitespace error")
            if trailing_blank_start is not None and number >= trailing_blank_start and not content.strip():
                findings.append(f"{path}:{number}: added blank line at end of file")
            if CONFLICT.match(content):
                findings.append(f"{path}:{number}: conflict marker")
            if ATTRIBUTION.search(content):
                findings.append(f"{path}:{number}: forbidden attribution trailer")
            findings.extend(content_findings(path, number, content, allow_terms, forbidden_hosts=forbidden_hosts))
            number += 1
        elif number is not None and line.startswith(" "):
            number += 1
    return findings


def source_range(event, event_name):
    if event_name == "pull_request":
        base = event["pull_request"]["base"]["sha"]
        head = event["pull_request"]["head"]["sha"]
    elif event_name == "workflow_dispatch":
        base, head = None, os.environ["GITHUB_SHA"]
    elif event_name == "push" and not event.get("deleted"):
        head = event["after"]
        if not re.fullmatch(r"[0-9a-f]{40}", head) or head == ZERO:
            raise ValueError("policy requires a full, nonzero head commit SHA")
        base = push_base(event)
    else:
        raise ValueError("policy requires a pull_request, workflow_dispatch or non-deletion push")
    commits = (head,) if event_name != "pull_request" and base is None else (base, head)
    if any(not re.fullmatch(r"[0-9a-f]{40}", value) or value == ZERO for value in commits):
        raise ValueError("policy requires full, nonzero source commit SHAs")
    return base, head


def check(event, event_name, *, allow_terms=frozenset(), verify_commits=False, forbidden_hosts=()):
    if event_name == "push" and event.get("deleted"):
        print("::notice::Policy skipped branch deletion push")
        return []
    base, head = source_range(event, event_name)
    findings = []
    if event_name == "pull_request":
        title = event["pull_request"]["title"]
        if "\n" in title or "\r" in title:
            findings.append("PR title: expected a single line")
        findings.extend(message_findings("PR title", title))
        findings.extend(content_findings("PR title", 1, title, allow_terms, forbidden_hosts=forbidden_hosts))
        comparison = git("merge-base", base, head).strip()
    elif event_name == "push" and base is None:
        parents = git("rev-list", "--parents", "-n", "1", head).split()
        comparison = parents[1] if len(parents) > 1 else git("mktree").strip()
    elif event_name == "push" and event["ref"] != "refs/heads/" + event["repository"]["default_branch"]:
        try:
            comparison = git("merge-base", base, head).strip()
        except subprocess.CalledProcessError:
            # An orphan branch has no shared ancestor with the default branch.
            comparison = base
    else:
        comparison = base
    if event_name == "pull_request":
        # Members squash-merge with the PR title as the subject and an empty
        # body, so pull-request commits never reach the default branch. The
        # default-branch push checks the squash commit's message.
        commits = []
    else:
        commits = [head] if base is None else git("rev-list", "--reverse", base + ".." + head).splitlines()
    if event_name == "push":
        if base is None:
            print(f"::notice::Policy push: validating only {head}; previous default-branch tip unavailable or absent")
        else:
            print(f"::notice::Policy push: validating {len(commits)} commits in {base}..{head}")
    for commit in commits:
        message = subprocess.check_output(
            ["git", "show", "-s", "--format=%B", commit], stdin=subprocess.DEVNULL
        ).decode("utf-8", errors="replace")
        if verify_commits:
            findings.extend(commit_findings(commit, api_commit(event["repository"]["full_name"], commit)))
        findings.extend(message_findings(commit, message, allow_terms=allow_terms,
                                         forbidden_hosts=forbidden_hosts, check_content=True))
    if comparison is None:
        # Dispatch supplies a selected commit but no new-change range.
        return findings
    paths = git("diff", "--name-only", "--no-renames", "--diff-filter=ACMT", "-z",
                comparison, head, "--").split("\0")
    for path in filter(None, paths):
        file = Path(path)
        if private_execution_file(file):
            findings.append(f"{path}: private execution file")
        if git("--literal-pathspecs", "ls-tree", head, "--", path).startswith("160000 "):
            continue
        blob = subprocess.check_output(["git", "cat-file", "blob", head + ":" + path])
        # Determine binary content ourselves; consumer attributes cannot hide
        # text from the pinned checker or disable its whitespace rules.
        if b"\0" in blob[:8000]:
            continue
        lines = blob.decode("utf-8", errors="replace").splitlines()
        trailing_blank_start = len(lines) + 1
        while trailing_blank_start > 1 and not lines[trailing_blank_start - 2].strip():
            trailing_blank_start -= 1
        patch = git("--literal-pathspecs", "diff", "--text", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                    "--unified=0", comparison, head, "--", path)
        terms = allow_terms | PRODUCT_TERMS if allows_product_terms(file) else allow_terms
        findings.extend(added_findings(
            patch,
            trailing_blank_start=trailing_blank_start,
            allow_terms=terms,
            forbidden_hosts=forbidden_hosts,
        ))
    return findings


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    verify = os.environ.get("REQUIRE_VERIFIED_COMMITS", "false").strip().lower() == "true"
    findings = check(
        event,
        os.environ["GITHUB_EVENT_NAME"],
        allow_terms={term.strip().lower() for term in os.environ.get("ALLOW_TERMS", "").splitlines() if term.strip()},
        verify_commits=verify,
        forbidden_hosts=parse_forbidden_hosts(os.environ.get("FORBIDDEN_HOSTS", "")),
    )
    # Avoid interpreting source-controlled text as workflow commands.
    for finding in findings:
        print("FAIL " + finding.replace("\n", " | "))
    if not findings:
        print("PASS source policy")
    return int(bool(findings))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"FAIL policy could not complete: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
