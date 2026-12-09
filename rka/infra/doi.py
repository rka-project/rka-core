"""The DOI normaliser shared by every literature writer and DOI lookup (#269).

DOIs are case-insensitive, and the same DOI arrives in several spellings:
bare (``10.1000/ABC``), as a resolver URL (``https://doi.org/10.1000/abc``)
or with a ``doi:`` label. ``literature.doi`` keeps the spelling it was given;
``literature.doi_normalized`` holds the value returned here, and the
per-project unique index on it makes those spellings one record.

The same function is registered on every database connection as the SQL
function ``rka_normalize_doi`` (see ``rka.infra.database``), so migration 064
and the maintenance report compute exactly the value the services write.
"""

from __future__ import annotations

import string

# Matched against the case-folded value, so ``HTTPS://DOI.ORG/`` and ``DOI:``
# match too.
_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi.org/",
    "dx.doi.org/",
    "doi:",
)

# ASCII only. The DOI system folds case for ASCII letters; folding other
# letters too could make two distinct DOIs one record, which a 409 would then
# refuse. A missed duplicate stays visible and fixable; a false one is not.
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def normalize_doi(value: object) -> str | None:
    """Return the comparison form of a DOI, or None when there is no DOI.

    Strips surrounding whitespace, folds ASCII letters to lower case and
    removes the resolver prefixes ``https://doi.org/``, ``http://doi.org/``,
    ``https://dx.doi.org/``, ``http://dx.doi.org/`` (also without a scheme)
    and the ``doi:`` label, in any letter case, with any whitespace after
    them. Prefixes are removed repeatedly, so ``doi:https://doi.org/10.1/x``
    is ``10.1/x``; no DOI begins with one, since every DOI begins ``10.``.

    Nothing else changes: no percent-decoding, no trailing-punctuation trim,
    no check that the value is a well-formed DOI. A value that is empty after
    stripping (``""``, ``"  "``, ``"doi:"``, ``"https://doi.org/"``) and any
    non-string return None.
    """
    if not isinstance(value, str):
        return None
    folded = value.strip().translate(_ASCII_LOWER)
    stripped = True
    while stripped and folded:
        stripped = False
        for prefix in _PREFIXES:
            if folded.startswith(prefix):
                folded = folded[len(prefix) :].strip()
                stripped = True
                break
    return folded or None
