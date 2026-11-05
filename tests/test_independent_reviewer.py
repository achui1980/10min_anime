"""Independent provider routing at real generation/publication boundaries; offline only."""

import asyncio
import hashlib
import json

import pytest
from pydantic import ValidationError

from tenmin import config_slices, pipeline
from tenmin.config import EpisodeConfig, LLMConfig, ProjectConfig
from tenmin.script.factual_models import BeatPatch, ReviewResponse
from tenmin.script.llm import LLMError, LLMUsage
from tenmin.script.single import generate_script
from tests.fakes import FakeProvider
from tests.test_pipeline_factual_review import add_materials, draft, issue, read_json


@pytest.fixture
def project(tmp_path):
    cfg = ProjectConfig(slug="test", show="测试", target_seconds=90,
                        episodes=[EpisodeConfig(number=1, srt="E01.srt")])
    cfg.llm.budget_rewrite_rounds = 0
    cfg.bind_root(tmp_path)
    add_materials(cfg, 1)
    return cfg


def configure(cfg, **overrides):
    cfg.llm = LLMConfig.model_validate({
        **cfg.llm.model_dump(), "factual_reviewer": {**overrides},
    })


class MeteredProvider(FakeProvider):
    def __init__(self, responses, tokens):
        super().__init__(responses)
        self.tokens = tokens

    async def complete(self, system, user, schema=None):
        self.last_usage = LLMUsage(prompt_tokens=self.tokens, completion_tokens=7,
                                   cached_tokens=2, requests=1)
        if self.responses and isinstance(self.responses[0], BaseException):
            raise self.responses.pop(0)
        return await super().complete(system, user, schema)


def test_reviewer_defaults_are_nonrecursive_and_absence_preserves_slice_bytes(tmp_path):
    cfg = ProjectConfig(slug="test", show="测试")
    payload = config_slices.slice_payload(cfg, "script", None)
    assert hashlib.sha256(payload.encode()).hexdigest() == (
        "b7d2eadd7af3a154f59f9188d6361ddb6ac2163285b66cc57405fc9b2f192257"
    )
    configure(cfg)
    reviewer = cfg.llm.factual_reviewer
    assert (reviewer.provider, reviewer.model) == ("gemini", "gemini-flash-latest")
    assert reviewer.api_type == "chat_completions"
    assert "factual_reviewer" not in type(reviewer).model_fields
    with pytest.raises(ValidationError):
        configure(cfg, factual_reviewer={})


def test_responses_api_type_is_limited_to_openai_compatible_reviewer():
    from tenmin.config import ReviewerConfig

    reviewer = ReviewerConfig(
        provider="openai_compatible", model="gpt-6-luna",
        base_url="http://localhost:4141/v1", api_type="responses",
    )
    assert reviewer.api_type == "responses"
    with pytest.raises(ValidationError):
        ReviewerConfig(provider="gemini", api_type="responses")
    with pytest.raises(ValidationError):
        LLMConfig(provider="minimax", api_type="responses")


def test_reviewer_provider_factory_selects_responses_without_changing_generation_factory():
    from tenmin.config import ReviewerConfig, Settings
    from tenmin.script.llm import (
        MiniMaxProvider,
        OpenAIResponsesProvider,
        build_provider,
        build_reviewer_provider,
    )

    reviewer_cfg = ReviewerConfig(
        provider="openai_compatible", model="gpt-6-luna",
        base_url="http://localhost:4141/v1", api_type="responses",
    )
    settings = Settings(_env_file=None, openai_compatible_api_key="placeholder")
    reviewer = build_reviewer_provider(reviewer_cfg, settings)
    assert isinstance(reviewer, OpenAIResponsesProvider)
    generation = build_provider(
        LLMConfig(), Settings(_env_file=None, minimax_api_key="placeholder")
    )
    assert isinstance(generation, MiniMaxProvider)


def test_reviewer_changes_only_script_identity_and_freshness(project):
    ep = project.episodes[0]
    old = {s: config_slices.slice_payload(project, s, ep) for s in pipeline.STAGES}
    configure(project)
    for stage in pipeline.STAGES:
        new = config_slices.slice_payload(project, stage, ep)
        assert (new != old[stage]) == (stage == "script")
    path = project.root / "slice.json"
    config_slices.write_slice(path, old["script"])
    import os
    os.utime(path, ns=(10**18, 10**18))
    config_slices.write_slice(path, old["script"])
    assert path.stat().st_mtime_ns == 10**18
    config_slices.write_slice(path, config_slices.slice_payload(project, "script", ep))
    assert path.stat().st_mtime_ns > 10**18


@pytest.mark.asyncio
@pytest.mark.parametrize("later_failure", [False, "repair", "recheck"])
async def test_all_reviews_use_reviewer_repairs_use_generator_best_draft_survives(
    project, later_failure,
):
    configure(project)
    project.llm.factual_repair_rounds = 2
    first = draft()
    one = first.beats[0].model_copy(deep=True)
    one.narration = "首轮已确认修复" * 15
    two = first.beats[1].model_copy(deep=True)
    two.narration = "第二轮修复" * 15
    generation = MeteredProvider([
        first, BeatPatch(beats=[one]),
        LLMError("offline repair failure") if later_failure == "repair"
        else BeatPatch(beats=[two]),
    ], 101)
    remaining = {**issue(), "beat_id": "B2"}
    reviewer = MeteredProvider([
        ReviewResponse(issues=[issue(), remaining]), ReviewResponse(issues=[remaining]),
        LLMError("offline failure") if later_failure == "recheck" else ReviewResponse(issues=[]),
    ], 202)
    script, warnings = await pipeline.run_script(project, generation, 1, reviewer=reviewer)
    paths = pipeline.Paths(project.root)
    report = read_json(paths.script_review(1))
    history = read_json(paths.script_review_drafts(1))
    assert script.beats[0].narration == one.narration
    expected_second = first.beats[1].narration if later_failure else two.narration
    assert script.beats[1].narration == expected_second
    assert report["status"] == ("review_failed" if later_failure else "clean")
    assert report["accepted_rounds"] == (1 if later_failure else 2)
    assert bool(warnings and any("审稿未完成" in w for w in warnings)) == bool(later_failure)
    for payload in (report, history):
        assert payload["schema_version"] == 3
        assert (payload["provider"], payload["model"]) == ("minimax", "MiniMax-M3")
        assert (payload["reviewer_provider"], payload["reviewer_model"]) == (
            "gemini", "gemini-flash-latest",
        )
    assert pipeline._load_matching_script_review(paths, 1) == report
    calls = read_json(paths.script_usage(1))["calls"]
    expected_calls = [
        ("draft", "minimax", "MiniMax-M3", 101, True),
        ("factual_review", "gemini", "gemini-flash-latest", 202, True),
        ("factual_repair", "minimax", "MiniMax-M3", 101, True),
        ("factual_recheck", "gemini", "gemini-flash-latest", 202, True),
        ("factual_repair", "minimax", "MiniMax-M3", 101, later_failure != "repair"),
    ]
    if later_failure != "repair":
        expected_calls.append(("factual_recheck", "gemini", "gemini-flash-latest",
                               202, not later_failure))
    assert [(c["round"], c["provider"], c["model"], c["prompt_tokens"], c["ok"])
            for c in calls] == expected_calls
    assert len(generation.responses) == 0
    assert all(c["schema"] is ReviewResponse for c in reviewer.calls)
    assert "复核" in reviewer.calls[1]["user"] and "B5" in reviewer.calls[1]["user"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [LLMError("offline"), RuntimeError("unknown"),
                                    OSError("io"), asyncio.CancelledError()])
async def test_initial_reviewer_failure_is_not_clean_and_unknowns_propagate(project, error):
    configure(project)
    generation = MeteredProvider([draft()], 101)
    reviewer = MeteredProvider([error], 202)
    if isinstance(error, LLMError):
        script, warnings = await pipeline.run_script(project, generation, 1, reviewer=reviewer)
        report = read_json(pipeline.Paths(project.root).script_review(1))
        assert report["status"] == "review_failed" and not report["repair_attempted"]
        assert script.beats[0].narration == draft().beats[0].narration
        assert any("继续交付" in w for w in warnings)
    else:
        with pytest.raises(type(error)):
            await pipeline.run_script(project, generation, 1, reviewer=reviewer)
        assert not pipeline.Paths(project.root).script(1).exists()


@pytest.mark.asyncio
async def test_generator_requires_configured_reviewer_before_any_generation(project):
    configure(project)
    generation = FakeProvider([draft()])
    track = pipeline._load_tracks(project)[0]
    signals = pipeline._load_reports(project)[0]
    with pytest.raises(ValueError, match="reviewer"):
        await generate_script(project, track, signals, generation)
    assert generation.calls == []


@pytest.mark.asyncio
async def test_builds_native_gemini_only_for_actual_script_review(project, monkeypatch):
    from tenmin import config
    from tenmin.script import llm

    configure(project)
    # Real factory receives Settings; replace only credential loading and native request IO.
    config_settings = config.Settings(_env_file=None, gemini_api_key="offline-test-key")
    monkeypatch.setattr(config, "Settings", lambda: config_settings)
    models = []
    clients = []

    async def offline_complete(self, system, user, schema=None):
        models.append(self.model)
        clients.append(self._httpx_client)
        return ReviewResponse(issues=[])

    monkeypatch.setattr(llm.GeminiProvider, "complete", offline_complete)
    generation = FakeProvider([draft()])
    await pipeline.run_pipeline(project, generation, only=["script"], force=True)
    assert models == ["gemini-flash-latest"]
    assert all(client.is_closed for client in clients)
    report = read_json(pipeline.Paths(project.root).script_review(1))
    assert report["status"] == "clean" and report["reviewer_provider"] == "gemini"

    def forbidden_settings():
        raise AssertionError("Settings must not be loaded")

    monkeypatch.setattr(config, "Settings", forbidden_settings)
    await pipeline.run_pipeline(project, FakeProvider([]), only=["script"])
    await pipeline.run_pipeline(project, None, only=["docgen"], force=True)
    project.llm.factual_review_enabled = False
    await pipeline.run_pipeline(project, FakeProvider([draft()]), only=["script"], force=True)
    assert read_json(pipeline.Paths(project.root).script_review(1))["status"] == "disabled"


@pytest.mark.asyncio
async def test_reviewer_identity_changes_digest_and_invalid_v3_is_rejected(project):
    from tenmin import atomic

    paths = pipeline.Paths(project.root)
    digests = []
    for model in [None, "gemini-flash-latest", "another-offline-model"]:
        if model is not None:
            configure(project, model=model)
        await pipeline.run_script(project, FakeProvider(
            [draft(), ReviewResponse(issues=[])] if model is None else [draft()],
        ), 1, **({"reviewer": FakeProvider([ReviewResponse(issues=[])])} if model else {}))
        digests.append(read_json(paths.script_review(1))["input_sha256"])
    assert len(set(digests)) == 3
    payload = read_json(paths.script_review(1))
    for field in ["reviewer_provider", "reviewer_model", "rounds", "stop_reason"]:
        damaged = {k: v for k, v in payload.items() if k != field}
        atomic.write_text(paths.script_review(1), json.dumps(damaged))
        assert pipeline._load_matching_script_review(paths, 1) is None


@pytest.mark.asyncio
async def test_budget_rewrite_and_pipeline_injection_keep_generation_provider(project):
    configure(project)
    project.llm.budget_rewrite_rounds = 1
    project.target_seconds = 240
    generation = FakeProvider([draft(), draft()])
    reviewer = FakeProvider([ReviewResponse(issues=[])])
    await pipeline.run_pipeline(project, generation, reviewer=reviewer,
                                only=["script"], force=True)
    calls = read_json(pipeline.Paths(project.root).script_usage(1))["calls"]
    assert [(c["round"], c["provider"]) for c in calls] == [
        ("draft", "minimax"), ("budget_rewrite", "minimax"), ("factual_review", "gemini"),
    ]


def test_missing_reviewer_credentials_have_controlled_cli_diagnostic(project, monkeypatch):
    from typer.testing import CliRunner

    from tenmin import cli, config

    configure(project)
    settings = config.Settings(_env_file=None, gemini_api_key=None, minimax_api_key=None,
                               openai_compatible_api_key=None)
    monkeypatch.setattr(config, "Settings", lambda: settings)
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    monkeypatch.setattr(cli, "load_project", lambda _: project)
    monkeypatch.setattr(cli, "_project_file", lambda *_: project.root / "project.yaml")
    generation = FakeProvider([draft()])
    monkeypatch.setattr(cli, "build_provider", lambda *_: generation)
    (project.root / "project.yaml").touch()
    result = CliRunner().invoke(cli.app, [
        "run", project.slug, "--work-dir", str(project.root.parent),
        "--only", "script", "--force",
    ])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "TENMIN_GEMINI_API_KEY" in result.output
    assert not generation.calls
    assert not pipeline.Paths(project.root).script(1).exists()


@pytest.mark.asyncio
async def test_unknown_reviewer_construction_runtime_error_propagates(project, monkeypatch):
    from tenmin import config
    from tenmin.script import llm

    configure(project)
    monkeypatch.setattr(config, "Settings", lambda: None)
    error = RuntimeError("unknown factory defect")

    def broken_factory(*_):
        raise error

    monkeypatch.setattr(llm, "build_provider", broken_factory)
    with pytest.raises(RuntimeError) as caught:
        await pipeline.run_script(project, FakeProvider([draft()]), 1)
    assert caught.value is error


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [[], {}, [2], {"value": 3}, None, True, False,
                                     "3", 3.0, 0, 4])
async def test_loader_rejects_malformed_version_without_raising(project, version):
    await pipeline.run_script(project, FakeProvider([draft(), ReviewResponse(issues=[])]), 1)
    paths = pipeline.Paths(project.root)
    payload = read_json(paths.script_review(1))
    payload["schema_version"] = version
    paths.script_review(1).write_text(json.dumps(payload), encoding="utf-8")
    assert pipeline._load_matching_script_review(paths, 1) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("owned", [True, False])
@pytest.mark.parametrize("outcome", ["clean", "review_failed", "draft_error", "unknown",
                                     "usage_io", "cancel"])
async def test_reviewer_client_ownership_on_all_exit_paths(project, monkeypatch, owned, outcome):
    import httpx

    from tenmin import config
    from tenmin.script import llm

    configure(project)
    entered = asyncio.Event()
    client = httpx.AsyncClient()
    closes = []

    class ClientReviewer(MeteredProvider):
        async def complete(self, system, user, schema=None):
            if outcome == "cancel":
                entered.set()
                await asyncio.Event().wait()
            return await super().complete(system, user, schema)

        async def aclose(self):
            closes.append("closed")
            await client.aclose()

    response = {
        "review_failed": LLMError("offline review failure"),
        "unknown": RuntimeError("unknown review defect"),
    }.get(outcome, ReviewResponse(issues=[]))
    reviewer = ClientReviewer([response], 202)
    generation = MeteredProvider([
        llm.LLMSchemaError("offline draft failure") if outcome == "draft_error" else draft(),
    ], 101)
    if owned:
        monkeypatch.setattr(config, "Settings", lambda: None)
        monkeypatch.setattr(llm, "build_provider", lambda *_: reviewer)
    if outcome == "usage_io":
        def fail_write(*_):
            raise OSError("offline usage write failure")

        monkeypatch.setattr(pipeline, "write_usage", fail_write)
    try:
        task = asyncio.create_task(pipeline.run_script(
            project, generation, 1, **({} if owned else {"reviewer": reviewer}),
        ))
        if outcome == "cancel":
            await asyncio.wait_for(entered.wait(), timeout=2)
            task.cancel()
        expected_error = {
            "draft_error": llm.LLMSchemaError, "unknown": RuntimeError,
            "usage_io": OSError, "cancel": asyncio.CancelledError,
        }.get(outcome)
        if expected_error is not None:
            with pytest.raises(expected_error):
                await task
        else:
            await task
            report = read_json(pipeline.Paths(project.root).script_review(1))
            assert report["status"] == outcome
        assert client.is_closed is owned
        assert closes == (["closed"] if owned else [])
    finally:
        # Caller cleanup for shared injection, also keeps RED failures leak-free.
        await client.aclose()
