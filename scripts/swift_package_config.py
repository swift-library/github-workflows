#!/usr/bin/env python3
"""Validate a member declaration and emit the shared workflow's job matrices."""

import argparse
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
from urllib.request import Request, urlopen
import uuid

from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parent))
import github_env

ROOT = Path(__file__).resolve().parents[1]
JOBS = ('compiler', 'format', 'linux', 'apple', 'docs', 'demo', 'commands')
ZERO_SHA = '0' * 40
MAX_COMPARE_FILES = 300
DOC_ONLY_ROOT_FILES = frozenset({
    'README.md', 'CHANGELOG.md', 'LICENSE', 'LICENSE.txt', 'LICENSE.md',
    'NOTICE', 'CONTRIBUTING.md', 'SECURITY.md', 'SUPPORT.md', 'AGENTS.md',
    '.gitignore', '.github/dependabot.yml',
})


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate configuration key: ' + key)
        value[key] = item
    return value


def read_json(path):
    return json.loads(Path(path).read_text(), object_pairs_hook=unique_object)


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]+\.[0-9]+(?:\.[0-9]+)?', value):
        raise ValueError('Expected a Swift major.minor or major.minor.patch version')
    return tuple(map(int, value.split('.'))) + (0,) * (3 - len(value.split('.')))


def inside(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('Configuration path escapes the repository: ' + relative)
    return path


def validate(config, root=None):
    schema = read_json(ROOT / 'schemas/swift-package.schema.json')
    errors = sorted(Draft202012Validator(schema).iter_errors(config), key=lambda e: str(e.json_path))
    if errors:
        raise ValueError('; '.join(f'{e.json_path}: {e.message}' for e in errors))
    for entries in (config['compilers'], config.get('commands', []),
                    *config.get('platforms', {}).values()):
        names = [entry['name'] for entry in entries]
        if len(names) != len(set(names)):
            raise ValueError('Matrix names must be unique within each job')
    if root is not None:
        root = Path(root).resolve()
        package = inside(root, config.get('package_directory', '.'))
        for path in config.get('format', {}).get('paths', ['Package.swift', 'Sources', 'Tests']):
            inside(package, path)
        if 'demo' in config:
            inside(root, config['demo'].get('script', '.github/assets/terminal/script.yml'))
    return config


def load(root):
    root = Path(root).resolve()
    return validate(read_json(root / '.github/swift-package.json'), root)


def matrices(config):
    latest = config['compilers'][-1]
    default = {key: latest.get(key, '') for key in ('runner', 'xcode', 'swift')}
    result = {'compiler': config['compilers'], 'format': [{**default, 'name': 'format'}]}
    platforms = config.get('platforms', {})
    result['linux'] = platforms.get('linux', [])
    result['apple'] = [{**default, **entry} for entry in platforms.get('apple', [])]
    for job in ('docs', 'demo'):
        result[job] = [{**default, 'name': job, **config[job]}] if job in config else []
    result['commands'] = [{**default, **entry} for entry in config.get('commands', [])]
    # An explicit Xcode override uses that Xcode's bundled compiler unless the
    # compiler entry itself requested the supplemental toolchain.
    for job in ('apple', 'commands'):
        for original, entry in zip(platforms.get(job, []) if job == 'apple' else config.get(job, []), result[job]):
            if 'xcode' in original:
                entry['swift'] = ''
    return result


def normalize_repo_path(path):
    while path.startswith('./'):
        path = path[2:]
    return path.lstrip('/')


def is_doc_only_path(path):
    normalized = normalize_repo_path(path)
    if normalized in DOC_ONLY_ROOT_FILES:
        return True
    if normalized in {'facet.yaml', 'facet.lock'} or normalized.startswith(('.agent/', '.agents/', 'Documentation/Assets/')):
        return True
    parts = Path(normalized).parts
    if normalized.startswith('Documentation/') and normalized.endswith('.md') and not any(part.endswith('.docc') for part in parts):
        return True
    return False


def is_docc_path(path):
    return any(part.endswith('.docc') for part in Path(normalize_repo_path(path)).parts)


def is_demo_asset_path(path):
    return normalize_repo_path(path).startswith('.github/assets/terminal/')


def compare_paths(repository, base, head, token=None, *, opener=urlopen):
    """Fetch changed file paths for base...head via the GitHub Compare API; return None to fail closed."""
    if not repository or not re.fullmatch(r'[0-9a-f]{40}', base or '') or not re.fullmatch(r'[0-9a-f]{40}', head or ''):
        return None
    if base == ZERO_SHA or head == ZERO_SHA:
        return None
    url = f'{github_env.api_url()}/repos/{repository}/compare/{base}...{head}'
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'swift-package-configure'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    try:
        with opener(Request(url, headers=headers), timeout=30) as response:
            payload = json.load(response)
    except (HTTPException, OSError, ValueError):
        return None
    files = payload.get('files')
    if not isinstance(files, list) or not files or len(files) >= MAX_COMPARE_FILES:
        return None
    paths = []
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get('filename'), str) or not item['filename']:
            return None
        paths.append(item['filename'])
        previous = item.get('previous_filename')
        if isinstance(previous, str) and previous:
            paths.append(previous)
    return paths


def select_jobs(declared_jobs, *, changed_paths=None, full_validation=False, event_name='', ref_type=''):
    """Select which declared jobs must run; fail closed to all declared jobs whenever unsure."""
    declared_set = [job for job in JOBS if job in declared_jobs]
    if full_validation:
        return declared_set, 'full validation requested'
    if ref_type == 'tag':
        return declared_set, 'release tag event requires full validation'
    if event_name == 'workflow_dispatch':
        return declared_set, 'workflow_dispatch requires full validation'
    if changed_paths is None:
        return declared_set, 'diff unavailable or truncated (fail-closed full validation)'
    if not changed_paths:
        return declared_set, 'empty diff list (fail-closed full validation)'

    selected = set()
    for raw_path in changed_paths:
        path = normalize_repo_path(raw_path)
        if is_doc_only_path(path):
            continue
        if path == '.swift-format' and 'format' in declared_set:
            selected.add('format')
            continue
        if is_docc_path(path) and 'docs' in declared_set:
            selected.add('docs')
            continue
        if is_demo_asset_path(path) and 'demo' in declared_set:
            selected.add('demo')
            continue
        return declared_set, f'full validation triggered by {path}'

    ordered = [job for job in declared_set if job in selected]
    if not ordered:
        return [], 'docs/metadata-only change; skipping build/test jobs'
    return ordered, 'targeted validation for ' + ', '.join(ordered)


def event_changed_paths(env=None, *, opener=urlopen):
    source = os.environ if env is None else env
    event_name = source.get('GITHUB_EVENT_NAME', '')
    event_path = source.get('GITHUB_EVENT_PATH', '')
    repository = source.get('GITHUB_REPOSITORY', '')
    token = source.get('GH_TOKEN') or source.get('GITHUB_TOKEN') or source.get('GH_ENTERPRISE_TOKEN')
    if not event_path or not Path(event_path).is_file():
        return None
    try:
        event = json.loads(Path(event_path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if event_name == 'pull_request':
        pr = event.get('pull_request') or {}
        base = (pr.get('base') or {}).get('sha')
        head = (pr.get('head') or {}).get('sha')
        return compare_paths(repository, base, head, token, opener=opener)
    if event_name == 'push':
        if event.get('deleted'):
            return None
        return compare_paths(repository, event.get('before'), event.get('after'), token, opener=opener)
    return None


def outputs(config, *, changed_paths=None, full_validation=False, event_name='', ref_type=''):
    job_matrices = matrices(config)
    declared_jobs = [job for job, entries in job_matrices.items() if entries]
    if changed_paths is None and not full_validation and not event_name and not ref_type:
        selected_jobs, reason = declared_jobs, 'default full validation'
    else:
        selected_jobs, reason = select_jobs(
            declared_jobs,
            changed_paths=changed_paths,
            full_validation=full_validation,
            event_name=event_name,
            ref_type=ref_type,
        )
    result = {
        'timeout': config.get('timeout_minutes', 45),
        'declared': ['configure', *declared_jobs],
        'selected': ['configure', *selected_jobs],
        'selection_reason': reason,
    }
    for job, entries in job_matrices.items():
        result[job] = {'include': entries}
        result[job + '_declared'] = bool(entries)
        result[job + '_selected'] = job in selected_jobs
    return result


def write_summary(result):
    summary_path = os.environ.get('GITHUB_STEP_SUMMARY')
    if not summary_path:
        return
    declared = [job for job in result['declared'] if job != 'configure']
    selected = [job for job in result['selected'] if job != 'configure']
    skipped = [job for job in declared if job not in selected]
    lines = [
        '### Validation Selection',
        f"- **Reason**: {result['selection_reason']}",
        f"- **Selected jobs**: {', '.join(selected) if selected else 'none (docs/metadata-only)'}",
        f"- **Skipped jobs**: {', '.join(skipped) if skipped else 'none'}",
        '',
    ]
    with Path(summary_path).open('a', encoding='utf-8') as stream:
        stream.write('\n'.join(lines))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--github-output', type=Path)
    parser.add_argument('--full-validation', action='store_true')
    args = parser.parse_args()
    event_name = os.environ.get('GITHUB_EVENT_NAME', '')
    ref_type = os.environ.get('GITHUB_REF_TYPE', '')
    full = args.full_validation or os.environ.get('FULL_VALIDATION', '').strip().lower() == 'true'
    changed = None
    if not full and event_name in {'pull_request', 'push'} and ref_type != 'tag':
        changed = event_changed_paths()
    result = outputs(
        load(args.root),
        changed_paths=changed,
        full_validation=full,
        event_name=event_name,
        ref_type=ref_type,
    )
    release = args.root / '.github/release.json'
    result['minimum'] = read_json(release)['minimum_swift'] if release.exists() else ''
    if release.exists():
        version(result['minimum'])
    result['execution'] = uuid.uuid4().hex
    write_summary(result)
    if args.github_output:
        with args.github_output.open('a') as stream:
            for key, value in result.items():
                print(key + '=' + (value if isinstance(value, str) else json.dumps(value, separators=(',', ':'))), file=stream)
    else:
        print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit('Configuration: ' + str(error))
