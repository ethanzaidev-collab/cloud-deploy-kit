from __future__ import annotations

from datetime import date

import pytest
from scan_images import judge

TODAY = date(2026, 12, 25)
ACCEPTED = [{"id": "CVE-1", "packages": ["libc6"], "reason": "looked at", "review_by": "2027-01-01"}]


def match(id="CVE-1", severity="High", package="libc6", fixes=()):
    return {"vulnerability": {"id": id, "severity": severity, "fix": {"versions": list(fixes)}}, "artifact": {"name": package, "version": "1"}}


def test_an_accepted_finding_and_minor_ones_pass():
    assert judge([match(), match("CVE-2", "Medium", fixes=["2"])], ACCEPTED, TODAY) == ([], {"CVE-1"})


@pytest.mark.parametrize(
    ("finding", "today", "says"),
    [
        (match("CVE-2"), TODAY, "nobody has judged it"),
        (match("CVE-2", "Critical", fixes=["1.1"]), TODAY, "fixed in 1.1"),
        (match(package="openssl"), TODAY, "nobody has judged it"),
        (match(fixes=["1.1"]), TODAY, "there is a fix now"),
        (match(), date(2027, 1, 2), "look at it again"),
    ],
)
def test_everything_else_fails(finding, today, says):
    problems, _ = judge([finding], ACCEPTED, today)
    assert len(problems) == 1 and says in problems[0]
