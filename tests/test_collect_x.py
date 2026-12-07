import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


collect = load_module("collect_x", ROOT / "src" / "collect_x.py")


def utc(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class FakeResponse:
    def __init__(self, status_code, payload, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        return self._payload


class FakeSession:
    """Returns queued responses and records the parameters of each request."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params or {})})
        return self.responses.pop(0)


def make_client(tmp_path, responses, monkeypatch):
    monkeypatch.setattr(collect.time, "sleep", lambda seconds: None)
    client = collect.Client("token", tmp_path / "manifest.jsonl")
    client.session = FakeSession(responses)
    return client


def test_month_slices_covers_partial_months():
    slices = collect.month_slices(utc("2022-04-10T00:00:00"), utc("2022-06-15T00:00:00"))
    assert [label for label, _, _ in slices] == ["2022-04", "2022-05", "2022-06"]
    assert slices[0][1] == utc("2022-04-10T00:00:00")
    assert slices[0][2] == utc("2022-05-01T00:00:00")
    assert slices[-1][2] == utc("2022-06-15T00:00:00")


def test_month_slices_crosses_year_end():
    slices = collect.month_slices(utc("2022-12-01T00:00:00"), utc("2023-02-01T00:00:00"))
    assert [label for label, _, _ in slices] == ["2022-12", "2023-01"]


def test_query_and_timestamp_formats():
    assert collect.build_query("from:{x_user_id} -is:retweet", "123") == "from:123 -is:retweet"
    assert collect.api_timestamp(utc("2023-08-17T05:06:07")) == "2023-08-17T05:06:07Z"
    assert collect.parse_day("2023-08-17") == utc("2023-08-17T00:00:00")


def test_manifest_round_trip(tmp_path):
    path = tmp_path / "manifest.jsonl"
    collect.append_manifest(path, {"type": "request", "actor_id": "a", "month": "2024-01"})
    collect.append_manifest(path, {"type": "month_complete", "actor_id": "a", "month": "2024-01"})
    collect.append_manifest(path, {"type": "month_complete", "actor_id": "b", "month": "2024-02"})
    completed = collect.load_manifest(path)
    assert set(completed) == {("a", "2024-01"), ("b", "2024-02")}
    assert collect.load_manifest(tmp_path / "missing.jsonl") == {}


def complete(month, start, end):
    return {"type": "month_complete", "actor_id": "a", "month": month, "start_time": start, "end_time": end}


def test_manifest_keeps_every_part_of_a_month(tmp_path):
    path = tmp_path / "manifest.jsonl"
    collect.append_manifest(path, complete("2026-10", "2026-10-01T00:00:00Z", "2026-10-02T10:38:57Z"))
    collect.append_manifest(path, complete("2026-10", "2026-10-02T10:38:57Z", "2026-11-01T00:00:00Z"))
    assert len(collect.load_manifest(path)[("a", "2026-10")]) == 2


def test_covered_until_follows_contiguous_parts():
    whole = [complete("2026-09", "2026-09-01T00:00:00Z", "2026-10-01T00:00:00Z")]
    assert collect.covered_until(whole, utc("2026-09-01T00:00:00")) == utc("2026-10-01T00:00:00")
    partial = [complete("2026-10", "2026-10-01T00:00:00Z", "2026-10-02T10:38:57Z")]
    assert collect.covered_until(partial, utc("2026-10-01T00:00:00")) == utc("2026-10-02T10:38:57")
    # A later --start inside the covered stretch is covered as far as it goes.
    assert collect.covered_until(partial, utc("2026-10-02T00:00:00")) == utc("2026-10-02T10:38:57")
    parts = partial + [complete("2026-10", "2026-10-02T10:38:57Z", "2026-11-01T00:00:00Z")]
    assert collect.covered_until(parts, utc("2026-10-01T00:00:00")) == utc("2026-11-01T00:00:00")
    # A gap stops the reach; a start outside the covered stretch is not covered.
    gap = partial + [complete("2026-10", "2026-10-15T00:00:00Z", "2026-11-01T00:00:00Z")]
    assert collect.covered_until(gap, utc("2026-10-01T00:00:00")) == utc("2026-10-02T10:38:57")
    assert collect.covered_until(partial, utc("2026-10-20T00:00:00")) is None
    assert collect.covered_until([], utc("2026-10-01T00:00:00")) is None


def test_slice_file_name_keeps_earlier_pages():
    assert collect.slice_file_name("2026-11", utc("2026-11-01T00:00:00"), resumed=False) == "2026-11.jsonl"
    assert (
        collect.slice_file_name("2026-10", utc("2026-10-02T10:38:57"), resumed=True)
        == "2026-10_from-20261002T103857Z.jsonl"
    )


def test_partial_month_is_resumed_without_touching_earlier_pages(tmp_path, monkeypatch):
    """A month an earlier run ended inside is collected from where that run stopped."""
    raw_dir = tmp_path / "raw"
    earlier = raw_dir / "a" / "2026-10.jsonl"
    earlier.parent.mkdir(parents=True)
    earlier.write_text('{"data": [{"id": "1"}]}\n', encoding="utf-8")
    collect.append_manifest(
        raw_dir / "manifest.jsonl",
        {**complete("2026-10", "2026-10-01T00:00:00Z", "2026-10-02T10:38:57Z"), "file": "a/2026-10.jsonl"},
    )
    (tmp_path / "accounts.json").write_text(json.dumps([{"actor_id": "a", "x_handle": "h", "x_user_id": "123"}]), encoding="utf-8")
    (tmp_path / "config.json").write_text(
        json.dumps({"collection_start": "2022-04-01", "query_template": "from:{x_user_id} -is:retweet", "tweet_fields": []}),
        encoding="utf-8",
    )
    (tmp_path / ".env").write_text("X_BEARER_TOKEN=token\n", encoding="utf-8")
    session = FakeSession([
        FakeResponse(200, {"meta": {"total_tweet_count": 1}}),
        FakeResponse(200, {"meta": {"total_tweet_count": 0}}),
        FakeResponse(200, {"data": [{"id": "2"}], "meta": {}}),
        FakeResponse(200, {"meta": {}}),
    ])
    monkeypatch.setattr(collect.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(collect.requests, "Session", lambda: session)
    monkeypatch.setattr(sys, "argv", [
        "collect_x.py", "--yes", "--accounts", str(tmp_path / "accounts.json"),
        "--config", str(tmp_path / "config.json"), "--env-file", str(tmp_path / ".env"),
        "--raw-dir", str(raw_dir), "--start", "2026-10-01", "--end", "2026-11-15",
    ])
    assert collect.main() == 0
    assert session.calls[0]["params"]["start_time"] == "2026-10-02T10:38:57Z"
    assert session.calls[0]["params"]["end_time"] == "2026-11-01T00:00:00Z"
    assert session.calls[1]["params"]["start_time"] == "2026-11-01T00:00:00Z"
    assert earlier.read_text(encoding="utf-8") == '{"data": [{"id": "1"}]}\n'
    assert (raw_dir / "a" / "2026-10_from-20261002T103857Z.jsonl").exists()
    assert (raw_dir / "a" / "2026-11.jsonl").exists()
    # Both parts of October are now recorded and cover the whole month.
    records = collect.load_manifest(raw_dir / "manifest.jsonl")[("a", "2026-10")]
    assert collect.covered_until(records, utc("2026-10-01T00:00:00")) == utc("2026-11-01T00:00:00")


def test_manifest_survives_unicode_line_separators(tmp_path):
    """U+2028 in a logged value must not be treated as a line break."""
    path = tmp_path / "manifest.jsonl"
    collect.append_manifest(path, {"type": "request", "note": "a b"})
    collect.append_manifest(path, {"type": "month_complete", "actor_id": "a", "month": "2024-01"})
    assert set(collect.load_manifest(path)) == {("a", "2024-01")}


def test_count_month_adds_up_pages(tmp_path, monkeypatch):
    responses = [
        FakeResponse(200, {"meta": {"total_tweet_count": 40, "next_token": "t1"}}),
        FakeResponse(200, {"meta": {"total_tweet_count": 2}}),
    ]
    client = make_client(tmp_path, responses, monkeypatch)
    total = collect.count_month(
        client, "from:1 -is:retweet", utc("2024-01-01T00:00:00"), utc("2024-02-01T00:00:00"), {}
    )
    assert total == 42
    assert client.session.calls[1]["params"]["next_token"] == "t1"
    assert client.session.calls[0]["params"]["granularity"] == "day"


def test_collect_month_writes_pages_and_follows_tokens(tmp_path, monkeypatch):
    responses = [
        FakeResponse(200, {"data": [{"id": "1"}, {"id": "2"}], "includes": {"tweets": [{"id": "9"}]}, "meta": {"next_token": "t1"}}),
        FakeResponse(200, {"data": [{"id": "3"}], "meta": {}}),
    ]
    client = make_client(tmp_path, responses, monkeypatch)
    out_file = tmp_path / "raw" / "2024-01.jsonl"
    settings = {"max_results": 500, "tweet_fields": ["created_at", "lang"], "expand_referenced_posts": True}
    posts, referenced, pages = collect.collect_month(
        client, "from:1 -is:retweet", utc("2024-01-01T00:00:00"), utc("2024-02-01T00:00:00"), settings, out_file, {}
    )
    assert (posts, referenced, pages) == (3, 1, 2)
    lines = out_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["data"][0]["id"] == "1"
    first = client.session.calls[0]["params"]
    assert first["tweet.fields"] == "created_at,lang"
    assert first["expansions"] == "referenced_tweets.id,author_id"
    assert first["max_results"] == "500"


def test_collect_month_stops_when_a_page_adds_nothing(tmp_path, monkeypatch):
    """The API sends a next_token on the last page; following it only repeats a post."""
    responses = [
        FakeResponse(200, {"data": [{"id": "1"}, {"id": "2"}], "meta": {"next_token": "t1"}}),
        FakeResponse(200, {"data": [{"id": "2"}], "meta": {"next_token": "t2"}}),
        FakeResponse(200, {"data": [{"id": "3"}], "meta": {}}),
    ]
    client = make_client(tmp_path, responses, monkeypatch)
    posts, _, pages = collect.collect_month(
        client, "q", utc("2024-01-01T00:00:00"), utc("2024-02-01T00:00:00"),
        {"tweet_fields": []}, tmp_path / "raw" / "2024-01.jsonl", {},
    )
    assert (posts, pages) == (2, 2)
    assert len(client.session.responses) == 1  # the third request was never sent


def test_collect_month_rewrites_file_when_run_again(tmp_path, monkeypatch):
    out_file = tmp_path / "raw" / "2024-01.jsonl"
    out_file.parent.mkdir(parents=True)
    out_file.write_text("stale\n", encoding="utf-8")
    client = make_client(tmp_path, [FakeResponse(200, {"data": [{"id": "1"}], "meta": {}})], monkeypatch)
    collect.collect_month(
        client, "q", utc("2024-01-01T00:00:00"), utc("2024-02-01T00:00:00"), {"tweet_fields": []}, out_file, {}
    )
    assert "stale" not in out_file.read_text(encoding="utf-8")


def test_cost_counts_posts_referenced_posts_and_counts_requests(tmp_path, monkeypatch):
    responses = [
        FakeResponse(200, {"meta": {"total_tweet_count": 10}}),
        FakeResponse(200, {"data": [{"id": "1"}, {"id": "2"}], "includes": {"tweets": [{"id": "9"}]}}),
    ]
    client = make_client(tmp_path, responses, monkeypatch)
    client.get("/tweets/counts/all", {}, {})
    client.get("/tweets/search/all", {}, {})
    assert client.counts_requests == 1
    assert client.posts_read == 3
    assert client.cost() == pytest.approx(0.010 + 3 * 0.005)
    assert client.over_budget() is False


def test_collect_month_stops_when_over_budget(tmp_path, monkeypatch):
    responses = [
        FakeResponse(200, {"data": [{"id": "1"}, {"id": "2"}], "meta": {"next_token": "t1"}}),
        FakeResponse(200, {"data": [{"id": "3"}], "meta": {"next_token": "t2"}}),
    ]
    client = make_client(tmp_path, responses, monkeypatch)
    client.max_cost = 0.011  # covers two posts, not three
    out_file = tmp_path / "raw" / "2024-01.jsonl"
    with pytest.raises(collect.BudgetExceeded):
        collect.collect_month(
            client, "q", utc("2024-01-01T00:00:00"), utc("2024-02-01T00:00:00"), {"tweet_fields": []}, out_file, {}
        )
    # Pages already paid for are kept, so the data is not lost.
    assert len(out_file.read_text(encoding="utf-8").strip().splitlines()) == 2


def test_access_errors_stop_the_run(tmp_path, monkeypatch):
    payload = {"title": "Client Forbidden", "reason": "client-not-enrolled"}
    client = make_client(tmp_path, [FakeResponse(403, payload)], monkeypatch)
    with pytest.raises(collect.AccessError) as error:
        client.get("/tweets/search/all", {}, {})
    assert "not-enrolled" in str(error.value)


def test_rate_limit_is_retried(tmp_path, monkeypatch):
    responses = [
        FakeResponse(429, {"title": "Too Many Requests"}, {"x-rate-limit-reset": "1"}),
        FakeResponse(200, {"data": []}),
    ]
    client = make_client(tmp_path, responses, monkeypatch)
    assert client.get("/tweets/search/all", {}, {}) == {"data": []}
    assert client.requests_made == 2


def test_server_errors_are_retried_then_raise(tmp_path, monkeypatch):
    responses = [FakeResponse(500, {"title": "Internal Error"}) for _ in range(collect.MAX_RETRIES)]
    client = make_client(tmp_path, responses, monkeypatch)
    with pytest.raises(RuntimeError):
        client.get("/tweets/search/all", {}, {})


def test_requests_are_logged_in_the_manifest(tmp_path, monkeypatch):
    client = make_client(tmp_path, [FakeResponse(200, {"data": [{"id": "1"}]})], monkeypatch)
    client.get("/tweets/search/all", {}, {"actor_id": "pedro_sanchez", "month": "2024-01"})
    record = json.loads((tmp_path / "manifest.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert record["type"] == "request"
    assert record["actor_id"] == "pedro_sanchez"
    assert record["status"] == 200
    assert record["results"] == 1
