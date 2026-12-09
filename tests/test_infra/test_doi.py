"""The shared DOI normaliser (#269) and its SQL registration."""

from __future__ import annotations

import pytest

from rka.infra.doi import normalize_doi

SAME = [
    "10.1000/abc",
    "10.1000/ABC",
    "  10.1000/AbC\t\n",
    " 10.1000/abc ",  # copy-pasted non-breaking and thin spaces
    "https://doi.org/10.1000/abc",
    "http://doi.org/10.1000/abc",
    "https://dx.doi.org/10.1000/abc",
    "http://dx.doi.org/10.1000/abc",
    "HTTPS://DOI.ORG/10.1000/ABC",
    "Http://Dx.Doi.Org/10.1000/abc",
    "doi.org/10.1000/abc",
    "dx.doi.org/10.1000/abc",
    "doi:10.1000/abc",
    "DOI:10.1000/abc",
    "DOI: 10.1000/abc",
    "doi:https://doi.org/10.1000/abc",
    "https://doi.org/doi:10.1000/abc",
]


@pytest.mark.parametrize("spelling", SAME)
def test_case_whitespace_and_prefix_variants_are_one_doi(spelling):
    assert normalize_doi(spelling) == "10.1000/abc"


@pytest.mark.parametrize(
    "value", [None, "", "   ", "doi:", "DOI:  ", "https://doi.org/", "dx.doi.org/", 10.1, b"10.1/x"]
)
def test_no_doi_is_none(value):
    assert normalize_doi(value) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        # Only ASCII letters fold: DOI case-insensitivity is ASCII-only, and a
        # false match would refuse a different paper.
        ("10.1000/ÄBC", "10.1000/Äbc"),
        ("10.1000/straße", "10.1000/straße"),
        # Nothing else is rewritten.
        ("10.1000/abc%2Fdef", "10.1000/abc%2fdef"),
        ("10.1000/abc.", "10.1000/abc."),
        ("10.1000/a b", "10.1000/a b"),
        ("https://doi.org/10.1000/abc?x=1#y", "10.1000/abc?x=1#y"),
        ("https://www.doi.org/10.1000/abc", "https://www.doi.org/10.1000/abc"),
        ("urn:doi:10.1000/abc", "urn:doi:10.1000/abc"),
        ("arXiv:2401.00001", "arxiv:2401.00001"),
        # A prefix only counts at the start.
        ("10.1000/doi:abc", "10.1000/doi:abc"),
    ],
)
def test_edge_cases(value, expected):
    assert normalize_doi(value) == expected


def test_idempotent():
    for spelling in SAME + ["10.1000/ÄBC", "urn:doi:10.1000/abc"]:
        once = normalize_doi(spelling)
        assert normalize_doi(once) == once


@pytest.mark.asyncio
async def test_every_connection_registers_the_same_function_in_sql(db):
    for value in SAME + [None, "", "doi:", "10.1000/ÄBC"]:
        row = await db.fetchone("SELECT rka_normalize_doi(?) AS n", [value])
        assert row["n"] == normalize_doi(value)
