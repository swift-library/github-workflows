#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0 WITH Swift-exception
"""Record a CLI terminal demo script and compare recording.json without rendering SVGs."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import yaml


FIXED_ENV_KEYS = frozenset({
    "HOME", "PATH", "TMPDIR", "LC_ALL", "TERM", "NO_COLOR",
    "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_TERMINAL_PROMPT",
    "GIT_ALLOW_PROTOCOL", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
    "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "GIT_AUTHOR_DATE",
    "GIT_COMMITTER_DATE",
})


def base_environment(home):
    return {
        "HOME": str(home),
        "PATH": f"{home / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
        "TMPDIR": str(home / "tmp"),
        "LC_ALL": "C",
        "TERM": "dumb",
        "NO_COLOR": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "file",
        "GIT_AUTHOR_NAME": "Demo",
        "GIT_AUTHOR_EMAIL": "demo@example.invalid",
        "GIT_COMMITTER_NAME": "Demo",
        "GIT_COMMITTER_EMAIL": "demo@example.invalid",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }


def _inside(root, target, label):
    root_real = Path(root).resolve()
    target_real = Path(target).resolve()
    if not target_real.is_relative_to(root_real):
        raise ValueError(f"{label}: path escapes {root}")
    return target_real


def _home_path(home, raw):
    if Path(raw).is_absolute() or (raw.startswith("~") and raw != "~" and not raw.startswith("~/")):
        raise ValueError(f"{raw}: use a relative path or ~/ inside the sandbox home")
    rel = "." if raw == "~" else raw[2:] if raw.startswith("~/") else raw
    return _inside(home, Path(home) / rel, raw)


def parse_script(path):
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a YAML mapping")
    allowed = {"title", "executable", "env", "files", "copy", "steps", "expect"}
    extra = set(raw) - allowed
    if extra:
        raise ValueError(f"{path}: unsupported keys {sorted(extra)}")
    title = raw.get("title")
    executable = raw.get("executable")
    if not isinstance(title, str) or not title.strip():
        raise ValueError(f"{path}.title: expected a nonempty string")
    if not isinstance(executable, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", executable):
        raise ValueError(f"{path}.executable: expected a bare executable name")
    env = raw.get("env") or {}
    if not isinstance(env, dict):
        raise ValueError(f"{path}.env: expected a mapping")
    for key, value in env.items():
        if key in FIXED_ENV_KEYS:
            raise ValueError(f"{path}.env.{key}: fixed environment key cannot be overridden")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or not isinstance(value, str):
            raise ValueError(f"{path}.env.{key}: invalid environment entry")
    files = raw.get("files") or {}
    if not isinstance(files, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in files.items()):
        raise ValueError(f"{path}.files: expected a string map")
    copy_entries = raw.get("copy") or []
    if not isinstance(copy_entries, list):
        raise ValueError(f"{path}.copy: expected a list")
    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ValueError(f"{path}.steps: expected a nonempty list")
    steps = []
    for index, item in enumerate(steps_raw, 1):
        if not isinstance(item, dict):
            raise ValueError(f"{path} step {index}: expected a mapping")
        if "run" in item:
            if not isinstance(item["run"], str) or not item["run"].strip():
                raise ValueError(f"{path} step {index}.run: expected a nonempty string")
            show = item.get("show", True)
            if not isinstance(show, bool):
                raise ValueError(f"{path} step {index}.show: expected a boolean")
            cwd = item.get("cwd", "~/project")
            if not isinstance(cwd, str) or not cwd:
                raise ValueError(f"{path} step {index}.cwd: expected a string")
            steps.append({"run": item["run"], "cwd": cwd, "show": show})
        elif "write" in item:
            if not isinstance(item["write"], str) or not isinstance(item.get("content"), str):
                raise ValueError(f"{path} step {index}: write step requires string write and content")
            steps.append({"write": item["write"], "content": item["content"]})
        else:
            raise ValueError(f"{path} step {index}: expected run or write")
    if not any("run" in step and step["show"] for step in steps):
        raise ValueError(f"{path}.steps: needs at least one shown run step")
    expect = raw.get("expect") or []
    if not isinstance(expect, list):
        raise ValueError(f"{path}.expect: expected a list")
    return {
        "title": title,
        "executable": executable,
        "env": env,
        "files": files,
        "copy": copy_entries,
        "steps": steps,
        "expect": expect,
    }


def normalize_output(output, home, canonical_home):
    for prefix in sorted({str(home), str(canonical_home)}, key=len, reverse=True):
        output = output.replace(prefix, "~")
    return output[:-1] if output.endswith("\n") else output


def record(script_file, executable, *, timeout=120):
    script_file = Path(script_file).resolve()
    script = parse_script(script_file)
    product = Path(executable).resolve()
    if not product.is_file() or not os.access(product, os.X_OK):
        raise ValueError(f"{executable}: expected an existing regular executable file")
    with tempfile.TemporaryDirectory(prefix="demo-home-") as tmp:
        home = Path(tmp)
        canonical_home = home.resolve()
        for sub in ("project", "bin", "tmp"):
            (home / sub).mkdir()
        (home / "bin" / script["executable"]).symlink_to(product)
        env = {**base_environment(home), **script["env"]}

        def put(rel_path, content):
            target = _home_path(home, rel_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        for rel_path, content in script["files"].items():
            put(rel_path, content)
        for entry in script["copy"]:
            fixture_root = (script_file.parent / "fixture").resolve()
            src = _inside(fixture_root, script_file.parent / entry["from"], entry["from"])
            dst = _home_path(home, entry["to"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dst)
            else:
                shutil.copyfile(src, dst)

        recorded_steps = []
        for index, step in enumerate(script["steps"], 1):
            label = f"{script_file} step {index}"
            if "write" in step:
                put(step["write"], step["content"])
                continue
            cwd = _home_path(home, step["cwd"])
            result = subprocess.run(
                ["/bin/sh", "-c", step["run"]],
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if result.returncode != 0 or result.stderr:
                raise ValueError(
                    f"{label} ({step['run']}): exit {result.returncode}; stderr: {result.stderr or '(empty)'}"
                )
            if step["show"]:
                recorded_steps.append({
                    "command": step["run"],
                    "output": normalize_output(result.stdout, home, canonical_home),
                })

        for expectation in script["expect"]:
            target = _home_path(home, expectation["file"])
            actual = target.read_text(encoding="utf-8")
            if "contains" in expectation:
                if expectation["contains"] not in actual:
                    raise ValueError(f"{script_file} expect {expectation['file']}: contains expectation failed")
            elif "equals" in expectation:
                if actual != expectation["equals"]:
                    raise ValueError(f"{script_file} expect {expectation['file']}: equals expectation failed")
        return {"title": script["title"], "steps": recorded_steps}


def changed_steps(before, after):
    changes = []
    if before.get("title") != after.get("title"):
        changes.append("recording.json: title changed")
    old_steps = before.get("steps", [])
    new_steps = after.get("steps", [])
    for index in range(max(len(old_steps), len(new_steps))):
        old = old_steps[index] if index < len(old_steps) else None
        nxt = new_steps[index] if index < len(new_steps) else None
        if old is None:
            changes.append(f"recording.json: added step {index + 1}: {nxt['command']}")
        elif nxt is None:
            changes.append(f"recording.json: removed step {index + 1}: {old['command']}")
        elif old.get("command") != nxt.get("command") or old.get("output") != nxt.get("output"):
            suffix = f" -> {nxt['command']}" if old.get("command") != nxt.get("command") else ""
            changes.append(f"recording.json: changed step {index + 1}: {old['command']}{suffix}")
    return changes


def unified_diff(before_text, after_text, file_label):
    a = before_text[:-1].split("\n") if before_text.endswith("\n") else before_text.split("\n")
    b = after_text[:-1].split("\n") if after_text.endswith("\n") else after_text.split("\n")
    return "\n".join([
        f"--- {file_label}",
        f"+++ regenerated/{file_label}",
        f"@@ -1,{len(a)} +1,{len(b)} @@",
        *[f"-{line}" for line in a],
        *[f"+{line}" for line in b],
    ])


def check_demo(assets, executable, artifact_dir=None):
    assets_path = Path(assets)
    recording = record(assets_path / "script.yml", executable)
    rendered = json.dumps(recording, indent=2) + "\n"
    committed_path = assets_path / "recording.json"
    before_text = committed_path.read_text(encoding="utf-8") if committed_path.is_file() else None
    if before_text == rendered:
        print(f"{assets}: recording.json matches")
        return 0
    if before_text is not None:
        try:
            for line in changed_steps(json.loads(before_text), recording):
                print(line)
        except (ValueError, KeyError, TypeError) as error:
            print(f"{committed_path}: {error}")
    else:
        print(f"{committed_path}: missing committed recording")
    print(unified_diff(before_text or "", rendered, str(committed_path)))
    if artifact_dir:
        out_dir = Path(artifact_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "recording.json").write_text(rendered, encoding="utf-8")
        print(f"Regenerated recording: {out_dir / 'recording.json'}")
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", required=True, help="Terminal asset directory containing script.yml and recording.json")
    parser.add_argument("--executable", required=True, help="Path to the built CLI executable")
    parser.add_argument("--artifact-dir", help="Optional directory to write regenerated recording.json on drift")
    args = parser.parse_args(argv)
    try:
        return check_demo(args.assets, args.executable, args.artifact_dir)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"check-demo: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
