"""Интеграционный тест неразрушающего слияния и отмены (нужна база с миграцией V0004).

Запуск: DB_HOST=localhost DB_PORT=14432 DB_USER=… DB_PASS=… DB_NAME=… pytest services/nlp/tests
Тест создаёт две временные записи dim_skill, связи и привязки к трём вакансиям, проверяет
слияние → состояние → отмену → исходное состояние, и удаляет за собой всё созданное.
"""
import os
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if not os.environ.get("DB_HOST"):
    pytest.skip("DB_* не заданы", allow_module_level=True)

from sqlalchemy import text  # noqa: E402

import db_ops  # noqa: E402


def snapshot(conn, ids, vacs):
    bridges = conn.execute(text(
        "select vacancy_id, skill_id from bridge_vacancy_skill where skill_id = any(:ids) order by 1, 2"),
        {"ids": ids}).fetchall()
    maps = conn.execute(text(
        "select skill_id, mapped_value, is_active from mapping_dim_skill where skill_id = any(:ids) order by 1, 2, 3"),
        {"ids": ids}).fetchall()
    dims = conn.execute(text(
        "select skill_id, merged_into from dim_skill where skill_id = any(:ids) order by 1"), {"ids": ids}).fetchall()
    return bridges, maps, dims


@pytest.fixture
def entities():
    tag = uuid.uuid4().hex[:8]
    with db_ops.engine.begin() as conn:
        vacs = [r[0] for r in conn.execute(text("select vacancy_id from fact_vacancy order by vacancy_id limit 3"))]
        cand = conn.execute(text("insert into dim_skill (skill) values (:s) returning skill_id"),
                            {"s": f"__test_cand_{tag}"}).scalar_one()
        gold = conn.execute(text("insert into dim_skill (skill, is_reference) values (:s, true) returning skill_id"),
                            {"s": f"__test_gold_{tag}"}).scalar_one()
        conn.execute(text("""insert into mapping_dim_skill (skill_id, mapped_value, is_canonical, origin)
                             values (:c, :cv, true, 'etl'), (:g, :gv, true, 'reference')"""),
                     {"c": cand, "g": gold, "cv": f"_cand_{tag}_", "gv": f"_gold_{tag}_"})
        # вакансия 0 — только кандидат, 1 — обе, 2 — только эталон
        conn.execute(text("""insert into bridge_vacancy_skill (vacancy_id, skill_id)
                             values (:v0, :c), (:v1, :c), (:v1, :g), (:v2, :g)"""),
                     {"v0": vacs[0], "v1": vacs[1], "v2": vacs[2], "c": cand, "g": gold})
    yield cand, gold, vacs
    with db_ops.engine.begin() as conn:
        dec = [r[0] for r in conn.execute(text(
            "select decision_id from link_decision where dimension = 'skill' and (candidate_id = any(:ids) or target_id = any(:ids))"),
            {"ids": [cand, gold]})]
        conn.execute(text("delete from link_decision_item where decision_id = any(:d)"), {"d": dec})
        conn.execute(text("delete from link_decision where decision_id = any(:d)"), {"d": dec})
        conn.execute(text("delete from bridge_vacancy_skill where skill_id = any(:ids)"), {"ids": [cand, gold]})
        conn.execute(text("delete from mapping_dim_skill where skill_id = any(:ids)"), {"ids": [cand, gold]})
        conn.execute(text("update dim_skill set merged_into = null where skill_id = any(:ids)"), {"ids": [cand, gold]})
        conn.execute(text("delete from dim_skill where skill_id = any(:ids)"), {"ids": [cand, gold]})


def test_merge_and_revert_restore_state(entities):
    cand, gold, vacs = entities
    with db_ops.engine.connect() as conn:
        before = snapshot(conn, [cand, gold], vacs)

    res = db_ops.apply_decisions("skill", "bridge",
                                 [{"candidate_id": cand, "golden_id": gold, "score": 0.91,
                                   "features": {"sem_score": 0.9}}],
                                 [], {"threshold": 0.9})
    assert res["applied"] == 1

    with db_ops.engine.connect() as conn:
        bridges, maps, dims = snapshot(conn, [cand, gold], vacs)
        assert {b[1] for b in bridges} == {gold}
        assert sorted(b[0] for b in bridges) == sorted(vacs)
        assert dict(dims)[cand] == gold
        active = {(m[0], m[1]) for m in maps if m[2]}
        assert all(sid == gold for sid, _ in active)
        assert len(active) == 2  # своя связь эталона + перенесённая от кандидата
        dec = conn.execute(text(
            "select decision_id, decision, method, score from link_decision where candidate_id = :c"),
            {"c": cand}).fetchone()
        assert dec.decision == "accepted" and dec.method == "nlp"
        kinds = dict(conn.execute(text(
            "select kind, count(*) from link_decision_item where decision_id = :d group by kind"),
            {"d": dec.decision_id}).fetchall())
        assert kinds == {"bridge_moved": 1, "bridge_dropped": 1, "mapping_moved": 1}

    db_ops.revert_decision(dec.decision_id)

    with db_ops.engine.connect() as conn:
        after = snapshot(conn, [cand, gold], vacs)
    assert after[0] == before[0]                     # привязки вакансий
    assert after[2] == before[2]                     # merged_into
    active_after = {(m[0], m[1]) for m in after[1] if m[2]}
    active_before = {(m[0], m[1]) for m in before[1] if m[2]}
    assert active_after == active_before              # активные связи


def test_rejection_is_remembered(entities):
    cand, gold, _ = entities
    res = db_ops.apply_decisions("skill", "bridge", [], [{"candidate_id": cand, "golden_id": gold, "score": 0.8}], {})
    assert res["rejected"] == 1
    assert (cand, gold) in db_ops.get_rejected_pairs("skill")
    again = db_ops.apply_decisions("skill", "bridge", [], [{"candidate_id": cand, "golden_id": gold}], {})
    assert again["rejected"] == 0  # повторное отклонение не дублируется
