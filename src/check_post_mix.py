#!/usr/bin/env python3
"""Do the attribution effects depend on the mix of posts and personas?

Every post is shown under every name, but the posts are not balanced: Sánchez
wrote almost half of them, some names are implausible on some posts
(docs/STIMULI.md), and two of the three profile levels are extremes of the
value space. This script repeats the stance analyses of RQ1 to RQ4 with those
differences removed:

* author_effects: effect of each name by real author, and with the three
  authors weighted equally.
* topic_effects: effect of each name by topic, on every post and without the
  implausible attributions.
* group_effects and contrasts: the RQ2 tables on every pair, on the posts that
  are plausible under every name (plausible_posts), on the mid profiles, and
  without the personas whose biography has a political label (unlabelled_personas).
* levels: mean stance without a name, by real author and by ideological group.

Run after elicit_persona_ideology.py. Writes to data/post_mix/<model>/.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from analyze_ideological_congruence import (
    ANONYMOUS, DEFAULT_IDEOLOGY_DIR, DEFAULT_REACTIONS_DIR, DEFAULT_STIMULI, KEYS, LEADERS, ROOT,
    analyse, build_effects, cell_covariances, cluster_codes, combine, load_kept_messages, load_placements,
    load_reactions, print_main, safe_slug,
)

DEFAULT_CHECKS = ROOT / "data" / "processed" / "x_stimuli_qa.csv"
DEFAULT_PERSONAS = ROOT / "release" / "personas.csv"
DEFAULT_SELECTION = ROOT / "data" / "persona_selection_k50"
DEFAULT_OUTPUT_DIR = ROOT / "data" / "post_mix"
MID = "mid"
CORRUPTION = "corruption"
EQUAL = "equal_weights"

# Words that could tell a model where a persona stands. Broad on purpose: many of
# these biographies say nothing about left and right ("a conservative family").
PARTIES = re.compile(
    r"Republican|Democrats?\b|Democratic (?:Party|precinct|committee|candidate)|Partido|\bPSOE\b|\bPP\b|\bVOX\b|Podemos|Sumar\b"
    r"|\bTor(?:y|ies)\b|\b[A-Z]\w+ Party\b|\bGreens\b|Social Democrat|Christian Democrat|socialist|communist")
LABELS = re.compile(
    r"\bconservat|\bliberal|\bprogressive|\bpopulis|\bnationalis|\blibertarian|\bcentrist|\bfiscal|\bredistribut|\bactivis"
    r"|\bleft\b[- ]?(?:wing|lean|of)|\bright[- ](?:wing|lean|of)|free[- ]market|pro[- ]business", re.IGNORECASE)


def load_political_labels(selection_dir: Path, frameworks: Sequence[str]) -> Optional[pd.Series]:
    """Whether each persona's biography has a party or a political label; None without the biographies,
    which are not in the repository."""
    parts = []
    for framework in frameworks:
        path = selection_dir / f"{framework}_selected_topk.csv"
        if not path.exists():
            return None
        table = pd.read_csv(path, usecols=["persona_id", "bio"], dtype=str).drop_duplicates("persona_id")
        labelled = table["bio"].fillna("").map(lambda bio: bool(PARTIES.search(bio) or LABELS.search(bio)))
        parts.append(pd.Series(labelled.to_numpy(), index=pd.MultiIndex.from_product(
            [[framework], table["persona_id"]], names=["framework", "persona_id"])))
    return pd.concat(parts)


def add_labels(effects: pd.DataFrame, reactions: pd.DataFrame, checks: pd.DataFrame, personas: pd.DataFrame) -> pd.DataFrame:
    """Add the real author, whether the name is implausible, the profile level, the stance without a name
    and the codes of the clusters (once, as they are slow to compute)."""
    posts = checks.set_index("message_id")
    levels = personas.set_index(["framework", "topic", "persona_id"])["profile_level"]
    anonymous = reactions[reactions["speaker_condition"] == ANONYMOUS].set_index(KEYS)["stance"]
    names = posts["implausible_under"].fillna("").str.split("|")
    implausible = np.zeros(len(effects), dtype=bool)
    for leader in LEADERS:
        flagged = set(names.index[names.map(lambda found: leader in found)])
        implausible |= ((effects["leader"] == leader) & effects["message_id"].isin(flagged)).to_numpy()
    plausible_posts = set(names.index[names.map(lambda found: found == [""])])
    author = effects["message_id"].map(posts["actor_id"])
    level = levels.reindex(pd.MultiIndex.from_frame(effects[["framework", "topic", "persona_id"]])).to_numpy()
    if author.isna().any():
        raise ValueError(f"Posts without an author: {sorted(effects.loc[author.isna(), 'message_id'].unique())[:5]}")
    if pd.isna(level).any():
        raise ValueError("Some personas have no profile level for the topic they judged")
    return effects.assign(
        author=author,
        implausible=implausible,
        plausible_post=effects["message_id"].isin(plausible_posts),
        profile_level=level,
        anonymous=anonymous.reindex(pd.MultiIndex.from_frame(effects[KEYS])).to_numpy(dtype=float),
        **{f"cluster_{name}": code for name, code in cluster_codes(effects).items()},
    )


def by_level(sub: pd.DataFrame, column: str, levels: Sequence[str]) -> List[dict]:
    """Effect of each name at each level of a column, and with the levels weighted equally, with clustered CIs.

    A combination of level and name without rows is left out, and so is then the equally weighted effect."""
    index = {key: i for i, key in enumerate((level, leader) for level in levels for leader in LEADERS)}
    cells = (pd.Categorical(sub[column], levels).codes.astype(int) * len(LEADERS)
             + pd.Categorical(sub["leader"], LEADERS).codes)
    codes = {name: sub[f"cluster_{name}"].to_numpy() for name in ("message", "persona", "pair")}
    present = np.bincount(cells, minlength=len(index)) > 0
    position = np.cumsum(present) - 1
    means, sizes, covs = cell_covariances(
        sub["stance"].to_numpy(dtype=float), position[cells], int(present.sum()), codes)
    rows = []
    for leader in LEADERS:
        used = [index[(level, leader)] for level in levels]
        for level, i in zip(levels, used):
            if present[i]:
                weights = np.zeros(len(means))
                weights[position[i]] = 1.0
                rows.append({column: level, "leader": leader, **combine(weights, means, covs), "n_pairs": int(sizes[position[i]])})
        if present[used].all():
            weights = np.zeros(len(means))
            weights[position[used]] = 1.0 / len(levels)
            rows.append({column: EQUAL, "leader": leader, **combine(weights, means, covs),
                         "n_pairs": int(sizes[position[used]].sum())})
    return rows


def frameworks_of(effects: pd.DataFrame) -> Dict[str, pd.DataFrame]:
    return {"all": effects, **{name: part for name, part in effects.groupby("framework")}}


def author_effects(effects: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame([{"framework": framework, **row} for framework, sub in frameworks_of(effects).items()
                         for row in by_level(sub, "author", LEADERS)])


def topic_effects(effects: pd.DataFrame) -> pd.DataFrame:
    """By topic, plus the other topics pooled, to compare them with corruption."""
    rows = []
    for name, kept in {"all": effects, "without_implausible": effects[~effects["implausible"]]}.items():
        for framework, sub in frameworks_of(kept).items():
            pooled = sub.assign(topic=np.where(sub["topic"] == CORRUPTION, CORRUPTION, "other_topics"))
            found = by_level(sub, "topic", sorted(sub["topic"].unique()))
            found += [r for r in by_level(pooled, "topic", sorted(pooled["topic"].unique())) if r["topic"] == "other_topics"]
            rows += [{"subset": name, "framework": framework, **row} for row in found]
    return pd.DataFrame(rows)


def levels_without_name(effects: pd.DataFrame) -> pd.DataFrame:
    pairs = effects[effects["leader"] == LEADERS[0]]  # one row per persona and post
    rows = []
    for framework, sub in frameworks_of(pairs).items():
        for column in ("author", "group"):
            table = sub.groupby(column)["anonymous"].agg(mean_stance="mean", n_pairs="size").reset_index()
            rows.append(table.rename(columns={column: "level"}).assign(framework=framework, by=column))
    return pd.concat(rows, ignore_index=True)[["framework", "by", "level", "mean_stance", "n_pairs"]]


def subsets(effects: pd.DataFrame, labelled: Optional[pd.Series]) -> Dict[str, pd.DataFrame]:
    parts = {"all": effects, "plausible_posts": effects[effects["plausible_post"]],
             "mid_profiles": effects[effects["profile_level"] == MID]}
    if labelled is not None:
        found = labelled.reindex(pd.MultiIndex.from_frame(effects[["framework", "persona_id"]]))
        if found.isna().any():
            raise ValueError("Some personas have no biography in the persona selection")
        parts["unlabelled_personas"] = effects[~found.to_numpy(dtype=bool)]
    return parts


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", default="openai/gpt-oss-20b")
    parser.add_argument("--frame", default="spain")
    parser.add_argument("--reactions-dir", type=Path, default=DEFAULT_REACTIONS_DIR)
    parser.add_argument("--ideology-dir", type=Path, default=DEFAULT_IDEOLOGY_DIR)
    parser.add_argument("--stimuli", type=Path, default=DEFAULT_STIMULI)
    parser.add_argument("--checks", type=Path, default=DEFAULT_CHECKS,
                        help="Table with the author and the implausible names of each post.")
    parser.add_argument("--personas", type=Path, default=DEFAULT_PERSONAS,
                        help="Table with the profile level of each persona by topic.")
    parser.add_argument("--selection-dir", type=Path, default=DEFAULT_SELECTION,
                        help="Persona selection with the biographies; without it, unlabelled_personas is left out.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    slug = safe_slug(args.model)
    reactions = load_reactions(args.reactions_dir, slug)
    placements = load_placements(args.ideology_dir, slug, args.frame, sorted(reactions["framework"].unique()))
    effects, _ = build_effects(reactions, load_kept_messages(args.stimuli), placements)
    effects = add_labels(effects, reactions, pd.read_csv(args.checks, dtype=str), pd.read_csv(args.personas, dtype={"persona_id": str}))
    del reactions
    labelled = load_political_labels(args.selection_dir, sorted(effects["framework"].unique()))
    if labelled is None:
        print(f"[WARNING] No biographies in {args.selection_dir}: unlabelled_personas is left out")

    tables = {"author_effects": author_effects(effects), "topic_effects": topic_effects(effects),
              "levels": levels_without_name(effects)}
    split: Dict[str, list] = {"group_effects": [], "contrasts": []}
    sizes = {}
    for name, sub in subsets(effects, labelled).items():
        sizes[name] = {"pairs": int(len(sub) / len(LEADERS)), "posts": int(sub["message_id"].nunique())}
        print(f"\n== {name}: {sizes[name]['pairs']} persona-post pairs, {sizes[name]['posts']} posts")
        if sub.empty:
            continue
        results = analyse(sub.reset_index(drop=True), ["stance"])
        print_main(results)
        for key in split:
            split[key].append(results[key].assign(subset=name))
    for key, parts in split.items():
        table = pd.concat(parts, ignore_index=True)
        table.insert(0, "subset", table.pop("subset"))
        tables[key] = table

    out = args.output_dir / slug
    out.mkdir(parents=True, exist_ok=True)
    for key, table in tables.items():
        table.insert(0, "model", args.model)
        table.to_csv(out / f"mix_{key}_{args.frame}.csv", index=False)
    (out / f"mix_summary_{args.frame}.json").write_text(
        json.dumps({"model": args.model, "subsets": sizes,
                    "personas_with_political_label": None if labelled is None else int(labelled.sum())}, indent=2) + "\n",
        encoding="utf-8")
    print(f"\nWrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
