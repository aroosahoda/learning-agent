from dataclasses import FrozenInstanceError

import pytest

from modules.cli import main
from modules.config import MAX_CONFIG_BYTES, MAX_EVENT_BYTES_LIMIT, Config, ConfigError, load_config, parse_config


def test_missing_file_and_none_give_defaults(tmp_path):
    assert load_config(None) == Config()
    assert load_config(tmp_path / "nope.toml") == Config()


def test_repo_config_toml_is_valid_and_frozen():
    cfg = load_config("config.toml")
    assert cfg.mastery.pass_threshold == 0.85
    assert cfg.logging.max_event_bytes <= MAX_EVENT_BYTES_LIMIT
    assert isinstance(cfg.research.source_allowlist, tuple)
    with pytest.raises(FrozenInstanceError):
        cfg.mastery.pass_threshold = 0.9  # type: ignore[misc]


def test_valid_bare_hostnames_and_float_normalization():
    cfg = parse_config(
        {
            "mastery": {"pass_threshold": 1},
            "research": {"source_allowlist": ["en.wikipedia.org", "arxiv.org", "a.co"]},
            "logging": {"max_event_bytes": MAX_EVENT_BYTES_LIMIT},
        }
    )
    assert isinstance(cfg.mastery.pass_threshold, float)
    assert cfg.mastery.pass_threshold == 1.0
    assert cfg.research.source_allowlist == ("en.wikipedia.org", "arxiv.org", "a.co")
    assert cfg.logging.max_event_bytes == MAX_EVENT_BYTES_LIMIT


@pytest.mark.parametrize(
    "data",
    [
        {"mastery": {"pass_threshold": 0}},
        {"mastery": {"pass_threshold": 0.5}},  # lower bound is exclusive
        {"mastery": {"pass_threshold": 1.5}},
        {"mastery": {"pass_threshold": float("nan")}},
        {"mastery": {"pass_threshold": float("inf")}},
        {"mastery": {"pass_threshold": True}},
        {"mastery": {"pass_treshold": 0.9}},  # typo must not be ignored
        {"mastery": 123},  # non-table section
        {"bogus": {}},
        {"probe": {"min_questions_per_strand": 0}},
        {"probe": {"max_questions_per_strand": 21}},
        {"probe": {"min_questions_per_strand": 5, "max_questions_per_strand": 2}},
        {"probe": {"min_questions_per_strand": True}},
        {"fsrs": {"desired_retention": 0.7}},  # exclusive lower bound
        {"fsrs": {"desired_retention": 1.0}},
        {"fsrs": {"maximum_interval_days": 0}},
        {"fsrs": {"maximum_interval_days": 36501}},
        {"research": "oops"},  # non-table section
        {"research": {"api_key": "sk-secret"}},  # secrets disallowed via unknown-key rejection
        {"research": {"min_independent_sources": 1}},  # verification requires >= 2
        {"research": {"min_independent_sources": 11}},
        {"research": {"ttl_days_time_sensitive": -1}},
        {"research": {"ttl_days_default": 0}},
        {"research": {"source_allowlist": "en.wikipedia.org"}},
        {"research": {"source_allowlist": [123]}},
        {"research": {"source_allowlist": ["https://evil.com/x"]}},
        {"research": {"source_allowlist": ["http://example.org"]}},
        {"research": {"source_allowlist": ["example.org:8080"]}},
        {"research": {"source_allowlist": ["example.org/path"]}},
        {"research": {"source_allowlist": ["Example.org"]}},
        {"research": {"source_allowlist": ["*.example.org"]}},
        {"research": {"source_allowlist": ["127.0.0.1"]}},
        {"research": {"source_allowlist": ["localhost"]}},
        {"research": {"source_allowlist": ["example.org."]}},
        {"research": {"source_allowlist": [""]}},
        {"logging": {"max_event_bytes": 1023}},
        {"logging": {"max_event_bytes": MAX_EVENT_BYTES_LIMIT + 1}},
        {"logging": {"max_event_bytes": 10**9}},
        {"logging": {"max_event_bytes": False}},
    ],
)
def test_invalid_configs_rejected(data):
    with pytest.raises(ConfigError):
        parse_config(data)


def test_malformed_toml_utf8_directory_and_size_cap(tmp_path):
    bad = tmp_path / "c.toml"
    bad.write_text("this is = = not toml", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad)

    bad.write_bytes(b"\xff\xfeinvalid")
    with pytest.raises(ConfigError):
        load_config(bad)

    exact = tmp_path / "exact.toml"
    exact.write_text("# " + "x" * (MAX_CONFIG_BYTES - 2), encoding="utf-8")
    assert load_config(exact) == Config()

    bad.write_text("# " + "x" * (MAX_CONFIG_BYTES + 1), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(bad)

    with pytest.raises(ConfigError):
        load_config(tmp_path)


def test_cli_non_validate_rejects_bad_config(tmp_path, capsys):
    (tmp_path / "config.toml").write_text("[research]\napi_key = 'nope'\n", encoding="utf-8")
    assert main(["--project", str(tmp_path), "init"]) == 2
    assert "unknown key" in capsys.readouterr().err
