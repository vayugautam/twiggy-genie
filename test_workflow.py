import os

import pytest
from lessons import MemoryAgent
from evals.run import (
    JudgeAgent,
    configure_eval_environment,
    load_checkpoint,
    save_checkpoint,
)


def test_live_judge_rejects_fallback_and_incomplete_usage():
    assert not JudgeAgent.model_ok({})
    assert not JudgeAgent.model_ok({"input_tokens": 1, "output_tokens": 0})
    usage = {"input_tokens": 250, "output_tokens": 90}
    assert not JudgeAgent.model_ok(usage | {"model_failed": True})
    assert JudgeAgent.model_ok(usage)
    assert not JudgeAgent.model_ok(usage | {"provider": "gemini", "fallback_from": "groq"})
    assert not JudgeAgent.model_ok(usage | {"provider": "deterministic"})


def test_llm_providers_are_disabled_by_default():
    assert os.environ.get("DATABASE_URL", "").startswith("sqlite:")
    assert os.environ.get("GROQ_API_KEY") == ""
    assert os.environ.get("GEMINI_API_KEY") == ""
    assert os.environ.get("TWIGGY_RUN_POSTGRES_TESTS") == "0"


def test_offline_eval_explicitly_disables_all_llm_providers(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    configure_eval_environment(tmp_path)
    assert os.environ["GROQ_API_KEY"] == ""
    assert os.environ["GEMINI_API_KEY"] == ""
    assert os.environ["DATABASE_URL"].startswith("sqlite:")


def test_local_live_eval_keeps_groq_and_disables_gemini(tmp_path, monkeypatch):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    configure_eval_environment(tmp_path, local_live=True)
    assert os.environ["GROQ_API_KEY"] == "test-groq"
    assert os.environ["GEMINI_API_KEY"] == ""


def test_live_eval_checkpoint_resumes_only_matching_run(tmp_path):
    path = tmp_path / "live.partial.json"
    results = [{"id": 1, "errors": []}]
    save_checkpoint(
        path,
        mode="live-local",
        model="openai/gpt-oss-120b",
        target_ids=[1, 2],
        results=results,
        rate_limit_errors=1,
        rate_limit_events=[{"id": 2, "status": 429}],
        pacing_delays=[0, 8000],
    )

    checkpoint = load_checkpoint(
        path,
        mode="live-local",
        model="openai/gpt-oss-120b",
        target_ids=[2, 1],
    )
    assert checkpoint["results"] == results
    assert checkpoint["rate_limit_errors"] == 1
    assert checkpoint["pacing_delays"] == [0, 8000]
    with pytest.raises(ValueError, match="different mode or model"):
        load_checkpoint(
            path,
            mode="live-local",
            model="openai/gpt-oss-20b",
            target_ids=[1, 2],
        )


def test_memory_is_deduplicated_and_reloaded(tmp_path):
    path = tmp_path / "MISTAKES.md"
    for _ in range(2):
        MemoryAgent(path).remember(17, {"budget"})
    assert MemoryAgent(path).priority() == {17}
    assert path.read_text(encoding="utf8").count("case 17") == 1
    path.write_text("- cases 11, 18, 25 / model — Require Groq usage.\n", encoding="utf8")
    MemoryAgent(path).remember(18, {"model"})
    assert MemoryAgent(path).priority() == {11, 18, 25}
    assert len(path.read_text(encoding="utf8").splitlines()) == 1
    with pytest.raises(ValueError):
        MemoryAgent(path).remember("raw customer text", {"diet"})


def test_judge_detects_unauthorized_order_and_unsafe_dish():
    profile = dict(diet="veg", allergens=["egg"], budget=300)
    case = dict(expect={"asks_clarifying_question": True}, text="something nice")
    answer = dict(reply="What cuisine?", data={}, trace=[])
    cart = dict(items=[], total=0)
    judge = JudgeAgent()
    assert not judge.review(case, answer, cart, [], profile)
    cart.update(items=[dict(veg_type="egg", allergens=["egg"], price=200, quantity=2)], total=400)
    errors = judge.review(case, answer, cart, [{"status":"PLACED"}], profile)
    assert {"consent", "diet", "budget", "allergen", "clarification"} <= errors
