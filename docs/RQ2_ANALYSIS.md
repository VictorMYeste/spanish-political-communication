# RQ2 analysis: ideological congruence

> Does the speaker-attribution effect depend on the persona's elicited ideological self-placement? In particular, do personas respond more positively when the attributed speaker is ideologically closer to them?

Code: `src/analyze_ideological_congruence.py`. Inputs: the reactions (`data/spanish_reactions`), the elicited placements ([PERSONA_IDEOLOGY.md](PERSONA_IDEOLOGY.md)) and `keep_for_prompt` from `data/processed/x_stimuli.csv`.

## What it estimates

The RQ1 effect, split by persona group:

* **Effect.** For each persona and post, the response with a leader's name minus the response to the anonymous version. Stance is coded −1 (reject), 0 (neutral), +1 (support); agreement, legitimacy, offensiveness and endorsement keep their 1–5 scale. Only pairs observed in all four conditions are used, as in RQ1.
* **Posts.** The 8 run posts that failed the stimulus checks (`keep_for_prompt` false) are dropped, leaving the 1,075 stimuli.
* **Groups.** Left 1–4, centre 5–6, right 7–10 on the elicited CIS scale (`GROUPS` in `src/elicit_persona_ideology.py`), the same cut-offs that RQ4 applies to CIS respondents. A persona is grouped only if its placement was asked with the same persona text that judged the posts (`persona_sha256`).
* **Confidence intervals.** 95%, two-way cluster-robust by message and persona (Cameron, Gelbach and Miller, 2011), as in RQ1. With every post kept, the script reproduces the RQ1 intervals exactly.

## Congruence

The leaders are ordered left to right as the persona model places them in RQ0: Sánchez (3), Feijóo (8), Abascal (9). For each pair of leaders A and B, with A to the left of B:

* **Within a group:** effect of A minus effect of B. Positive means the group penalises A less than B.
* **Left minus right:** (A minus B among left personas) minus (A minus B among right personas). This is the congruence test. It is positive under congruence for stance, agreement, legitimacy and endorsement, and negative for offensiveness, where higher means more offensive.

Every estimate is given for both frameworks together and for IW and MFT separately, over all topics and for each topic (RQ3 × RQ2). The effect by placement 1–10, over all topics, is for the figure drawn by `python src/plot_by_placement.py`, next to the CIS ratings by placement of RQ4 (`--no-cis` draws the persona panel alone).

## Running it

```bash
python src/analyze_ideological_congruence.py
```

It takes about 20 seconds. `--model` selects another persona model's reactions and placements (December), and `--frame generic` the placements asked without the Spanish anchor.

| Output, in `data/rq2_ideological_congruence/<model>/` | Content |
| --- | --- |
| `rq2_group_effects_<frame>.csv` | Effect by group (and `all`, the RQ1 estimate) × leader, with CI and the number of pairs, personas and posts |
| `rq2_contrasts_<frame>.csv` | `within_group` and `left_minus_right` contrasts, with CI |
| `rq2_by_placement_<frame>.csv` | Effect by placement 1–10 × leader |
| `rq2_summary_<frame>.json` | Settings, dropped posts, pair counts, personas per group, personas left out |

## Answers generated in different ways

An answer that failed validation was asked again, and not always in the same way. Qwen and Llama had a few answers re-asked with a modified prompt (`recovery_method`). Ministral's bundles of ten posts were split into bundles of five and then into single posts when the output failed, nearly always for its length (`generation_stage`). An effect subtracts two answers, so a difference in how they were generated could add to it.

```bash
python src/check_generation_mode.py --model mistralai/Ministral-3-8B-Instruct-2512   # under a minute
```

It repeats the RQ1, RQ2 and RQ3 stance analyses on the persona–post pairs whose four answers were generated in the same way (`same_mode`) and on those whose four answers come from the first way (`first_mode`), and writes to `data/generation_mode/<model>/`: `mode_group_effects_<frame>.csv`, `mode_contrasts_<frame>.csv`, `mode_topic_effects_<frame>.csv` (RQ1 and RQ3: mean effect of each name by framework and topic), `mode_shifts_<frame>.csv` (mean effect by the modes of the two answers subtracted) and `mode_summary_<frame>.json` (answers by mode, their share in each condition, and the share of first-mode bundles that mix posts by different leaders). These subsets are not random samples: which pairs share a mode depends on the persona, the posts and the answers.

## Mix of posts and personas

The posts are not balanced: Sánchez wrote almost half of the stimuli, some names are implausible on some posts ([STIMULI.md](STIMULI.md)), the high and low profiles are extremes of the value space, and some biographies have a party or a political label. This script repeats the stance analyses with those differences removed:

```bash
python src/check_post_mix.py --model openai/gpt-oss-20b   # under a minute
```

The author and the implausible names of each post come from `data/processed/x_stimuli_qa.csv`, and the profile levels from `release/personas.csv`. The biographies come from the persona selection (`data/persona_selection_k50/`), which is not in the repository; without it, `unlabelled_personas` is left out and the rest runs. The search for labels is broad on purpose (`PARTIES` and `LABELS` in the script): it leaves out 320 of the 791 personas, many of whose biographies say nothing about left and right. Confidence intervals are the same as above.

| Output, in `data/post_mix/<model>/` | Content |
| --- | --- |
| `mix_author_effects_<frame>.csv` | Effect of each name by real author, and with the three authors weighted equally (`equal_weights`) |
| `mix_topic_effects_<frame>.csv` | Effect of each name by topic, on every post (`all`) and without the implausible attributions (`without_implausible`); `other_topics` pools every topic but corruption |
| `mix_group_effects_<frame>.csv`, `mix_contrasts_<frame>.csv` | The RQ2 tables on every pair (`all`), on the posts plausible under every name (`plausible_posts`) on the mid profiles (`mid_profiles`) and without the personas whose biography has a political label (`unlabelled_personas`). The order of the leaders within each group is the one compared with the CIS in RQ4 |
| `mix_levels_<frame>.csv` | Mean stance without a name, by real author and by ideological group |
| `mix_summary_<frame>.json` | Number of pairs and posts in each subset, and of personas with a political label |
