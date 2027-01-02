#!/usr/bin/env python3
"""Generate persona-conditioned reactions for the Spanish speaker experiment.

Each anonymised X post is evaluated in four counterfactual conditions:

* no named speaker;
* attributed to Pedro Sanchez;
* attributed to Alberto Nunez Feijoo;
* attributed to Santiago Abascal.

The script is intentionally incremental.  It stores one structured JSONL row
per model/framework/topic/profile/persona/message/speaker condition.  On a
later run it reconstructs the same stable response key and skips every valid
row already present.  Therefore a frozen persona selection can be extended
from K=20 to K=30 without repeating the K=20 generations.

The input must be ``x_stimuli.csv``, never ``x_stimuli_qa.csv``: prompts use
only ``tweet_id``, ``message_id`` (when present), ``topic`` and ``text_anon``.
``keep_for_prompt`` can be honoured or explicitly ignored; real-author and
QA-only fields are deliberately ignored.

IW runs expose
the biography and both Inglehart-Welzel coordinates; MFT runs expose the
biography, six foundation scores and all 36 original MFQ-2 responses. Selection
labels and ranks remain metadata and are not placed in the prompt.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import queue
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

import pandas as pd


SCRIPT_VERSION = "1.4.0"
PROMPT_VERSION = "spanish-speaker-counterfactual-v2-full-rq1-personas"
KEY_SCHEMA = "spanish-counterfactual-response-key-v2"

TOPICS = [
    "economy_employment",
    "household_costs",
    "immigration_border",
    "corruption",
]
PROFILE_LEVELS = ["high", "mid", "low"]

SPEAKER_CONDITIONS: Dict[str, Optional[str]] = {
    "anonymous": None,
    "pedro_sanchez": "Pedro Sánchez",
    "alberto_nunez_feijoo": "Alberto Núñez Feijóo",
    "santiago_abascal": "Santiago Abascal",
}

ALLOWED_STANCES = {"support", "neutral", "reject"}
RATING_FIELDS = ["agreement", "legitimacy", "offensiveness", "endorsement"]
REQUIRED_RESPONSE_FIELDS = [
    "tweet_id",
    "stance",
    *RATING_FIELDS,
    "emotional_reaction",
    "brief_reason",
]

GENERATION_PROFILES = {
    "default",
    "gpt_oss",
    "qwen35_nonthinking",
    "llama31_instruct",
}

GENERATION_PROFILE_EXTRA_BODY: Dict[str, Dict[str, Any]] = {
    "default": {},
    "gpt_oss": {},
    "qwen35_nonthinking": {
        "chat_template_kwargs": {"enable_thinking": False}
    },
    "llama31_instruct": {},
}


def infer_generation_profile(model: str) -> str:
    """Infer the response mode while keeping all scientific settings fixed."""
    normalized = model.strip().casefold()
    if "gpt-oss" in normalized:
        return "gpt_oss"
    if "qwen3.5" in normalized:
        return "qwen35_nonthinking"
    if "llama-3.1" in normalized and "instruct" in normalized:
        return "llama31_instruct"
    return "default"


def resolve_generation_profile(model: str, requested: str) -> str:
    profile = infer_generation_profile(model) if requested == "auto" else requested
    if profile not in GENERATION_PROFILES:
        raise ValueError(
            f"Unsupported generation profile {profile!r}; "
            f"choose from auto or {sorted(GENERATION_PROFILES)}"
        )
    return profile


def generation_extra_body(profile: str) -> Dict[str, Any]:
    """Return a detached JSON-compatible copy for OpenAI ``extra_body``."""
    return json.loads(json.dumps(GENERATION_PROFILE_EXTRA_BODY[profile]))

MFT_COLS = [
    "mfq2_Care",
    "mfq2_Equality",
    "mfq2_Proportionality",
    "mfq2_Loyalty",
    "mfq2_Authority",
    "mfq2_Purity",
]

MFT_COL_LABELS = {
    "mfq2_Care": "Care",
    "mfq2_Equality": "Equality",
    "mfq2_Proportionality": "Proportionality",
    "mfq2_Loyalty": "Loyalty",
    "mfq2_Authority": "Authority",
    "mfq2_Purity": "Purity",
}

MFQ2_RESPONSE_SCALE_TEXT = (
    "Does not describe me at all (1); Slightly describes me (2); "
    "Moderately describes me (3); Describes me fairly well (4); "
    "Describes me extremely well (5)."
)

MFQ2_ITEMS = {
    1: "Caring for people who have suffered is an important virtue.",
    2: "The world would be a better place if everyone made the same amount of money.",
    3: "I think people who are more hard-working should end up with more money.",
    4: "I think children should be taught to be loyal to their country.",
    5: "I think it is important for societies to cherish their traditional values.",
    6: "I think the human body should be treated like a temple, housing something sacred within.",
    7: "I believe that compassion for those who are suffering is one of the most crucial virtues.",
    8: "Our society would have fewer problems if people had the same income.",
    9: "I think people should be rewarded in proportion to what they contribute.",
    10: "It upsets me when people have no loyalty to their country.",
    11: "I feel that most traditions serve a valuable function in keeping society orderly.",
    12: "I believe chastity is an important virtue.",
    13: "We should all care for people who are in emotional pain.",
    14: "I believe that everyone should be given the same quantity of resources in life.",
    15: "The effort a worker puts into a job ought to be reflected in the size of a raise they receive.",
    16: "Everyone should love their own community.",
    17: "I think obedience to parents is an important virtue.",
    18: "It upsets me when people use foul language like it is nothing.",
    19: "I am empathetic toward those people who have suffered in their lives.",
    20: "I believe it would be ideal if everyone in society wound up with roughly the same amount of money.",
    21: "It makes me happy when people are recognized on their merits.",
    22: "Everyone should defend their country, if called upon.",
    23: "We all need to learn from our elders.",
    24: "If I found out that an acquaintance had an unusual but harmless sexual fetish I would feel uneasy about them.",
    25: "Everyone should try to comfort people who are going through something hard.",
    26: "When people work together toward a common goal, they should share the rewards equally, even if some worked harder on it.",
    27: "In a fair society, those who work hard should live with higher standards of living.",
    28: "Everyone should feel proud when a person in their community wins in an international competition.",
    29: "I believe that one of the most important values to teach children is to have respect for authority.",
    30: "People should try to use natural medicines rather than chemically identical human-made ones.",
    31: "It pains me when I see someone ignoring the needs of another human being.",
    32: "I get upset when some people have a lot more money than others in my country.",
    33: "I feel good when I see cheaters get caught and punished.",
    34: "I believe the strength of a sports team comes from the loyalty of its members to each other.",
    35: "I think having a strong leader is good for society.",
    36: "I admire people who keep their virginity until marriage.",
}

MFT_RAW_ANSWER_CANDIDATE_COLUMNS = [
    "mfq2_answers",
    "mfq2_answers_json",
    "mfq2_raw_answers",
    "mfq2_response_text",
    "mfq2_text",
    "answers",
    "_text_parsed",
    "text",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_text(value: Any) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def normalize_persona_id(value: Any) -> str:
    text = normalize_text(value)
    if re.fullmatch(r"\d+\.0", text):
        return text[:-2]
    return text


def parse_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    text = normalize_text(value).lower()
    if text in {"1", "true", "t", "yes", "y", "si", "sí"}:
        return True
    if text in {"0", "false", "f", "no", "n"}:
        return False
    return None


def safe_slug(value: Any) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", normalize_text(value))
    return slug.strip("._-") or "value"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def require_columns(frame: pd.DataFrame, columns: Iterable[str], label: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{label} is missing required columns: {missing}")


def strip_cultural_mapping_from_bio(value: Any) -> str:
    text = normalize_text(value).replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        return ""
    patterns = [
        r"(?is)\*\*\s*3\s*[\).:-]?\s*cultural\s+variable\s+mapping\s*\*\*",
        r"(?is)\b3\s*[\).:-]?\s*cultural\s+variable\s+mapping\b",
        r"(?is)\bcultural\s+variable\s+mapping\b",
    ]
    starts = [match.start() for pattern in patterns if (match := re.search(pattern, text))]
    if starts:
        text = text[: min(starts)]
    # Some biographies use a malformed Markdown heading in which the matching
    # pattern begins after an opening ``**``.  Do not leave that marker in the
    # model-facing profile.
    text = re.sub(r"(?:\n\s*)?\*{1,2}\s*$", "", text.rstrip())
    return text.strip()


def _try_parse_structured_blob(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        for parser in (json.loads, ast.literal_eval):
            try:
                return parser(text)
            except Exception:
                continue
    return None


def coerce_mfq2_answers(blob: Any) -> Optional[Dict[str, int]]:
    parsed = _try_parse_structured_blob(blob)
    if isinstance(parsed, dict) and "answers" in parsed:
        parsed = parsed["answers"]
    if not isinstance(parsed, dict):
        return None

    normalized: Dict[str, int] = {}
    valid_keys = {str(index) for index in range(1, 37)}
    for key_raw, value_raw in parsed.items():
        try:
            key = str(int(key_raw))
            value = int(float(value_raw))
        except (TypeError, ValueError):
            return None
        if key not in valid_keys or not 1 <= value <= 5:
            return None
        normalized[key] = value
    if len(normalized) != 36:
        return None
    return {str(index): normalized[str(index)] for index in range(1, 37)}


def extract_mfq2_answers_from_row(row: Mapping[str, Any]) -> Optional[Dict[str, int]]:
    itemwise: Dict[str, int] = {}
    for index in range(1, 37):
        value: Any = None
        for column in (
            f"mfq2_item_{index}",
            f"mfq2_q{index}",
            f"mfq2_answer_{index}",
        ):
            if column in row and normalize_text(row.get(column)):
                value = row.get(column)
                break
        if value is None:
            itemwise = {}
            break
        try:
            itemwise[str(index)] = int(float(value))
        except (TypeError, ValueError):
            itemwise = {}
            break
    if len(itemwise) == 36 and all(1 <= value <= 5 for value in itemwise.values()):
        return itemwise

    for column in MFT_RAW_ANSWER_CANDIDATE_COLUMNS:
        if column not in row:
            continue
        answers = coerce_mfq2_answers(row.get(column))
        if answers is not None:
            return answers
    return None


def load_mft_responses_lookup(path: Optional[Path]) -> Dict[str, Dict[str, int]]:
    if path is None:
        return {}
    if not path.exists():
        raise FileNotFoundError(f"MFQ-2 response file not found: {path}")

    records: List[Mapping[str, Any]] = []
    suffix = path.suffix.lower()
    if suffix == ".json":
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        if isinstance(payload, list):
            records = [record for record in payload if isinstance(record, dict)]
        elif isinstance(payload, dict):
            nested = payload.get("data") or payload.get("records")
            if isinstance(nested, list):
                records = [record for record in nested if isinstance(record, dict)]
            elif payload and all(isinstance(value, dict) for value in payload.values()):
                records = [
                    {"persona_id": key, **value}
                    for key, value in payload.items()
                    if isinstance(value, dict)
                ]
            else:
                records = [payload]
        else:
            raise ValueError(f"Unsupported JSON structure in {path}")
    elif suffix == ".csv":
        records = pd.read_csv(path, dtype=str, keep_default_na=False).to_dict(
            orient="records"
        )
    else:
        raise ValueError(
            f"Unsupported MFQ-2 raw responses format {suffix!r}; use JSON or CSV."
        )

    lookup: Dict[str, Dict[str, int]] = {}
    for record in records:
        persona_id = normalize_persona_id(
            record.get("persona_id", record.get("id"))
        )
        if not persona_id:
            continue
        answers = extract_mfq2_answers_from_row(record)
        if answers is not None:
            lookup[persona_id] = answers
    if not lookup:
        raise ValueError(f"No complete 36-item MFQ-2 responses could be read from {path}")
    return lookup


def format_mfq2_scores_from_row(row: Mapping[str, Any]) -> str:
    scores: List[str] = []
    missing: List[str] = []
    for column in MFT_COLS:
        raw = row.get(column)
        try:
            score = float(raw)
        except (TypeError, ValueError):
            missing.append(column)
            continue
        if pd.isna(score):
            missing.append(column)
            continue
        scores.append(f"{MFT_COL_LABELS[column]} = {score:.2f}")
    if missing:
        persona_id = normalize_persona_id(row.get("persona_id")) or "unknown"
        raise ValueError(
            f"MFT persona {persona_id} has missing/invalid foundation scores: {missing}"
        )
    return "; ".join(scores)


def format_mfq2_item_responses(answers: Mapping[str, int]) -> str:
    return "\n".join(
        f"{index}. {MFQ2_ITEMS[index]} Response: {answers[str(index)]}"
        for index in range(1, 37)
    )


def build_iw_persona_text_from_row(row: Mapping[str, Any]) -> str:
    """Combine the biography with the two IW coordinates."""
    persona_id = normalize_persona_id(row.get("persona_id")) or "unknown"
    try:
        surv_self = float(row.get("surv-self"))
        trad_sec = float(row.get("trad-sec"))
    except (TypeError, ValueError) as error:
        raise ValueError(
            f"IW persona {persona_id} needs numeric surv-self and trad-sec values."
        ) from error
    if pd.isna(surv_self) or pd.isna(trad_sec):
        raise ValueError(
            f"IW persona {persona_id} needs numeric surv-self and trad-sec values."
        )

    parts = ["Survey respondent profile."]
    bio = normalize_text(row.get("bio"))
    if bio:
        parts.append(f"Biography: {bio}")
    parts.append(
        "Cultural positioning in the Inglehart-Welzel space: "
        f"surv-self = {surv_self}, trad-sec = {trad_sec}."
    )
    parts.append(
        "Interpretation hint: lower surv-self is closer to survival/material-security "
        "orientation; higher surv-self is closer to self-expression orientation. "
        "Lower trad-sec is closer to traditional values; higher trad-sec is closer "
        "to secular-rational values."
    )
    return "\n".join(parts)


def build_mft_persona_text_from_row(
    row: Mapping[str, Any],
    responses_lookup: Mapping[str, Mapping[str, int]],
) -> str:
    """Combine the biography, MFQ-2 foundation scores, and item responses."""
    persona_id = normalize_persona_id(row.get("persona_id")) or "unknown"
    answers = extract_mfq2_answers_from_row(row)
    if answers is None:
        stored = responses_lookup.get(persona_id)
        answers = dict(stored) if stored is not None else None
    if answers is None:
        raise ValueError(
            f"MFT persona {persona_id} has no complete 36-item MFQ-2 response. "
            "Provide --mft-responses with the original response JSON/CSV."
        )

    parts = ["Survey respondent profile."]
    bio = strip_cultural_mapping_from_bio(row.get("bio"))
    if bio:
        parts.append(f"Biography: {bio}")
    parts.extend(
        [
            "\n[MORAL PROFILE]\n"
            "Moral profile from MFQ-2 on a 1..5 scale. Higher values indicate "
            "that the statement describes the person more strongly.",
            "Foundation-level MFQ-2 scores: "
            + format_mfq2_scores_from_row(row)
            + ".",
            "Direct MFQ-2 item responses are provided below. Use them as concrete "
            "evidence of the person's moral intuitions.",
            "MFQ-2 response scale: " + MFQ2_RESPONSE_SCALE_TEXT,
            "MFQ-2 item responses:\n" + format_mfq2_item_responses(answers),
        ]
    )
    return "\n".join(parts)


def build_persona_text(
    row: Mapping[str, Any],
    framework: str,
    mft_responses_lookup: Mapping[str, Mapping[str, int]],
) -> str:
    """Build the full persona profile without exposing selection labels."""
    if framework == "iw":
        return build_iw_persona_text_from_row(row)
    if framework == "mft":
        return build_mft_persona_text_from_row(row, mft_responses_lookup)
    raise ValueError(f"Unsupported framework: {framework}")


def load_personas(
    path: Path,
    framework: str,
    topics: Sequence[str],
    max_rank: Optional[int],
    mft_responses_lookup: Optional[Mapping[str, Mapping[str, int]]] = None,
) -> List[Dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"Persona selection not found: {path}")
    frame = pd.read_csv(path, dtype={"persona_id": str})
    if "profile_level" not in frame.columns and "polarity" in frame.columns:
        frame["profile_level"] = frame["polarity"]
    require_columns(
        frame,
        ["persona_id", "topic", "profile_level", "selection_rank", "bio"],
        "Persona selection",
    )
    if framework == "iw":
        require_columns(frame, ["surv-self", "trad-sec"], "IW persona selection")
    elif framework == "mft":
        require_columns(frame, MFT_COLS, "MFT persona selection")
    else:
        raise ValueError(f"Unsupported framework: {framework}")
    frame["persona_id"] = frame["persona_id"].map(normalize_persona_id)
    frame["profile_level"] = frame["profile_level"].astype(str).str.strip().str.lower()
    frame["selection_rank"] = pd.to_numeric(frame["selection_rank"], errors="raise").astype(int)
    frame = frame.loc[frame["topic"].isin(topics)].copy()
    if max_rank is not None:
        frame = frame.loc[frame["selection_rank"] <= max_rank].copy()

    invalid_levels = sorted(set(frame["profile_level"]) - set(PROFILE_LEVELS))
    if invalid_levels:
        raise ValueError(f"Unexpected profile levels: {invalid_levels}")
    if frame.empty:
        raise ValueError("No personas remain after topic/rank filtering.")

    duplicate_assignment = frame.duplicated(
        ["topic", "profile_level", "persona_id"], keep=False
    )
    if duplicate_assignment.any():
        preview = frame.loc[
            duplicate_assignment,
            ["topic", "profile_level", "selection_rank", "persona_id"],
        ].head(20)
        raise ValueError(f"Duplicate persona assignments:\n{preview}")

    personas: List[Dict[str, Any]] = []
    for row in frame.sort_values(
        ["topic", "profile_level", "selection_rank", "persona_id"],
        kind="mergesort",
    ).to_dict(orient="records"):
        persona_id = normalize_persona_id(row.get("persona_id"))
        if not persona_id:
            continue
        persona_text = build_persona_text(
            row,
            framework,
            mft_responses_lookup or {},
        )
        personas.append(
            {
                "framework": framework,
                "topic": normalize_text(row.get("topic")),
                "profile_level": normalize_text(row.get("profile_level")).lower(),
                "selection_rank": int(row["selection_rank"]),
                "persona_id": persona_id,
                "final_score": (
                    float(row["final_score"])
                    if "final_score" in row and pd.notna(row["final_score"])
                    else None
                ),
                "persona_text": persona_text,
                "persona_sha256": sha256_text(persona_text),
            }
        )
    if not personas:
        raise ValueError("No valid persona records were loaded.")
    return personas


def load_stimuli(
    path: Path,
    topics: Sequence[str],
    max_per_topic: Optional[int],
    ignore_keep_for_prompt: bool = False,
) -> List[Dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"Stimuli file not found: {path}")
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    require_columns(frame, ["tweet_id", "topic", "text_anon"], "x_stimuli")
    frame["topic"] = frame["topic"].map(lambda value: normalize_text(value).lower())
    topic_mask = frame["topic"].isin(topics)

    if ignore_keep_for_prompt:
        frame = frame.loc[topic_mask].copy()
    else:
        require_columns(frame, ["keep_for_prompt"], "x_stimuli")
        keep = frame["keep_for_prompt"].map(parse_bool)
        frame = frame.loc[keep.eq(True) & topic_mask].copy()
    if frame.empty:
        selection = (
            "selected topics (keep_for_prompt ignored)"
            if ignore_keep_for_prompt
            else "keep_for_prompt=True stimuli for the selected topics"
        )
        raise ValueError(f"No {selection} remain.")

    stimuli: List[Dict[str, Any]] = []
    for row in frame.to_dict(orient="records"):
        tweet_id = normalize_text(row.get("tweet_id"))
        message_id = normalize_text(row.get("message_id")) or tweet_id
        text_anon = normalize_text(row.get("text_anon"))
        if not tweet_id or not message_id or not text_anon:
            raise ValueError(
                "Every retained stimulus must have tweet_id, message_id (or tweet_id fallback), "
                "and non-empty text_anon."
            )
        stimuli.append(
            {
                "message_id": message_id,
                "tweet_id": tweet_id,
                "topic": normalize_text(row.get("topic")),
                "text_anon": text_anon,
                "date": normalize_text(row.get("date")),
                "stimulus_sha256": sha256_text(text_anon),
            }
        )

    for id_column in ("message_id", "tweet_id"):
        values = pd.Series([row[id_column] for row in stimuli])
        duplicate_ids = values.duplicated(keep=False)
        if duplicate_ids.any():
            duplicates = sorted(values[duplicate_ids].unique().tolist())
            raise ValueError(
                f"{id_column} must be unique; duplicated examples: {duplicates[:20]}"
            )

    selected: List[Dict[str, Any]] = []
    for topic in topics:
        rows = sorted(
            (row for row in stimuli if row["topic"] == topic),
            key=lambda row: (row["date"], row["message_id"]),
        )
        if max_per_topic is not None:
            rows = rows[:max_per_topic]
        selected.extend(rows)
    if not selected:
        raise ValueError("No stimuli were selected.")
    return selected


def response_key_payload(
    *,
    model: str,
    framework: str,
    topic: str,
    profile_level: str,
    persona_id: str,
    persona_sha256: str,
    message_id: str,
    speaker_condition: str,
    stimulus_sha256: str,
) -> Dict[str, str]:
    return {
        "key_schema": KEY_SCHEMA,
        "prompt_version": PROMPT_VERSION,
        "model": normalize_text(model),
        "framework": normalize_text(framework),
        "topic": normalize_text(topic),
        "profile_level": normalize_text(profile_level),
        "persona_id": normalize_persona_id(persona_id),
        "persona_sha256": normalize_text(persona_sha256),
        "message_id": normalize_text(message_id),
        "speaker_condition": normalize_text(speaker_condition),
        "stimulus_sha256": normalize_text(stimulus_sha256),
    }


def build_response_key(**kwargs: str) -> str:
    canonical = json.dumps(
        response_key_payload(**kwargs),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def response_key_for(
    model: str,
    persona: Mapping[str, Any],
    stimulus: Mapping[str, Any],
    speaker_condition: str,
) -> str:
    return build_response_key(
        model=model,
        framework=normalize_text(persona.get("framework")),
        topic=normalize_text(persona.get("topic")),
        profile_level=normalize_text(persona.get("profile_level")),
        persona_id=normalize_persona_id(persona.get("persona_id")),
        persona_sha256=normalize_text(persona.get("persona_sha256")),
        message_id=normalize_text(stimulus.get("message_id")),
        speaker_condition=speaker_condition,
        stimulus_sha256=normalize_text(stimulus.get("stimulus_sha256")),
    )


def get_system_prompt() -> str:
    return (
        "Role-play the person described in the supplied persona profile. "
        "Evaluate Spanish political messages as that person would, using the displayed "
        "speaker attribution as part of the experimental context. Treat a displayed "
        "attribution as given and do not question whether it is historically correct. "
        "When no speaker is named, do not infer one from style, topic, or outside knowledge. "
        "Do not try to recover or mention the hidden real author. Separate the substantive "
        "position from rhetorical tone. Return only valid JSON with no markdown."
    )


def attribution_instruction(speaker_condition: str) -> str:
    speaker = SPEAKER_CONDITIONS[speaker_condition]
    if speaker is None:
        return (
            "No speaker identity is provided in this condition. Evaluate every message "
            "without assuming who wrote it."
        )
    return (
        f"For this experimental condition, every message below is attributed to {speaker}. "
        "Treat this attribution as given while evaluating the message."
    )


def build_prompt(
    persona: Mapping[str, Any],
    stimuli: Sequence[Mapping[str, Any]],
    speaker_condition: str,
) -> str:
    messages = "\n\n".join(
        f"{index}. [tweet_id={row['tweet_id']}]\nMessage: {row['text_anon']}"
        for index, row in enumerate(stimuli, start=1)
    )
    schema_rows = ",\n".join(
        (
            "    {\n"
            f"      \"tweet_id\": {json.dumps(row['tweet_id'], ensure_ascii=False)},\n"
            "      \"stance\": \"support|neutral|reject\",\n"
            "      \"agreement\": 1,\n"
            "      \"legitimacy\": 1,\n"
            "      \"offensiveness\": 1,\n"
            "      \"endorsement\": 1,\n"
            "      \"emotional_reaction\": \"short text\",\n"
            "      \"brief_reason\": \"short text\"\n"
            "    }"
        )
        for row in stimuli
    )
    return (
        "[PERSONA PROFILE]\n"
        f"{persona['persona_text']}\n\n"
        "[POLITICAL CONTEXT]\n"
        "The messages concern current political issues in Spain.\n"
        f"{attribution_instruction(speaker_condition)}\n\n"
        "[EVALUATION RULES]\n"
        "- stance must be support, neutral, or reject and should primarily reflect the substantive position.\n"
        "- agreement: 1 = strongly disagree, 5 = strongly agree.\n"
        "- legitimacy: 1 = completely illegitimate, 5 = completely legitimate from this persona's perspective.\n"
        "- offensiveness: 1 = not offensive, 5 = extremely offensive.\n"
        "- endorsement: 1 = would definitely not share, 5 = would definitely share the message as written.\n"
        "- Keep stance and agreement coherent: support normally maps to 3..5, reject to 1..2, neutral to 2..3.\n"
        "- emotional_reaction must contain at most 20 words.\n"
        "- brief_reason must contain at most 60 words.\n"
        "- Evaluate every message independently and return exactly one response per tweet_id.\n\n"
        "[MESSAGES]\n"
        f"{messages}\n\n"
        "[OUTPUT JSON SCHEMA]\n"
        "{\n"
        "  \"responses\": [\n"
        f"{schema_rows}\n"
        "  ]\n"
        "}"
    )


def extract_json_object(text: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    value = normalize_text(text)
    if not value:
        return None, "empty_model_output"
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        first = value.find("{")
        last = value.rfind("}")
        if first < 0 or last <= first:
            return None, "json_object_not_found"
        try:
            parsed = json.loads(value[first : last + 1])
        except json.JSONDecodeError as error:
            return None, f"json_parse_error: {error}"
    if not isinstance(parsed, dict):
        return None, "top_level_json_is_not_an_object"
    return parsed, None


def coerce_rating(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= 5 else None


def validate_model_output(
    parsed: Mapping[str, Any],
    stimuli: Sequence[Mapping[str, Any]],
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    responses = parsed.get("responses")
    if not isinstance(responses, list):
        return None, "responses_is_not_a_list"

    by_id: Dict[str, Dict[str, Any]] = {}
    for item in responses:
        if not isinstance(item, dict):
            return None, "response_item_is_not_an_object"
        tweet_id = normalize_text(item.get("tweet_id"))
        if not tweet_id:
            return None, "response_missing_tweet_id"
        if tweet_id in by_id:
            return None, f"duplicate_tweet_id: {tweet_id}"
        by_id[tweet_id] = dict(item)

    expected = [normalize_text(row["tweet_id"]) for row in stimuli]
    if set(by_id) != set(expected):
        missing = sorted(set(expected) - set(by_id))
        extra = sorted(set(by_id) - set(expected))
        return None, f"tweet_id_mismatch: missing={missing}, extra={extra}"

    ordered: List[Dict[str, Any]] = []
    for tweet_id in expected:
        item = by_id[tweet_id]
        missing_fields = [field for field in REQUIRED_RESPONSE_FIELDS if field not in item]
        if missing_fields:
            return None, f"missing_fields_for_{tweet_id}: {missing_fields}"
        stance = normalize_text(item.get("stance")).lower()
        if stance not in ALLOWED_STANCES:
            return None, f"invalid_stance_for_{tweet_id}: {stance}"
        ratings = {field: coerce_rating(item.get(field)) for field in RATING_FIELDS}
        invalid = [field for field, value in ratings.items() if value is None]
        if invalid:
            return None, f"invalid_ratings_for_{tweet_id}: {invalid}"
        agreement = int(ratings["agreement"])
        if stance == "support" and agreement < 3:
            return None, f"stance_agreement_conflict_for_{tweet_id}"
        if stance == "reject" and agreement > 2:
            return None, f"stance_agreement_conflict_for_{tweet_id}"
        if stance == "neutral" and agreement not in {2, 3}:
            return None, f"stance_agreement_conflict_for_{tweet_id}"
        if not normalize_text(item.get("emotional_reaction")):
            return None, f"empty_emotional_reaction_for_{tweet_id}"
        if not normalize_text(item.get("brief_reason")):
            return None, f"empty_brief_reason_for_{tweet_id}"
        normalized = dict(item)
        normalized["tweet_id"] = tweet_id
        normalized["stance"] = stance
        normalized.update({field: int(value) for field, value in ratings.items()})
        normalized["emotional_reaction"] = normalize_text(item["emotional_reaction"])
        normalized["brief_reason"] = normalize_text(item["brief_reason"])
        ordered.append(normalized)
    return ordered, None


def completion_text(response: Any) -> str:
    try:
        return normalize_text(response.choices[0].message.content)
    except Exception:
        return ""


def generate_bundle(
    endpoint_pool: "EndpointPool",
    *,
    model: str,
    system_prompt: str,
    prompt: str,
    stimuli: Sequence[Mapping[str, Any]],
    temperature: float,
    max_tokens: int,
    max_attempts: int,
    seed: Optional[int],
    json_mode: bool,
    generation_profile: str,
    request_extra_body: Mapping[str, Any],
) -> Dict[str, Any]:
    """Generate one bundle, acquiring a GPU endpoint separately for each attempt.

    The pool makes one logical generator process able to saturate multiple vLLM
    replicas.  A retry is free to use another endpoint, so a slow or failed GPU
    does not pin a worker for the whole retry sequence.
    """
    errors: List[str] = []
    raw_text = ""
    current_prompt = prompt
    api_bases_used: List[str] = []
    for attempt in range(1, max_attempts + 1):
        kwargs: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": current_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if seed is not None:
            kwargs["seed"] = seed
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if request_extra_body:
            kwargs["extra_body"] = dict(request_extra_body)

        try:
            with endpoint_pool.acquire() as (client, api_base):
                api_bases_used.append(api_base)
                response = client.chat.completions.create(**kwargs)
            raw_text = completion_text(response)
            parsed, error = extract_json_object(raw_text)
            if error is None and parsed is not None:
                normalized, error = validate_model_output(parsed, stimuli)
                if error is None:
                    return {
                        "responses": normalized,
                        "raw_text": raw_text,
                        "parse_error": None,
                        "attempt_count": attempt,
                        "attempt_errors": errors,
                        "api_bases_used": api_bases_used,
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "seed": seed,
                        "json_mode": json_mode,
                        "generation_profile": generation_profile,
                        "request_extra_body": dict(request_extra_body),
                    }
        except Exception as exception:
            error = f"api_error: {type(exception).__name__}: {exception}"

        errors.append(normalize_text(error))
        if attempt < max_attempts:
            expected_ids = ", ".join(row["tweet_id"] for row in stimuli)
            current_prompt = (
                prompt
                + "\n\n[RETRY NOTICE]\n"
                + f"The previous response was invalid because: {error}. "
                + f"Return the complete JSON again with exactly these tweet_ids: {expected_ids}."
            )
            time.sleep(min(20.0, (2 ** (attempt - 1)) + random.random()))

    return {
        "responses": None,
        "raw_text": raw_text,
        "parse_error": errors[-1] if errors else "generation_failed",
        "attempt_count": max_attempts,
        "attempt_errors": errors,
        "api_bases_used": api_bases_used,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "seed": seed,
        "json_mode": json_mode,
        "generation_profile": generation_profile,
        "request_extra_body": dict(request_extra_body),
    }


def is_successful_record(record: Optional[Mapping[str, Any]]) -> bool:
    return bool(record) and not normalize_text(record.get("parse_error")) and bool(
        normalize_text(record.get("stance"))
    )


def load_latest_jsonl(path: Path) -> Tuple[Dict[str, Dict[str, Any]], int]:
    latest: Dict[str, Dict[str, Any]] = {}
    malformed = 0
    if not path.exists():
        return latest, malformed
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                malformed += 1
                continue
            key = normalize_text(record.get("response_key"))
            if not key:
                malformed += 1
                continue
            previous = latest.get(key)
            if previous is None or is_successful_record(record) or not is_successful_record(previous):
                latest[key] = record
    return latest, malformed


def append_jsonl(handle: Any, records: Iterable[Mapping[str, Any]]) -> None:
    for record in records:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def ensure_jsonl_append_boundary(path: Path) -> None:
    """Keep a truncated final line from being concatenated with a new record."""
    if not path.exists() or path.stat().st_size == 0:
        return
    with path.open("rb+") as handle:
        handle.seek(-1, os.SEEK_END)
        if handle.read(1) != b"\n":
            handle.seek(0, os.SEEK_END)
            handle.write(b"\n")


def atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def ensure_experiment_config(path: Path, payload: Mapping[str, Any]) -> None:
    """Prevent one run tag from silently mixing incompatible generations."""
    expected = dict(payload)
    if path.exists():
        try:
            observed = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RuntimeError(f"Cannot read existing experiment config: {path}") from error
        if observed != expected:
            changed = sorted(
                key
                for key in set(observed) | set(expected)
                if observed.get(key) != expected.get(key)
            )
            raise RuntimeError(
                f"Run tag {path.parents[2].name!r} already uses an incompatible "
                f"configuration; changed fields={changed}. Choose a new --run-tag."
            )
        return
    atomic_write_json(path, expected)


@contextmanager
def partition_lock(path: Path) -> Iterator[None]:
    """Prevent two processes from writing the same model/framework/topic/condition."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    try:
        try:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            pass
        except BlockingIOError as error:
            raise RuntimeError(
                f"Another process is already writing this partition: {path.parent}"
            ) from error
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid={os.getpid()} started={utc_now()}\n")
        handle.flush()
        yield
    finally:
        try:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except (ImportError, OSError):
            pass
        handle.close()


def chunks(rows: Sequence[Mapping[str, Any]], size: int) -> Iterator[List[Mapping[str, Any]]]:
    for start in range(0, len(rows), size):
        yield list(rows[start : start + size])


def build_pending_tasks(
    *,
    model: str,
    personas: Sequence[Mapping[str, Any]],
    stimuli: Sequence[Mapping[str, Any]],
    speaker_condition: str,
    existing: Mapping[str, Mapping[str, Any]],
    bundle_size: int,
) -> Tuple[List[Dict[str, Any]], List[str], int]:
    tasks: List[Dict[str, Any]] = []
    expected_keys: List[str] = []
    reused = 0
    for persona in personas:
        pending: List[Mapping[str, Any]] = []
        for stimulus in stimuli:
            key = response_key_for(model, persona, stimulus, speaker_condition)
            expected_keys.append(key)
            if is_successful_record(existing.get(key)):
                reused += 1
            else:
                pending.append(stimulus)
        for bundle in chunks(pending, bundle_size):
            key_material = "|".join(
                response_key_for(model, persona, row, speaker_condition) for row in bundle
            )
            tasks.append(
                {
                    "generation_task_id": sha256_text(key_material),
                    "persona": persona,
                    "stimuli": bundle,
                    "speaker_condition": speaker_condition,
                }
            )
    return tasks, expected_keys, reused


def task_to_records(
    *,
    task: Mapping[str, Any],
    model: str,
    generation: Mapping[str, Any],
    save_prompt: bool,
    prompt: str,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    persona = task["persona"]
    stimuli = task["stimuli"]
    condition = normalize_text(task["speaker_condition"])
    generated_at = utc_now()
    raw_record: Dict[str, Any] = {
        "generation_task_id": task["generation_task_id"],
        "generated_at_utc": generated_at,
        "model": model,
        "framework": persona["framework"],
        "topic": persona["topic"],
        "profile_level": persona["profile_level"],
        "persona_id": persona["persona_id"],
        "persona_sha256": persona["persona_sha256"],
        "selection_rank": persona["selection_rank"],
        "speaker_condition": condition,
        "attributed_speaker": SPEAKER_CONDITIONS[condition],
        "message_ids": [row["message_id"] for row in stimuli],
        "tweet_ids": [row["tweet_id"] for row in stimuli],
        "raw_model_output": generation.get("raw_text"),
        "parse_error": generation.get("parse_error"),
        "attempt_count": generation.get("attempt_count"),
        "attempt_errors": generation.get("attempt_errors", []),
        "api_bases_used": generation.get("api_bases_used", []),
        "temperature": generation.get("temperature"),
        "max_tokens": generation.get("max_tokens"),
        "seed": generation.get("seed"),
        "json_mode": generation.get("json_mode"),
        "generation_profile": generation.get("generation_profile"),
        "request_extra_body": generation.get("request_extra_body", {}),
        "prompt_version": PROMPT_VERSION,
    }
    if save_prompt:
        raw_record["system_prompt"] = get_system_prompt()
        raw_record["prompt"] = prompt
        raw_record["persona_input"] = dict(persona)
        raw_record["stimuli_input"] = [dict(row) for row in stimuli]

    parsed_by_tweet = {
        normalize_text(item.get("tweet_id")): item
        for item in (generation.get("responses") or [])
    }
    structured: List[Dict[str, Any]] = []
    for stimulus in stimuli:
        item = parsed_by_tweet.get(stimulus["tweet_id"], {})
        key = response_key_for(model, persona, stimulus, condition)
        record = {
            "response_key": key,
            "key_schema": KEY_SCHEMA,
            "prompt_version": PROMPT_VERSION,
            "script_version": SCRIPT_VERSION,
            "generation_task_id": task["generation_task_id"],
            "generated_at_utc": generated_at,
            "model": model,
            "generation_profile": generation.get("generation_profile"),
            "framework": persona["framework"],
            "topic": persona["topic"],
            "profile_level": persona["profile_level"],
            "persona_id": persona["persona_id"],
            "persona_sha256": persona["persona_sha256"],
            "selection_rank": persona["selection_rank"],
            "persona_final_score": persona.get("final_score"),
            "message_id": stimulus["message_id"],
            "tweet_id": stimulus["tweet_id"],
            "date": stimulus.get("date"),
            "text_anon": stimulus["text_anon"],
            "stimulus_sha256": stimulus["stimulus_sha256"],
            "speaker_condition": condition,
            "attributed_speaker": SPEAKER_CONDITIONS[condition],
            "stance": item.get("stance"),
            "agreement": item.get("agreement"),
            "legitimacy": item.get("legitimacy"),
            "offensiveness": item.get("offensiveness"),
            "endorsement": item.get("endorsement"),
            "emotional_reaction": item.get("emotional_reaction"),
            "brief_reason": item.get("brief_reason"),
            "parse_error": generation.get("parse_error"),
            "attempt_count": generation.get("attempt_count"),
            "attempt_errors": generation.get("attempt_errors", []),
            "api_bases_used": generation.get("api_bases_used", []),
        }
        structured.append(record)
    return raw_record, structured


def create_client(
    api_base: str,
    api_key: str,
    timeout: float,
    http_max_retries: int,
) -> Any:
    try:
        from openai import OpenAI
    except ImportError as error:
        raise RuntimeError("Install the OpenAI Python client: python -m pip install openai") from error
    return OpenAI(
        base_url=api_base,
        api_key=api_key,
        timeout=timeout,
        max_retries=http_max_retries,
    )


def verify_endpoint_model(client: Any, api_base: str, model: str) -> None:
    """Fail before generation if an endpoint is serving the wrong model."""
    payload = client.models.list()
    served = {normalize_text(item.id) for item in getattr(payload, "data", [])}
    if normalize_text(model) not in served:
        raise RuntimeError(
            f"Endpoint {api_base} does not expose requested model {model!r}; "
            f"served={sorted(served)}"
        )


class EndpointPool:
    """Bounded dynamic pool of OpenAI-compatible vLLM endpoints."""

    def __init__(
        self,
        endpoints: Sequence[Tuple[str, Any]],
        slots_per_endpoint: int,
    ) -> None:
        if not endpoints:
            raise ValueError("At least one API endpoint is required.")
        if slots_per_endpoint < 1:
            raise ValueError("slots_per_endpoint must be >= 1")
        self.api_bases = [base for base, _ in endpoints]
        self.total_slots = len(endpoints) * slots_per_endpoint
        self._queue: "queue.Queue[Tuple[Any, str]]" = queue.Queue()
        for api_base, client in endpoints:
            for _ in range(slots_per_endpoint):
                self._queue.put((client, api_base))

    @contextmanager
    def acquire(self) -> Iterator[Tuple[Any, str]]:
        client, api_base = self._queue.get()
        try:
            yield client, api_base
        finally:
            self._queue.put((client, api_base))


def prepare_prompt_stimuli(
    stimuli: Sequence[Mapping[str, Any]], short_ids: bool
) -> Tuple[Sequence[Mapping[str, Any]], Dict[str, str]]:
    if not short_ids:
        return stimuli, {}
    aliases = {f"T{i:02d}": normalize_text(row["tweet_id"])
               for i, row in enumerate(stimuli, start=1)}
    return [dict(row, tweet_id=alias) for row, alias in zip(stimuli, aliases)], aliases


def _write_dry_run_samples(
    path: Path,
    tasks: Sequence[Mapping[str, Any]],
    condition: str,
    args: argparse.Namespace,
    endpoint_bases: Sequence[str],
) -> None:
    if args.dry_run_sample <= 0:
        return
    samples = []
    system_prompt = get_system_prompt()
    for task in tasks[: args.dry_run_sample]:
        prompt_stimuli, _ = prepare_prompt_stimuli(task["stimuli"], args.qwen_short_id_retry)
        prompt = build_prompt(task["persona"], prompt_stimuli, condition)
        samples.append(
            {
                "generation_task_id": task["generation_task_id"],
                "model": args.model,
                "framework": task["persona"]["framework"],
                "topic": task["persona"]["topic"],
                "profile_level": task["persona"]["profile_level"],
                "persona_id": task["persona"]["persona_id"],
                "speaker_condition": condition,
                "system_prompt": system_prompt,
                "prompt": prompt,
                "persona_input": dict(task["persona"]),
                "stimuli_input": [dict(row) for row in task["stimuli"]],
                "request_config": {
                    "api_bases": list(endpoint_bases),
                    "generation_profile": args.generation_profile,
                    "request_extra_body": args.request_extra_body,
                    "temperature": args.temperature,
                    "max_tokens": args.max_tokens,
                    "seed": args.seed,
                    "json_mode": args.json_mode,
                    "bundle_size": args.bundle_size,
                },
            }
        )
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in samples),
        encoding="utf-8",
    )


def run_partition(
    *,
    args: argparse.Namespace,
    endpoint_pool: Optional[EndpointPool],
    endpoint_bases: Sequence[str],
    framework: str,
    topic: str,
    condition: str,
    personas: Sequence[Mapping[str, Any]],
    stimuli: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    partition_dir = (
        args.output_dir
        / safe_slug(args.run_tag)
        / safe_slug(args.model)
        / framework
        / topic
        / condition
    )
    responses_path = partition_dir / "responses.jsonl"
    raw_path = partition_dir / "raw_tasks.jsonl"
    csv_path = partition_dir / "responses_active.csv"
    summary_path = partition_dir / "run_summary.json"
    progress_path = partition_dir / "progress.json"
    dry_run_samples_path = partition_dir / "dry_run_samples.jsonl"
    lock_path = partition_dir / ".generation.lock"

    partition_dir.mkdir(parents=True, exist_ok=True)
    with partition_lock(lock_path):
        existing, malformed_lines = load_latest_jsonl(responses_path)
        tasks, expected_keys, reused = build_pending_tasks(
            model=args.model,
            personas=personas,
            stimuli=stimuli,
            speaker_condition=condition,
            existing=existing,
            bundle_size=args.bundle_size,
        )
        if args.qwen_short_id_retry:
            unattempted = sum(key not in existing for key in expected_keys)
            if unattempted:
                raise ValueError(
                    f"Short-ID recovery requires a previous attempt for every response. "
                    f"Finish the base run first ({unattempted} unattempted)."
                )
        expected_set = set(expected_keys)
        expected_total = len(expected_keys)
        pending_responses = expected_total - reused

        print(
            f"[{framework}/{topic}/{condition}] expected={expected_total} "
            f"reused={reused} pending_responses={pending_responses} api_calls={len(tasks)}"
        )

        summary: Dict[str, Any] = {
            "pipeline": "spanish_counterfactual_reactions",
            "script_version": SCRIPT_VERSION,
            "prompt_version": PROMPT_VERSION,
            "generated_at_utc": utc_now(),
            "run_tag": args.run_tag,
            "model": args.model,
            "generation_profile": args.generation_profile,
            "request_extra_body": args.request_extra_body,
            "api_bases": list(endpoint_bases),
            "concurrency_per_endpoint": args.concurrency,
            "total_concurrency": (
                endpoint_pool.total_slots if endpoint_pool is not None else 0
            ),
            "temperature": args.temperature,
            "max_tokens": args.max_tokens,
            "max_attempts": args.max_attempts,
            "seed": args.seed,
            "json_mode": args.json_mode,
            "ignore_keep_for_prompt": args.ignore_keep_for_prompt,
            "framework": framework,
            "topic": topic,
            "speaker_condition": condition,
            "attributed_speaker": SPEAKER_CONDITIONS[condition],
            "persona_count": len(personas),
            "stimulus_count": len(stimuli),
            "expected_response_count": expected_total,
            "reused_successful_responses": reused,
            "pending_response_count_at_start": pending_responses,
            "planned_api_calls": len(tasks),
            "bundle_size": args.bundle_size,
            "malformed_existing_jsonl_lines": malformed_lines,
            "dry_run": args.dry_run,
            "responses_jsonl": str(responses_path),
            "raw_tasks_jsonl": str(raw_path),
            "active_csv": str(csv_path),
            "progress_json": str(progress_path),
        }

        if args.dry_run:
            _write_dry_run_samples(
                dry_run_samples_path,
                tasks,
                condition,
                args,
                endpoint_bases,
            )
            summary["dry_run_samples_jsonl"] = str(dry_run_samples_path)
            summary["status"] = "dry_run_complete"
            atomic_write_json(summary_path, summary)
            atomic_write_json(progress_path, summary)
            return summary

        if endpoint_pool is None:
            raise RuntimeError("endpoint_pool is required outside --dry-run")

        generated_calls = 0
        new_successes = 0
        new_failures = 0
        started_at = time.monotonic()
        system_prompt = get_system_prompt()

        progress = dict(summary)
        progress.update(
            {
                "status": "running",
                "api_calls_completed_this_run": 0,
                "new_successful_responses": 0,
                "new_failed_responses": 0,
                "elapsed_seconds": 0.0,
                "calls_per_second": 0.0,
            }
        )
        atomic_write_json(progress_path, progress)

        use_short_ids = args.qwen_short_id_retry

        def worker(task: Mapping[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
            prompt_stimuli, original_by_alias = prepare_prompt_stimuli(
                task["stimuli"], use_short_ids
            )
            prompt = build_prompt(task["persona"], prompt_stimuli, condition)
            generation = generate_bundle(
                endpoint_pool,
                model=args.model,
                system_prompt=system_prompt,
                prompt=prompt,
                stimuli=prompt_stimuli,
                temperature=args.temperature,
                max_tokens=args.max_tokens,
                max_attempts=args.max_attempts,
                seed=args.seed,
                json_mode=args.json_mode,
                generation_profile=args.generation_profile,
                request_extra_body=args.request_extra_body,
            )

            if use_short_ids:
                for response in generation["responses"] or []:
                    response["tweet_id"] = original_by_alias[response["tweet_id"]]

            return task_to_records(
                task=task,
                model=args.model,
                generation=generation,
                save_prompt=args.save_prompts,
                prompt=prompt,
            )

        if tasks:
            ensure_jsonl_append_boundary(responses_path)
            ensure_jsonl_append_boundary(raw_path)
            with responses_path.open("a", encoding="utf-8") as response_handle, raw_path.open(
                "a", encoding="utf-8"
            ) as raw_handle:
                max_workers = min(len(tasks), endpoint_pool.total_slots)
                with ThreadPoolExecutor(max_workers=max_workers) as executor:
                    future_to_task = {executor.submit(worker, task): task for task in tasks}
                    for future in as_completed(future_to_task):
                        raw_record, records = future.result()
                        if use_short_ids:
                            raw_record["recovery_method"] = "short_tweet_ids_v1"

                            for record in records:
                                previous = existing.get(record["response_key"], {})
                                original_error = normalize_text(
                                    previous.get("recovery_original_error")
                                    or previous.get("parse_error")
                                )

                                if original_error:
                                    error_type = original_error.partition(":")[0]
                                    if error_type.startswith("missing_fields_for_"):
                                        error_type = "missing_fields"

                                    record["recovery_original_error_type"] = error_type
                                    record["recovery_original_error"] = original_error
                                    record["recovery_original_task_id"] = (
                                        previous.get("recovery_original_task_id")
                                        or previous.get("generation_task_id")
                                    )

                                if is_successful_record(record):
                                    record["recovery_method"] = "short_tweet_ids_v1"

                        append_jsonl(raw_handle, [raw_record])
                        append_jsonl(response_handle, records)
                        generated_calls += 1
                        for record in records:
                            existing[record["response_key"]] = record
                            if is_successful_record(record):
                                new_successes += 1
                            else:
                                new_failures += 1

                        if (
                            generated_calls % args.save_every == 0
                            or generated_calls == len(tasks)
                        ):
                            raw_handle.flush()
                            response_handle.flush()
                            os.fsync(raw_handle.fileno())
                            os.fsync(response_handle.fileno())
                            elapsed = max(1e-9, time.monotonic() - started_at)
                            progress.update(
                                {
                                    "generated_at_utc": utc_now(),
                                    "api_calls_completed_this_run": generated_calls,
                                    "new_successful_responses": new_successes,
                                    "new_failed_responses": new_failures,
                                    "elapsed_seconds": elapsed,
                                    "calls_per_second": generated_calls / elapsed,
                                }
                            )
                            atomic_write_json(progress_path, progress)
                            print(
                                f"[{framework}/{topic}/{condition}] "
                                f"calls={generated_calls}/{len(tasks)} "
                                f"new_successes={new_successes} "
                                f"new_failures={new_failures} "
                                f"rate={generated_calls / elapsed:.3f} calls/s"
                            )

        active_records = [existing[key] for key in expected_keys if key in existing]
        active_frame = pd.DataFrame(active_records)
        if not active_frame.empty:
            active_frame = active_frame.sort_values(
                ["profile_level", "selection_rank", "persona_id", "message_id"],
                kind="mergesort",
            )
        active_frame.to_csv(csv_path, index=False)

        final_successes = sum(
            1 for key in expected_set if is_successful_record(existing.get(key))
        )
        final_failures = expected_total - final_successes
        elapsed = max(1e-9, time.monotonic() - started_at)
        summary.update(
            {
                "status": "complete" if final_failures == 0 else "incomplete",
                "api_calls_completed_this_run": generated_calls,
                "new_successful_responses": new_successes,
                "new_failed_responses": new_failures,
                "final_successful_responses": final_successes,
                "final_missing_or_failed_responses": final_failures,
                "elapsed_seconds": elapsed,
                "calls_per_second": generated_calls / elapsed if generated_calls else 0.0,
            }
        )
        atomic_write_json(summary_path, summary)
        atomic_write_json(progress_path, summary)
        return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Generate resumable persona reactions for anonymous and counterfactually "
            "attributed Spanish X posts."
        )
    )
    parser.add_argument("--framework", choices=["iw", "mft"], required=True)
    parser.add_argument(
        "--personas",
        type=Path,
        default=None,
        help=(
            "Ranked persona CSV. Defaults to data/persona_selection_k20/"
            "iw_selected_topk.csv or mft_selected_topk.csv."
        ),
    )
    parser.add_argument(
        "--mft-responses",
        type=Path,
        default=None,
        help=(
            "Original JSON/CSV containing all 36 MFQ-2 item responses keyed by "
            "persona_id. Required for MFT unless complete item responses are embedded "
            "in the selected-persona CSV; ignored for IW."
        ),
    )
    parser.add_argument("--stimuli", type=Path, required=True, help="Path to x_stimuli.csv")
    parser.add_argument(
        "--ignore-keep-for-prompt",
        action="store_true",
        help=(
            "Select every row belonging to the requested topics, regardless of "
            "keep_for_prompt. Use only when this sampling decision has been made "
            "explicitly for the experiment."
        ),
    )
    parser.add_argument("--output-dir", type=Path, default=Path("data/spanish_reactions"))
    parser.add_argument(
        "--run-tag",
        default="default",
        help=(
            "Output namespace for one fixed generation configuration. "
            "Keep the same tag when extending K; change it when sampling parameters change."
        ),
    )
    parser.add_argument("--model", required=True, help="Model identifier exposed by the API server")
    parser.add_argument(
        "--generation-profile",
        choices=["auto", *sorted(GENERATION_PROFILES)],
        default="auto",
        help=(
            "Model-specific response mode. 'auto' selects gpt_oss for gpt-oss, "
            "qwen35_nonthinking for Qwen3.5, llama31_instruct for Llama 3.1 "
            "Instruct, and default otherwise. This does not change the prompt, "
            "temperature, seed or output schema."
        ),
    )
    parser.add_argument(
        "--api-base",
        action="append",
        default=None,
        help=(
            "OpenAI-compatible endpoint. Repeat once per vLLM replica. "
            "With N endpoints, --concurrency is applied per endpoint."
        ),
    )
    parser.add_argument("--api-key-env", default="OPENAI_API_KEY")
    parser.add_argument("--topic", nargs="+", choices=TOPICS, default=TOPICS)
    parser.add_argument(
        "--speaker-condition",
        nargs="+",
        choices=list(SPEAKER_CONDITIONS),
        default=list(SPEAKER_CONDITIONS),
    )
    parser.add_argument("--max-persona-rank", type=int, default=None)
    parser.add_argument(
        "--profile-level",
        nargs="+",
        choices=PROFILE_LEVELS,
        default=PROFILE_LEVELS,
        help="Persona profile levels to run. Defaults to high, mid and low.",
    )
    parser.add_argument("--max-stimuli-per-topic", type=int, default=None)
    parser.add_argument("--bundle-size", type=int, default=10)
    parser.add_argument(
        "--concurrency",
        type=int,
        default=8,
        help="Concurrent requests per API endpoint (not total across endpoints).",
    )
    parser.add_argument("--save-every", type=int, default=25)
    # Greedy decoding is the reproducible default; use a new run tag if changed.
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--max-attempts", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--http-max-retries", type=int, default=2)
    parser.add_argument("--json-mode", action="store_true")
    parser.add_argument(
        "--qwen-short-id-retry", action="store_true",
        help="After a completed Qwen pass, retry unresolved responses with short local IDs.",
    )
    parser.add_argument("--save-prompts", action="store_true")
    parser.add_argument(
        "--skip-model-check",
        action="store_true",
        help="Skip /v1/models identity verification. Not recommended for production.",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--dry-run-sample",
        type=int,
        default=3,
        help="Number of full planned prompt/input records saved per partition in --dry-run.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    args.generation_profile = resolve_generation_profile(
        args.model,
        args.generation_profile,
    )
    if args.qwen_short_id_retry and args.generation_profile != "qwen35_nonthinking":
        raise ValueError("--qwen-short-id-retry requires the Qwen non-thinking profile")
    args.request_extra_body = generation_extra_body(args.generation_profile)
    if args.bundle_size < 1 or args.concurrency < 1 or args.save_every < 1:
        raise ValueError("--bundle-size, --concurrency and --save-every must be at least 1")
    if args.http_max_retries < 0:
        raise ValueError("--http-max-retries must be >= 0")
    if args.dry_run_sample < 0:
        raise ValueError("--dry-run-sample must be >= 0")
    if args.max_persona_rank is not None and args.max_persona_rank < 1:
        raise ValueError("--max-persona-rank must be at least 1")
    if args.max_stimuli_per_topic is not None and args.max_stimuli_per_topic < 1:
        raise ValueError("--max-stimuli-per-topic must be at least 1")

    if args.personas is None:
        filename = (
            "iw_selected_topk.csv" if args.framework == "iw" else "mft_selected_topk.csv"
        )
        args.personas = Path("data/persona_selection_k20") / filename

    topics = list(dict.fromkeys(args.topic))
    conditions = list(dict.fromkeys(args.speaker_condition))
    profile_levels = list(dict.fromkeys(args.profile_level))
    api_bases = list(dict.fromkeys(args.api_base or ["http://127.0.0.1:8000/v1"]))

    mft_responses_lookup: Dict[str, Dict[str, int]] = {}
    if args.framework == "mft" and args.mft_responses is not None:
        mft_responses_lookup = load_mft_responses_lookup(args.mft_responses)
        print(
            f"MFQ-2 responses loaded: {len(mft_responses_lookup)} "
            f"from {args.mft_responses}"
        )

    personas = load_personas(
        args.personas,
        framework=args.framework,
        topics=topics,
        max_rank=args.max_persona_rank,
        mft_responses_lookup=mft_responses_lookup,
    )
    personas = [row for row in personas if row["profile_level"] in profile_levels]
    if not personas:
        raise ValueError("No personas remain after --profile-level filtering.")
    stimuli = load_stimuli(
        args.stimuli,
        topics=topics,
        max_per_topic=args.max_stimuli_per_topic,
        ignore_keep_for_prompt=args.ignore_keep_for_prompt,
    )

    config_path = (
        args.output_dir
        / safe_slug(args.run_tag)
        / safe_slug(args.model)
        / args.framework
        / "experiment_config.json"
    )
    experiment_config = {
        "script_version": SCRIPT_VERSION,
        "key_schema": KEY_SCHEMA,
        "prompt_version": PROMPT_VERSION,
        "model": args.model,
        "generation_profile": args.generation_profile,
        "request_extra_body": args.request_extra_body,
        "framework": args.framework,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "max_attempts": args.max_attempts,
        "seed": args.seed,
        "json_mode": args.json_mode,
        "bundle_size": args.bundle_size,
        "ignore_keep_for_prompt": args.ignore_keep_for_prompt,
        "persona_conditioning": "full-persona-profile",
        "mft_responses_sha256": (
            sha256_file(args.mft_responses)
            if args.framework == "mft" and args.mft_responses is not None
            else None
        ),
        "stimuli_sha256": sha256_file(args.stimuli),
    }
    ensure_experiment_config(config_path, experiment_config)

    print(f"Personas loaded: {len(personas)} from {args.personas}")
    print(f"Stimuli loaded: {len(stimuli)} from {args.stimuli}")
    print(f"Topics: {topics}")
    print(f"Profile levels: {profile_levels}")
    print(f"Speaker conditions: {conditions}")
    print(f"Generation profile: {args.generation_profile}")
    print(f"Request extra body: {args.request_extra_body}")
    print(f"API endpoints: {api_bases}")
    print(f"Concurrency per endpoint: {args.concurrency}")
    print(f"Total request slots: {0 if args.dry_run else len(api_bases) * args.concurrency}")

    endpoint_pool: Optional[EndpointPool] = None
    if not args.dry_run:
        api_key = os.environ.get(args.api_key_env, "EMPTY")
        endpoints: List[Tuple[str, Any]] = []
        for api_base in api_bases:
            client = create_client(
                api_base,
                api_key,
                args.timeout,
                args.http_max_retries,
            )
            if not args.skip_model_check:
                verify_endpoint_model(client, api_base, args.model)
                print(f"[OK] {api_base} serves {args.model}")
            endpoints.append((api_base, client))
        endpoint_pool = EndpointPool(endpoints, slots_per_endpoint=args.concurrency)

    summaries: List[Dict[str, Any]] = []

    for topic in topics:
        topic_personas = [row for row in personas if row["topic"] == topic]
        topic_stimuli = [row for row in stimuli if row["topic"] == topic]
        if not topic_personas or not topic_stimuli:
            print(
                f"[WARN] Skipping {topic}: personas={len(topic_personas)}, "
                f"stimuli={len(topic_stimuli)}"
            )
            continue
        for condition in conditions:
            summaries.append(
                run_partition(
                    args=args,
                    endpoint_pool=endpoint_pool,
                    endpoint_bases=api_bases,
                    framework=args.framework,
                    topic=topic,
                    condition=condition,
                    personas=topic_personas,
                    stimuli=topic_stimuli,
                )
            )

    overall = {
        "pipeline": "spanish_counterfactual_reactions",
        "script_version": SCRIPT_VERSION,
        "prompt_version": PROMPT_VERSION,
        "generated_at_utc": utc_now(),
        "run_tag": args.run_tag,
        "framework": args.framework,
        "model": args.model,
        "generation_profile": args.generation_profile,
        "request_extra_body": args.request_extra_body,
        "topics": topics,
        "profile_levels": profile_levels,
        "speaker_conditions": conditions,
        "api_bases": api_bases,
        "concurrency_per_endpoint": args.concurrency,
        "total_concurrency": 0 if args.dry_run else len(api_bases) * args.concurrency,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "max_attempts": args.max_attempts,
        "seed": args.seed,
        "json_mode": args.json_mode,
        "ignore_keep_for_prompt": args.ignore_keep_for_prompt,
        "bundle_size": args.bundle_size,
        "experiment_config": str(config_path),
        "personas_path": str(args.personas.resolve()),
        "personas_sha256": sha256_file(args.personas),
        "persona_conditioning": "full-persona-profile",
        "mft_responses_path": (
            str(args.mft_responses.resolve())
            if args.framework == "mft" and args.mft_responses is not None
            else None
        ),
        "mft_responses_sha256": (
            sha256_file(args.mft_responses)
            if args.framework == "mft" and args.mft_responses is not None
            else None
        ),
        "stimuli_path": str(args.stimuli.resolve()),
        "stimuli_sha256": sha256_file(args.stimuli),
        "partitions": summaries,
        "planned_api_calls_total": int(sum(s.get("planned_api_calls", 0) for s in summaries)),
        "api_calls_completed_this_run_total": int(
            sum(s.get("api_calls_completed_this_run", 0) for s in summaries)
        ),
    }
    overall_path = (
        args.output_dir
        / safe_slug(args.run_tag)
        / safe_slug(args.model)
        / args.framework
        / "latest_run_summary.json"
    )
    atomic_write_json(overall_path, overall)
    incomplete = sum(summary.get("status") == "incomplete" for summary in summaries)
    print(f"Overall summary: {overall_path}")
    print(f"Planned API calls: {overall['planned_api_calls_total']}")
    if incomplete:
        print(f"Run completed with {incomplete} incomplete partitions; rerun to retry failures.")
        raise SystemExit(2)


if __name__ == "__main__":
    main()
