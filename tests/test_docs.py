"""The README and the submission file point at things that exist."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_file_the_readmes_link_to_exists():
    for doc in (ROOT / "README.md", ROOT / "evals" / "README.md"):
        text = doc.read_text(encoding="utf-8")
        links = [m for m in re.findall(r"\]\(([^)\s]+)\)", text) if not m.startswith("http")]
        for link in links:
            assert (doc.parent / link.split("#")[0]).exists(), f"{doc.name} links to a missing file: {link}"


def test_submission_json_is_valid():
    sub = json.loads((ROOT / "submission.json").read_text(encoding="utf-8"))
    assert sub["deploy_url"].startswith("https://") and sub["authors"] == ["jjw2206"]


def test_readme_lists_three_grader_tasks():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert len(re.findall(r"^### [123]\. ", text, re.M)) == 3
