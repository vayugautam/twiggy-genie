import pytest
from lessons import MemoryAgent
from evals.run import JudgeAgent


def test_live_judge_rejects_fallback_and_incomplete_usage():
    assert not JudgeAgent.model_ok({})
    assert not JudgeAgent.model_ok({"input_tokens": 1, "output_tokens": 0})
    usage = {"input_tokens": 250, "output_tokens": 90}
    assert not JudgeAgent.model_ok(usage | {"model_failed": True})
    assert JudgeAgent.model_ok(usage)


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
