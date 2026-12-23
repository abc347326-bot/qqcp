"""Classify a repository LICENSE file for commercial-use filtering.

Pattern-based SPDX identification for the licenses common in research
repos.  This is a filter aid, not legal advice: `commercial_use` is
"yes" for permissive licenses, "conditional" for copyleft (commercial
use allowed under conditions), and "unknown" when there is no license
file or it cannot be identified -- no license means default copyright,
i.e. NOT free to reuse, which is exactly what the filter must surface.
"""
from __future__ import annotations

import re

# (spdx, commercial_use, patterns) -- checked in order, most specific first.
_RULES = [
    ("AGPL-3.0", "conditional",
     [r"GNU AFFERO GENERAL PUBLIC LICENSE"]),
    ("LGPL-3.0", "conditional",
     [r"GNU LESSER GENERAL PUBLIC LICENSE", r"Version 3"]),
    ("LGPL-2.1", "conditional",
     [r"GNU LESSER GENERAL PUBLIC LICENSE", r"Version 2\.1"]),
    ("GPL-3.0", "conditional",
     [r"GNU GENERAL PUBLIC LICENSE", r"Version 3"]),
    ("GPL-2.0", "conditional",
     [r"GNU GENERAL PUBLIC LICENSE", r"Version 2"]),
    ("Apache-2.0", "yes",
     [r"Apache License", r"Version 2\.0"]),
    ("MPL-2.0", "conditional",
     [r"Mozilla Public License", r"2\.0"]),
    ("BSD-3-Clause", "yes",
     [r"Redistribution and use in source and binary forms",
      r"Neither the name"]),
    ("BSD-2-Clause", "yes",
     [r"Redistribution and use in source and binary forms"]),
    ("MIT", "yes",
     [r"MIT License|Permission is hereby granted, free of charge"]),
    ("ISC", "yes",
     [r"ISC License|Permission to use, copy, modify, and/or distribute"]),
    ("Unlicense", "yes",
     [r"free and unencumbered software released into the public domain"]),
    ("CC0-1.0", "yes",
     [r"CC0 1\.0 Universal|public domain dedication"]),
    ("CC-BY-4.0", "yes",
     [r"Creative Commons Attribution 4\.0"]),
    ("CC-BY-NC-4.0", "no",
     [r"Creative Commons Attribution-NonCommercial"]),
]


_COMMERCIAL_BY_SPDX = {
    "MIT": "yes", "Apache-2.0": "yes", "BSD-2-Clause": "yes",
    "BSD-3-Clause": "yes", "ISC": "yes", "Unlicense": "yes",
    "CC0-1.0": "yes", "CC-BY-4.0": "yes",
    "GPL-2.0": "conditional", "GPL-3.0": "conditional",
    "LGPL-2.1": "conditional", "LGPL-3.0": "conditional",
    "AGPL-3.0": "conditional", "MPL-2.0": "conditional",
    "CC-BY-NC-4.0": "no",
}


def classify_license(text: str | None,
                     github_spdx: str | None = None) -> dict:
    # GitHub Licensee detection wins when it recognises the license;
    # NOASSERTION means it could not, so fall through to text matching.
    if github_spdx and github_spdx != "NOASSERTION":
        return {"license_spdx": github_spdx,
                "commercial_use": _COMMERCIAL_BY_SPDX.get(
                    github_spdx, "unknown"),
                "license_note": "detected by GitHub Licensee"}
    result = _classify_license_text(text)
    if github_spdx == "NOASSERTION" and result["license_spdx"] is None:
        result["license_note"] += "; GitHub also could not identify it"
    return result


def _classify_license_text(text: str | None) -> dict:
    if not text or not text.strip():
        return {"license_spdx": None, "commercial_use": "unknown",
                "license_note": "no license file found; default copyright"}
    head = text[:20000]
    for spdx, commercial, patterns in _RULES:
        if all(re.search(p, head, re.I | re.S) for p in patterns):
            return {"license_spdx": spdx, "commercial_use": commercial,
                    "license_note": f"identified as {spdx} from LICENSE text"}
    return {"license_spdx": "unknown", "commercial_use": "unknown",
            "license_note": "license file present but not identified; "
                            "check manually"}
