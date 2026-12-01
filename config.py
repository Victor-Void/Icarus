"""config.yaml loading and helpers."""

from __future__ import annotations

import os
from typing import Any

import yaml

from filter import MATCHERS

CONFIG_PATH = "config.yaml"


class ConfigError(RuntimeError):
    pass


def load_config(path: str = CONFIG_PATH) -> dict[str, Any]:
    with open(path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    return cfg


def webhook_url(cfg: dict[str, Any]) -> str:
    url = os.environ.get("WEBHOOK_URL", "").strip() or str(cfg.get("webhook_url") or "").strip()
    if not url:
        raise ConfigError("webhook_url is not set in config.yaml or WEBHOOK_URL env var")
    return url


class _Dumper(yaml.SafeDumper):
    """Block mappings, inline sequences of scalars — matches the hand-written file."""

    def represent_sequence(self, tag, sequence, flow_style=None):
        if flow_style is None and len(sequence) <= 4 and all(
                not isinstance(v, (dict, list)) for v in sequence):
            flow_style = True
        return super().represent_sequence(tag, sequence, flow_style)


def save_config(cfg: dict[str, Any], path: str = CONFIG_PATH) -> None:
    # yaml.safe_dump rewrites the whole file in its own style; this keeps the
    # shape a human wrote (block sites, inline categories). Comments are lost.
    with open(path, "w", encoding="utf-8") as fh:
        yaml.dump(cfg, fh, Dumper=_Dumper, sort_keys=False, allow_unicode=True)


def _check_categories(names: list[str] | None, where: str) -> None:
    for name in names or []:
        if name not in MATCHERS:
            raise ConfigError(
                f"unknown category '{name}' in {where} "
                f"(known: {', '.join(sorted(MATCHERS))})"
            )


def validate_config(cfg: dict[str, Any]) -> None:
    if not cfg.get("sites"):
        raise ConfigError("no sites configured in config.yaml — use 'manage.py add <url>'")
    _check_categories(cfg.get("categories"), "config")
    for site in cfg["sites"]:
        if not site.get("feed_url"):
            raise ConfigError(f"site '{site.get('name', '?')}' is missing feed_url")
        _check_categories(site.get("categories"), f"site '{site.get('name', '?')}'")
    mppf = cfg.get("max_post_per_feed", 0)
    if not isinstance(mppf, int) or mppf < 1:
        raise ConfigError("max_post_per_feed must be >= 1")
    mppr = cfg.get("max_post_per_run", 0)
    if not isinstance(mppr, int) or mppr < 1:
        raise ConfigError("max_post_per_run must be >= 1")
