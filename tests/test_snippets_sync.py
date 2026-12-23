"""snippets.json is the single source; generated JS must not drift,
and SVG text is capped.

Run: python3 tests/test_snippets_sync.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import sync_snippets  # noqa: E402
from snippets import framework_snippets  # noqa: E402
from svg_sanitize import sanitize_svg  # noqa: E402


def test_generated_js_matches_canonical_json():
    generated = (ROOT / "web" / "functions" / "_snippets.js").read_text()
    assert generated == sync_snippets.render(), \
        "run python3 tools/sync_snippets.py"


def test_snippets_render_placeholders():
    out = framework_snippets("https://example.com/", "abc", 3)
    assert "https://example.com/api/circuits/abc/qasm?format=3" \
        in out["qiskit"]["code"]
    assert "wires=3" in out["pennylane"]["code"]
    assert "{qasm" not in str(out) and "{wires}" not in str(out)


def test_svg_text_capped():
    svg = ('<svg xmlns="http://www.w3.org/2000/svg"><text>'
           + "A" * 5000 + "</text></svg>")
    clean, removed = sanitize_svg(svg)
    assert "text-truncated" in removed
    assert clean.count("A") == 2000


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
