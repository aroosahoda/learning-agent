"""Configuration loading with strict validation (Phase 1.4)."""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

MAX_CONFIG_BYTES = 64 * 1024
MAX_EVENT_BYTES_LIMIT = 64 * 1024
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class MasteryConfig:
    pass_threshold: float = 0.85


@dataclass(frozen=True)
class ProbeConfig:
    min_questions_per_strand: int = 2
    max_questions_per_strand: int = 4


@dataclass(frozen=True)
class FsrsConfig:
    desired_retention: float = 0.90
    maximum_interval_days: int = 365


@dataclass(frozen=True)
class ResearchConfig:
    min_independent_sources: int = 2
    source_allowlist: tuple[str, ...] = ()
    ttl_days_time_sensitive: int = 7
    ttl_days_default: int = 90


@dataclass(frozen=True)
class LoggingConfig:
    max_event_bytes: int = 16384


@dataclass(frozen=True)
class Config:
    mastery: MasteryConfig = field(default_factory=MasteryConfig)
    probe: ProbeConfig = field(default_factory=ProbeConfig)
    fsrs: FsrsConfig = field(default_factory=FsrsConfig)
    research: ResearchConfig = field(default_factory=ResearchConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)


_SECTIONS: dict[str, type] = {
    "mastery": MasteryConfig,
    "probe": ProbeConfig,
    "fsrs": FsrsConfig,
    "research": ResearchConfig,
    "logging": LoggingConfig,
}


def _int(section: str, key: str, v: Any, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ConfigError(f"[{section}] {key} must be an integer in [{lo}, {hi}], got {v!r}")
    return v


def _float(section: str, key: str, v: Any, lo: float, hi: float) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo < v <= hi:
        raise ConfigError(f"[{section}] {key} must be a number in ({lo}, {hi}], got {v!r}")
    return float(v)


def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    raw = data.get(name, {})
    if not isinstance(raw, dict):
        raise ConfigError(f"[{name}] must be a TOML table/section, got {type(raw).__name__}")
    return raw


def _check_keys(section: str, cls: type, raw: dict[str, Any]) -> None:
    known = {f.name for f in fields(cls)}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"[{section}] unknown key(s): {sorted(unknown)}")


def parse_config(data: dict[str, Any]) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("config root must be a TOML table")
    unknown = set(data) - set(_SECTIONS)
    if unknown:
        raise ConfigError(f"unknown section(s): {sorted(unknown)}")

    m = _section(data, "mastery")
    p = _section(data, "probe")
    f = _section(data, "fsrs")
    r = _section(data, "research")
    lg = _section(data, "logging")

    for name, raw in (("mastery", m), ("probe", p), ("fsrs", f), ("research", r), ("logging", lg)):
        _check_keys(name, _SECTIONS[name], raw)

    allow = r.get("source_allowlist", [])
    if not isinstance(allow, list) or not all(isinstance(h, str) for h in allow):
        raise ConfigError("[research] source_allowlist must be a list of hostnames")
    for h in allow:
        if not _HOST_RE.fullmatch(h):
            raise ConfigError(
                f"[research] source_allowlist entry {h!r} must be a bare lowercase hostname (no scheme/path/port)"
            )

    mastery = MasteryConfig(
        pass_threshold=_float(
            "mastery", "pass_threshold", m.get("pass_threshold", MasteryConfig.pass_threshold), 0.5, 1.0
        )
    )
    lo = _int(
        "probe",
        "min_questions_per_strand",
        p.get("min_questions_per_strand", ProbeConfig.min_questions_per_strand),
        1,
        20,
    )
    hi = _int(
        "probe",
        "max_questions_per_strand",
        p.get("max_questions_per_strand", ProbeConfig.max_questions_per_strand),
        1,
        20,
    )
    if lo > hi:
        raise ConfigError("[probe] min_questions_per_strand must be <= max_questions_per_strand")
    probe = ProbeConfig(min_questions_per_strand=lo, max_questions_per_strand=hi)
    fsrs = FsrsConfig(
        desired_retention=_float(
            "fsrs", "desired_retention", f.get("desired_retention", FsrsConfig.desired_retention), 0.7, 0.99
        ),
        maximum_interval_days=_int(
            "fsrs", "maximum_interval_days", f.get("maximum_interval_days", FsrsConfig.maximum_interval_days), 1, 36500
        ),
    )
    research = ResearchConfig(
        min_independent_sources=_int(
            "research",
            "min_independent_sources",
            r.get("min_independent_sources", ResearchConfig.min_independent_sources),
            2,
            10,
        ),
        source_allowlist=tuple(allow),
        ttl_days_time_sensitive=_int(
            "research",
            "ttl_days_time_sensitive",
            r.get("ttl_days_time_sensitive", ResearchConfig.ttl_days_time_sensitive),
            0,
            3650,
        ),
        ttl_days_default=_int(
            "research", "ttl_days_default", r.get("ttl_days_default", ResearchConfig.ttl_days_default), 1, 3650
        ),
    )
    logging = LoggingConfig(
        max_event_bytes=_int(
            "logging",
            "max_event_bytes",
            lg.get("max_event_bytes", LoggingConfig.max_event_bytes),
            1024,
            MAX_EVENT_BYTES_LIMIT,
        )
    )
    return Config(mastery=mastery, probe=probe, fsrs=fsrs, research=research, logging=logging)


def load_config(path: Path | str | None) -> Config:
    """Missing file -> defaults. Malformed/invalid file -> ConfigError (never silently ignored)."""
    if path is None:
        return Config()
    p = Path(path)
    if not p.exists():
        return Config()
    if not p.is_file():
        raise ConfigError(f"{p} is not a regular file")
    try:
        with p.open("rb") as fh:
            raw = fh.read(MAX_CONFIG_BYTES + 1)
    except OSError as e:
        raise ConfigError(f"{p}: {e}") from e
    if len(raw) > MAX_CONFIG_BYTES:
        raise ConfigError(f"{p} is larger than {MAX_CONFIG_BYTES} bytes")
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{p}: {e}") from e
    return parse_config(data)
