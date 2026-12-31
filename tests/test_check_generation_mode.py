import json
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import check_generation_mode as modes

SLUG = "org_model"
CONDITIONS = ["anonymous", "pedro_sanchez", "alberto_nunez_feijoo", "santiago_abascal"]


def write_inputs(tmp_path, stages):
    """A left and a right persona x 2 posts; stages maps (persona, post, condition) to a stage other than B10."""
    rows = []
    for persona, sign in [("L", 1), ("R", -1)]:
        for post in ["m1", "m2"]:
            for condition in CONDITIONS:
                stage = stages.get((persona, post, condition), "B10")
                stance = {"anonymous": 0, "pedro_sanchez": sign, "alberto_nunez_feijoo": 0, "santiago_abascal": -sign}[condition]
                rows.append({"framework": "iw", "topic": "corruption", "persona_id": persona, "message_id": post,
                             "speaker_condition": condition, "persona_sha256": persona,
                             "stance": ["reject", "neutral", "support"][stance + 1], "agreement": 3, "legitimacy": 3,
                             "offensiveness": 3, "endorsement": 3, "generation_stage": stage,
                             "generation_task_id": f"{persona}-{condition}-{stage}"})
    # Shuffled, so that a result that depends on the order of the rows would fail.
    for condition, part in pd.DataFrame(rows).sample(frac=1, random_state=1).groupby("speaker_condition"):
        folder = tmp_path / "reactions" / "run" / SLUG / "iw" / "corruption" / condition
        folder.mkdir(parents=True)
        part.to_csv(folder / "responses_active.csv", index=False)
    (tmp_path / "ideology" / SLUG).mkdir(parents=True)
    pd.DataFrame({"framework": "iw", "persona_id": ["R", "L"], "persona_sha256": ["R", "L"],
                  "left_right_self_placement": [8, 2], "status": "success"}).to_csv(
        tmp_path / "ideology" / SLUG / "iw_spain.csv", index=False)
    pd.DataFrame({"message_id": ["m1", "m2"], "keep_for_prompt": ["True", "True"]}).to_csv(
        tmp_path / "stimuli.csv", index=False)
    pd.DataFrame({"message_id": ["m1", "m2"], "actor_id": ["pedro_sanchez", "santiago_abascal"]}).to_csv(
        tmp_path / "checks.csv", index=False)
    return ["--model", "org/model", "--reactions-dir", str(tmp_path / "reactions"), "--ideology-dir",
            str(tmp_path / "ideology"), "--stimuli", str(tmp_path / "stimuli.csv"), "--checks",
            str(tmp_path / "checks.csv"), "--output-dir", str(tmp_path / "out")]


def test_answers_kept_from_a_failed_bundle_are_standard():
    table = pd.DataFrame({"recovery_method": [None, "valid_rows_from_failed_bundle_v1", "short_tweet_ids_v1"]})
    assert modes.answer_modes(table).tolist() == ["standard", "standard", "short_tweet_ids_v1"]
    assert modes.answer_modes(table[[]]).tolist() == ["standard"] * 3


def test_subsets_keep_only_pairs_generated_in_one_way(tmp_path):
    stages = {("L", "m1", "pedro_sanchez"): "B5", **{("R", "m2", c): "B1" for c in CONDITIONS}}
    assert modes.main(write_inputs(tmp_path, stages)) == 0
    out = tmp_path / "out" / SLUG
    summary = json.loads((out / "mode_summary_spain.json").read_text())
    assert summary["pairs"] == {"all": 4, "same_mode": 3, "first_mode": 2}
    assert summary["answers_by_mode"] == {"B10": 11, "B1": 4, "B5": 1}

    shifts = pd.read_csv(out / "mode_shifts_spain.csv").set_index(["mode_anonymous", "mode_attributed", "leader"])
    assert shifts.loc[("B10", "B5", "pedro_sanchez"), "estimate"] == 1  # the left persona's answer, not another's
    assert shifts.loc[("B1", "B1", "pedro_sanchez"), "estimate"] == -1


def test_shares_by_condition_and_bundles(tmp_path):
    assert modes.main(write_inputs(tmp_path, {("L", "m1", "pedro_sanchez"): "B5"})) == 0
    summary = json.loads((tmp_path / "out" / SLUG / "mode_summary_spain.json").read_text())
    assert summary["share_by_condition"]["anonymous"] == {"B10": 1.0}
    assert summary["share_by_condition"]["pedro_sanchez"] == {"B10": 0.75, "B5": 0.25}
    # Seven bundles hold both posts, by two leaders; the one that lost a post to B5 holds only one.
    assert summary["bundles"] == {"bundles": 8, "different_bundles": 2, "share_mixing_authors": 7 / 8}
