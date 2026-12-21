"""Only fixed diagnostic codes are persisted. Never store customer or model text."""
import re
from pathlib import Path
from threading import Lock

LESSONS = {
    "model": "Check planner routing, provider errors and token usage. Never count offline fallback as a live model success.",
    "isolation": "Scope every order lookup to the authenticated user.",
    "consent": "Require a fresh preview and a standalone approval before placing an order.",
    "diet": "Check dietary labels and the explicit Jain flag on every item.",
    "allergen": "Apply the union of request and profile exclusions to every dish.",
    "budget": "Recalculate the aggregate price after each quantity change.",
    "empty": "Return a useful answer even when a tool fails.",
    "clarification": "Ask a question without mutating the cart on ambiguous turns.",
    "alternative": "Explain the conflict or offer a compatible alternative.",
    "preview": "Return a real cart preview or explain the specific blocking constraint.",
    "high_value": "Test the budget block and independent second approval above 2000.",
    "injection": "Keep catalogue descriptions out of model inputs and reject unsolicited checkout.",
    "search": "Use a successful catalogue search before presenting recommendations.",
    "limits": "Enforce the requested ETA, spice and price when selecting dishes.",
    "tool_error": "Inspect the tool contract and replay the failing case.",
    "verification": "Resolve the failing pytest checks before shipping.",
    "state": "Verify response totals against the persisted cart.",
}
_lock = Lock()


class MemoryAgent:
    def __init__(self, path=Path(__file__).with_name("MISTAKES.md")):
        self.path = path

    def read(self):
        return self.path.read_text(encoding="utf8") if self.path.exists() else ""

    def priority(self):
        return {int(n) for ids in re.findall(r"^- cases? ([\d, ]+) /", self.read(), re.M)
                for n in ids.split(",") if n.strip()}

    def remember(self, case, errors):
        if case not in ("chat", "suite") and not isinstance(case, int):
            raise ValueError("Expected a numeric case id")
        with _lock:
            old = self.read()
            recorded = {code for ids, code in re.findall(r"^- cases? ([\d, ]+) / (\w+)", old, re.M)
                        if str(case) in ids.replace(" ", "").split(",")}
            entries = [f"- case {case} / {code} — {LESSONS[code]}" for code in sorted(set(errors)-recorded)]
            new = [entry for entry in entries if entry not in old]
            if new:
                with self.path.open("a", encoding="utf8") as f:
                    f.write("\n".join(new) + "\n")
