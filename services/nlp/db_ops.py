import json
import os

from sqlalchemy import create_engine, text

import config

engine = create_engine(config.DB_URL, pool_pre_ping=True, pool_size=5)

ACTIVE = "merged_into IS NULL"


def get_counts(dimension_name: str) -> tuple[int, int]:
    table = f"dim_{dimension_name}"
    with engine.connect() as conn:
        row = conn.execute(text(f"""
            SELECT
                COUNT(*) FILTER (WHERE is_reference = true)  AS ref_count,
                COUNT(*) FILTER (WHERE is_reference = false) AS cand_count
            FROM {table}
            WHERE {ACTIVE}
        """)).fetchone()
        return int(row[0]), int(row[1])


def get_records(dimension_name: str, is_reference: bool) -> list[tuple[int, str]]:
    table = f"dim_{dimension_name}"
    id_col = f"{dimension_name}_id"
    name_col = dimension_name
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT {id_col}, {name_col}
            FROM {table}
            WHERE is_reference = :is_ref AND {ACTIVE}
        """), {"is_ref": is_reference}).fetchall()
        return [(r[0], r[1]) for r in rows]


def get_rejected_pairs(dimension_name: str) -> set[tuple[int, int]]:
    """Пары (кандидат, эталон), отклонённые оператором: больше не предлагаются."""
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT candidate_id, target_id
            FROM link_decision
            WHERE dimension = :d AND decision = 'rejected' AND reverted_at IS NULL
        """), {"d": dimension_name}).fetchall()
    return {(r[0], r[1]) for r in rows}


def _usage_subquery(dimension_name: str, relation_type: str) -> str:
    id_col = f"{dimension_name}_id"
    if relation_type == "bridge":
        bridge = f"bridge_vacancy_{dimension_name}"
        return f"SELECT {id_col} AS id, COUNT(*) AS cnt FROM {bridge} GROUP BY {id_col}"
    if relation_type == "fact":
        return (
            f"SELECT {id_col} AS id, COUNT(*) AS cnt FROM fact_vacancy "
            f"WHERE {id_col} IS NOT NULL GROUP BY {id_col}"
        )
    if relation_type == "language_bridge":
        return "SELECT language_id AS id, COUNT(*) AS cnt FROM bridge_vacancy_language GROUP BY language_id"
    if relation_type == "language_level_bridge":
        return "SELECT language_level_id AS id, COUNT(*) AS cnt FROM bridge_vacancy_language GROUP BY language_level_id"
    if relation_type == "country_dim":
        return (
            "SELECT l.country_id AS id, COUNT(*) AS cnt "
            "FROM bridge_vacancy_location b "
            "JOIN dim_location l ON b.location_id = l.location_id "
            "GROUP BY l.country_id"
        )
    raise ValueError(f"Неизвестный relation_type: {relation_type}")


_SORT_COLUMNS = {"mentions": "mentions", "name": "name", "id": "id"}


def list_records(
    dimension_name: str,
    relation_type: str,
    *,
    search: str = "",
    ref_filter: str = "all",
    min_cnt: int = 0,
    max_cnt: int | None = None,
    sort: str = "mentions",
    direction: str = "desc",
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict], int]:
    table = f"dim_{dimension_name}"
    id_col = f"{dimension_name}_id"
    name_col = dimension_name
    usage = _usage_subquery(dimension_name, relation_type)

    sort_col = _SORT_COLUMNS.get(sort, "mentions")
    dir_sql = "ASC" if str(direction).lower() == "asc" else "DESC"

    ref = {"ref": True, "cand": False}.get(ref_filter, None)

    where = [
        "(:search = '' OR d.{nc} ILIKE '%' || :search || '%')".format(nc=name_col),
        f"d.{ACTIVE}",
    ]
    params: dict = {"search": search or ""}

    if ref is not None:
        where.append("d.is_reference = :ref")
        params["ref"] = ref

    where.append("COALESCE(u.cnt, 0) >= :min_cnt")
    params["min_cnt"] = int(min_cnt)
    if max_cnt is not None:
        where.append("COALESCE(u.cnt, 0) <= :max_cnt")
        params["max_cnt"] = int(max_cnt)

    where_sql = " AND ".join(where)

    base_from = f"""
        FROM {table} d
        LEFT JOIN ({usage}) u ON u.id = d.{id_col}
        WHERE {where_sql}
    """

    with engine.connect() as conn:
        total = conn.execute(
            text(f"SELECT COUNT(*) {base_from}"), params
        ).scalar_one()

        rows = conn.execute(
            text(f"""
                SELECT d.{id_col} AS id, d.{name_col} AS name,
                       d.is_reference AS is_reference, COALESCE(u.cnt, 0) AS mentions
                {base_from}
                ORDER BY {sort_col} {dir_sql}, d.{id_col} ASC
                LIMIT :limit OFFSET :offset
            """),
            {**params, "limit": int(limit), "offset": int(offset)},
        ).mappings().all()

    return [dict(r) for r in rows], int(total)


def set_reference(dimension_name: str, ids: list[int], value: bool) -> int:
    table = f"dim_{dimension_name}"
    id_col = f"{dimension_name}_id"
    with engine.begin() as conn:
        result = conn.execute(
            text(f"UPDATE {table} SET is_reference = :val WHERE {id_col} = ANY(:ids)"),
            {"val": bool(value), "ids": list(ids)},
        )
        return result.rowcount


def rename_record(dimension_name: str, record_id: int, new_name: str) -> None:
    table = f"dim_{dimension_name}"
    id_col = f"{dimension_name}_id"
    name_col = dimension_name
    with engine.begin() as conn:
        conn.execute(
            text(f"UPDATE {table} SET {name_col} = :name WHERE {id_col} = :id"),
            {"name": new_name, "id": record_id},
        )


def delete_records(dimension_name: str, relation_type: str, ids: list[int]) -> int:
    """Удаление мусорных значений. Слитые в них записи блокируют удаление (их сначала отменить)."""
    id_col = f"{dimension_name}_id"
    dim_table = f"dim_{dimension_name}"
    mapping_table = f"mapping_dim_{dimension_name}"
    log_table = f"match_log_{dimension_name}"
    ids = list(ids)

    with engine.begin() as conn:
        merged = conn.execute(
            text(f"SELECT count(*) FROM {dim_table} WHERE merged_into = ANY(:ids)"), {"ids": ids}
        ).scalar_one()
        if merged:
            raise ValueError("В эти записи уже слиты другие; сначала отмените слияния в журнале.")

        conn.execute(text(f"""
            DELETE FROM {log_table}
            WHERE mapping_id IN (SELECT mapping_id FROM {mapping_table} WHERE {id_col} = ANY(:ids))
        """), {"ids": ids})
        conn.execute(
            text(f"DELETE FROM {mapping_table} WHERE {id_col} = ANY(:ids)"), {"ids": ids}
        )

        if relation_type == "bridge":
            bridge_table = f"bridge_vacancy_{dimension_name}"
            conn.execute(
                text(f"DELETE FROM {bridge_table} WHERE {id_col} = ANY(:ids)"), {"ids": ids}
            )
        elif relation_type == "fact":
            conn.execute(
                text(f"UPDATE fact_vacancy SET {id_col} = NULL WHERE {id_col} = ANY(:ids)"),
                {"ids": ids},
            )
        elif relation_type == "language_bridge":
            conn.execute(
                text("DELETE FROM bridge_vacancy_language WHERE language_id = ANY(:ids)"),
                {"ids": ids},
            )
        elif relation_type == "language_level_bridge":
            conn.execute(
                text("DELETE FROM bridge_vacancy_language WHERE language_level_id = ANY(:ids)"),
                {"ids": ids},
            )
        elif relation_type == "country_dim":
            conn.execute(
                text("UPDATE dim_location SET country_id = 0 WHERE country_id = ANY(:ids)"),
                {"ids": ids},
            )
        else:
            raise ValueError(f"Неизвестный relation_type: {relation_type}")

        result = conn.execute(
            text(f"DELETE FROM {dim_table} WHERE {id_col} = ANY(:ids)"), {"ids": ids}
        )
        return result.rowcount




def _start_run(conn, run_config: dict) -> int:
    return conn.execute(text("""
        INSERT INTO normalization_run (component, code_version, config, finished_at)
        VALUES ('nlp', :ver, CAST(:cfg AS jsonb), now())
        RETURNING run_id
    """), {"ver": os.getenv("ASH_CODE_VERSION"), "cfg": json.dumps(run_config, ensure_ascii=False)}).scalar_one()


def _name(conn, dimension_name: str, entity_id: int) -> str | None:
    return conn.execute(
        text(f"SELECT {dimension_name} FROM dim_{dimension_name} WHERE {dimension_name}_id = :id"),
        {"id": entity_id},
    ).scalar_one_or_none()


def _resolve(conn, dimension_name: str, entity_id: int) -> int:
    """Конечная запись цепочки merged_into (цепочки не длиннее одного шага, но проверяем)."""
    seen = set()
    cur = entity_id
    while cur not in seen:
        seen.add(cur)
        nxt = conn.execute(
            text(f"SELECT merged_into FROM dim_{dimension_name} WHERE {dimension_name}_id = :id"),
            {"id": cur},
        ).scalar_one_or_none()
        if nxt is None:
            return cur
        cur = nxt
    raise ValueError(f"Цикл в merged_into для {dimension_name}:{entity_id}")


def _record_decision(conn, *, run_id, dimension, cand_id, golden_id, method, decision,
                     score=None, features=None, decided_by=None, parent=None) -> int | None:
    params = {
        "run": run_id, "parent": parent, "d": dimension,
        "c": cand_id, "cv": _name(conn, dimension, cand_id) or "",
        "g": golden_id, "gv": _name(conn, dimension, golden_id) or "",
        "m": method, "s": score,
        "f": json.dumps(features, ensure_ascii=False) if features else None,
        "dec": decision, "by": decided_by,
    }
    sql = """
        INSERT INTO link_decision (run_id, parent_decision_id, dimension, candidate_id, candidate_value,
                                   target_id, target_value, method, score, features, decision, decided_by)
        VALUES (:run, :parent, :d, :c, :cv, :g, :gv, :m, :s, CAST(:f AS jsonb), :dec, :by)
    """
    if decision == "rejected":
        sql += " ON CONFLICT (dimension, candidate_id, target_id) WHERE decision = 'rejected' AND reverted_at IS NULL DO NOTHING"
    return conn.execute(text(sql + " RETURNING decision_id"), params).scalar_one_or_none()


def _item(conn, decision_id, kind, **kw):
    conn.execute(text("""
        INSERT INTO link_decision_item (decision_id, kind, vacancy_id, mapping_id, new_mapping_id, entity_id, extra)
        VALUES (:d, :k, :v, :m, :nm, :e, CAST(:x AS jsonb))
    """), {
        "d": decision_id, "k": kind, "v": kw.get("vacancy_id"), "m": kw.get("mapping_id"),
        "nm": kw.get("new_mapping_id"), "e": kw.get("entity_id"),
        "x": json.dumps(kw["extra"]) if kw.get("extra") is not None else None,
    })


def _bulk_items(conn, sql: str, params: dict):
    """INSERT ... SELECT в link_decision_item одним запросом."""
    conn.execute(text(sql), params)


def _merge(conn, dimension_name: str, relation_type: str, cand_id: int, golden_id: int,
           decision_id: int, run_id: int, score, decided_by) -> None:
    """Неразрушающее слияние cand -> golden. Все изменения пишутся в link_decision_item."""
    id_col = f"{dimension_name}_id"
    dim_table = f"dim_{dimension_name}"
    mapping_table = f"mapping_dim_{dimension_name}"
    p = {"c": cand_id, "g": golden_id, "dec": decision_id, "run": run_id, "s": score}

    cand_maps = conn.execute(text(f"""
        SELECT mapping_id, mapped_value FROM {mapping_table} WHERE {id_col} = :c AND is_active
    """), p).fetchall()
    for mapping_id, mapped_value in cand_maps:
        existing = conn.execute(text(f"""
            SELECT mapping_id, is_active FROM {mapping_table} WHERE {id_col} = :g AND mapped_value = :mv
        """), {**p, "mv": mapped_value}).fetchone()
        if existing is None:
            new_id = conn.execute(text(f"""
                INSERT INTO {mapping_table} ({id_col}, mapped_value, is_canonical, origin, method, run_id, link_score)
                VALUES (:g, :mv, false, 'nlp_merge', 'nlp', :run, :s)
                RETURNING mapping_id
            """), {**p, "mv": mapped_value}).scalar_one()
            extra = None
        elif not existing[1]:
            conn.execute(text(f"""
                UPDATE {mapping_table} SET is_active = true, deactivated_at = NULL WHERE mapping_id = :m
            """), {"m": existing[0]})
            new_id, extra = existing[0], {"reactivated": True}
        else:
            new_id, extra = None, None
        conn.execute(text(f"""
            UPDATE {mapping_table} SET is_active = false, deactivated_at = now() WHERE mapping_id = :m
        """), {"m": mapping_id})
        _item(conn, decision_id, "mapping_moved", mapping_id=mapping_id, new_mapping_id=new_id, extra=extra)

    if relation_type == "bridge":
        bridge = f"bridge_vacancy_{dimension_name}"
        _bulk_items(conn, f"""
            INSERT INTO link_decision_item (decision_id, kind, vacancy_id)
            SELECT :dec,
                   CASE WHEN EXISTS (SELECT 1 FROM {bridge} b2 WHERE b2.vacancy_id = b.vacancy_id AND b2.{id_col} = :g)
                        THEN 'bridge_dropped' ELSE 'bridge_moved' END,
                   b.vacancy_id
            FROM {bridge} b WHERE b.{id_col} = :c
        """, p)
        conn.execute(text(f"""
            INSERT INTO {bridge} (vacancy_id, {id_col})
            SELECT vacancy_id, :g FROM {bridge} WHERE {id_col} = :c
            ON CONFLICT DO NOTHING
        """), p)
        conn.execute(text(f"DELETE FROM {bridge} WHERE {id_col} = :c"), p)

    elif relation_type == "fact":
        _bulk_items(conn, f"""
            INSERT INTO link_decision_item (decision_id, kind, vacancy_id)
            SELECT :dec, 'fact_updated', vacancy_id FROM fact_vacancy WHERE {id_col} = :c
        """, p)
        conn.execute(text(f"UPDATE fact_vacancy SET {id_col} = :g WHERE {id_col} = :c"), p)

    elif relation_type in ("language_bridge", "language_level_bridge"):
        own, other = ("language_id", "language_level_id") if relation_type == "language_bridge" \
            else ("language_level_id", "language_id")
        _bulk_items(conn, f"""
            INSERT INTO link_decision_item (decision_id, kind, vacancy_id, entity_id)
            SELECT :dec,
                   CASE WHEN EXISTS (SELECT 1 FROM bridge_vacancy_language b2
                                     WHERE b2.vacancy_id = b.vacancy_id AND b2.{own} = :g AND b2.{other} = b.{other})
                        THEN 'bridge_dropped' ELSE 'bridge_moved' END,
                   b.vacancy_id, b.{other}
            FROM bridge_vacancy_language b WHERE b.{own} = :c
        """, p)
        conn.execute(text(f"""
            INSERT INTO bridge_vacancy_language (vacancy_id, {own}, {other})
            SELECT vacancy_id, :g, {other} FROM bridge_vacancy_language WHERE {own} = :c
            ON CONFLICT DO NOTHING
        """), p)
        conn.execute(text(f"DELETE FROM bridge_vacancy_language WHERE {own} = :c"), p)

    elif relation_type == "country_dim":
        # Одноимённые локации сливаются каскадно, остальные переносятся к эталону.
        dupes = conn.execute(text("""
            SELECT c.location_id, g.location_id
            FROM dim_location c
            JOIN dim_location g ON g.location = c.location AND g.country_id = :g AND g.merged_into IS NULL
            WHERE c.country_id = :c AND c.merged_into IS NULL
        """), p).fetchall()
        for cand_loc, gold_loc in dupes:
            child = _record_decision(conn, run_id=run_id, dimension="location", cand_id=cand_loc,
                                     golden_id=gold_loc, method="cascade", decision="accepted",
                                     decided_by=decided_by, parent=decision_id)
            _merge(conn, "location", "bridge", cand_loc, gold_loc, child, run_id, None, decided_by)
        _bulk_items(conn, """
            INSERT INTO link_decision_item (decision_id, kind, entity_id)
            SELECT :dec, 'parent_moved', location_id FROM dim_location
            WHERE country_id = :c AND merged_into IS NULL
        """, p)
        conn.execute(text(
            "UPDATE dim_location SET country_id = :g WHERE country_id = :c AND merged_into IS NULL"), p)
    else:
        raise ValueError(f"Неизвестный relation_type: {relation_type}")

    _bulk_items(conn, f"""
        INSERT INTO link_decision_item (decision_id, kind, entity_id)
        SELECT :dec, 'merged_redirect', {id_col} FROM {dim_table} WHERE merged_into = :c
    """, p)
    conn.execute(text(f"UPDATE {dim_table} SET merged_into = :g WHERE merged_into = :c"), p)

    conn.execute(text(f"""
        UPDATE {dim_table} SET merged_into = :g, merged_at = now() WHERE {id_col} = :c
    """), p)


def apply_decisions(dimension_name: str, relation_type: str, merges: list[dict],
                    rejections: list[dict], run_config: dict, decided_by: str = "operator") -> dict:
    """Принятые пары сливаются, отклонённые запоминаются. Одна транзакция, один запуск."""
    with engine.begin() as conn:
        run_id = _start_run(conn, {**run_config, "dimension": dimension_name})
        applied = 0
        for m in merges:
            cand_id = int(m["candidate_id"])
            golden_id = _resolve(conn, dimension_name, int(m["golden_id"]))
            if _resolve(conn, dimension_name, cand_id) != cand_id or cand_id == golden_id:
                continue  # кандидат уже слит в этом же пакете или совпадает с эталоном
            dec = _record_decision(
                conn, run_id=run_id, dimension=dimension_name, cand_id=cand_id, golden_id=golden_id,
                method="nlp", decision="accepted", score=m.get("score"),
                features=m.get("features"), decided_by=decided_by,
            )
            _merge(conn, dimension_name, relation_type, cand_id, golden_id, dec, run_id,
                   m.get("score"), decided_by)
            applied += 1
        rejected = 0
        for r in rejections:
            dec = _record_decision(
                conn, run_id=run_id, dimension=dimension_name, cand_id=int(r["candidate_id"]),
                golden_id=int(r["golden_id"]), method="nlp", decision="rejected",
                score=r.get("score"), features=r.get("features"), decided_by=decided_by,
            )
            rejected += dec is not None
    return {"run_id": run_id, "applied": applied, "rejected": rejected}




def _revert_items(conn, dimension_name: str, relation_type: str, decision_id: int, cand_id: int, golden_id: int):
    id_col = f"{dimension_name}_id"
    dim_table = f"dim_{dimension_name}"
    mapping_table = f"mapping_dim_{dimension_name}"
    p = {"c": cand_id, "g": golden_id, "dec": decision_id}

    conn.execute(text(f"""
        UPDATE {dim_table} SET merged_into = NULL, merged_at = NULL WHERE {id_col} = :c
    """), p)
    conn.execute(text(f"""
        UPDATE {dim_table} d SET merged_into = :c
        FROM link_decision_item i
        WHERE i.decision_id = :dec AND i.kind = 'merged_redirect' AND d.{id_col} = i.entity_id
    """), p)

    if relation_type == "bridge":
        bridge = f"bridge_vacancy_{dimension_name}"
        conn.execute(text(f"""
            INSERT INTO {bridge} (vacancy_id, {id_col})
            SELECT vacancy_id, :c FROM link_decision_item
            WHERE decision_id = :dec AND kind IN ('bridge_moved', 'bridge_dropped')
            ON CONFLICT DO NOTHING
        """), p)
        conn.execute(text(f"""
            DELETE FROM {bridge} b USING link_decision_item i
            WHERE i.decision_id = :dec AND i.kind = 'bridge_moved'
              AND b.vacancy_id = i.vacancy_id AND b.{id_col} = :g
        """), p)
    elif relation_type == "fact":
        conn.execute(text(f"""
            UPDATE fact_vacancy f SET {id_col} = :c
            FROM link_decision_item i
            WHERE i.decision_id = :dec AND i.kind = 'fact_updated'
              AND f.vacancy_id = i.vacancy_id AND f.{id_col} = :g
        """), p)
    elif relation_type in ("language_bridge", "language_level_bridge"):
        own, other = ("language_id", "language_level_id") if relation_type == "language_bridge" \
            else ("language_level_id", "language_id")
        conn.execute(text(f"""
            INSERT INTO bridge_vacancy_language (vacancy_id, {own}, {other})
            SELECT vacancy_id, :c, entity_id FROM link_decision_item
            WHERE decision_id = :dec AND kind IN ('bridge_moved', 'bridge_dropped')
            ON CONFLICT DO NOTHING
        """), p)
        conn.execute(text(f"""
            DELETE FROM bridge_vacancy_language b USING link_decision_item i
            WHERE i.decision_id = :dec AND i.kind = 'bridge_moved'
              AND b.vacancy_id = i.vacancy_id AND b.{own} = :g AND b.{other} = i.entity_id
        """), p)
    elif relation_type == "country_dim":
        conn.execute(text("""
            UPDATE dim_location l SET country_id = :c
            FROM link_decision_item i
            WHERE i.decision_id = :dec AND i.kind = 'parent_moved' AND l.location_id = i.entity_id
        """), p)

    rows = conn.execute(text("""
        SELECT mapping_id, new_mapping_id, extra FROM link_decision_item
        WHERE decision_id = :dec AND kind = 'mapping_moved' ORDER BY item_id DESC
    """), p).fetchall()
    for mapping_id, new_mapping_id, _extra in rows:
        if new_mapping_id is not None:
            # Копию у эталона не удаляем: на неё ссылается match_log.
            conn.execute(text(f"""
                UPDATE {mapping_table} SET is_active = false, deactivated_at = now() WHERE mapping_id = :m
            """), {"m": new_mapping_id})
        conn.execute(text(f"""
            UPDATE {mapping_table} SET is_active = true, deactivated_at = NULL WHERE mapping_id = :m
        """), {"m": mapping_id})


def revert_decision(decision_id: int, reverted_by: str = "operator") -> dict:
    with engine.begin() as conn:
        d = conn.execute(text("""
            SELECT decision_id, dimension, candidate_id, target_id, decision, reverted_at, parent_decision_id
            FROM link_decision WHERE decision_id = :id FOR UPDATE
        """), {"id": decision_id}).mappings().fetchone()
        if d is None:
            raise ValueError(f"Решение {decision_id} не найдено")
        if d["reverted_at"] is not None:
            raise ValueError("Решение уже отменено")
        if d["parent_decision_id"] is not None:
            raise ValueError("Каскадное слияние отменяется вместе с родительским решением")

        if d["decision"] == "accepted":
            dim = d["dimension"]
            target_merged = conn.execute(text(
                f"SELECT merged_into FROM dim_{dim} WHERE {dim}_id = :g"), {"g": d["target_id"]}).scalar_one_or_none()
            if target_merged is not None:
                raise ValueError("Эталон этого слияния позже сам был слит; сначала отмените более позднее слияние")
            relation_type = config.DIMENSIONS[dim]["relation_type"]
            _revert_items(conn, dim, relation_type, d["decision_id"], d["candidate_id"], d["target_id"])
            children = conn.execute(text("""
                SELECT decision_id, dimension, candidate_id, target_id FROM link_decision
                WHERE parent_decision_id = :id AND reverted_at IS NULL ORDER BY decision_id DESC
            """), {"id": decision_id}).fetchall()
            for cid, cdim, ccand, ctarget in children:
                _revert_items(conn, cdim, "bridge", cid, ccand, ctarget)
            conn.execute(text("""
                UPDATE link_decision SET reverted_at = now(), reverted_by = :by
                WHERE decision_id = :id OR parent_decision_id = :id
            """), {"id": decision_id, "by": reverted_by})
        else:
            conn.execute(text("""
                UPDATE link_decision SET reverted_at = now(), reverted_by = :by WHERE decision_id = :id
            """), {"id": decision_id, "by": reverted_by})
    return {"reverted": decision_id}


def list_decisions(dimension_name: str | None, limit: int = 100, offset: int = 0) -> tuple[list[dict], int]:
    where = "parent_decision_id IS NULL" + (" AND dimension = :d" if dimension_name else "")
    params = {"d": dimension_name, "limit": int(limit), "offset": int(offset)}
    with engine.connect() as conn:
        total = conn.execute(text(f"SELECT count(*) FROM link_decision WHERE {where}"), params).scalar_one()
        rows = conn.execute(text(f"""
            SELECT decision_id, dimension, candidate_value, target_value, decision, score,
                   decided_at, reverted_at
            FROM link_decision WHERE {where}
            ORDER BY decision_id DESC LIMIT :limit OFFSET :offset
        """), params).mappings().all()
    out = []
    for r in rows:
        r = dict(r)
        r["decided_at"] = r["decided_at"].isoformat(timespec="seconds") if r["decided_at"] else None
        r["reverted_at"] = r["reverted_at"].isoformat(timespec="seconds") if r["reverted_at"] else None
        out.append(r)
    return out, int(total)
