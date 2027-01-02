from collections import defaultdict
import sys

import generate_spanish_counterfactual_reactions_v1_4_0 as r

import argparse
MODEL = "mistralai/Ministral-3-8B-Instruct-2512"
PROFILE = "ministral_json_schema_short_ids_cascade_v1"
STAGES = ((10, 4096), (5, 4096), (1, 1024))
base_tasks = r.build_pending_tasks
base_records = r.task_to_records
base_config = r.ensure_experiment_config

def fixed_tasks(*, existing, **kwargs):
    planned, keys, _ = base_tasks(existing={}, **kwargs)
    pending = []
    for task in planned:
        original = task["stimuli"]
        remaining, previous = [], {}
        for stimulus in original:
            key = r.response_key_for(kwargs["model"], task["persona"], stimulus,
                                     task["speaker_condition"])
            prior = existing.get(key)
            if not r.is_successful_record(prior):
                remaining.append(stimulus)
                if prior:
                    previous[stimulus["tweet_id"]] = prior
        if remaining:
            pending.append(dict(task, stimuli=remaining, primary_stimuli=original,
                                previous_by_tweet=previous))
    return pending, keys, len(keys) - sum(len(task["stimuli"]) for task in pending)

def config(path, payload):
    base_config(path, dict(payload, ministral_protocol={
        "profile": PROFILE, "max_model_len": 16384, "response_format": "json_schema",
        "short_tweet_ids": True,
        "stages": [{"bundle_size": size, "max_tokens": cap} for size, cap in STAGES],
    }))

def defer(pool, **settings):
    return {"pool": pool, "settings": settings, "responses": None}

def make_format(local):
    fields = {
        "tweet_id": {"type": "string", "enum": [item["tweet_id"] for item in local]},
        "stance": {"type": "string", "enum": sorted(r.ALLOWED_STANCES)},
        **{key: {"type": "integer", "enum": [1, 2, 3, 4, 5]} for key in r.RATING_FIELDS},
        "emotional_reaction": {"type": "string", "minLength": 1},
        "brief_reason": {"type": "string", "minLength": 1},
    }
    return {
        "type": "json_schema",
        "json_schema": {"name": "spanish_reactions", "schema": {
            "type": "object",
            "properties": {"responses": {
                "type": "array", "minItems": len(local), "maxItems": len(local),
                "items": {"type": "object", "properties": fields,
                          "required": r.REQUIRED_RESPONSE_FIELDS, "additionalProperties": False},
            }},
            "required": ["responses"],
            "additionalProperties": False,
        }},
    }

def one_call(pool, settings, persona, condition, group, size, limit):
    originals = [item["tweet_id"] for item in group]
    local = [dict(item, tweet_id=f"T{i:02d}") for i, item in enumerate(group, 1)]
    detail = {
        "stage": f"B{size}", "bundle_size": len(group), "max_tokens": limit,
        "tweet_ids": originals, "response_format_type": "json_schema",
        "finish_reason": None, "api_base": None, "parse_error": None,
    }
    raw = ""
    responses = []
    try:
        with pool.acquire() as (client, api_base):
            detail["api_base"] = api_base
            result = client.chat.completions.create(
                model=settings["model"], temperature=settings["temperature"],
                seed=settings["seed"], max_tokens=limit, response_format=make_format(local),
                messages=[
                    {"role": "system", "content": settings["system_prompt"]},
                    {"role": "user", "content": r.build_prompt(persona, local, condition)},
                ],
            )
        choice = result.choices[0]
        raw = choice.message.content or ""
        detail["finish_reason"] = choice.finish_reason
        if result.usage is not None:
            detail.update(prompt_tokens=result.usage.prompt_tokens,
                          completion_tokens=result.usage.completion_tokens)
        parsed, error = r.extract_json_object(raw)
        if error is None:
            validated, error = r.validate_model_output(parsed, local)
            if error is None:
                responses = [dict(item, tweet_id=original)
                             for original, item in zip(originals, validated)]
        detail["parse_error"] = error
    except Exception as error:
        detail["parse_error"] = f"api_error: {type(error).__name__}: {str(error)[:350]}"
    if detail["parse_error"]:
        detail["error_type"] = (
            "output_length" if detail["finish_reason"] == "length"
            else detail["parse_error"].split(":", 1)[0].split("_for_", 1)[0]
        )
        detail["output_end"] = raw[-350:]
    return responses, detail, raw

def cascade_records(*, task, model, generation, save_prompt, prompt):
    pool, settings = generation["pool"], generation["settings"]
    wanted = {item["tweet_id"] for item in task["stimuli"]}
    persona, condition = task["persona"], task["speaker_condition"]
    answers, attempts, trace = {}, [], defaultdict(list)
    primary_raw = ""

    def visit(group, stage):
        nonlocal primary_raw
        targets = {item["tweet_id"] for item in group} & wanted
        if not targets:
            return
        size, limit = STAGES[stage]
        results, attempt, raw = one_call(pool, settings, persona, condition, group, size, limit)
        attempts.append(attempt)
        for tweet_id in targets:
            trace[tweet_id].append(attempt)
        if stage == 0:
            primary_raw = raw
        if results:
            answers.update({item["tweet_id"]: item for item in results if item["tweet_id"] in targets})
        elif stage + 1 < len(STAGES):
            for chunk in r.chunks(group, STAGES[stage + 1][0]):
                visit(chunk, stage + 1)

    visit(task["primary_stimuli"], 0)
    unresolved = wanted - answers.keys()
    raw_record, records = base_records(
        task=task, model=model, save_prompt=save_prompt, prompt=prompt,
        generation={
            "responses": list(answers.values()), "raw_text": primary_raw,
            "parse_error": "unresolved_after_b1" if unresolved else None,
            "attempt_count": len(attempts), "generation_profile": PROFILE,
            "temperature": settings["temperature"], "seed": settings["seed"],
            "json_mode": True, "max_tokens": STAGES[0][1],
        },
    )
    raw_record.update(cascade_attempts=attempts,
                      primary_tweet_ids=[s["tweet_id"] for s in task["primary_stimuli"]])
    for row in records:
        tweet_id = row["tweet_id"]
        history = trace[tweet_id]
        first, final = history[0], history[-1]
        previous = task["previous_by_tweet"].get(tweet_id, {})
        original_error = previous.get("recovery_original_error") or first["parse_error"]
        original_type = previous.get("recovery_original_error_type") or first.get("error_type")
        stage = final["stage"]
        method = None
        if tweet_id in answers:
            if stage != "B10":
                method = f"{stage.lower()}_json_schema_short_ids_v1"
            elif previous:
                method = "b10_rerun_json_schema_short_ids_v1"
        row.update(
            generation_stage=stage, bundle_size=final["bundle_size"],
            max_tokens=final["max_tokens"], response_format_type="json_schema",
            finish_reason=final["finish_reason"], parse_error=final["parse_error"],
            attempt_count=len(history),
            attempt_errors=[a["parse_error"] for a in history if a["parse_error"]],
            api_bases_used=[a["api_base"] for a in history if a["api_base"]],
            recovery_method=method, recovery_original_error=original_error,
            recovery_original_error_type=original_type,
        )
    return raw_record, records

class StopPendingExecutor(r.ThreadPoolExecutor):
    def __exit__(self, kind, value, traceback):
        self.shutdown(wait=True, cancel_futures=kind is not None)
        return False

def main():
    r.build_pending_tasks = fixed_tasks
    r.ensure_experiment_config = config
    r.generate_bundle = defer
    r.task_to_records = cascade_records
    r.ThreadPoolExecutor = StopPendingExecutor

    parser = argparse.ArgumentParser()
    parser.add_argument("--api-base", action="append", required=True)
    parser.add_argument("--run-tag", default="prod_fullpersona_k50_alltopics_ministral3_8b_fp8_t0_b10_b5_b1_v1_4_0")
    args = parser.parse_args()
    TAG = args.run_tag
    api_args = [a for base in args.api_base for a in ("--api-base",base)]
    exit_code = 0
    for framework in ("iw", "mft"):
        sys.argv = [
            "generate_spanish_counterfactual_reactions_v1_4_0.py",
            "--framework", framework, "--model", MODEL, "--generation-profile", "default",
            "--personas", f"data/persona_selection_k50/{framework}_selected_topk.csv",
            "--stimuli", "data/processed/x_stimuli.csv", "--ignore-keep-for-prompt",
            "--run-tag", TAG, "--bundle-size", "10", "--max-tokens", "4096",
            "--temperature", "0.0", "--seed", "42", "--json-mode",
            "--concurrency", "8", "--save-every", "25", "--timeout", "360",
            "--max-attempts", "1", "--http-max-retries", "0",
            *api_args,
        ]
        if framework == "mft":
            sys.argv += ["--mft-responses",
                         "data/persona_selection_k50/mft_selected_responses_k50_normalized.json"]
        print(f"Starting {framework} | B10/4096 -> B5/4096 -> B1/1024 | {TAG}")
        try:
            r.main()
        except SystemExit as error:
            if error.code != 2:
                raise
            exit_code = 2
    raise SystemExit(exit_code)

if __name__ == "__main__":
    main()
