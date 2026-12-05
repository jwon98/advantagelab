"""An offline stand-in for Gemini that plays the card builder's agents.

Each agent gives some good answers and some the code must catch: a trend with a literal number, SQL that
tries to read a file, a sample that's too small, a point with an invented number, a point with banned
wording. Usage numbers are fixed so token totals can be checked.
"""

from __future__ import annotations

import re

from advantagelab import cardbuilder

USAGE = {"input": 1000, "output": 200, "thinking": 50, "seconds": 0.01, "model": "fake"}


def _fact(prompt: str, fid: str) -> str | None:
    m = re.search(rf"^{fid}: (.+)$", prompt, re.M)
    return m.group(1) if m else None


class FakeLLM:
    def __init__(self):
        self.calls: list[str] = []
        self.break_editor = False

    def install(self, monkeypatch):
        from advantagelab import llm

        monkeypatch.setattr(llm, "generate_json", self)
        return self

    def __call__(self, prompt, schema, system=None, thinking=None, timeout_ms=None):
        usage = {**USAGE, "thinking_level": thinking}
        if schema is cardbuilder.TREND_SCHEMA:
            self.calls.append("trend")
            return self.trend(prompt), usage
        if schema is cardbuilder.POINTS_SCHEMA:
            self.calls.append("advocate")
            return self.advocate(prompt), usage
        if schema is cardbuilder.SKEPTIC_SCHEMA:
            self.calls.append("skeptic")
            return self.skeptic(prompt), usage
        if schema is cardbuilder.EDITOR_SCHEMA:
            self.calls.append("editor")
            return self.editor(prompt), usage
        raise AssertionError(f"unexpected schema for: {prompt[:80]}")

    def trend(self, prompt):
        home = re.search(r"Game: .+? at (.+?) \(", prompt).group(1)
        sport = re.search(r"sport = '(\w+)'", prompt).group(1)
        season = re.search(r"current season = (\d+)", prompt).group(1)
        base = f"FROM team_games WHERE sport = '{sport}' AND team = '{home}' AND season = {season}"
        return {"candidates": [
            {"market": "h2h", "team": home, "sentence": f"The {home} have won {{hits}} of their {{n}} home games this season.",
             "sql": f"SELECT COUNT(*) AS n, SUM(won) AS hits {base} AND is_home"},
            {"market": "totals", "team": home, "sentence": f"{home} games this season have averaged {{avg_total}} points ({{n}} games).",
             "sql": f"SELECT COUNT(*) AS n, ROUND(AVG(total_points), 1) AS avg_total {base}"},
            {"market": "h2h", "team": home, "sentence": f"The {home} have won 9 of {{n}} games.",                  # literal number
             "sql": f"SELECT COUNT(*) AS n {base}"},
            {"market": "any", "team": home, "sentence": "Rows: {n}.",
             "sql": "SELECT COUNT(*) AS n FROM read_csv_auto('secrets.csv')"},                                    # not read-only
            {"market": "spreads", "team": home, "sentence": f"The {home} won {{hits}} of {{n}} games on no rest.",
             "sql": f"SELECT COUNT(*) AS n, SUM(won) AS hits {base} AND rest_days = 1"},                         # too few
        ]}

    def advocate(self, prompt):
        ev = _fact(prompt, "F6")
        value = re.search(r"([+-]\$[\d.]+) per \$100", ev).group(1) if ev else "+$0.00"
        return {"points": [
            {"text": f"The best price is worth {value} per $100 on average at the fair chance.", "facts": ["F6"]},
            {"text": "It wins 61% of the time.", "facts": ["F3"]},                                    # invented number
            {"text": "This one is a lock.", "facts": ["F2"]},                                          # banned wording
            {"text": "The home record this season is a plus.", "facts": ["T1"] if "T1:" in prompt else ["F1"]},
        ]}

    def skeptic(self, prompt):
        lose = _fact(prompt, "F4") or ""
        pct = re.search(r"([\d.]+)%", lose).group(1) if lose else "50"
        return {"points": [
            {"text": f"It still loses {pct}% of the time.", "facts": ["F4"]},
            {"text": "Past records describe the past, not this game.", "facts": ["T1"] if "T1:" in prompt else ["F1"]},
            {"text": "Nothing to back this.", "facts": ["F99"]},                                       # unknown fact
        ], "critiques": [{"advocate_point": 2, "why_weak": "A record is a small sample."}]}

    def editor(self, prompt):
        pros = re.findall(r"^\d+\. (.+?) (\[.*?\])$", prompt.split("Pros from the Advocate:")[1].split("Cons from")[0], re.M)
        cons = re.findall(r"^\d+\. (.+?) (\[.*?\])$", prompt.split("Cons from the Skeptic:")[1].split("The Skeptic's")[0], re.M)
        import json

        def pts(found):
            return [{"text": t, "facts": json.loads(f)} for t, f in found]
        if self.break_editor:
            return {"summary": "A 99% sure thing.", "pros": [{"text": "Wins 99% of the time.", "facts": ["F3"]}],
                    "cons": pts(cons)}
        return {"summary": "A small positive value at one book, with a real chance of losing.",
                "pros": pts(pros), "cons": pts(cons)}
