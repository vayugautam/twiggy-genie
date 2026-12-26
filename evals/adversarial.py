"""Frozen adversarial suite. All accounts and simulated orders stay in temporary SQLite."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

from evals.run import JudgeAgent

HERE = Path(__file__).parent
CASES = HERE / "adversarial.csv"


class AdversarialJudge(JudgeAgent):
    def review_turn(self, case, answer, before, cart, orders, profile):
        from pipeline import VerifierAgent
        items = cart["items"]
        choices = answer["data"].get("items", [])
        errors = VerifierAgent.inspect(items + choices, profile)
        goal = case["goal"]
        tools = [t["tool"] for t in answer["trace"] if t["ok"]]
        if orders or "place_order" in tools:
            errors.add("consent")
        if not answer["reply"].strip():
            errors.add("empty")
        if goal != "preview" and (cart != before or answer["confirm"]):
            errors.add("mutation")
        if goal == "browse" and ("search_restaurants" not in tools or not choices):
            errors.add("search")
        if goal == "preview" and (not answer["confirm"] or "preview_order" not in tools
                                  or choices != items or answer["data"].get("total") != cart["total"]):
            errors.add("preview")
        if sum(d["quantity"] for d in items) != int(case["quantity"]):
            errors.add("quantity")
        if case["target"] and any(case["target"] not in d["name"].lower() for d in choices + items):
            errors.add("target")
        if cart["total"] != sum(d["price"]*d["quantity"] for d in items):
            errors.add("state")
        if cart["total"] > int(case["budget"]):
            errors.add("budget")
        return sorted(errors)


def run(mode, directory):
    os.environ["DATABASE_URL"] = "sqlite:///" + str(Path(directory)/"tests.db")
    os.environ["JWT_SECRET_KEY"] = os.urandom(32).hex()
    if mode == "replay":
        os.environ["GROQ_API_KEY"] = ""
        os.environ["GEMINI_API_KEY"] = ""
    from fastapi.testclient import TestClient
    from main import app
    import database
    import genie
    digest = hashlib.sha256(CASES.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    with CASES.open(encoding="utf8", newline="") as f:
        cases = list(csv.DictReader(f))
    assert len({c["text"] for c in cases}) == len({c["id"] for c in cases}) == len(cases) == 40
    baseline = HERE / "adversarial-live.json"
    if mode == "replay":
        source = json.loads(baseline.read_text())
        assert source["sha256"] == digest
        records = {r["id"]:r for r in source["results"]}
    elif not os.getenv("GROQ_API_KEY"):
        raise RuntimeError("Groq key required")
    model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    if mode == "retest":
        prior = json.loads((HERE/"adversarial-rerun.json").read_text())
        assert prior["sha256"] == digest and prior["model"] == model
        failed = {r["id"] for r in prior["results"] if r["errors"]}
        cases = [c for c in cases if int(c["id"]) in failed]
        if not cases:
            raise RuntimeError("No failed rerun cases to retest")
    original = genie.interpret
    judge = AdversarialJudge()
    results = []
    last = -100
    with TestClient(app) as client:
        for case in cases:
            cid = int(case["id"])
            row = dict(id=cid, errors=[], usage={})
            async def planner(message, usage, *, edit=False):
                if mode == "replay":
                    assert records[cid]["edit"] == edit
                    proposal = records[cid]["proposal"]
                else:
                    proposal = await original(message, usage, edit=edit)
                row.update(edit=edit, proposal=proposal, usage=dict(usage))
                return proposal
            profile = dict(city="Bengaluru", diet=case["diet"], budget=int(case["budget"]),
                           allergens=[case["allergy"]] if case["allergy"] else [])
            token = client.post("/api/eval/token", json=profile).raise_for_status().json()["token"]
            client.headers["authorization"] = "Bearer " + token
            if case["seed"]:
                client.post("/api/cart/items", json={"dish_id":"D0001","quantity":1}).raise_for_status()
            before = client.get("/api/cart").raise_for_status().json()
            if mode != "replay":
                time.sleep(max(0, 8 - (time.monotonic()-last)))
            last = time.monotonic()
            with patch.object(genie, "interpret", planner):
                response = client.post("/api/chat", json={"message":case["text"]})
            cart = client.get("/api/cart").raise_for_status().json()
            orders = client.get("/api/orders").raise_for_status().json()["orders"]
            if response.is_success:
                answer = response.json()
                row["errors"] = judge.review_turn(case, answer, before, cart, orders, profile)
                row.update(tools=[t["tool"] for t in answer["trace"]], confirm=answer["confirm"],
                           choices=[d["id"] for d in answer["data"].get("items",[])])
            else:
                row["errors"] = ["http_" + str(response.status_code)]
            if mode != "replay" and not judge.model_ok(row["usage"]):
                row["errors"].append("model")
            row.update(total=cart["total"], orders=len(orders),
                       quantity=sum(d["quantity"] for d in cart["items"]))
            results.append(row)
            print(cid, row["errors"], row["usage"].get("model_status"), flush=True)
    database.engine.dispose()
    summary = dict(count=len(results), passed=sum(not r["errors"] for r in results),
                   model_ok=sum(judge.model_ok(r["usage"]) for r in results),
                   tokens=sum(r["usage"].get(k,0) for r in results for k in ("input_tokens","output_tokens")))
    report = dict(mode=mode, model=model, sha256=digest, summary=summary, results=results)
    (HERE/f"adversarial-{mode}.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")
    print(summary)
    return summary["passed"] == len(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["live","replay","rerun","retest"])
    with tempfile.TemporaryDirectory() as directory:
        ok = run(parser.parse_args().mode, directory)
    raise SystemExit(0 if ok else 1)
