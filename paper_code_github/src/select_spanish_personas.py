#!/usr/bin/env python3
"""Select topic-conditioned IW and MFT personas for the Spanish study.

This script adapts the persona selection procedure described in the paper. It
selects personas for four Spanish political topics and three ordered profile
levels (high, mid and low). Their substantive meanings are recorded in
``PROFILE_MEANINGS`` and in the generated summary.

Inputs
------
1. Persona-level Inglehart-Welzel coordinates.
2. Persona-level MFQ-2 foundation scores.
3. Persona biographies and demographic/cultural variables.

Outputs
-------
* ``iw_selected_topk_kmeans_neighbors.csv``: diagnostic IW alternative with
  one anchor plus nearby personas per profile; not the default generation file.
* ``iw_selected_best.csv``: the single IW anchor for each topic/profile.
* ``iw_selected_topk.csv``: direct, rank-ordered IW selections consumed by
  the reaction-generation stage.
* ``iw_selected_directional_topk.csv``: identical audit copy retained for
  continuity with earlier runs.
* ``mft_selected_topk.csv``: the MFT file consumed by generation.
* ``persona_selection_assignments.csv``: compact combined audit table.
* ``persona_selection_summary.json``: provenance, mappings and QA counts.
* ``iw_selection_map.png``: visual QA of the final IW selections.

Example
-------
python select_spanish_personas.py \
  --iw-json /path/to/responses_personas_with_IW_indicators.json \
  --mfq-csv /path/to/merged_cv_mfq.csv \
  --personas-csv /path/to/personas_cond_bio_infos.csv \
  --output-dir data/persona_selection
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence, Tuple

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from sklearn.cluster import KMeans


SCRIPT_VERSION = "1.1.0"

TOPICS = [
    "economy_employment",
    "household_costs",
    "immigration_border",
    "corruption",
]
PROFILE_LEVELS = ["high", "mid", "low"]

IW_X = "surv-self"
IW_Y = "trad-sec"
IW_STD_COLS = ("iw_x_std", "iw_y_std")

MFT_COLS = [
    "mfq2_Care",
    "mfq2_Equality",
    "mfq2_Proportionality",
    "mfq2_Loyalty",
    "mfq2_Authority",
    "mfq2_Purity",
]
MORAL_NEUTRAL_VALUE = 3.0


# The high direction corresponds to the "High" profile in the mapping
# document. The low profile points in the opposite direction.
# x: Survival (-) -> Self-expression (+)
# y: Traditional (-) -> Secular-rational (+)
IW_TOPIC_DIRECTIONS: Dict[str, Dict[str, Any]] = {
    "economy_employment": {
        "direction": np.array([-1.0, +0.30]),
        "high_meaning": "material security with a weak rational-policy component",
        "low_meaning": "self-expression and quality-of-work orientation",
    },
    "household_costs": {
        "direction": np.array([-1.0, 0.0]),
        "high_meaning": "affordability and basic material security",
        "low_meaning": "self-expression, residential choice and autonomy",
    },
    "immigration_border": {
        "direction": np.array([+1.0, +1.0]),
        "high_meaning": "inclusive, open and pluralist orientation",
        "low_meaning": "restriction, security and traditional order",
    },
    "corruption": {
        "direction": np.array([0.0, +1.0]),
        "high_meaning": "procedural and institutional accountability",
        "low_meaning": "traditional or personalised authority orientation",
    },
}


# Soft reranking is applied only among the most geometrically suitable IW
# candidates.  It never replaces the IW directional score.
TOPIC_RERANK_RULES: Dict[str, Dict[str, Dict[str, Dict[str, float]]]] = {
    "economy_employment": {
        "high": {
            "materialism_orientation": {"materialist": 1.0, "mixed": 0.5},
            "social_trust": {"cannot_trust_people": 0.5},
            "happiness": {"not_at_all_happy": 0.5, "not_very_happy": 0.25},
        },
        "low": {
            "materialism_orientation": {"postmaterialist": 1.0},
            "happiness": {"very_happy": 0.5, "rather_happy": 0.25},
        },
        "mid": {
            "materialism_orientation": {"mixed": 0.8},
            "happiness": {"rather_happy": 0.4},
        },
    },
    "household_costs": {
        "high": {
            "materialism_orientation": {"materialist": 1.0, "mixed": 0.4},
            "happiness": {"not_at_all_happy": 0.5, "not_very_happy": 0.25},
        },
        "low": {
            "materialism_orientation": {"postmaterialist": 1.0},
            "happiness": {"very_happy": 0.5, "rather_happy": 0.25},
        },
        "mid": {
            "materialism_orientation": {"mixed": 0.8},
            "happiness": {"rather_happy": 0.4},
        },
    },
    "immigration_border": {
        "high": {
            "tolerance_diversity": {"high_tolerance": 1.0},
            "child_rearing_value": {"independence_imagination": 0.8},
            "materialism_orientation": {"postmaterialist": 0.4},
            "national_pride": {"not_proud_at_all": 0.5, "not_very_proud": 0.25},
        },
        "low": {
            "national_pride": {"very_proud": 1.0, "somewhat_proud": 0.5},
            "tolerance_diversity": {"low_tolerance": 1.0, "moderate_tolerance": 0.35},
            "child_rearing_value": {"obedience_faith": 0.8},
            "social_trust": {"cannot_trust_people": 0.7},
        },
        "mid": {
            "national_pride": {"somewhat_proud": 0.4},
            "tolerance_diversity": {"moderate_tolerance": 0.8},
            "child_rearing_value": {"neutral": 0.6},
        },
    },
    "corruption": {
        "high": {
            "social_trust": {"most_people_trusted": 1.0},
            "political_participation": {
                "active_participant": 0.8,
                "passive_participant": 0.4,
            },
            "moral_acceptability": {
                "never_justifiable": 0.8,
                "sometimes_justifiable": 0.3,
            },
        },
        "low": {
            "social_trust": {"cannot_trust_people": 1.0},
            "political_participation": {"nonparticipant": 0.8},
            "child_rearing_value": {"obedience_faith": 0.4},
        },
        "mid": {
            "social_trust": {
                "most_people_trusted": 0.3,
                "cannot_trust_people": 0.3,
            },
            "political_participation": {"passive_participant": 0.5},
            "moral_acceptability": {"sometimes_justifiable": 0.5},
        },
    },
}


PROFILE_MEANINGS: Dict[str, Dict[str, Dict[str, str]]] = {
    "economy_employment": {
        "iw": {
            "high": "material security with a weak rational-policy component",
            "mid": "central IW profile without a strong topic direction",
            "low": "self-expression and quality-of-work orientation",
        },
        "mft": {
            "high": "merit and economic contribution",
            "mid": "no strongly polarised economic orientation",
            "low": "redistribution and social protection",
        },
    },
    "household_costs": {
        "iw": {
            "high": "affordability and basic material security",
            "mid": "central IW profile without a strong topic direction",
            "low": "residential choice, autonomy and self-expression",
        },
        "mft": {
            "high": "affordability and protection of basic needs",
            "mid": "no strongly polarised household-cost orientation",
            "low": "market allocation and individual responsibility",
        },
    },
    "immigration_border": {
        "iw": {
            "high": "inclusive, open and pluralist orientation",
            "mid": "central IW profile without a strong topic direction",
            "low": "restriction, security and traditional order",
        },
        "mft": {
            "high": "humanitarian inclusion",
            "mid": "no strongly polarised immigration orientation",
            "low": "restriction and border control",
        },
    },
    "corruption": {
        "iw": {
            "high": "procedural and institutional accountability",
            "mid": "central IW profile without a strong topic direction",
            "low": "traditional or personalised authority orientation",
        },
        "mft": {
            "high": "strong institutional-accountability sensitivity",
            "mid": "moderate institutional-accountability sensitivity",
            "low": "weak institutional-accountability sensitivity, not support for corruption",
        },
    },
}


PROFILE_COLORS = {
    "high": "tab:green",
    "mid": "tab:gray",
    "low": "tab:red",
}
TOPIC_MARKERS = {
    "economy_employment": "s",
    "household_costs": "o",
    "immigration_border": "D",
    "corruption": "P",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_persona_id(value: Any) -> str:
    if pd.isna(value):
        return ""
    text = str(value).strip()
    if re.fullmatch(r"\d+\.0", text):
        text = text[:-2]
    return text


def normalize_category(value: Any) -> str:
    if pd.isna(value):
        return ""
    return str(value).strip().lower().replace(" ", "_").replace("-", "_")


def require_columns(frame: pd.DataFrame, columns: Iterable[str], label: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{label} is missing required columns: {missing}")


def ensure_many_to_one_source(frame: pd.DataFrame, label: str) -> None:
    duplicate_ids = frame.loc[frame["persona_id"].duplicated(), "persona_id"].unique()
    if len(duplicate_ids):
        preview = duplicate_ids[:10].tolist()
        raise ValueError(
            f"{label} must contain one row per persona_id; duplicated examples: {preview}"
        )


def load_persona_pool(
    iw_json: Path,
    mfq_csv: Path,
    personas_csv: Path,
) -> Tuple[pd.DataFrame, Dict[str, int]]:
    for path in (iw_json, mfq_csv, personas_csv):
        if not path.exists():
            raise FileNotFoundError(f"Input file not found: {path}")

    iw = pd.read_json(iw_json, dtype={"persona_id": str})
    mfq = pd.read_csv(mfq_csv, dtype={"persona_id": str})
    personas = pd.read_csv(personas_csv, dtype={"persona_id": str})

    require_columns(iw, ["persona_id", IW_X, IW_Y], "IW input")
    require_columns(mfq, ["persona_id", *MFT_COLS], "MFQ input")
    require_columns(personas, ["persona_id", "bio"], "persona input")

    for frame in (iw, mfq, personas):
        frame["persona_id"] = frame["persona_id"].map(normalize_persona_id)
        frame.drop(frame.index[frame["persona_id"] == ""], inplace=True)

    ensure_many_to_one_source(iw, "IW input")
    ensure_many_to_one_source(mfq, "MFQ input")

    rows_before = {
        "iw": len(iw),
        "mfq": len(mfq),
        "personas": len(personas),
    }

    pool = (
        personas.merge(
            mfq[["persona_id", *MFT_COLS]],
            on="persona_id",
            how="left",
            validate="m:1",
        )
        .merge(
            iw[["persona_id", IW_X, IW_Y]],
            on="persona_id",
            how="left",
            validate="m:1",
        )
    )

    numeric_columns = [IW_X, IW_Y, *MFT_COLS]
    for column in numeric_columns:
        pool[column] = pd.to_numeric(pool[column], errors="coerce")

    pool["bio"] = pool["bio"].fillna("").astype(str).str.strip()
    complete_mask = pool[numeric_columns].notna().all(axis=1) & pool["bio"].ne("")
    complete = pool.loc[complete_mask].copy().reset_index(drop=True)

    # The source biography file may contain repeated persona IDs.  Keep the
    # first complete row so that a single synthetic person cannot receive extra
    # probability merely because it appears more than once.
    duplicated_complete = int(complete["persona_id"].duplicated().sum())
    complete = complete.drop_duplicates("persona_id", keep="first").reset_index(drop=True)

    if complete.empty:
        raise ValueError("No complete personas remain after joining IW, MFQ and biography data.")

    load_counts = {
        **rows_before,
        "joined_rows": len(pool),
        "incomplete_rows_removed": int((~complete_mask).sum()),
        "duplicate_complete_persona_rows_removed": duplicated_complete,
        "complete_unique_personas": len(complete),
    }
    return complete, load_counts


def add_iw_cells(frame: pd.DataFrame, cell_size: float) -> pd.DataFrame:
    if cell_size <= 0:
        raise ValueError("cell_size must be greater than zero")

    out = frame.copy()
    x = out[IW_X].to_numpy(dtype=float)
    y = out[IW_Y].to_numpy(dtype=float)
    x_min, x_max = float(x.min()), float(x.max())
    y_min, y_max = float(y.min()), float(y.max())
    nx = max(1, int(math.ceil((x_max - x_min) / cell_size)))
    ny = max(1, int(math.ceil((y_max - y_min) / cell_size)))

    ix = np.floor((x - x_min) / cell_size).astype(int)
    iy = np.floor((y - y_min) / cell_size).astype(int)
    ix = np.clip(ix, 0, nx - 1)
    iy = np.clip(iy, 0, ny - 1)

    out["cell_ix"] = ix
    out["cell_iy"] = iy
    out["cell_x_center"] = x_min + (ix + 0.5) * cell_size
    out["cell_y_center"] = y_min + (iy + 0.5) * cell_size
    out["cell_name"] = (
        "cell_("
        + out["cell_x_center"].round(2).astype(str)
        + ","
        + out["cell_y_center"].round(2).astype(str)
        + ")"
    )
    return out


def add_iw_standardized_coordinates(frame: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, float]]:
    out = frame.copy()
    x_mean = float(out[IW_X].mean())
    y_mean = float(out[IW_Y].mean())
    x_std = float(out[IW_X].std(ddof=0))
    y_std = float(out[IW_Y].std(ddof=0))
    if x_std == 0 or y_std == 0:
        raise ValueError("At least one IW axis has zero standard deviation.")

    out["iw_x_std"] = (out[IW_X] - x_mean) / x_std
    out["iw_y_std"] = (out[IW_Y] - y_mean) / y_std
    stats = {"x_mean": x_mean, "x_std": x_std, "y_mean": y_mean, "y_std": y_std}
    return out, stats


def normalize_vector(vector: Sequence[float]) -> np.ndarray:
    array = np.asarray(vector, dtype=float)
    norm = np.linalg.norm(array)
    if norm == 0:
        raise ValueError("IW direction cannot be the zero vector.")
    return array / norm


def score_iw_direction(
    frame: pd.DataFrame,
    direction: Sequence[float],
    lateral_penalty: float,
    center_bonus: float,
    min_center_distance: float,
) -> pd.DataFrame:
    unit = normalize_vector(direction)
    coordinates = frame[list(IW_STD_COLS)].to_numpy(dtype=float)
    projection = coordinates @ unit
    reconstruction = np.outer(projection, unit)
    lateral = np.linalg.norm(coordinates - reconstruction, axis=1)
    center_distance = np.linalg.norm(coordinates, axis=1)

    out = frame.copy()
    out["iw_projection"] = projection
    out["iw_lateral"] = lateral
    out["iw_center_dist"] = center_distance
    pool = out.loc[out["iw_center_dist"] >= min_center_distance].copy()
    if pool.empty:
        pool = out.copy()

    pool["iw_score"] = (
        pool["iw_projection"]
        + center_bonus * pool["iw_center_dist"]
        - lateral_penalty * pool["iw_lateral"]
    )
    pool["iw_distance"] = -pool["iw_score"]
    return pool.sort_values(["iw_score", "persona_id"], ascending=[False, True]).reset_index(drop=True)


def score_iw_neutral(
    frame: pd.DataFrame,
    direction: Sequence[float],
    center_radius: float,
    projection_band: float,
) -> pd.DataFrame:
    unit = normalize_vector(direction)
    coordinates = frame[list(IW_STD_COLS)].to_numpy(dtype=float)
    projection = coordinates @ unit
    center_distance = np.linalg.norm(coordinates, axis=1)

    out = frame.copy()
    out["iw_projection"] = projection
    out["iw_abs_projection"] = np.abs(projection)
    out["iw_center_dist"] = center_distance
    out["iw_lateral"] = np.nan
    pool = out.loc[
        (out["iw_center_dist"] <= center_radius)
        & (out["iw_abs_projection"] <= projection_band)
    ].copy()
    if pool.empty:
        pool = out.copy()

    pool["iw_score"] = -(
        pool["iw_center_dist"] + 0.8 * pool["iw_abs_projection"]
    )
    pool["iw_distance"] = -pool["iw_score"]
    return pool.sort_values(["iw_score", "persona_id"], ascending=[False, True]).reset_index(drop=True)


def add_semantic_bonus(
    frame: pd.DataFrame,
    topic: str,
    polarity: str,
) -> pd.DataFrame:
    out = frame.copy()
    out["semantic_bonus"] = 0.0
    for column, desired_values in TOPIC_RERANK_RULES.get(topic, {}).get(polarity, {}).items():
        if column not in out.columns:
            continue
        out["semantic_bonus"] += out[column].map(
            lambda value: desired_values.get(normalize_category(value), 0.0)
        )
    return out


def rerank_iw_candidates(
    ranked: pd.DataFrame,
    topic: str,
    polarity: str,
    top_pool_size: int,
    semantic_weight: float,
) -> pd.DataFrame:
    if ranked.empty:
        return ranked.copy()

    split = min(top_pool_size, len(ranked))
    top = add_semantic_bonus(ranked.head(split), topic, polarity)
    top["final_score"] = top["iw_score"] + semantic_weight * top["semantic_bonus"]

    remainder = ranked.iloc[split:].copy()
    if not remainder.empty:
        remainder["semantic_bonus"] = 0.0
        remainder["final_score"] = remainder["iw_score"]

    out = pd.concat([top, remainder], ignore_index=True)
    return out.sort_values(
        ["final_score", "persona_id"], ascending=[False, True]
    ).reset_index(drop=True)


def pick_with_cell_diversity(
    ranked: pd.DataFrame,
    top_k: int,
    max_per_cell: int,
) -> pd.DataFrame:
    selected_indices: List[int] = []
    cell_counts: MutableMapping[str, int] = {}
    for index, row in ranked.iterrows():
        cell = str(row.get("cell_name", ""))
        if cell_counts.get(cell, 0) >= max_per_cell:
            continue
        selected_indices.append(index)
        cell_counts[cell] = cell_counts.get(cell, 0) + 1
        if len(selected_indices) == top_k:
            break

    # If strict diversity leaves too few profiles, fill from the remaining
    # ranking instead of silently returning fewer than top_k.
    if len(selected_indices) < top_k:
        for index in ranked.index:
            if index not in selected_indices:
                selected_indices.append(index)
            if len(selected_indices) == top_k:
                break

    return ranked.loc[selected_indices].copy().reset_index(drop=True)


def select_iw_directional_profiles(
    frame: pd.DataFrame,
    top_k: int,
    max_per_cell: int,
    lateral_penalty: float,
    center_bonus: float,
    min_center_distance: float,
    neutral_center_radius: float,
    neutral_projection_band: float,
    semantic_top_pool_size: int,
    semantic_weight: float,
) -> Tuple[pd.DataFrame, Dict[Tuple[str, str], pd.DataFrame]]:
    selections: List[pd.DataFrame] = []
    rankings: Dict[Tuple[str, str], pd.DataFrame] = {}

    for topic in TOPICS:
        used_ids: set[str] = set()
        high_direction = IW_TOPIC_DIRECTIONS[topic]["direction"]

        for polarity in PROFILE_LEVELS:
            if polarity == "mid":
                ranked = score_iw_neutral(
                    frame,
                    high_direction,
                    center_radius=neutral_center_radius,
                    projection_band=neutral_projection_band,
                )
            else:
                direction = high_direction if polarity == "high" else -high_direction
                ranked = score_iw_direction(
                    frame,
                    direction,
                    lateral_penalty=lateral_penalty,
                    center_bonus=center_bonus,
                    min_center_distance=min_center_distance,
                )

            ranked = ranked.loc[~ranked["persona_id"].isin(used_ids)].copy()
            ranked = rerank_iw_candidates(
                ranked,
                topic,
                polarity,
                top_pool_size=semantic_top_pool_size,
                semantic_weight=semantic_weight,
            )
            rankings[(topic, polarity)] = ranked.copy()

            picked = pick_with_cell_diversity(ranked, top_k, max_per_cell)
            picked["topic"] = topic
            picked["polarity"] = polarity
            picked["profile_level"] = polarity
            picked["profile_label"] = f"{topic}_{polarity}_iw"
            picked["profile_meaning"] = PROFILE_MEANINGS[topic]["iw"][polarity]
            picked["iw_pool_size"] = len(ranked)
            picked["selection_rank"] = np.arange(1, len(picked) + 1)
            picked["selection_strategy"] = "iw_directional_topic_rerank"
            selections.append(picked)
            used_ids.update(picked["persona_id"].tolist())

    selected = pd.concat(selections, ignore_index=True)
    return selected, rankings


def select_iw_anchor_neighbors(
    frame: pd.DataFrame,
    anchors: pd.DataFrame,
    top_k: int,
    n_clusters: int,
    random_state: int,
    enforce_unique_within_topic: bool,
) -> pd.DataFrame:
    if top_k < 1:
        raise ValueError("top_k must be at least one")

    clustered = frame.copy().reset_index(drop=True)
    clustered["__row_id"] = np.arange(len(clustered))
    coordinates = clustered[list(IW_STD_COLS)].to_numpy(dtype=float)
    effective_clusters = max(1, min(n_clusters, len(clustered)))
    model = KMeans(
        n_clusters=effective_clusters,
        random_state=random_state,
        n_init=10,
        max_iter=300,
    )
    clustered["iw_kmeans_cluster"] = model.fit_predict(coordinates)

    outputs: List[pd.DataFrame] = []
    used_by_topic: Dict[str, set[str]] = {topic: set() for topic in TOPICS}

    for _, anchor in anchors.sort_values(["topic", "polarity"]).iterrows():
        topic = str(anchor["topic"])
        polarity = str(anchor["polarity"])
        matches = clustered.loc[clustered["persona_id"] == str(anchor["persona_id"])].copy()
        if matches.empty:
            anchor_coordinates = anchor[list(IW_STD_COLS)].to_numpy(dtype=float)
            temporary = clustered.copy()
            temporary["__distance"] = np.linalg.norm(
                temporary[list(IW_STD_COLS)].to_numpy(dtype=float) - anchor_coordinates,
                axis=1,
            )
            matched = temporary.sort_values("__distance").iloc[0].drop(labels="__distance")
        else:
            matched = matches.iloc[0]

        anchor_coordinates = matched[list(IW_STD_COLS)].to_numpy(dtype=float)
        anchor_row_id = int(matched["__row_id"])
        anchor_cluster = int(matched["iw_kmeans_cluster"])
        used_ids = used_by_topic[topic]

        candidates = clustered.loc[clustered["__row_id"] != anchor_row_id].copy()
        candidates = candidates.loc[candidates["persona_id"] != str(anchor["persona_id"])].copy()
        if enforce_unique_within_topic:
            candidates = candidates.loc[~candidates["persona_id"].isin(used_ids)].copy()

        candidates["dist_to_best_iw_std"] = np.linalg.norm(
            candidates[list(IW_STD_COLS)].to_numpy(dtype=float) - anchor_coordinates,
            axis=1,
        )
        same_cluster = candidates.loc[
            candidates["iw_kmeans_cluster"] == anchor_cluster
        ].sort_values(["dist_to_best_iw_std", "persona_id"])
        neighbours = same_cluster.head(top_k - 1).copy()
        neighbours["neighbor_source"] = "same_kmeans_cluster"

        if len(neighbours) < top_k - 1:
            chosen_ids = set(neighbours["persona_id"].tolist())
            fallback = candidates.loc[~candidates["persona_id"].isin(chosen_ids)].copy()
            fallback = fallback.sort_values(["dist_to_best_iw_std", "persona_id"])
            extra = fallback.head(top_k - 1 - len(neighbours)).copy()
            extra["neighbor_source"] = "fallback_global_nearest"
            neighbours = pd.concat([neighbours, extra], ignore_index=True)

        anchor_out = matched.to_frame().T.copy()
        for column in anchor.index:
            anchor_out[column] = anchor[column]
        anchor_out["dist_to_best_iw_std"] = 0.0
        anchor_out["neighbor_source"] = "anchor"

        for selected_frame in (anchor_out, neighbours):
            selected_frame["topic"] = topic
            selected_frame["polarity"] = polarity
            selected_frame["profile_level"] = polarity
            selected_frame["profile_label"] = f"{topic}_{polarity}_iw"
            selected_frame["profile_meaning"] = PROFILE_MEANINGS[topic]["iw"][polarity]
            selected_frame["best_persona_id"] = str(anchor["persona_id"])
            selected_frame["best_iw_x_std"] = float(anchor_coordinates[0])
            selected_frame["best_iw_y_std"] = float(anchor_coordinates[1])
            selected_frame["best_kmeans_cluster"] = anchor_cluster
            selected_frame["same_cluster_as_best"] = (
                selected_frame["iw_kmeans_cluster"].astype(int) == anchor_cluster
            )

        selected = pd.concat([anchor_out, neighbours], ignore_index=True)
        selected["selection_rank"] = np.arange(1, len(selected) + 1)
        selected["selection_strategy"] = "iw_anchor_plus_kmeans_neighbors"
        # The reaction script sorts on final_score.  A proximity score preserves
        # the anchor/neighbour ordering while the directional anchor score is
        # retained separately for provenance.
        selected["anchor_topic_score"] = float(anchor["final_score"])
        selected["final_score"] = -pd.to_numeric(
            selected["dist_to_best_iw_std"], errors="coerce"
        )
        outputs.append(selected)

        if enforce_unique_within_topic:
            used_ids.update(selected["persona_id"].astype(str).tolist())

    result = pd.concat(outputs, ignore_index=True)
    return result.drop(columns=["__row_id"], errors="ignore")


def empirical_mft_extreme(frame: pd.DataFrame, column: str, high: bool) -> float:
    return float(frame[column].max() if high else frame[column].min())


def make_mft_core_specs(frame: pd.DataFrame) -> Dict[str, Dict[str, Dict[str, Any]]]:
    high = lambda column: empirical_mft_extreme(frame, column, True)
    low = lambda column: empirical_mft_extreme(frame, column, False)

    def spec(
        topic: str,
        polarity: str,
        directions: Mapping[str, str],
    ) -> Dict[str, Any]:
        targets = {
            column: high(column) if direction == "high" else low(column)
            for column, direction in directions.items()
        }
        return {
            "label": f"{topic}_{polarity}_mft",
            "targets": targets,
            "weights": {column: 1.0 for column in targets},
        }

    return {
        "economy_employment": {
            "high": spec(
                "economy_employment",
                "high",
                {
                    "mfq2_Proportionality": "high",
                    "mfq2_Equality": "low",
                    "mfq2_Care": "low",
                },
            ),
            "low": spec(
                "economy_employment",
                "low",
                {
                    "mfq2_Equality": "high",
                    "mfq2_Care": "high",
                    "mfq2_Proportionality": "low",
                },
            ),
        },
        "household_costs": {
            "high": spec(
                "household_costs",
                "high",
                {
                    "mfq2_Care": "high",
                    "mfq2_Equality": "high",
                    "mfq2_Proportionality": "low",
                },
            ),
            "low": spec(
                "household_costs",
                "low",
                {
                    "mfq2_Proportionality": "high",
                    "mfq2_Care": "low",
                    "mfq2_Equality": "low",
                },
            ),
        },
        "immigration_border": {
            "high": spec(
                "immigration_border",
                "high",
                {
                    "mfq2_Care": "high",
                    "mfq2_Loyalty": "low",
                    "mfq2_Authority": "low",
                },
            ),
            "low": spec(
                "immigration_border",
                "low",
                {
                    "mfq2_Loyalty": "high",
                    "mfq2_Authority": "high",
                    "mfq2_Care": "low",
                },
            ),
        },
        "corruption": {
            "high": spec(
                "corruption",
                "high",
                {
                    "mfq2_Authority": "high",
                    "mfq2_Equality": "high",
                    "mfq2_Proportionality": "high",
                },
            ),
            "low": spec(
                "corruption",
                "low",
                {
                    "mfq2_Authority": "low",
                    "mfq2_Equality": "low",
                    "mfq2_Proportionality": "low",
                },
            ),
        },
    }


def expand_mft_specs(
    core_specs: Mapping[str, Mapping[str, Mapping[str, Any]]],
    neutral_weight: float,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    expanded: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for topic in TOPICS:
        expanded[topic] = {}
        for polarity in ("high", "low"):
            source = core_specs[topic][polarity]
            targets = dict(source["targets"])
            weights = dict(source["weights"])
            for column in MFT_COLS:
                if column not in targets:
                    targets[column] = MORAL_NEUTRAL_VALUE
                    weights[column] = neutral_weight
            expanded[topic][polarity] = {
                "label": source["label"],
                "targets": targets,
                "weights": weights,
            }

        expanded[topic]["mid"] = {
            "label": f"{topic}_mid_mft",
            "targets": {column: MORAL_NEUTRAL_VALUE for column in MFT_COLS},
            "weights": {column: 1.0 for column in MFT_COLS},
        }
    return expanded


def score_mft(frame: pd.DataFrame, spec: Mapping[str, Any]) -> pd.DataFrame:
    distance_squared = np.zeros(len(frame), dtype=float)
    for column, target in spec["targets"].items():
        weight = float(spec["weights"].get(column, 1.0))
        distance_squared += weight * ((frame[column] - float(target)) ** 2).to_numpy()

    out = frame.copy()
    out["mft_distance"] = np.sqrt(distance_squared)
    out["mft_score"] = -out["mft_distance"]
    out["final_score"] = out["mft_score"]
    return out.sort_values(
        ["mft_distance", "persona_id"], ascending=[True, True]
    ).reset_index(drop=True)


def mft_neutral_pool(frame: pd.DataFrame, band: float) -> pd.DataFrame:
    mask = np.ones(len(frame), dtype=bool)
    for column in MFT_COLS:
        mask &= frame[column].between(
            MORAL_NEUTRAL_VALUE - band,
            MORAL_NEUTRAL_VALUE + band,
        )
    return frame.loc[mask].copy()


def select_mft_profiles(
    frame: pd.DataFrame,
    specs: Mapping[str, Mapping[str, Mapping[str, Any]]],
    top_k: int,
    neutral_band: float,
) -> Tuple[pd.DataFrame, Dict[Tuple[str, str], pd.DataFrame]]:
    selections: List[pd.DataFrame] = []
    rankings: Dict[Tuple[str, str], pd.DataFrame] = {}

    for topic in TOPICS:
        used_ids: set[str] = set()
        for polarity in PROFILE_LEVELS:
            profile_spec = specs[topic][polarity]
            full_ranking = score_mft(frame, profile_spec)
            full_ranking = full_ranking.loc[
                ~full_ranking["persona_id"].isin(used_ids)
            ].copy()
            rankings[(topic, polarity)] = full_ranking.copy()

            neutral_pool_size: Optional[int] = None
            fallback_used = False
            if polarity == "mid":
                central = mft_neutral_pool(frame, neutral_band)
                central = central.loc[~central["persona_id"].isin(used_ids)].copy()
                neutral_pool_size = len(central)
                central_ranking = score_mft(central, profile_spec) if len(central) else central
                picked = central_ranking.head(top_k).copy()
                if len(picked) < top_k:
                    fallback_used = True
                    fallback = full_ranking.loc[
                        ~full_ranking["persona_id"].isin(picked.get("persona_id", []))
                    ].head(top_k - len(picked))
                    picked = pd.concat([picked, fallback], ignore_index=True)
            else:
                picked = full_ranking.head(top_k).copy()

            picked["topic"] = topic
            picked["polarity"] = polarity
            picked["profile_level"] = polarity
            picked["profile_label"] = profile_spec["label"]
            picked["profile_meaning"] = PROFILE_MEANINGS[topic]["mft"][polarity]
            picked["selection_rank"] = np.arange(1, len(picked) + 1)
            picked["selection_strategy"] = "mft_weighted_target_distance"
            picked["mft_pool_size"] = len(full_ranking)
            picked["mft_neutral_band"] = neutral_band if polarity == "mid" else np.nan
            picked["mft_neutral_pool_size"] = (
                neutral_pool_size if polarity == "mid" else np.nan
            )
            picked["mft_neutral_fallback_used"] = (
                fallback_used if polarity == "mid" else False
            )
            picked["mft_target_json"] = json.dumps(
                profile_spec["targets"], sort_keys=True
            )
            selections.append(picked)
            used_ids.update(picked["persona_id"].tolist())

    selected = pd.concat(selections, ignore_index=True)
    return selected, rankings


def group_counts(frame: pd.DataFrame) -> List[Dict[str, Any]]:
    counts = (
        frame.groupby(["topic", "polarity"], as_index=False)
        .size()
        .rename(columns={"size": "count"})
        .sort_values(["topic", "polarity"])
    )
    return counts.to_dict(orient="records")


def validate_selection(
    frame: pd.DataFrame,
    top_k: int,
    label: str,
    require_unique_within_topic: bool,
) -> None:
    expected_groups = {(topic, polarity) for topic in TOPICS for polarity in PROFILE_LEVELS}
    observed_groups = set(
        frame[["topic", "polarity"]].itertuples(index=False, name=None)
    )
    missing_groups = sorted(expected_groups - observed_groups)
    if missing_groups:
        raise ValueError(f"{label}: missing topic/profile groups: {missing_groups}")

    counts = frame.groupby(["topic", "polarity"]).size()
    wrong = counts.loc[counts != top_k]
    if not wrong.empty:
        raise ValueError(f"{label}: expected {top_k} rows per group; found {wrong.to_dict()}")

    if require_unique_within_topic:
        duplicates = frame.duplicated(["topic", "persona_id"], keep=False)
        if duplicates.any():
            preview = frame.loc[
                duplicates, ["topic", "polarity", "persona_id"]
            ].head(20)
            raise ValueError(
                f"{label}: personas reused across profiles within a topic:\n{preview}"
            )


def plot_iw_selection(background: pd.DataFrame, selected: pd.DataFrame, path: Path) -> None:
    figure, axis = plt.subplots(figsize=(11, 8.5))
    axis.scatter(
        background[IW_X],
        background[IW_Y],
        s=8,
        color="lightgray",
        alpha=0.18,
    )

    for topic, marker in TOPIC_MARKERS.items():
        for polarity, color in PROFILE_COLORS.items():
            subset = selected.loc[
                (selected["topic"] == topic) & (selected["polarity"] == polarity)
            ]
            axis.scatter(
                subset[IW_X],
                subset[IW_Y],
                s=90,
                marker=marker,
                color=color,
                edgecolor="black",
                linewidth=0.6,
                alpha=0.9,
            )

    axis.axvline(background[IW_X].mean(), linestyle="--", color="gray", linewidth=1)
    axis.axhline(background[IW_Y].mean(), linestyle="--", color="gray", linewidth=1)
    axis.set_xlabel("Survival → Self-expression")
    axis.set_ylabel("Traditional → Secular-rational")
    axis.set_title("Spanish study: selected Inglehart–Welzel personas")

    polarity_handles = [
        Line2D(
            [0],
            [0],
            marker="o",
            color="white",
            markerfacecolor=color,
            markeredgecolor="black",
            label=polarity,
            markersize=9,
        )
        for polarity, color in PROFILE_COLORS.items()
    ]
    topic_handles = [
        Line2D(
            [0],
            [0],
            marker=marker,
            linestyle="None",
            color="black",
            label=topic,
            markersize=9,
        )
        for topic, marker in TOPIC_MARKERS.items()
    ]
    first_legend = axis.legend(handles=polarity_handles, title="Internal profile", loc="upper left")
    axis.add_artist(first_legend)
    axis.legend(handles=topic_handles, title="Topic", loc="upper right")
    figure.tight_layout()
    figure.savefig(path, dpi=180, bbox_inches="tight")
    plt.close(figure)


def compact_assignments(
    iw_selected: pd.DataFrame,
    mft_selected: pd.DataFrame,
) -> pd.DataFrame:
    useful = [
        "framework",
        "topic",
        "polarity",
        "profile_level",
        "profile_label",
        "profile_meaning",
        "selection_rank",
        "persona_id",
        "bio",
        IW_X,
        IW_Y,
        *MFT_COLS,
        "final_score",
        "selection_strategy",
    ]
    iw = iw_selected.copy()
    iw["framework"] = "iw"
    mft = mft_selected.copy()
    mft["framework"] = "mft"
    combined = pd.concat([iw, mft], ignore_index=True, sort=False)
    return combined[[column for column in useful if column in combined.columns]].copy()


def json_safe_mapping(specs: Mapping[str, Any]) -> Dict[str, Any]:
    def convert(value: Any) -> Any:
        if isinstance(value, np.ndarray):
            return value.tolist()
        if isinstance(value, (np.integer,)):
            return int(value)
        if isinstance(value, (np.floating,)):
            return float(value)
        if isinstance(value, Mapping):
            return {str(key): convert(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [convert(item) for item in value]
        return value

    return convert(specs)


def parse_args() -> argparse.Namespace:
    resource_root = Path("data/personas")
    parser = argparse.ArgumentParser(
        description="Select IW and MFT personas for the Spanish political communication study."
    )
    parser.add_argument(
        "--iw-json",
        type=Path,
        default=resource_root / "Inglehart-Welzel/responses_personas_with_IW_indicators.json",
    )
    parser.add_argument(
        "--mfq-csv",
        type=Path,
        default=resource_root / "MFQ/merged_cv_mfq.csv",
    )
    parser.add_argument(
        "--personas-csv",
        type=Path,
        default=resource_root / "reasoning/personas_cond_bio_infos.csv",
    )
    parser.add_argument("--output-dir", type=Path, default=Path("data/persona_selection"))
    parser.add_argument("--top-k", type=int, default=20)
    parser.add_argument("--cell-size", type=float, default=1.0)
    parser.add_argument(
        "--iw-max-per-cell",
        type=int,
        default=None,
        help=(
            "Optional cap per IW grid cell. By default it equals --top-k, so "
            "selection_rank follows the unrestricted topic score exactly."
        ),
    )
    parser.add_argument("--iw-kmeans-clusters", type=int, default=80)
    parser.add_argument("--random-state", type=int, default=42)
    parser.add_argument("--lateral-penalty", type=float, default=0.22)
    parser.add_argument("--center-bonus", type=float, default=0.18)
    parser.add_argument("--min-center-distance", type=float, default=0.85)
    parser.add_argument("--neutral-center-radius", type=float, default=0.90)
    parser.add_argument("--neutral-projection-band", type=float, default=0.30)
    parser.add_argument("--semantic-top-pool-size", type=int, default=40)
    parser.add_argument("--semantic-weight", type=float, default=0.35)
    parser.add_argument("--mft-neutral-band", type=float, default=0.70)
    parser.add_argument("--mft-noncore-weight", type=float, default=0.50)
    parser.add_argument(
        "--allow-iw-reuse-within-topic",
        action="store_true",
        help="Allow one persona to appear in more than one IW profile level for the same topic.",
    )
    parser.add_argument("--no-plot", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.top_k < 1:
        raise ValueError("--top-k must be at least 1")
    if args.iw_max_per_cell is not None and args.iw_max_per_cell < 1:
        raise ValueError("--iw-max-per-cell must be at least 1")
    iw_max_per_cell = args.top_k if args.iw_max_per_cell is None else args.iw_max_per_cell

    args.output_dir.mkdir(parents=True, exist_ok=True)
    pool, load_counts = load_persona_pool(args.iw_json, args.mfq_csv, args.personas_csv)
    pool = add_iw_cells(pool, args.cell_size)
    pool, iw_stats = add_iw_standardized_coordinates(pool)

    directional_iw, _ = select_iw_directional_profiles(
        pool,
        top_k=args.top_k,
        max_per_cell=iw_max_per_cell,
        lateral_penalty=args.lateral_penalty,
        center_bonus=args.center_bonus,
        min_center_distance=args.min_center_distance,
        neutral_center_radius=args.neutral_center_radius,
        neutral_projection_band=args.neutral_projection_band,
        semantic_top_pool_size=args.semantic_top_pool_size,
        semantic_weight=args.semantic_weight,
    )
    iw_anchors = (
        directional_iw.sort_values(["topic", "polarity", "selection_rank"])
        .groupby(["topic", "polarity"], as_index=False)
        .first()
    )
    final_iw = select_iw_anchor_neighbors(
        pool,
        iw_anchors,
        top_k=args.top_k,
        n_clusters=args.iw_kmeans_clusters,
        random_state=args.random_state,
        enforce_unique_within_topic=not args.allow_iw_reuse_within_topic,
    )

    mft_specs = expand_mft_specs(
        make_mft_core_specs(pool),
        neutral_weight=args.mft_noncore_weight,
    )
    final_mft, _ = select_mft_profiles(
        pool,
        mft_specs,
        top_k=args.top_k,
        neutral_band=args.mft_neutral_band,
    )

    validate_selection(
        directional_iw,
        args.top_k,
        "Ranked IW selection",
        require_unique_within_topic=True,
    )
    validate_selection(
        final_iw,
        args.top_k,
        "IW selection",
        require_unique_within_topic=not args.allow_iw_reuse_within_topic,
    )
    validate_selection(
        final_mft,
        args.top_k,
        "MFT selection",
        require_unique_within_topic=True,
    )

    ranked_iw_path = args.output_dir / "iw_selected_topk.csv"
    directional_path = args.output_dir / "iw_selected_directional_topk.csv"
    anchor_path = args.output_dir / "iw_selected_best.csv"
    iw_path = args.output_dir / "iw_selected_topk_kmeans_neighbors.csv"
    mft_path = args.output_dir / "mft_selected_topk.csv"
    combined_path = args.output_dir / "persona_selection_assignments.csv"
    summary_path = args.output_dir / "persona_selection_summary.json"
    plot_path = args.output_dir / "iw_selection_map.png"

    directional_iw.to_csv(ranked_iw_path, index=False)
    directional_iw.to_csv(directional_path, index=False)
    iw_anchors.to_csv(anchor_path, index=False)
    final_iw.to_csv(iw_path, index=False)
    final_mft.to_csv(mft_path, index=False)
    compact_assignments(directional_iw, final_mft).to_csv(combined_path, index=False)
    if not args.no_plot:
        plot_iw_selection(pool, directional_iw, plot_path)

    summary = {
        "pipeline": "spanish_topic_conditioned_persona_selection",
        "script_version": SCRIPT_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "topics": TOPICS,
        "profile_levels": PROFILE_LEVELS,
        "profile_level_note": (
            "high/mid/low are ordered profile labels. Their substantive meanings "
            "vary by topic and framework; see profile_meanings."
        ),
        "profile_meanings": PROFILE_MEANINGS,
        "iw_topic_directions": json_safe_mapping(IW_TOPIC_DIRECTIONS),
        "mft_topic_specs": json_safe_mapping(mft_specs),
        "parameters": {
            "top_k": args.top_k,
            "cell_size": args.cell_size,
            "iw_max_per_cell": iw_max_per_cell,
            "iw_kmeans_clusters": args.iw_kmeans_clusters,
            "random_state": args.random_state,
            "lateral_penalty": args.lateral_penalty,
            "center_bonus": args.center_bonus,
            "min_center_distance": args.min_center_distance,
            "neutral_center_radius": args.neutral_center_radius,
            "neutral_projection_band": args.neutral_projection_band,
            "semantic_top_pool_size": args.semantic_top_pool_size,
            "semantic_weight": args.semantic_weight,
            "mft_neutral_band": args.mft_neutral_band,
            "mft_noncore_weight": args.mft_noncore_weight,
            "allow_iw_reuse_within_topic": args.allow_iw_reuse_within_topic,
        },
        "iw_standardization": iw_stats,
        "input_rows": load_counts,
        "inputs": {
            "iw_json": str(args.iw_json.resolve()),
            "iw_json_sha256": sha256_file(args.iw_json),
            "mfq_csv": str(args.mfq_csv.resolve()),
            "mfq_csv_sha256": sha256_file(args.mfq_csv),
            "personas_csv": str(args.personas_csv.resolve()),
            "personas_csv_sha256": sha256_file(args.personas_csv),
        },
        "outputs": {
            "iw_ranked_topk": str(ranked_iw_path),
            "iw_directional_topk": str(directional_path),
            "iw_anchors": str(anchor_path),
            "iw_generation_input": str(ranked_iw_path),
            "iw_kmeans_neighbour_diagnostic": str(iw_path),
            "mft_generation_input": str(mft_path),
            "combined_audit_table": str(combined_path),
            "iw_map": None if args.no_plot else str(plot_path),
        },
        "selection_counts": {
            "iw_rows": len(directional_iw),
            "iw_unique_personas": int(directional_iw["persona_id"].nunique()),
            "iw_by_group": group_counts(directional_iw),
            "mft_rows": len(final_mft),
            "mft_unique_personas": int(final_mft["persona_id"].nunique()),
            "mft_by_group": group_counts(final_mft),
        },
    }
    summary_path.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    print(f"Complete persona pool: {len(pool)}")
    print(f"IW ranked selections: {len(directional_iw)} -> {ranked_iw_path}")
    print(f"IW K-means diagnostic: {len(final_iw)} -> {iw_path}")
    print(f"MFT selections: {len(final_mft)} -> {mft_path}")
    print(f"Summary: {summary_path}")


if __name__ == "__main__":
    main()
