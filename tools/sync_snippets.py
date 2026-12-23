"""Generate web/functions/_snippets.js from snippets.json.

snippets.json is the single source of truth for framework snippet
templates; snippets.py (local) reads it directly and the Pages
Functions import the generated module.  Run after editing
snippets.json:  python3 tools/sync_snippets.py
tests/test_snippets_sync.py fails if the generated file drifts.
"""
import json
from pathlib import Path

ROOT = Path(__file__).parent.parent


def render() -> str:
    templates = json.loads((ROOT / "snippets.json").read_text())
    body = json.dumps(templates, ensure_ascii=False, indent=2)
    return ("// GENERATED from snippets.json by tools/sync_snippets.py --\n"
            "// do not edit by hand; edit snippets.json and re-run.\n"
            f"export const SNIPPET_TEMPLATES = {body};\n")


if __name__ == "__main__":
    out = ROOT / "web" / "functions" / "_snippets.js"
    out.write_text(render())
    print("wrote", out)
