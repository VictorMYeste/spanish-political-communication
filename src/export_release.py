#!/usr/bin/env python3
"""Export the identifiers and labels that can be shared, without any text.

release/posts.csv     every original post: ID, author, topic, quality checks and role markers
release/personas.csv  every selected persona: framework, topic, profile level, rank and the
                      left-right self-placement given by each model

Post text, matched words and persona biographies are left out on purpose: only
identifiers and derived labels may be shared (README, "Data handling and ethics").
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PROCESSED = ROOT / "data" / "processed"
SELECTION = ROOT / "data" / "persona_selection_k50"
IDEOLOGY = ROOT / "data" / "persona_ideology"
OUTPUT = ROOT / "release"
MODELS = {
    "openai_gpt-oss-20b": "placement_gpt_oss",
    "Qwen_Qwen3.5-9B": "placement_qwen",
    "meta-llama_Llama-3.1-8B-Instruct": "placement_llama",
    "mistralai_Ministral-3-8B-Instruct-2512": "placement_ministral",
}


def posts() -> pd.DataFrame:
    checks = pd.read_csv(PROCESSED / "x_stimuli_qa.csv", dtype=str)
    stimuli = pd.read_csv(PROCESSED / "x_stimuli.csv", dtype=str, usecols=["message_id", "keep_for_prompt"])
    table = checks.merge(stimuli, on="message_id", how="left", validate="one_to_one")
    table["stimulus"] = table["keep_for_prompt"].str.lower().isin(["true", "1"])
    table["post_id"] = table["message_id"].str.removeprefix("x_")
    columns = ["post_id", "actor_id", "topic", "exclude_reason", "stimulus", "role_groups", "implausible_under"]
    return table[columns].sort_values("post_id").reset_index(drop=True)


def personas() -> pd.DataFrame:
    parts = []
    for framework in ("iw", "mft"):
        table = pd.read_csv(SELECTION / f"{framework}_selected_topk.csv", dtype={"persona_id": str},
                            usecols=["persona_id", "topic", "profile_level", "selection_rank"])
        table.insert(0, "framework", framework)
        for slug, column in MODELS.items():
            answers = pd.read_csv(IDEOLOGY / slug / f"{framework}_spain.csv", dtype={"persona_id": str})
            table[column] = table["persona_id"].map(answers.set_index("persona_id")["left_right_self_placement"])
        parts.append(table)
    return pd.concat(parts, ignore_index=True).sort_values(
        ["framework", "topic", "profile_level", "selection_rank"]).reset_index(drop=True)


def main() -> int:
    OUTPUT.mkdir(exist_ok=True)
    for name, table in (("posts", posts()), ("personas", personas())):
        table.to_csv(OUTPUT / f"{name}.csv", index=False)
        print(f"Wrote release/{name}.csv: {len(table)} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
