"""PDF link extraction and license signal tests (offline).

Run: python3 tests/test_submission_discovery.py
Live Papers with Code / arXiv PDF checks are measured separately.
"""
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "worker"))
import license_classify  # noqa: E402
import link_discovery  # noqa: E402


def _fake_pdf() -> bytes:
    content = (b"BT (Code available at https://github.com/author/"
               b"quantum-code) Tj ET\n"
               b"/Type /Annot /Subtype /Link "
               b"/A << /URI (https://github.com/other/repo) >>")
    stream = zlib.compress(content)
    return (b"%PDF-1.5\n1 0 obj\n<< /Length " + str(len(stream)).encode()
            + b" /Filter /FlateDecode >>\nstream\n" + stream
            + b"\nendstream\nendobj\n%%EOF")


def test_pdf_text_repos():
    repos = link_discovery.pdf_text_repos(_fake_pdf())
    assert "https://github.com/author/quantum-code" in repos
    assert "https://github.com/other/repo" in repos


def test_license_github_signal_wins():
    result = license_classify.classify_license(None, "Apache-2.0")
    assert result["license_spdx"] == "Apache-2.0"
    assert result["commercial_use"] == "yes"
    # NOASSERTION falls through to text classification.
    result = license_classify.classify_license(
        "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007",
        "NOASSERTION")
    assert result["license_spdx"] == "GPL-3.0"
    assert result["commercial_use"] == "conditional"
    result = license_classify.classify_license(None, None)
    assert result["commercial_use"] == "unknown"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
