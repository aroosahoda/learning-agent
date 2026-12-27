import json
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator

from modules.schema_check import SCHEMA_DIR, SchemaError, schema_names, validate
from modules.state.states import State

GOOD_TS = "2026-04-12T10:00:00Z"
GOOD_SESSION = "2026-04-12-differential-forms-a1b2c3"
GOOD_HASH = "a" * 64

GOOD_NODE = {
    "node_id": "forms.pullback",
    "label": "Pullback",
    "prerequisites": ["forms.covector"],
    "teaches": ["definition"],
    "misconception_tags": ["pullback-not-pushforward"],
    "quiz_blueprint": {"recall": 1, "application": 1},
    "sources": [],
}

GOOD_CIT = {"url": "https://a.org/doc", "quote": "quoted text", "retrieved_at": GOOD_TS}

GOOD_ANSWER = {
    "question_id": "q-17",
    "node_id": "forms.pullback",
    "selected": "B",
    "correct": False,
    "confidence": "high",
    "response_time_ms": 8200,
    "misconception_tag": "pullback-not-pushforward",
}

GOOD_CARD = {
    "node_id": "forms.pullback",
    "stability": 8.4,
    "difficulty": 5.8,
    "due_at": GOOD_TS,
    "last_rating": "good",
    "reps": 4,
    "lapses": 1,
}

# Reusable Hypothesis strategies aligned with schema regexes and bounds
NODE_IDS = st.from_regex(r"^[a-z][a-z0-9-]{0,12}\.[a-z][a-z0-9-]{0,12}$", fullmatch=True)
TAGS = st.from_regex(r"^[a-z][a-z0-9-]{0,20}$", fullmatch=True)
QUESTION_IDS = st.from_regex(r"^[A-Za-z0-9_-]{1,24}$", fullmatch=True)
URLS = st.from_regex(r"^https?://[a-z0-9-]{1,12}\.[a-z]{2,6}/[a-z0-9/_-]{0,20}$", fullmatch=True)
STATE_VALUES = st.sampled_from([s.value for s in State])
CONFIDENCE = st.sampled_from(["high", "low"])
RATINGS = st.sampled_from(["again", "hard", "good", "easy"])
EXTRA_KEYS = st.text(min_size=1, max_size=12, alphabet="abcdefghijklmnopqrstuvwxyz").filter(lambda k: k != "t")


def _walk_object_schemas(node: Any, path: str = "$") -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    if isinstance(node, dict):
        if node.get("type") == "object":
            found.append((path, node))
        for k, v in node.items():
            # Conditional branches refine an enclosing object schema; they must not set additionalProperties.
            if k in {"if", "then", "else"}:
                continue
            found.extend(_walk_object_schemas(v, f"{path}.{k}"))
    elif isinstance(node, list):
        for i, item in enumerate(node):
            found.extend(_walk_object_schemas(item, f"{path}[{i}]"))
    return found


def test_all_schemas_are_valid_and_loadable():
    expected = {"answer_record", "event", "fsrs_card", "node_contract", "review_queue", "verdict"}
    assert set(schema_names()) == expected
    for name in expected:
        schema = json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)


def test_all_object_schemas_forbid_additional_properties():
    for name in schema_names():
        schema = json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
        objects = _walk_object_schemas(schema)
        assert objects, f"{name} should contain at least one object schema"
        for path, obj in objects:
            assert obj.get("additionalProperties") is False, f"{name} at {path} missing additionalProperties: false"


def test_event_state_enum_matches_State_enum():
    s = json.loads((SCHEMA_DIR / "event.schema.json").read_text(encoding="utf-8"))
    expected = {x.value for x in State}
    for prop in ("from", "to", "state"):
        assert set(s["properties"][prop]["enum"]) == expected, f"event.{prop} drifted from State enum"


@pytest.mark.parametrize(
    "payload",
    [
        {"t": GOOD_TS, "event": "session_started", "session": GOOD_SESSION, "seq": 1, "topic": "Forms"},
        {"t": GOOD_TS, "event": "session_resumed", "session": GOOD_SESSION, "seq": 2, "from_seq": 1},
        {"t": GOOD_TS, "event": "state_transition", "session": GOOD_SESSION, "seq": 3, "from": "GREET", "to": "PROBE"},
        {"t": GOOD_TS, "event": "checkpoint", "session": GOOD_SESSION, "seq": 4, "state": "TEACH", "summary": "ok"},
        {
            "t": GOOD_TS,
            "event": "quiz_answered",
            "session": GOOD_SESSION,
            "seq": 5,
            "node": "forms.pullback",
            "correct": True,
            "confidence": "high",
            "misconception": None,
        },
        {
            "t": GOOD_TS,
            "event": "source_fetched",
            "session": GOOD_SESSION,
            "seq": 6,
            "url": "https://example.org",
            "content_hash": GOOD_HASH,
        },
        {
            "t": GOOD_TS,
            "event": "claim_verified",
            "session": GOOD_SESSION,
            "seq": 7,
            "claim": "x",
            "verdict": "confirmed",
            "citations": ["https://a.org", "https://b.org"],
        },
        {
            "t": GOOD_TS,
            "event": "dag_overlay_insert",
            "session": GOOD_SESSION,
            "seq": 8,
            "node": "remed.covector-basis",
            "parent": "forms.pullback",
        },
        {
            "t": GOOD_TS,
            "event": "srs_card_scheduled",
            "session": GOOD_SESSION,
            "seq": 9,
            "node": "forms.pullback",
            "rating": "good",
            "due_at": GOOD_TS,
        },
        {"t": GOOD_TS, "event": "session_ended", "session": GOOD_SESSION, "seq": 10, "reason": "completed"},
    ],
)
def test_event_valid_all_types(payload):
    validate("event", payload)


@pytest.mark.parametrize(
    "bad",
    [
        {"t": GOOD_TS, "event": "session_started", "session": GOOD_SESSION, "seq": 1},  # missing topic
        {"t": GOOD_TS, "event": "state_transition", "session": GOOD_SESSION, "seq": 1, "from": "GREET"},  # missing to
        {
            "t": GOOD_TS,
            "event": "session_started",
            "session": "../escape-a1b2c3",
            "seq": 1,
            "topic": "Forms",
        },
        {"t": GOOD_TS, "event": "session_started", "session": GOOD_SESSION, "seq": 0, "topic": "Forms"},
        {
            "t": "not-a-timestamp",
            "event": "session_started",
            "session": GOOD_SESSION,
            "seq": 1,
            "topic": "Forms",
        },
        {
            "t": GOOD_TS,
            "event": "session_started",
            "session": GOOD_SESSION,
            "seq": 1,
            "topic": "Forms",
            "unexpected": True,
        },
        {
            "t": GOOD_TS,
            "event": "source_fetched",
            "session": GOOD_SESSION,
            "seq": 1,
            "url": "file:///etc/passwd",
            "content_hash": GOOD_HASH,
        },
    ],
)
def test_event_rejects_invalid(bad):
    with pytest.raises(SchemaError):
        validate("event", bad)


def test_node_contract_ok_and_rejects_invalid():
    validate("node_contract", GOOD_NODE)
    with pytest.raises(SchemaError):
        validate("node_contract", {**GOOD_NODE, "quiz_blueprint": {"recall": 1}})
    with pytest.raises(SchemaError):
        validate("node_contract", {**GOOD_NODE, "extra": 1})
    with pytest.raises(SchemaError):
        validate("node_contract", {**GOOD_NODE, "node_id": "../etc/passwd"})
    with pytest.raises(SchemaError):
        validate("node_contract", {**GOOD_NODE, "prerequisites": ["forms.covector", "forms.covector"]})
    with pytest.raises(SchemaError):
        validate("node_contract", {**GOOD_NODE, "teaches": []})


def test_verdict_valid_and_invalid():
    base = {"verdict": "confirmed", "confidence": 0.9, "checked_at": GOOD_TS}
    validate("verdict", {**base, "citations": [GOOD_CIT, {**GOOD_CIT, "url": "https://b.org"}]})
    validate("verdict", {"verdict": "unknown", "confidence": 0, "citations": [], "checked_at": GOOD_TS})

    with pytest.raises(SchemaError):
        validate("verdict", {**base, "citations": [GOOD_CIT]})  # confirmed needs >= 2 citations
    with pytest.raises(SchemaError):
        validate(
            "verdict",
            {
                "verdict": "qualified",
                "confidence": 0.5,
                "citations": [{**GOOD_CIT, "url": "javascript:alert(1)"}],
                "checked_at": GOOD_TS,
            },
        )
    with pytest.raises(SchemaError):
        validate("verdict", {**base, "confidence": 1.5, "citations": [GOOD_CIT, {**GOOD_CIT, "url": "https://b.org"}]})
    with pytest.raises(SchemaError):
        validate("verdict", {**base, "citations": [GOOD_CIT, {**GOOD_CIT, "url": "https://b.org"}], "extra": "x"})


def test_answer_record_valid_and_invalid():
    validate("answer_record", GOOD_ANSWER)
    validate("answer_record", {**GOOD_ANSWER, "misconception_tag": None})
    with pytest.raises(SchemaError):
        validate("answer_record", {**GOOD_ANSWER, "response_time_ms": -1})
    with pytest.raises(SchemaError):
        validate("answer_record", {**GOOD_ANSWER, "selected": "Z"})
    with pytest.raises(SchemaError):
        validate("answer_record", {**GOOD_ANSWER, "confidence": "medium"})
    with pytest.raises(SchemaError):
        validate("answer_record", {**GOOD_ANSWER, "extra": 123})


def test_fsrs_card_and_review_queue_valid_and_invalid():
    validate("fsrs_card", GOOD_CARD)
    validate("fsrs_card", {**GOOD_CARD, "last_rating": None})
    with pytest.raises(SchemaError):
        validate("fsrs_card", {**GOOD_CARD, "difficulty": 11})
    with pytest.raises(SchemaError):
        validate("fsrs_card", {**GOOD_CARD, "stability": -0.1})
    with pytest.raises(SchemaError):
        validate("fsrs_card", {**GOOD_CARD, "lapses": -1})
    with pytest.raises(SchemaError):
        validate("fsrs_card", {**GOOD_CARD, "extra": True})

    # Cross-schema $ref resolution for review_queue -> fsrs_card
    validate("review_queue", {"version": 1, "cards": []})
    validate("review_queue", {"version": 1, "cards": [GOOD_CARD]})
    with pytest.raises(SchemaError):
        validate("review_queue", {"version": 2, "cards": [GOOD_CARD]})
    with pytest.raises(SchemaError):
        validate("review_queue", {"version": 1, "cards": [{**GOOD_CARD, "reps": -1}]})
    with pytest.raises(SchemaError):
        validate("review_queue", {"version": 1, "cards": [GOOD_CARD], "extra": []})


def test_validate_sorts_mixed_path_types_without_type_error():
    # Triggers errors at both string ("version") and int/mixed ("cards/0/reps") path segments.
    with pytest.raises(SchemaError, match="review_queue schema violation"):
        validate("review_queue", {"version": 2, "cards": [{**GOOD_CARD, "reps": -1}, "not-a-card"]})


@pytest.mark.parametrize("bad_name", ["nope", "../event", "sub/event", "event.schema", ""])
def test_unknown_or_unsafe_schema_name(bad_name):
    with pytest.raises(SchemaError):
        validate(bad_name, {})


# --- Property-based tests (Hypothesis) ---


@settings(max_examples=50, deadline=None)
@given(
    qid=QUESTION_IDS,
    node_id=NODE_IDS,
    selected=st.sampled_from(["A", "B", "C", "D", "E", "F"]),
    correct=st.booleans(),
    confidence=CONFIDENCE,
    response_time_ms=st.integers(min_value=0, max_value=3600000),
    tag=st.one_of(st.none(), TAGS),
)
def test_prop_valid_answer_records_accepted(qid, node_id, selected, correct, confidence, response_time_ms, tag):
    validate(
        "answer_record",
        {
            "question_id": qid,
            "node_id": node_id,
            "selected": selected,
            "correct": correct,
            "confidence": confidence,
            "response_time_ms": response_time_ms,
            "misconception_tag": tag,
        },
    )


@settings(max_examples=50, deadline=None)
@given(extra_key=EXTRA_KEYS.filter(lambda k: k not in GOOD_ANSWER))
def test_prop_answer_record_rejects_extra_keys(extra_key):
    with pytest.raises(SchemaError):
        validate("answer_record", {**GOOD_ANSWER, extra_key: "injected"})


@settings(max_examples=50, deadline=None)
@given(
    urls=st.lists(URLS, min_size=0, max_size=5),
    confidence=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
def test_prop_confirmed_verdict_citation_threshold(urls, confidence):
    citations = [{"url": u, "quote": "q", "retrieved_at": GOOD_TS} for u in urls]
    doc = {"verdict": "confirmed", "confidence": confidence, "citations": citations, "checked_at": GOOD_TS}
    if len(citations) >= 2:
        validate("verdict", doc)
    else:
        with pytest.raises(SchemaError):
            validate("verdict", doc)


@settings(max_examples=50, deadline=None)
@given(
    recall=st.integers(min_value=0, max_value=10),
    application=st.integers(min_value=0, max_value=10),
)
def test_prop_node_contract_quiz_blueprint_bounds(recall, application):
    doc = {**GOOD_NODE, "quiz_blueprint": {"recall": recall, "application": application}}
    if recall >= 1 and application >= 1:
        validate("node_contract", doc)
    else:
        with pytest.raises(SchemaError):
            validate("node_contract", doc)


@settings(max_examples=50, deadline=None)
@given(
    stability=st.floats(min_value=0.0, max_value=1e6, allow_nan=False, allow_infinity=False),
    difficulty=st.floats(min_value=0.0, max_value=12.0, allow_nan=False, allow_infinity=False),
    rating=st.one_of(st.none(), RATINGS),
    reps=st.integers(min_value=0, max_value=10000),
    lapses=st.integers(min_value=0, max_value=10000),
)
def test_prop_fsrs_card_bounds(stability, difficulty, rating, reps, lapses):
    card = {
        **GOOD_CARD,
        "stability": stability,
        "difficulty": difficulty,
        "last_rating": rating,
        "reps": reps,
        "lapses": lapses,
    }
    if 1.0 <= difficulty <= 10.0:
        validate("fsrs_card", card)
    else:
        with pytest.raises(SchemaError):
            validate("fsrs_card", card)


@settings(max_examples=50, deadline=None)
@given(
    from_state=STATE_VALUES,
    to_state=STATE_VALUES,
    seq=st.integers(min_value=1, max_value=100000),
)
def test_prop_state_transition_event_accepted(from_state, to_state, seq):
    validate(
        "event",
        {
            "t": GOOD_TS,
            "event": "state_transition",
            "session": GOOD_SESSION,
            "seq": seq,
            "from": from_state,
            "to": to_state,
        },
    )
