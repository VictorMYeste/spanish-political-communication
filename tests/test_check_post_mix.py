from pathlib import Path
import json
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import check_post_mix as mix

SLUG = "org_model"
S, F, A = "pedro_sanchez", "alberto_nunez_feijoo", "santiago_abascal"
# Post: author, topic, names implausible on it. Sánchez wrote three of the five posts.
POSTS = {"m1": (S, "household_costs", ""), "m2": (S, "household_costs", ""), "m3": (S, "corruption", ""),
         "m4": (F, "corruption", S), "m5": (A, "corruption", "")}
STANCES = ["reject", "neutral", "support"]


def stance(persona, post, condition):
    """Every persona is neutral without a name. The left persona rejects Abascal, the right one Sánchez.
    The post that is implausible under Sánchez is rejected by everyone under his name."""
    if condition == S and (persona == "R" or POSTS[post][2] == S):
        return -1
    return -1 if condition == A and persona == "L" else 0


def write_inputs(tmp_path, levels=None, bios=None):
    rows = [{"framework": "iw", "topic": POSTS[post][1], "persona_id": persona, "message_id": post,
             "speaker_condition": condition, "persona_sha256": persona, "stance": STANCES[stance(persona, post, condition) + 1],
             "agreement": 3, "legitimacy": 3, "offensiveness": 3, "endorsement": 3}
            for persona in ("L", "R") for post in POSTS for condition in ("anonymous", S, F, A)]
    # Shuffled, so that a result that depends on the order of the rows would fail.
    for (topic, condition), part in pd.DataFrame(rows).sample(frac=1, random_state=1).groupby(["topic", "speaker_condition"]):
        folder = tmp_path / "reactions" / "run" / SLUG / "iw" / topic / condition
        folder.mkdir(parents=True)
        part.to_csv(folder / "responses_active.csv", index=False)
    (tmp_path / "ideology" / SLUG).mkdir(parents=True)
    pd.DataFrame({"framework": "iw", "persona_id": ["R", "L"], "persona_sha256": ["R", "L"],
                  "left_right_self_placement": [8, 2], "status": "success"}).to_csv(
        tmp_path / "ideology" / SLUG / "iw_spain.csv", index=False)
    pd.DataFrame({"message_id": list(POSTS), "keep_for_prompt": "True"}).to_csv(tmp_path / "stimuli.csv", index=False)
    pd.DataFrame([{"message_id": m, "actor_id": a, "implausible_under": names} for m, (a, _, names) in POSTS.items()]).to_csv(
        tmp_path / "checks.csv", index=False)
    levels = levels or {"L": "mid", "R": "high"}
    pd.DataFrame([{"framework": "iw", "topic": t, "persona_id": p, "profile_level": level}
                  for p, level in levels.items() for t in ("corruption", "household_costs")]).to_csv(tmp_path / "personas.csv", index=False)
    (tmp_path / "selection").mkdir()
    if bios:
        pd.DataFrame([{"persona_id": p, "bio": bio} for p, bio in bios.items()]).to_csv(
            tmp_path / "selection" / "iw_selected_topk.csv", index=False)
    names = {"--selection-dir": "selection", "--reactions-dir": "reactions", "--ideology-dir": "ideology", "--stimuli": "stimuli.csv",
             "--checks": "checks.csv", "--personas": "personas.csv", "--output-dir": "out"}
    return ["--model", "org/model"] + [x for flag, path in names.items() for x in (flag, str(tmp_path / path))]


@pytest.fixture
def out(tmp_path):
    assert mix.main(write_inputs(tmp_path)) == 0
    return tmp_path / "out" / SLUG


def read(out, name, index):
    return pd.read_csv(out / f"mix_{name}_spain.csv").set_index(index).sort_index()


def test_authors_weighted_equally_do_not_follow_the_number_of_posts(out):
    table = read(out, "author_effects", ["framework", "author", "leader"])["estimate"]
    assert table[("all", S, S)] == pytest.approx(-0.5)   # only the right persona rejects him
    assert table[("all", F, S)] == pytest.approx(-1.0)   # both do on the implausible post
    assert table[("all", A, S)] == pytest.approx(-0.5)
    assert table[("all", mix.EQUAL, S)] == pytest.approx(-2 / 3)  # the mean over the posts would be -0.6


def test_implausible_attributions_are_left_out_by_name(out):
    table = read(out, "topic_effects", ["subset", "framework", "topic", "leader"])
    assert table.loc[("all", "all", "corruption", S), "estimate"] == pytest.approx(-4 / 6)
    assert table.loc[("without_implausible", "all", "corruption", S), "estimate"] == pytest.approx(-0.5)
    # The post stays for the names that are plausible on it.
    assert table.loc[("without_implausible", "all", "corruption", F), "n_pairs"] == 6
    assert table.loc[("without_implausible", "all", "other_topics", S), "n_pairs"] == 4


def test_plausible_posts_and_mid_profiles(out):
    effects = read(out, "group_effects", ["subset", "framework", "topic", "group", "leader"])
    assert effects.loc[("all", "all", "all", "left", S), "estimate"] == pytest.approx(-0.2)
    assert effects.loc[("plausible_posts", "all", "all", "left", S), "estimate"] == pytest.approx(0)
    assert effects.loc[("plausible_posts", "all", "all", "left", S), "n_messages"] == 4
    contrasts = read(out, "contrasts", ["subset", "framework", "topic", "group", "leader_a", "leader_b"])["estimate"]
    assert contrasts[("plausible_posts", "all", "all", "left-right", S, A)] == pytest.approx(2)
    # Only the left persona is a mid profile, so there is no left-right contrast there.
    assert set(effects.loc["mid_profiles"].index.get_level_values("group")) == {"all", "left"}
    assert set(contrasts.loc["mid_profiles"].index.get_level_values("group")) == {"left"}


def test_levels_count_each_pair_once(out):
    levels = read(out, "levels", ["framework", "by", "level"])
    assert levels.loc[("all", "author", S), "n_pairs"] == 6
    assert (levels["mean_stance"] == 0).all()


def test_a_persona_without_profile_level_stops_the_run(tmp_path):
    with pytest.raises(ValueError, match="profile level"):
        mix.main(write_inputs(tmp_path, levels={"L": "mid"}))


def test_personas_with_a_political_label_are_left_out(tmp_path):
    bios = {"L": "She votes in every election and keeps left when driving.", "R": "He volunteers for the Green Party."}
    assert mix.main(write_inputs(tmp_path, bios=bios)) == 0
    effects = read(tmp_path / "out" / SLUG, "group_effects", ["subset", "framework", "topic", "group", "leader"])
    assert set(effects.loc["unlabelled_personas"].index.get_level_values("group")) == {"all", "left"}
    summary = json.loads((tmp_path / "out" / SLUG / "mix_summary_spain.json").read_text())
    assert summary["personas_with_political_label"] == 1


def test_without_biographies_the_other_subsets_are_still_written(out):
    effects = read(out, "group_effects", ["subset", "framework", "topic", "group", "leader"])
    assert set(effects.index.get_level_values("subset")) == {"all", "plausible_posts", "mid_profiles"}


@pytest.mark.parametrize("bio, labelled", [
    ("raised in a Conservative household", True), ("backs fiscally prudent mayors", True), ("a right-leaning uncle", True),
    ("the right of every neighbor to speak", True), ("does not vote or attend rallies", False), ("left the city at 20", False)])
def test_political_labels(bio, labelled):
    assert bool(mix.PARTIES.search(bio) or mix.LABELS.search(bio)) is labelled
