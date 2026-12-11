"""An independently authored example component: proposes a review of each
stored ``note`` whose text is at least ``min_length`` characters long.
It shows the generator protocol; it is not a research result."""


class NoteReview:
    def __init__(self, config, identity):
        self.min_length = config["min_length"]
        self.done = []
        self._work = 0

    def propose(self, view, budget, tick):
        out = []
        self._work = 0
        for e in view:
            self._work += 1
            if len(out) >= budget:
                break
            text = e["body"].get("claim", "")
            if e["id"] in self.done or len(text) < self.min_length:
                continue
            self.done.append(e["id"])
            out.append({"target": e["id"], "claim": f"Note worth a second look: {text[:200]}",
                        "test": "re-read the note against current data", "reason": "long_note",
                        "provenance": [e["id"]], "body": {"topic": e["body"].get("subject", "notes")}})
        return out

    def observe(self, proposal, outcome):
        if outcome["disposition"] == "not_selected" and proposal["target"] in self.done:
            self.done.remove(proposal["target"])

    def state(self):
        return {"done": list(self.done)}

    def load(self, state):
        self.done = list(state["done"])

    def last_work(self):
        return self._work
