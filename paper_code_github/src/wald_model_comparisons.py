from pathlib import Path
from datetime import datetime, timezone
from itertools import product, combinations
from statistics import NormalDist
import gc, hashlib, json, math, os, re
import numpy as np
import pandas as pd
display = print
PROJECT_ROOT = Path(os.environ.get("SPANISH_PROJECT_ROOT", "."))
OUT = PROJECT_ROOT / 'data/analysis/rq1_rq3_contrasts' / datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%fZ')
MODELS = ['gpt_oss', 'qwen', 'llama', 'ministral']
FW = ['iw','mft']
TOPIC_ORDER = ['economy_employment', 'household_costs', 'immigration_border', 'corruption']
NAMED_SPEAKERS = ['pedro_sanchez', 'alberto_nunez_feijoo', 'santiago_abascal']

COMPARISONS = [(a, b) for b, a in combinations(MODELS, 2)]
CELLS = [('RQ1', 'all', 'all')] + [('RQ3', f, t) for f, t in product(FW, TOPIC_ORDER)]
N_EST = len(MODELS) * len(CELLS) * len(NAMED_SPEAKERS)
N_DIFF = len(COMPARISONS) * len(CELLS) * len(NAMED_SPEAKERS)
ALPHA = 0.05
FILES = ['RQ1_overall_by_model.csv', 'RQ3_topic_by_model.csv']
assert (N_EST, N_DIFF) == (108, 162)
def critical(n):
    return NormalDist().inv_cdf(1 - ALPHA / (2*n))

SHOW_DETAILS = False
GPT_TAGS = {
    "economy_immigration": "prod_fullpersona_k50_t0_b10_v1_3_0",
    "corruption_household": "prod_fullpersona_k50_corruption_household_t0_b10_v1_3_0",
}
GPT_TOPIC_GROUP = {
    "economy_employment": "economy_immigration",
    "immigration_border": "economy_immigration",
    "corruption": "corruption_household",
    "household_costs": "corruption_household",
}
RUNS = {
    "gpt_oss": ("openai/gpt-oss-20b", GPT_TAGS),
    "qwen": (
        "Qwen/Qwen3.5-9B",
        "prod_fullpersona_k50_alltopics_qwen35_9b_t0_b10_v1_4_0",
    ),
    "llama": (
        "meta-llama/Llama-3.1-8B-Instruct",
        "prod_fullpersona_k50_alltopics_llama31_8b_t0_b10_v1_4_0",
    ),
    "ministral": (
        "mistralai/Ministral-3-8B-Instruct-2512",
        "prod_fullpersona_k50_alltopics_ministral3_8b_fp8_t0_b10_b5_b1_v1_4_0",
    ),
}

def run_roots(key):
    model_id, tags = RUNS[key]
    if isinstance(tags, str):
        tags = {"all_topics": tags}
    return {label: PROJECT_ROOT / "data/spanish_reactions" / tag / model_id.replace("/", "_")
            for label, tag in tags.items()}

def partition_paths(key):
    roots = run_roots(key)
    parts = []
    for fw, topic, speaker in product(PERSONA_FILES, TOPIC_ORDER, SPEAKER_ORDER):
        label = GPT_TOPIC_GROUP[topic] if key == "gpt_oss" else "all_topics"
        parts.append((fw, topic, speaker, roots[label] / fw / topic / speaker))
    filename = "responses_active.csv"

    if (key == "gpt_oss" and not all((p / filename).is_file() for *_, p in parts)
            and all((p / "responses.jsonl").is_file() for *_, p in parts)):
        filename = "responses.jsonl"
    for fw, topic, speaker, folder in parts:
        yield fw, topic, speaker, folder / filename

def show_detail(value):
    if SHOW_DETAILS:
        display(value)

PERSONA_FILES = {
    "iw": PROJECT_ROOT / "data/persona_selection_k50/iw_selected_topk.csv",
    "mft": PROJECT_ROOT / "data/persona_selection_k50/mft_selected_topk.csv",
}

STIMULI_FILE = PROJECT_ROOT / "data/processed/x_stimuli.csv"
STIMULI_QA_FILE = PROJECT_ROOT / "data/processed/x_stimuli_qa.csv"

PROFILE_ORDER = ["high", "mid", "low"]

SPEAKER_ORDER = ["anonymous", *NAMED_SPEAKERS]

STANCE_TO_SCORE = {
    "support": 1,
    "supportive": 1,
    "in_favor": 1,
    "in favour": 1,
    "neutral": 0,
    "mixed": 0,
    "ambivalent": 0,
    "reject": -1,
    "rejection": -1,
    "rejecting": -1,
    "oppose": -1,
    "opposed": -1,
}

EXPECTED_STIMULI_BEFORE_QA = 1_083
EXPECTED_VALID_STIMULI = 1_075
EXPECTED_EXCLUDED_STIMULI = 8
EXPECTED_EXCLUSION_REASONS = {
    "duplicate_text": 4,
    "too_short|too_few_words|anonymization_degraded": 4,
}
EXPECTED_TOTAL_RESPONSES = 1_290_000
STRICT_EXPECTED_COUNT = False

def check_inputs():
    if not MODELS or len(set(MODELS)) != len(MODELS) or not set(MODELS) <= set(RUNS):
        raise ValueError(f"Select each model once from {list(RUNS)}.")
    shared = [*PERSONA_FILES.values(), STIMULI_FILE, STIMULI_QA_FILE]
    missing = [str(p) for p in shared if not p.is_file()]
    for key in MODELS:
        paths = list(partition_paths(key))
        count = sum(p.is_file() for *_, p in paths)
        print(f"{key:10s} {count}/32 {paths[0][-1].name}", flush=True)
        for label, root in run_roots(key).items():
            print(f"    {label}  {root}")
        missing.extend(str(p) for *_, p in paths if not p.is_file())
    if missing:
        raise FileNotFoundError(f"Missing {len(missing)} files. Check the project root and input paths.\n"
                                + "\n".join(missing[:8]))

def normalize_text(value):
    if value is None:
        return ""
    if isinstance(value, float) and pd.isna(value):
        return ""
    return str(value).strip()

def normalize_id(value):
    value = normalize_text(value)
    return re.sub(r"\.0$", "", value)

def normalize_key(value):
    value = normalize_text(value).lower()
    value = re.sub(r"[^a-z0-9]+", "_", value).strip("_")
    return value

def maybe_json(value):
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text or text[0] not in "[{":
        return value
    try:
        return json.loads(text)
    except Exception:
        return value

def normalize_actor_id(value):

    key = normalize_key(value)
    if not key or key in {"none", "null", "nan", "unknown"}:
        return ""
    if "sanchez" in key:
        return "pedro_sanchez"
    if "feijoo" in key or "nunez" in key:
        return "alberto_nunez_feijoo"
    if "abascal" in key:
        return "santiago_abascal"
    return key

def parse_implausible_speakers(value):

    if value is None or (isinstance(value, float) and pd.isna(value)):
        return []
    parsed = maybe_json(value)
    if isinstance(parsed, dict):
        values = [key for key, flag in parsed.items() if bool(flag)]
    elif isinstance(parsed, list):
        values = parsed
    else:
        text = normalize_text(parsed)
        if not text or text.lower() in {"none", "null", "nan", "false", "[]"}:
            return []
        values = re.split(r"[;,|]+", text)

    actors = []
    for item in values:
        actor = normalize_actor_id(item)
        if actor in NAMED_SPEAKERS and actor not in actors:
            actors.append(actor)
    return actors

SECONDARY_FIELDS = {
    "agreement": ("agreement", "agreement_score"),
    "legitimacy": ("legitimacy", "legitimacy_score"),
    "offensiveness": ("offensiveness", "offensiveness_score"),
    "endorsement": ("endorsement", "endorsement_score"),
}

def normalize_stance(value):
    key = normalize_text(value).lower().replace("-", "_")
    key = re.sub(r"\s+", " ", key)
    if key in STANCE_TO_SCORE:
        score = STANCE_TO_SCORE[key]
        return {1: "support", 0: "neutral", -1: "reject"}[score]
    return key

def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

PAIR_KEYS = [
    "framework",
    "topic",
    "profile_level",
    "selection_rank",
    "persona_id",
    "message_id",
]
RESPONSE_KEYS = PAIR_KEYS + ["speaker_condition"]

DATA_COLUMNS = RESPONSE_KEYS + [
    "stance", *SECONDARY_FIELDS, "emotional_reaction", "brief_reason",
]
SOURCE_COLUMNS = DATA_COLUMNS + ["model", "response_key", "parse_error"]
AUDIT_COLUMNS = ["recovery_method", "recovery_original_error_type", "generation_stage"]

def read_gpt_jsonl(path):

    by_key = {}
    seen_stance = {}
    with path.open(encoding="utf-8-sig") as file:
        for i, line in enumerate(file, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or not set(SOURCE_COLUMNS).issubset(row):
                raise ValueError(f"{path} row {i} has an unexpected format")
            rid = normalize_text(row["response_key"])
            stance = normalize_stance(row["stance"])
            ok = not normalize_text(row["parse_error"]) and stance in {"support", "neutral", "reject"}
            if ok:
                if rid in seen_stance and seen_stance[rid] != stance:
                    raise ValueError(f"{path} row {i} has conflicting stances for {rid}")
                seen_stance[rid] = stance
            if ok or rid not in seen_stance:
                by_key[rid] = {k: normalize_text(row[k]) for k in SOURCE_COLUMNS}
    return pd.DataFrame(by_key.values(), columns=SOURCE_COLUMNS)

def read_partition(key, fw, topic, speaker, path):
    if key == "gpt_oss" and path.suffix == ".jsonl":
        df = read_gpt_jsonl(path)
        fields = set(df.columns)
    else:
        fields = set(pd.read_csv(path, nrows=0, encoding="utf-8-sig").columns)
        missing = set(SOURCE_COLUMNS) - fields
        if missing:
            raise ValueError(f"{path} — missing columns {sorted(missing)}")
        df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8-sig",
                         usecols=SOURCE_COLUMNS + [c for c in AUDIT_COLUMNS if c in fields])
    for name, value in {"model": RUNS[key][0], "framework": fw, "topic": topic,
                        "speaker_condition": speaker}.items():
        if df.empty or not df[name].eq(value).all():
            raise ValueError(f"{path} — {name} does not match {value}")
    for name in ("message_id", "persona_id"):
        df[name] = df[name].map(normalize_id)
    df["profile_level"] = df["profile_level"].map(normalize_key)
    df["selection_rank"] = pd.to_numeric(df["selection_rank"], errors="raise").astype("Int64")
    if (df["response_key"].duplicated().any() or df["response_key"].str.strip().eq("").any()
            or df.duplicated(RESPONSE_KEYS).any()):
        raise ValueError(f"Duplicate or empty keys in {path}")
    if (df[["persona_id", "message_id"]].eq("").any().any()
            or not df["profile_level"].isin(PROFILE_ORDER).all()
            or not df["selection_rank"].between(1, 50).fillna(False).all()):
        raise ValueError(f"Invalid identifiers, profiles, or ranks in {path}")

    df["stance"] = df["stance"].map(normalize_stance)
    ok = df["parse_error"].str.strip().eq("") & df["stance"].isin(["support","neutral","reject"])

    rec = (int((df["recovery_method"].str.strip().ne("") & ok).sum())
           if "recovery_method" in df else None)
    record = dict(model=RUNS[key][0], framework=fw, topic=topic, speaker_condition=speaker,
                  file=str(path.relative_to(PROJECT_ROOT)), sha256=sha256(path), rows=len(df),
                  valid=int(ok.sum()), unresolved=int((~ok).sum()), flagged_recoveries=rec)
    keep = DATA_COLUMNS + [c for c in AUDIT_COLUMNS if c in fields]
    clean = df.loc[ok, keep].copy()
    for col in SECONDARY_FIELDS:
        clean[col] = pd.to_numeric(clean[col], errors="coerce").astype(float)
    return clean, record

def load_final_responses(key, TABLE_DIR):
    parts, audit = [], []
    for i, (fw, topic, speaker, path) in enumerate(partition_paths(key), 1):
        block, record = read_partition(key, fw, topic, speaker, path)
        parts.append(block)
        audit.append(record)
        if i % 4 == 0:
            print(f"  {i}/32  {fw} / {topic}", flush=True)
    counts = pd.DataFrame(audit)
    counts.to_csv(TABLE_DIR / "input_partitions.csv", index=False)
    n = int(counts["rows"].sum())
    if n != 1_299_600:
        raise ValueError(f"{key} — found {n:,} rows before QA, expected 1,299,600. "
                         "Check input_partitions.csv.")
    responses = pd.concat(parts, ignore_index=True)
    print(f"Before QA | valid {len(responses):,}/{n:,} | unresolved {n-len(responses):,}")
    return responses, counts

def attach_metadata(responses, TABLE_DIR):

    def load_persona_selection(framework, path):
        df = pd.read_csv(path, dtype={"persona_id": str})
        df.columns = [normalize_key(c) for c in df.columns]

        aliases = {
            "polarity": "profile_level",
            "position": "profile_level",
            "rank": "selection_rank",
        }
        for old, new in aliases.items():
            if new not in df.columns and old in df.columns:
                df = df.rename(columns={old: new})

        required = {"topic", "profile_level", "selection_rank", "persona_id"}
        missing = required - set(df.columns)
        if missing:
            raise ValueError(f"{path}: missing persona columns {sorted(missing)}")

        df["framework"] = framework
        df["persona_id"] = df["persona_id"].map(normalize_id)
        df["topic"] = df["topic"].map(normalize_key)
        df["profile_level"] = df["profile_level"].map(normalize_key)
        df["selection_rank"] = pd.to_numeric(df["selection_rank"], errors="coerce")
        return df

    persona_selection = pd.concat(
        [load_persona_selection(f, p) for f, p in PERSONA_FILES.items()],
        ignore_index=True,
    )

    persona_keys = [
        "framework",
        "topic",
        "persona_id",
        "profile_level",
        "selection_rank",
    ]

    persona_lookup = persona_selection[persona_keys].drop_duplicates()

    lookup_unique = persona_lookup.copy()
    duplicate_lookup = lookup_unique.duplicated(
        ["framework", "topic", "persona_id"], keep=False
    )
    if duplicate_lookup.any():
        print(
            "Persona lookup rows ambiguous within framework/topic/persona:",
            int(duplicate_lookup.sum()),
        )
    lookup_unique = lookup_unique.loc[~duplicate_lookup]

    responses = responses.merge(
        lookup_unique.rename(columns={
            "profile_level": "profile_level_lookup",
            "selection_rank": "selection_rank_lookup",
        }),
        on=["framework", "topic", "persona_id"],
        how="left",
    )

    responses["profile_level"] = responses["profile_level"].replace("", np.nan)
    responses["profile_level"] = responses["profile_level"].fillna(
        responses["profile_level_lookup"]
    )
    responses["selection_rank"] = responses["selection_rank"].fillna(
        responses["selection_rank_lookup"]
    )
    responses = responses.drop(
        columns=["profile_level_lookup", "selection_rank_lookup"]
    )

    stimuli = pd.read_csv(STIMULI_FILE, dtype=str, keep_default_na=False)
    stimuli.columns = [normalize_key(c) for c in stimuli.columns]

    if "message_id" not in stimuli.columns:
        for candidate in ("tweet_id", "post_id", "id"):
            if candidate in stimuli.columns:
                stimuli["message_id"] = stimuli[candidate]
                break

    if "message_id" not in stimuli.columns:
        raise ValueError("No message ID column found in x_stimuli.csv")

    stimuli["message_id"] = stimuli["message_id"].map(normalize_id)
    if "topic" in stimuli.columns:
        stimuli["stimulus_topic"] = stimuli["topic"].map(normalize_key)

    stimuli_qa = pd.read_csv(
        STIMULI_QA_FILE,
        dtype=str,
        keep_default_na=False,
    )
    stimuli_qa.columns = [normalize_key(c) for c in stimuli_qa.columns]

    if "message_id" not in stimuli_qa.columns:
        for candidate in ("tweet_id", "post_id", "id"):
            if candidate in stimuli_qa.columns:
                stimuli_qa["message_id"] = stimuli_qa[candidate]
                break
    if "message_id" not in stimuli_qa.columns:
        raise ValueError("No message ID column found in x_stimuli_qa.csv")

    real_actor_column = next(
        (
            column
            for column in ("actor_id", "real_actor_id", "author_id", "original_actor_id")
            if column in stimuli_qa.columns
        ),
        None,
    )
    implausible_column = next(
        (
            column
            for column in ("implausible_under", "implausible_speakers")
            if column in stimuli_qa.columns
        ),
        None,
    )
    if real_actor_column is None or implausible_column is None:
        raise ValueError(
            "x_stimuli_qa.csv must contain the real actor and implausible_under. "
            f"Columns found: {sorted(stimuli_qa.columns)}"
        )

    stimuli_qa["message_id"] = stimuli_qa["message_id"].map(normalize_id)
    if "topic" not in stimuli_qa.columns:
        raise ValueError("x_stimuli_qa.csv must contain topic")
    if "exclude_reason" not in stimuli_qa.columns:
        raise ValueError("x_stimuli_qa.csv must contain exclude_reason")

    stimuli_qa["topic"] = stimuli_qa["topic"].map(normalize_key)
    stimuli_qa["exclude_reason"] = (
        stimuli_qa["exclude_reason"].astype(str).str.strip()
    )
    experiment_stimuli_qa = stimuli_qa.loc[
        stimuli_qa["topic"].isin(TOPIC_ORDER)
    ].copy()
    excluded_stimuli = experiment_stimuli_qa.loc[
        experiment_stimuli_qa["exclude_reason"].ne(""),
        ["message_id", "topic", "exclude_reason"],
    ].drop_duplicates("message_id")
    valid_stimuli_qa = experiment_stimuli_qa.loc[
        experiment_stimuli_qa["exclude_reason"].eq("")
    ].copy()
    valid_message_ids = set(valid_stimuli_qa["message_id"])

    if experiment_stimuli_qa["message_id"].nunique() != EXPECTED_STIMULI_BEFORE_QA:
        raise AssertionError(
            "Expected "
            f"{EXPECTED_STIMULI_BEFORE_QA:,} candidate stimuli in the four topics, "
            f"found {experiment_stimuli_qa['message_id'].nunique():,}."
        )
    if len(valid_message_ids) != EXPECTED_VALID_STIMULI:
        raise AssertionError(
            f"Expected {EXPECTED_VALID_STIMULI:,} QA-valid stimuli, "
            f"found {len(valid_message_ids):,}."
        )
    if excluded_stimuli["message_id"].nunique() != EXPECTED_EXCLUDED_STIMULI:
        raise AssertionError(
            f"Expected {EXPECTED_EXCLUDED_STIMULI} excluded stimuli, "
            f"found {excluded_stimuli['message_id'].nunique():,}."
        )
    actual_exclusion_reasons = {
        str(reason): int(count)
        for reason, count in excluded_stimuli["exclude_reason"].value_counts().items()
    }
    if actual_exclusion_reasons != EXPECTED_EXCLUSION_REASONS:
        raise AssertionError(
            f"Unexpected stimulus-QA reasons: {actual_exclusion_reasons}. "
            f"Expected {EXPECTED_EXCLUSION_REASONS}."
        )

    excluded_stimuli.to_csv(
        TABLE_DIR / "rq1_excluded_stimuli.csv", index=False
    )
    print("Candidate stimuli in four topics:", EXPECTED_STIMULI_BEFORE_QA)
    print("QA-valid stimuli retained:", len(valid_message_ids))
    print("Stimuli excluded by exclude_reason:", len(excluded_stimuli))
    show_detail(excluded_stimuli.sort_values(["exclude_reason", "message_id"]))

    stimuli = stimuli.loc[stimuli["message_id"].isin(valid_message_ids)].copy()
    responses = responses.loc[responses["message_id"].isin(valid_message_ids)].copy()
    stimuli_qa = valid_stimuli_qa
    stimuli_qa["real_actor_id"] = stimuli_qa[real_actor_column].map(
        normalize_actor_id
    )
    stimuli_qa["implausible_speakers"] = stimuli_qa[implausible_column].map(
        lambda value: "|".join(parse_implausible_speakers(value))
    )

    qa_lookup = stimuli_qa[
        ["message_id", "exclude_reason", "real_actor_id", "implausible_speakers"]
    ].drop_duplicates()
    qa_conflicts = qa_lookup.duplicated("message_id", keep=False)
    if qa_conflicts.any():
        show_detail(qa_lookup.loc[qa_conflicts].head(20))
        raise ValueError("Conflicting QA metadata found for the same message_id")

    stimuli = stimuli.merge(
        qa_lookup,
        on="message_id",
        how="left",
        validate="one_to_one",
    )

    missing_qa = stimuli["real_actor_id"].isna() | stimuli["real_actor_id"].eq("")
    print("Stimuli missing real-author QA metadata:", int(missing_qa.sum()))
    if missing_qa.any():
        show_detail(stimuli.loc[missing_qa, ["message_id"]].head(20))
        raise ValueError("Some stimuli are missing real-author QA metadata")

    stimulus_keep = [
        c for c in (
            "message_id",
            "stimulus_topic",
            "tweet_id",
            "date",
            "text_anon",
            "keep_for_prompt",
            "exclude_reason",
            "real_actor_id",
            "implausible_speakers",
        )
        if c in stimuli.columns
    ]

    responses = responses.merge(
        stimuli[stimulus_keep].drop_duplicates("message_id"),
        on="message_id",
        how="left",
    )

    if not responses["stimulus_topic"].eq(responses["topic"]).all():
        raise ValueError("Response and post topics differ.")
    if len(persona_lookup) != 1200 or len(persona_selection) != 1200:
        raise ValueError("Expected 1,200 persona assignments across both frameworks.")
    assignments = responses[persona_keys].drop_duplicates()
    if not assignments.merge(persona_lookup, on=persona_keys, how="left", indicator=True)["_merge"].eq("both").all():
        raise ValueError("Persona IDs, profiles, or ranks differ from the top-50 selection.")

    responses["stance_score"] = responses["stance"].map(
        {"support": 1, "neutral": 0, "reject": -1}
    )
    responses["selection_rank"] = pd.to_numeric(
        responses["selection_rank"], errors="coerce"
    ).astype("Int64")

    show_detail(persona_selection.groupby(
        ["framework", "topic", "profile_level"], observed=True
    ).size().rename("selected_personas").reset_index())
    return (
        responses, persona_selection, stimuli, qa_lookup, excluded_stimuli,
        valid_message_ids,
    )

def validate_responses(responses, persona_selection, stimuli, TABLE_DIR):

    required_columns = [
        "framework",
        "topic",
        "profile_level",
        "selection_rank",
        "persona_id",
        "message_id",
        "speaker_condition",
        "stance",
        "stance_score",
    ]

    missing_columns = [c for c in required_columns if c not in responses.columns]
    if missing_columns:
        raise ValueError(f"Missing required flattened columns: {missing_columns}")

    print("Rows before validity filtering:", len(responses))
    print("Frameworks:", sorted(responses["framework"].dropna().unique()))
    print("Topics:", sorted(responses["topic"].dropna().unique()))
    print("Profiles:", sorted(responses["profile_level"].dropna().unique()))
    print("Speakers:", sorted(responses["speaker_condition"].dropna().unique()))
    print("Stances:", responses["stance"].value_counts(dropna=False).to_dict())

    invalid = responses[
        responses[required_columns[:-1]].isna().any(axis=1)
        | responses["stance_score"].isna()
    ].copy()

    print("Rows with missing keys or unmapped stance:", len(invalid))
    if not invalid.empty:
        show_detail(invalid.head(20))

    analysis_df = responses[
        responses["framework"].isin(["iw", "mft"])
        & responses["topic"].isin(TOPIC_ORDER)
        & responses["profile_level"].isin(PROFILE_ORDER)
        & responses["speaker_condition"].isin(SPEAKER_ORDER)
        & responses["stance_score"].notna()
        & responses["message_id"].ne("")
        & responses["persona_id"].ne("")
    ].copy()

    duplicates = analysis_df.duplicated(RESPONSE_KEYS, keep=False)
    print("Duplicate response rows:", int(duplicates.sum()))
    if duplicates.any():
        duplicate_check = (
            analysis_df.loc[duplicates]
            .groupby(RESPONSE_KEYS, dropna=False)["stance"]
            .agg(n="size", unique_stances="nunique")
            .reset_index()
        )
        conflicting = duplicate_check[duplicate_check["unique_stances"] > 1]
        if not conflicting.empty:
            show_detail(conflicting.head(20))
            raise ValueError("Conflicting duplicate responses detected; do not deduplicate silently.")
        analysis_df = analysis_df.drop_duplicates(RESPONSE_KEYS, keep="last")

    if STRICT_EXPECTED_COUNT and len(analysis_df) != EXPECTED_TOTAL_RESPONSES:
        raise AssertionError(
            f"Expected {EXPECTED_TOTAL_RESPONSES:,} successful responses, "
            f"found {len(analysis_df):,}."
        )

    observed_counts = (
        analysis_df.groupby(
            ["framework", "topic", "speaker_condition"], observed=True
        )
        .size()
        .rename("successful_responses")
        .reset_index()
    )

    expected_by_cell = (
        persona_selection.groupby(["framework", "topic"], observed=True)
        .size()
        .rename("personas")
        .reset_index()
        .merge(
            stimuli.groupby("stimulus_topic", observed=True)
            .size()
            .rename("messages")
            .reset_index()
            .rename(columns={"stimulus_topic": "topic"}),
            on="topic",
            how="left",
        )
    )
    expected_by_cell["expected_per_speaker"] = (
        expected_by_cell["personas"] * expected_by_cell["messages"]
    )

    expected_by_cell = expected_by_cell.merge(
        pd.DataFrame({"speaker_condition": SPEAKER_ORDER}), how="cross"
    )
    missingness = observed_counts.merge(
        expected_by_cell,
        on=["framework", "topic", "speaker_condition"],
        how="outer", validate="one_to_one",
    )
    missingness["successful_responses"] = missingness["successful_responses"].fillna(0)
    missingness["missing_responses"] = (
        missingness["expected_per_speaker"] - missingness["successful_responses"]
    )

    missingness.to_csv(TABLE_DIR / "rq1_missingness_by_condition.csv", index=False)
    show_detail(missingness.sort_values(["framework", "topic", "speaker_condition"]))

    print(f"Valid successful responses: {len(analysis_df):,}")
    print(f"Expected responses:         {EXPECTED_TOTAL_RESPONSES:,}")
    print(f"Difference:                 {EXPECTED_TOTAL_RESPONSES - len(analysis_df):,}")

    if (len(missingness) != 32
            or missingness["expected_per_speaker"].sum() != EXPECTED_TOTAL_RESPONSES
            or missingness["missing_responses"].lt(0).any()
            or len(analysis_df) != len(responses)):
        raise ValueError("Inconsistent counts after QA. Check rq1_missingness_by_condition.csv.")
    return analysis_df

def load_quartets(model_key, directory):

    directory.mkdir(parents=True, exist_ok=False)
    responses, audit = load_final_responses(model_key, directory)
    clean, persons, posts, _, _, _ = attach_metadata(responses, directory)
    del responses
    validated = validate_responses(clean, persons, posts, directory)
    del clean
    wide = validated.pivot(index=PAIR_KEYS, columns='speaker_condition', values='stance_score')
    complete = wide.reindex(columns=SPEAKER_ORDER).dropna(how='any')
    if not complete.index.is_unique or complete.empty or not complete.isin([-1, 0, 1]).all().all():
        raise ValueError(f'Invalid quartets for {model_key}')
    changes = complete[NAMED_SPEAKERS].sub(complete['anonymous'], axis='index').astype('int8')
    return changes.sort_index()

def groups(index):
    d = index.to_frame(index=False)
    yield CELLS[0], np.arange(len(d))
    ix = d.groupby(['framework', 'topic'], observed=True, sort=False).indices
    if set(ix) != set(product(FW, TOPIC_ORDER)):
        raise ValueError('Expected eight framework and topic combinations.')
    for cell in CELLS[1:]:
        yield cell, ix[cell[1:]]

def cluster_estimator(index):

    msg, messages = pd.factorize(index.get_level_values('message_id').astype(str))
    per, persons = pd.factorize(index.get_level_values('persona_id').astype(str))
    n = len(index)
    if n < 3 or min(len(messages),len(persons)) < 2 or (msg < 0).any() or (per < 0).any():
        raise ValueError("Each dimension requires at least two clusters.")
    both = pd.factorize(msg.astype(np.int64)*len(persons) + per)[0]
    def estimate(y):
        y = np.asarray(y, dtype=np.float64)
        if y.shape != (n,) or not np.isfinite(y).all():
            raise ValueError('Incomplete or misaligned data.')
        mu = float(y.mean())
        residuals = y - mu
        def component(codes):
            sums = np.bincount(codes, weights=residuals)
            g = len(sums)
            return float(np.sum(sums*sums)) * (g / (g-1)) / (n*n)
        var = component(msg) + component(per) - component(both)

        se = math.sqrt(var) if np.isfinite(var) and var >= 0 else np.nan
        return mu, se
    return estimate, len(messages), len(persons)

def count_cells(model_key, changes):
    return {(rq,f,t,model_key):len(ix) for (rq,f,t),ix in groups(changes.index)}

def pair_models(by_model):
    if set(by_model) != set(MODELS):
        raise ValueError("All four models are required.")
    for m in MODELS:
        df = by_model[m]
        if (list(df.index.names) != PAIR_KEYS or not df.index.is_unique
                or list(df.columns) != NAMED_SPEAKERS or df.isna().any().any()):
            raise ValueError(f'Duplicate keys or missing observations in {m}')

    matched = pd.concat([by_model[m] for m in MODELS], axis=1, keys=MODELS,
                        join='inner', verify_integrity=True).sort_index()
    if matched.empty or matched.isna().any().any() or not matched.index.is_unique:
        raise ValueError("Nessuna intersezione valida fra i modelli.")
    return matched

def paired_intervals(matched, counts):
    rows = []
    z = critical(N_DIFF)
    for (rq,f,t), ix in groups(matched.index):
        block = matched.iloc[ix]
        estimate, n_posts, n_personas = cluster_estimator(block.index)
        for speaker, (a, b) in product(NAMED_SPEAKERS, COMPARISONS):
            ya = block[(a,speaker)].to_numpy(dtype=float)
            yb = block[(b,speaker)].to_numpy(dtype=float)
            d, se = estimate(ya - yb)
            if not np.isclose(d, ya.mean()-yb.mean(), rtol=0, atol=1e-12):
                raise AssertionError('Differenza does not match le medie appaiate.')
            lo, hi = d-z*se, d+z*se
            ok = bool(np.isfinite(se))
            rows.append(dict(rq=rq, framework=f, topic=t, speaker_condition=speaker,
                             model_a=a, model_b=b, effect_a=ya.mean(), effect_b=yb.mean(),
                             a_minus_b=d, sim95_lo=lo, sim95_hi=hi,
                             excludes_zero=(lo>0 or hi<0) if ok else pd.NA,
                             se_paired=se, n_common=len(block), n_posts=n_posts, n_personas=n_personas,
                             n_a_before_matching=counts[rq,f,t,a], n_b_before_matching=counts[rq,f,t,b],
                             ci_status='ok' if ok else 'invalid_two_way_variance',
                             method='Paired differences, two-way CR1 (post and persona), Bonferroni',
                             family_contrasts=N_DIFF, critical_z=z))
    result = pd.DataFrame(rows)
    if len(result) != N_DIFF:
        raise ValueError("Unexpected number of comparisons.")
    return result

def analyze_project(folder):
    check_inputs()
    by_model, counts = {}, {}
    for m in MODELS:
        print(f'\n{m}', flush=True)
        changes = load_quartets(m, folder/'audit'/m)
        counts.update(count_cells(m, changes))
        by_model[m] = changes
        print(f"{m} | {len(changes):,} complete quartets", flush=True)
        gc.collect()
    common = pair_models(by_model)
    print(f'Quartets matched across all four models {len(common):,}', flush=True)
    coverage = []
    for (rq,f,t), ix in groups(common.index):
        for m in MODELS:
            n0 = counts[rq,f,t,m]
            coverage.append(dict(rq=rq, framework=f, topic=t, model=m, n_model=n0, n_common=len(ix),
                                 dropped_for_matching=n0-len(ix)))
    pd.DataFrame(coverage).to_csv(folder/'coverage_matched.csv', index=False)
    paired = paired_intervals(common, counts)
    paired.to_csv(folder/'RQ1_RQ3_paired_comparisons.csv', index=False)
    if not paired.ci_status.eq('ok').all():
        display(paired[paired.ci_status.ne('ok')])
        print('Invalid variance estimates. Only point estimates are available for the flagged comparisons.')
    return paired, common

from scipy.stats import chi2, norm

def _rq3_component(scores, labels):

    codes, levels = pd.factorize(labels, sort=False)
    g = len(levels)
    if g < 2 or (codes < 0).any():
        raise ValueError("Missing or insufficient cluster identifiers.")
    if g == len(scores):
        sums = scores
    else:
        sums = np.zeros((g, scores.shape[1]), dtype=float)
        np.add.at(sums, codes, scores)
    return (g / (g-1)) * (sums.T @ sums)

def _rq3_basis(levels, a, b):

    unit = np.eye(len(levels))
    return (unit[levels.index(a)] - unit[levels.index(b)])[1:]

def _rq3_fit(block, framework, previous):

    ix = block.index
    cols = list(product(MODELS, NAMED_SPEAKERS))
    n = len(block)
    Y = block.loc[:, cols].to_numpy(dtype=float).reshape(n, len(MODELS), len(NAMED_SPEAKERS))
    if not np.isfinite(Y).all() or not ix.is_unique:
        raise ValueError("Complete quartets with unique keys are required.")
    top = pd.Categorical(ix.get_level_values("topic"), categories=TOPIC_ORDER).codes
    if (top < 0).any() or set(top) != set(range(len(TOPIC_ORDER))):
        raise ValueError(f"{framework} | missing or unexpected topic")
    sizes = np.bincount(top)

    for j, t in enumerate(TOPIC_ORDER):
        means = Y[top == j].mean(axis=0)
        for (a,b), s in product(COMPARISONS, NAMED_SPEAKERS):
            old = previous.loc[(framework, t, s, a, b)]
            k = NAMED_SPEAKERS.index(s)
            new = [means[MODELS.index(a),k], means[MODELS.index(b),k]]
            if old.n_common != sizes[j] or not np.allclose(
                    new, [old.effect_a, old.effect_b], atol=1e-10, rtol=0):
                raise ValueError(f"Previous comparison used a different sample for {framework}, {t}, {s}, {a}, {b}.")

    D = (Y[:,1:,1:] - Y[:,1:,:1] - Y[:,:1,1:] + Y[:,:1,:1]).reshape(n,-1)
    K = len(TOPIC_ORDER)
    means = np.stack([D[top == j].mean(axis=0) for j in range(K)])

    T = np.eye(K)[1:] - np.eye(K)[0]
    beta = (T @ means).ravel()
    residual = (D - means[top]) / sizes[top,None]
    scores = (T.T[top,:,None] * residual[:,None,:]).reshape(n, -1)

    post = ix.get_level_values("message_id").astype(str)
    person = ix.get_level_values("persona_id").astype(str)
    both = pd.MultiIndex.from_arrays([post, person])
    V = ((n-1) / (n-K)) * (_rq3_component(scores,post) + _rq3_component(scores,person)
                            - _rq3_component(scores,both))
    V = (V + V.T) / 2
    eigen = np.linalg.eigvalsh(V)
    df = len(beta)
    if df != 18:
        raise ValueError("Expected four models, three leaders, and four topics.")

    valid = np.isfinite(eigen).all() and eigen.min() > 1e-10 * max(eigen.max(), 0.)
    wald = float(beta @ np.linalg.solve(V,beta)) if valid else np.nan
    p = float(chi2.sf(wald, df)) if valid else np.nan
    p_adj = min(1., len(FW)*p) if valid else np.nan
    glob = dict(framework=framework, n_common=n, n_posts=post.nunique(),
                n_personas=person.nunique(), chi2=wald, df=df, p_raw=p, p_bonferroni=p_adj,
                n_global_tests=len(FW), alpha=ALPHA, min_eigenvalue=eigen.min(),
                status="ok" if valid else "check_covariance")
    return glob, beta, V

def rq3_interaction(common, paired, folder):
    if common.index.names != PAIR_KEYS or not common.index.is_unique:
        raise ValueError("Check matched keys.")
    if set(common.index.get_level_values("framework")) != set(FW):
        raise ValueError("Expected IW and MFT.")
    prev = paired.loc[paired.rq.eq("RQ3")].set_index(
        ["framework","topic","speaker_condition","model_a","model_b"], verify_integrity=True)
    if len(prev) != 144:
        raise ValueError("Expected 144 paired RQ3 comparisons.")

    leaders = [(a,b) for b,a in combinations(NAMED_SPEAKERS,2)]
    topics = [(a,b) for b,a in combinations(TOPIC_ORDER,2)]
    tests = list(product(COMPARISONS, leaders, topics))
    family = len(FW)*len(tests)
    assert family == 216
    z = critical(family)
    omnibus, local = [], []
    for fw in FW:
        block = common.xs(fw, level="framework", drop_level=False)
        glob, beta, V = _rq3_fit(block, fw, prev)
        omnibus.append(glob)

        for (a,b),(s,r),(t,u) in tests:
            ct = _rq3_basis(TOPIC_ORDER,t,u)
            cm = _rq3_basis(MODELS,a,b)
            cs = _rq3_basis(NAMED_SPEAKERS,s,r)
            h = np.kron(ct,np.kron(cm,cs))
            d = float(h @ beta)
            def gap(topic, speaker):
                return float(prev.loc[(fw,topic,speaker,a,b), "a_minus_b"])
            d1 = gap(t,s)-gap(t,r)
            d2 = gap(u,s)-gap(u,r)
            if not np.isclose(d, d1-d2, rtol=0, atol=1e-10):
                raise AssertionError("Interaction does not match the paired differences.")
            var = float(h @ V @ h)
            ok = np.isfinite(var) and var > 0
            se = math.sqrt(var) if ok else np.nan
            raw = float(2*norm.sf(abs(d)/se)) if ok else np.nan
            adj = min(1.,family*raw) if ok else np.nan
            local.append(dict(framework=fw,model_a=a,model_b=b,
                              leader_a=s,leader_b=r,topic_a=t,topic_b=u,
                              gap_topic_a=d1,gap_topic_b=d2,interaction=d,se=se,
                              sim95_lo=d-z*se,sim95_hi=d+z*se,p_raw=raw,
                              p_bonferroni=adj, family_contrasts=family,
                              status="ok" if ok else "check_variance",
                              passes_both=(glob["p_bonferroni"]<ALPHA and adj<ALPHA)
                              if ok and glob["status"]=="ok" else pd.NA))
    omnibus, local = pd.DataFrame(omnibus), pd.DataFrame(local)
    omnibus.to_csv(folder / "RQ3_omnibus.csv",index=False)
    local.to_csv(folder / "RQ3_interaction_contrasts.csv",index=False)
    print("Omnibus tests by framework. The Bonferroni correction covers both tests.")
    display(omnibus)
    if not (omnibus.status.eq("ok").all() and local.status.eq("ok").all()):
        print("Inspect rows with a status other than ok before interpretation.")
    return omnibus, local

if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=False)
    paired, common = analyze_project(OUT)
    rq3_global, rq3_contrasts = rq3_interaction(common, paired, OUT)
    print(OUT)
