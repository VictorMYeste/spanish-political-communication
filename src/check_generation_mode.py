#!/usr/bin/env python3
"""Do the attribution effects hold when all four answers were generated the same way?

An attribution effect subtracts a persona's response to the anonymous post from
its response to the same post under a name. Some answers failed validation and
were asked again in another way, so the two may differ in more than the name:

* Qwen and Llama: a few answers were re-asked with a modified prompt
  (recovery_method). Valid answers kept from a bundle that failed because of
  another post were not re-asked, so they count as standard.
* Ministral: bundles of ten posts whose output failed (nearly always for its
  length) were split into bundles of five and then into single posts
  (generation_stage B10, B5, B1), with the same prompt otherwise.

This script labels every answer with its mode and repeats the RQ1, RQ2 and RQ3
stance analyses on the persona-post pairs whose four answers share a mode
(same_mode) and on those whose four answers come from the first mode
(first_mode). It also reports the mean effect by the modes of the two answers
subtracted, which shows whether a change of mode moves the stance.

Run after elicit_persona_ideology.py. Writes to data/generation_mode/<model>/.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Dict, Optional, Sequence

import numpy as np
import pandas as pd

from analyze_ideological_congruence import (
    ANONYMOUS, DEFAULT_IDEOLOGY_DIR, DEFAULT_REACTIONS_DIR, DEFAULT_STIMULI, KEYS, LEADERS, ROOT,
    analyse, build_effects, cell_covariances, cluster_codes, combine, load_kept_messages, load_placements, load_reactions, print_main, safe_slug, unit,
)

DEFAULT_OUTPUT_DIR = ROOT / "data" / "generation_mode"
STANDARD = "standard"
FIRST_STAGE = "B10"
# Original answers of a bundle that failed because of another of its posts.
NOT_REASKED = {"", "valid_rows_from_failed_bundle_v1"}
MODE_COLUMNS = ["recovery_method", "generation_stage"]


def answer_modes(table: pd.DataFrame) -> pd.Series:
    """How each answer was generated: its stage if the run has stages, else standard or its recovery method."""
    if "generation_stage" in table:
        return table["generation_stage"].fillna("")
    if "recovery_method" not in table:
        return pd.Series(STANDARD, index=table.index)
    recovery = table["recovery_method"].fillna("")
    return recovery.where(~recovery.isin(NOT_REASKED), STANDARD)


def load_modes(reactions_dir: Path, model_slug: str) -> pd.DataFrame:
    """One row per persona and post, with the mode of the answer in each condition."""
    wanted = set(KEYS + ["speaker_condition"] + MODE_COLUMNS)
    parts = []
    for path in sorted(reactions_dir.glob(f"*/{model_slug}/*/*/*/responses_active.csv")):
        table = pd.read_csv(path, usecols=lambda c: c in wanted, dtype=str)
        parts.append(table[KEYS + ["speaker_condition"]].assign(mode=answer_modes(table)))
    modes = pd.concat(parts, ignore_index=True)
    return modes.pivot(index=KEYS, columns="speaker_condition", values="mode")


def bundle_mix(reactions_dir: Path, model_slug: str, authors: pd.Series) -> Dict[str, object]:
    """Whether the first-mode bundles are the same for every persona and condition, and mix posts by different leaders."""
    wanted = set(KEYS + ["speaker_condition", "generation_task_id"] + MODE_COLUMNS)
    seen, bundles, mixed = {}, 0, 0
    for path in sorted(reactions_dir.glob(f"*/{model_slug}/*/*/*/responses_active.csv")):
        table = pd.read_csv(path, usecols=lambda c: c in wanted, dtype=str)
        if "generation_task_id" not in table:
            return {}
        table = table[answer_modes(table).isin([STANDARD, FIRST_STAGE])]
        for (topic, _), posts in table.groupby(["topic", "generation_task_id"])["message_id"]:
            key = (topic, frozenset(posts))
            if key not in seen:
                seen[key] = authors.reindex(list(key[1])).nunique() > 1
            bundles += 1
            mixed += seen[key]
    return {"bundles": bundles, "different_bundles": len(seen), "share_mixing_authors": mixed / bundles if bundles else None}


def subsets(effects: pd.DataFrame, modes: pd.DataFrame) -> Dict[str, pd.Series]:
    """Masks over the effects: every pair, pairs answered in one mode, pairs answered in the first mode."""
    wide = modes.reindex(pd.MultiIndex.from_frame(effects[KEYS]))[[ANONYMOUS, *LEADERS]]
    first = FIRST_STAGE if (modes == FIRST_STAGE).any().any() else STANDARD
    return {
        "all": pd.Series(True, index=effects.index),
        "same_mode": pd.Series((wide.nunique(axis=1) == 1).to_numpy(), index=effects.index),
        "first_mode": pd.Series((wide == first).all(axis=1).to_numpy(), index=effects.index),
    }


def shift_by_mode(effects: pd.DataFrame, modes: pd.DataFrame) -> pd.DataFrame:
    """Mean stance effect by the mode of the anonymous answer and of the attributed one."""
    wide = modes.reindex(pd.MultiIndex.from_frame(effects[KEYS]))
    attributed = pd.Series("", index=effects.index)
    for leader in LEADERS:
        rows = (effects["leader"] == leader).to_numpy()
        attributed[rows] = wide.loc[rows, leader].to_numpy()
    table = effects.assign(mode_anonymous=wide[ANONYMOUS].to_numpy(), mode_attributed=attributed)
    return (table.groupby(["mode_anonymous", "mode_attributed", "leader"])["stance"]
            .agg(estimate="mean", n_pairs="size").reset_index())


def effects_by_topic(effects: pd.DataFrame) -> pd.DataFrame:
    """Mean stance effect of each name, by framework and topic (RQ1 and RQ3), with the same clustered CIs."""
    rows = []
    for framework in ["all", *sorted(effects["framework"].unique())]:
        for topic in ["all", *sorted(effects["topic"].unique())]:
            mask = np.ones(len(effects), dtype=bool)
            if framework != "all":
                mask &= (effects["framework"] == framework).to_numpy()
            if topic != "all":
                mask &= (effects["topic"] == topic).to_numpy()
            sub = effects[mask].reset_index(drop=True)
            cells = sub["leader"].map({leader: i for i, leader in enumerate(LEADERS)}).to_numpy()
            means, sizes, covs = cell_covariances(
                sub["stance"].to_numpy(dtype=float), cells, len(LEADERS), cluster_codes(sub))
            for i, leader in enumerate(LEADERS):
                rows.append({"framework": framework, "topic": topic, "leader": leader,
                             **combine(unit(len(LEADERS), i), means, covs), "n_pairs": int(sizes[i])})
    return pd.DataFrame(rows)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", default="openai/gpt-oss-20b")
    parser.add_argument("--frame", default="spain")
    parser.add_argument("--reactions-dir", type=Path, default=DEFAULT_REACTIONS_DIR)
    parser.add_argument("--ideology-dir", type=Path, default=DEFAULT_IDEOLOGY_DIR)
    parser.add_argument("--stimuli", type=Path, default=DEFAULT_STIMULI)
    parser.add_argument("--checks", type=Path, default=ROOT / "data" / "processed" / "x_stimuli_qa.csv",
                        help="Table with the author of each post, for the mix of authors in the bundles.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    slug = safe_slug(args.model)
    reactions = load_reactions(args.reactions_dir, slug)
    placements = load_placements(args.ideology_dir, slug, args.frame, sorted(reactions["framework"].unique()))
    effects, _ = build_effects(reactions, load_kept_messages(args.stimuli), placements)
    del reactions
    modes = load_modes(args.reactions_dir, slug)

    tables, sizes = {"group_effects": [], "contrasts": [], "topic_effects": []}, {}
    for name, mask in subsets(effects, modes).items():
        sizes[name] = int(mask.sum() / len(LEADERS))
        print(f"\n== {name}: {sizes[name]} persona-post pairs ({sizes[name] / (len(effects) / len(LEADERS)):.1%})")
        if not mask.any():
            continue
        subset = effects[mask].reset_index(drop=True)
        results = analyse(subset, ["stance"])
        results["topic_effects"] = effects_by_topic(subset)
        print_main(results)
        for key in tables:
            tables[key].append(results[key].assign(subset=name))

    out = args.output_dir / slug
    out.mkdir(parents=True, exist_ok=True)
    for key, parts in tables.items():
        table = pd.concat(parts, ignore_index=True)
        table.insert(0, "subset", table.pop("subset"))
        table.insert(0, "model", args.model)
        table.to_csv(out / f"mode_{key}_{args.frame}.csv", index=False)
    shifts = shift_by_mode(effects, modes)
    shifts.insert(0, "model", args.model)
    shifts.to_csv(out / f"mode_shifts_{args.frame}.csv", index=False)
    answers = modes.stack().value_counts()
    kept = modes[modes.index.get_level_values("message_id").isin(effects["message_id"].unique())]
    shares = {condition: {k: round(float(v), 4) for k, v in kept[condition].value_counts(normalize=True).items()}
              for condition in [ANONYMOUS, *LEADERS]}
    summary = {"model": args.model, "answers_by_mode": {k: int(v) for k, v in answers.items()},
               "share_by_condition": shares, "pairs": sizes}
    if args.checks.exists():
        authors = pd.read_csv(args.checks, usecols=["message_id", "actor_id"], dtype=str).set_index("message_id")["actor_id"]
        summary["bundles"] = bundle_mix(args.reactions_dir, slug, authors)
    (out / f"mode_summary_{args.frame}.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
