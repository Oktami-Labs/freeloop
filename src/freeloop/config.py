"""Settings: defaults, ~/.freeloop/config.json, and checks that fail loudly on a typo instead of running with a guess."""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DEFAULTS: dict[str, Any] = {
    # model and service
    "model": "anthropic/claude-opus-5.5",
    "reasoning_effort": "high",          # sent as OpenRouter's reasoning.effort when the model supports it
    "api_base": "https://openrouter.ai/api/v1",
    "api_key_env": "OPENROUTER_API_KEY",
    "provider": None,                    # OpenRouter provider routing, e.g. {"order": ["anthropic"]}
    "request_extra": None,               # extra request fields; they win over everything the harness sets
    "max_output_tokens": None,           # null: the model's own limit, from the OpenRouter catalog
    "cache_control": "auto",             # auto: cache breakpoints for anthropic/* models; true; false
    "keep_reasoning": True,              # keep reasoning (and reasoning_details) in the transcript and send it back
    # the bash tool
    "bash_timeout_s": 120,               # how long a command runs when the model does not say
    "login_shell": True,                 # bash -lc (profile PATH) instead of bash -c
    "tool_output_max_chars": 40000,      # longer output is cut in the middle; the full output stays on disk
    "pass_api_key_to_shell": False,      # commands do not see the API key unless this is true
    "web_search": False,                # provider-hosted, on demand (can cost extra on OpenRouter)
    "mcp_servers": {},                   # opt-in tool servers (stdio or Streamable HTTP)
    # budgets (checked before every model call)
    "max_turns": None,                   # per run; headless runs default to 1000
    "max_cost_usd": None,                # for the whole session
    # the per-turn meter
    "status_line": True,
    # network
    "request_max_retries": 10,           # retries for 408/429/5xx, dropped connections and cut-off streams
    "retry_budget_s": 900,               # most seconds spent waiting between retries of one model call
    "retry_base_s": 1.0,                 # first backoff; doubles up to 60 s, with jitter; Retry-After wins
    "stream_idle_timeout_s": 300,        # seconds without a byte from the service before the call is retried
}

MCP_TIMEOUT_S = 60
HEADLESS_MAX_TURNS = 1000
EFFORTS = (None, "none", "minimal", "low", "medium", "high", "xhigh", "max")


class ConfigError(Exception):
    pass


def home() -> Path:
    return Path(os.environ.get("FREELOOP_HOME") or Path.home() / ".freeloop")


def _int(cfg: dict[str, Any], key: str, lo: int, hi: int | None = None, nullable: bool = False) -> None:
    v = cfg[key]
    if v is None and nullable:
        return
    if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v or v < lo or (hi is not None and v > hi):
        rng = f"{lo}..{hi}" if hi is not None else f">= {lo}"
        raise ConfigError(f"{key} must be an integer {rng}{' or null' if nullable else ''}, got {json.dumps(v)}")
    cfg[key] = int(v)


def _check_mcp(servers: Any) -> None:
    if not isinstance(servers, dict):
        raise ConfigError("mcp_servers must be an object keyed by server name")
    for name, spec in servers.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ConfigError("mcp_servers names must use only letters, digits, underscores and hyphens")
        where = f"mcp_servers.{name}"
        if not isinstance(spec, dict) or ("command" in spec) == ("url" in spec):
            raise ConfigError(f"{where}: specify exactly one of command (stdio) or url (Streamable HTTP)")
        stdio = "command" in spec
        allowed = {"command", "args", "env"} if stdio else {"url", "headers"}
        unknown = set(spec) - allowed - {"timeout_s"}
        if unknown:
            raise ConfigError(f"{where}: unknown setting(s) {', '.join(sorted(unknown))}")
        timeout = spec.get("timeout_s", MCP_TIMEOUT_S)
        if type(timeout) is not int or not 1 <= timeout <= 86400:
            raise ConfigError(f"{where}.timeout_s must be an integer from 1 to 86400")
        if stdio:
            if not isinstance(spec["command"], str) or not spec["command"].strip() or "\0" in spec["command"]:
                raise ConfigError(f"{where}.command must be a non-empty executable name or path")
            args = spec.get("args", [])
            if not isinstance(args, list) or not all(isinstance(s, str) and "\0" not in s for s in args):
                raise ConfigError(f"{where}.args must be a list of strings without NULs")
        else:
            try:
                url = spec["url"]
                parsed = urlsplit(url)
                valid = (isinstance(url, str) and parsed.scheme in ("http", "https") and parsed.hostname
                         and parsed.username is None and not parsed.fragment and not re.search(r"[\s\x00-\x1f]", url))
                _ = parsed.port  # checks the range and spelling
            except (TypeError, AttributeError, ValueError):
                valid = False
            if not valid:
                raise ConfigError(f"{where}.url must be an absolute http(s) URL without userinfo or a fragment")
        key = "env" if stdio else "headers"
        values = spec.get(key, {})
        pattern = r"[A-Za-z_][A-Za-z0-9_]*" if stdio else r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
        if not isinstance(values, dict) or not all(re.fullmatch(pattern, k) and isinstance(v, str) and "\0" not in v
                                                   and (stdio or not re.search(r"[\r\n]", v)) for k, v in values.items()):
            raise ConfigError(f"{where}.{key} must map valid names to string values")


def check(cfg: dict[str, Any]) -> dict[str, Any]:
    _check_mcp(cfg["mcp_servers"])
    if type(cfg["web_search"]) is not bool:
        raise ConfigError("web_search must be true or false")
    if not isinstance(cfg.get("model"), str) or not cfg["model"].strip():
        raise ConfigError("model must be an OpenRouter model id, e.g. anthropic/claude-opus-5.5")
    if cfg["reasoning_effort"] not in EFFORTS:
        raise ConfigError(f"reasoning_effort must be one of {', '.join(str(e) for e in EFFORTS[1:])} or null")
    for key in ("provider", "request_extra"):
        if cfg[key] is not None and not isinstance(cfg[key], dict):
            raise ConfigError(f"{key} must be a JSON object or null")
    if cfg["cache_control"] not in ("auto", True, False):
        raise ConfigError('cache_control must be "auto", true or false')
    _int(cfg, "bash_timeout_s", 1, 86400)
    _int(cfg, "tool_output_max_chars", 1000)
    _int(cfg, "max_turns", 1, nullable=True)
    _int(cfg, "max_output_tokens", 1, nullable=True)
    _int(cfg, "request_max_retries", 0, 100)
    cost = cfg["max_cost_usd"]
    if cost is not None and (type(cost) not in (int, float) or cost <= 0 or
                             (isinstance(cost, float) and not math.isfinite(cost))):
        raise ConfigError("max_cost_usd must be a finite positive number or null")
    for key in ("retry_budget_s", "retry_base_s", "stream_idle_timeout_s"):
        if isinstance(cfg[key], bool) or not isinstance(cfg[key], (int, float)) or cfg[key] < 0:
            raise ConfigError(f"{key} must be a number >= 0")
    if cfg["stream_idle_timeout_s"] <= 0:
        raise ConfigError("stream_idle_timeout_s must be greater than 0")
    return cfg


def load(root: Path) -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    path = root / "config.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path}: line {exc.lineno}, column {exc.colno}: {exc.msg}") from None
        if not isinstance(data, dict):
            raise ConfigError(f"{path}: expected a JSON object")
        unknown = sorted(set(data) - set(DEFAULTS))
        if unknown:
            raise ConfigError(f"{path}: unknown setting(s) {', '.join(unknown)}; known: {', '.join(DEFAULTS)}")
        cfg.update(data)
    try:
        return check(cfg)
    except ConfigError as exc:
        raise ConfigError(f"{path}: {exc}") from None


# ---- remembered choices (/model, /effort): ~/.freeloop/state.json, written by freeloop, not by hand ------------- #
def remembered(root: Path) -> dict[str, Any]:
    try:
        data = json.loads((root / "state.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def remember(root: Path, **values: Any) -> None:
    data = remembered(root)
    data.update(values)
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / f"state.json.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, root / "state.json")
