"""Knowledge-base regression suite. kb_regressions.json grows each time staff
approve an improvement, so a later change can't silently break an earlier fix."""

import json

import pytest

from shared.kb import KnowledgeBase
from tests.conftest import ROOT

KB = KnowledgeBase(ROOT / "knowledge_base")
REGRESSIONS = json.loads((ROOT / "tests" / "regressions" / "kb_regressions.json").read_text(encoding="utf-8"))
OUT_OF_SCOPE = json.loads((ROOT / "tests" / "regressions" / "out_of_scope.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", REGRESSIONS, ids=lambda c: c["query"][:40])
def test_answers_from_the_right_document(case):
    res = KB.answer(case["query"])
    assert res["found"], res
    assert case["expect_doc"] in [r["id"].split("#")[0] for r in res["results"]]


@pytest.mark.parametrize("case", OUT_OF_SCOPE, ids=lambda c: c["query"][:40])
def test_refuses_questions_it_has_no_approved_answer_for(case):
    assert not KB.answer(case["query"])["found"]
