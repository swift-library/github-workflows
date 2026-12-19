# SPDX-License-Identifier: Apache-2.0 WITH Swift-exception
"""Resolve GitHub instance URLs and gh CLI environment for github.com and GHES."""

import os
from urllib.parse import urlsplit


def server_url(env=None):
    source = os.environ if env is None else env
    return source.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")


def host(env=None):
    return urlsplit(server_url(env)).netloc


def api_url(env=None):
    source = os.environ if env is None else env
    if value := source.get("GITHUB_API_URL"):
        return value.rstrip("/")
    current_host = host(source)
    return "https://api.github.com" if current_host == "github.com" else f"{server_url(source)}/api/v3"


def gh_env(base_env=None):
    env = dict(os.environ if base_env is None else base_env)
    current_host = host(env)
    if current_host and current_host != "github.com":
        env["GH_HOST"] = current_host
        token = env.get("GH_ENTERPRISE_TOKEN") or env.get("GH_TOKEN") or env.get("GITHUB_TOKEN")
        if token:
            env["GH_ENTERPRISE_TOKEN"] = token
    return env
