"""CV-03 residual: the offering relation enum has one source (the pack schema)."""

from typing import get_args

from core.brief_store import RELATIONS
from core.scope_pack import Relation


def test_brief_store_relations_follow_pack_schema() -> None:
    assert RELATIONS == get_args(Relation)
    assert RELATIONS[0] == "self_delivered"
    assert len(RELATIONS) == len(set(RELATIONS)) == 7
