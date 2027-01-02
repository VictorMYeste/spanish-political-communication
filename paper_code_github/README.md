# Political attribution in Spanish social media posts

This code covers persona selection, the core reaction generators, the Ministral response cascade, paired comparisons, and the available RQ1 and RQ3 displays. The study inputs and model weights are separate. Use Python 3.11 or later and run commands from the repository root. Install the analysis dependencies with `python -m pip install -r requirements.txt`. Model serving uses separate vLLM environments.

## Inputs and selection

Place the original persona resources under `data/personas/` or pass the corresponding CLI options. The default input names are `Inglehart-Welzel/responses_personas_with_IW_indicators.json`, `MFQ/merged_cv_mfq.csv`, and `reasoning/personas_cond_bio_infos.csv`.

```bash
python src/select_spanish_personas.py --top-k 50 --output-dir data/persona_selection_k50
```

The selection files are `iw_selected_topk.csv` and `mft_selected_topk.csv`. The item-level MFQ-2 lookup `mft_selected_responses_k50_normalized.json` is a separate input unless all 36 responses are embedded in the selection CSV. The generation input is `data/processed/x_stimuli.csv`. The analysis also needs `data/processed/x_stimuli_qa.csv` with the original actor, exclusion reason, and plausibility flags. Keep the two files separate. Do not include real-author metadata in the evaluation prompt.

## Reaction generation

Use vLLM 0.20.0 for GPT-OSS, Qwen, and Llama and 0.24.0 for Ministral. Supply each OpenAI-compatible endpoint through a repeated `--api-base` argument. The scripts use the model ID exposed by that endpoint. Start with `--dry-run` for the base generators. The full experiment uses the top 50 personas per topic and profile, both frameworks, and the four speaker conditions. Use a fresh output directory for a new experiment.

```bash
python src/generate_spanish_counterfactual_reactions_v1_4_0.py \
  --model Qwen/Qwen3.5-9B --framework iw --api-base "$API_BASE" \
  --personas data/persona_selection_k50/iw_selected_topk.csv \
  --stimuli data/processed/x_stimuli.csv --ignore-keep-for-prompt \
  --generation-profile qwen35_nonthinking --json-mode \
  --bundle-size 10 --max-tokens 4096 --temperature 0 --seed 42 \
  --run-tag prod_fullpersona_k50_alltopics_qwen35_9b_t0_b10_v1_4_0 --dry-run
```

Use the matching selection file for each framework. For MFT, add `--mft-responses data/persona_selection_k50/mft_selected_responses_k50_normalized.json`. Remove `--dry-run` for generation. The following run identifiers define the inputs to both analysis entry points.

| Model ID | Generator | Run tag |
|---|---|---|
| openai/gpt-oss-20b | v1.3.0, economy and immigration | `prod_fullpersona_k50_t0_b10_v1_3_0` |
| openai/gpt-oss-20b | v1.3.0, corruption and household costs | `prod_fullpersona_k50_corruption_household_t0_b10_v1_3_0` |
| Qwen/Qwen3.5-9B | v1.4.0, `qwen35_nonthinking` | `prod_fullpersona_k50_alltopics_qwen35_9b_t0_b10_v1_4_0` |
| meta-llama/Llama-3.1-8B-Instruct | v1.4.0, `llama31_instruct` | `prod_fullpersona_k50_alltopics_llama31_8b_t0_b10_v1_4_0` |
| mistralai/Ministral-3-8B-Instruct-2512 | `ministral_cascade.py` | `prod_fullpersona_k50_alltopics_ministral3_8b_fp8_t0_b10_b5_b1_v1_4_0` |

For GPT-OSS, omit `--generation-profile` and pass `--topic economy_employment immigration_border` or `--topic corruption household_costs`. For Ministral, run `python src/ministral_cascade.py --api-base "$API_BASE"` to process both frameworks. This wrapper uses short identifiers and a JSON schema, with bundles of ten, then five, then one for unresolved cases. 
For Qwen, the default pass uses the original post IDs. In the archived working copy, the short-ID patch was active for the Qwen profile because it had been applied at the recovery stage. This distribution separates the stages. Repeat the same command with `--qwen-short-id-retry` after the initial pass has attempted every row. The option uses temporary IDs for unresolved rows and restores the original IDs after validation. Previously successful answers are retained. The final historical retry recovered 960 responses before post quality filtering.

The Llama follow-up combined valid responses extracted from rejected bundles, an explicit restatement of the stance–agreement constraint, and single-post retries. The local one-off commands for those passes are not included. Exact reproduction of the reported analyses uses the final validated responses, including those recovered rows.

## Model comparisons

Run `python src/wald_model_comparisons.py`. Inputs follow `data/spanish_reactions/<run tag>/<model ID with slash replaced by underscore>/<framework>/<topic>/<speaker>/responses_active.csv`. There are 32 partitions per model. The analysis uses complete quartets common to all four models and writes the coverage, 162 paired comparisons, two omnibus Wald tests, and 216 follow-up contrasts under `data/analysis/rq1_rq3_contrasts/`. Inspect the status fields before interpreting results.

## Figures and tables

Run `figures_and_tables.ipynb` from the repository root. The notebook reads a single saved summary run under `data/analysis/rq1_rq3_v4/` or recomputes estimates from the individual responses. Set `PAPER_SUMMARIES` to a selected summary directory if there are several. Set `PAPER_RECOMPUTE=1` to rebuild from the response partitions. Set `IW_POOL_FILE` if the background coordinates are stored elsewhere. The response-level analysis uses the study's fixed sample sizes for quality checks.

The output directory `data/analysis/paper_outputs/` contains a separate folder for each run. Tables are saved in CSV and LaTeX, and plots in PDF and PNG. Post-level counts and the example depend on the QA data. The example is selected by a checksum of the anonymized text with only letters and numbers retained after case folding. Its LaTeX output contains post text and must stay outside the public release. The IW map needs the background pool and selection. Topic and profile comparisons preserve the study's model, topic, and speaker labels. A change in stance is the named score minus the anonymous score for the same persona and post. The secondary rating labels include endorsement.

The table of stance by actual author and displayed name requires the QA file and all 128 response partitions or the detailed `rq1_actual_by_displayed.csv` files produced in response-level mode. When only older summaries are present the notebook exports the supported own-name estimates and omits the full table. Generating only the available cells avoids reconstructing other leaders’ scores from pooled data.

The scope of this distribution is persona selection, generation, RQ1, RQ3, and their supporting displays. The CIS comparison, ideological-group analyses, and upstream corpus construction are separate components. Table captions and final layout may differ from the manuscript. Keep generated records, raw data, credentials, and executed notebook outputs outside version control.
