import dataclasses

from flask import Flask, jsonify, render_template, request
from sqlalchemy.exc import IntegrityError

import config
import db_ops
import lexical

app = Flask(__name__)

_matcher = None


def get_matcher():
    global _matcher
    if _matcher is None:
        from matcher import HybridMatcher
        _matcher = HybridMatcher()
    return _matcher


def _dimensions_payload() -> list[dict]:
    thresholds = config.load_thresholds()
    out = []
    for name, conf in config.DIMENSIONS.items():
        try:
            ref_count, cand_count = db_ops.get_counts(name)
            error = None
        except Exception as e:
            ref_count, cand_count = 0, 0
            error = str(e)
        out.append({
            "name": name,
            "label": conf["label"],
            "relation_type": conf["relation_type"],
            "threshold": thresholds[name],
            "ref_count": ref_count,
            "cand_count": cand_count,
            "error": error,
        })
    return out


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/dimensions", methods=["GET"])
def api_dimensions():
    return jsonify({"ok": True, "dimensions": _dimensions_payload()})


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    return jsonify({"ok": True, "dimensions": _dimensions_payload()})


@app.route("/api/match", methods=["POST"])
def api_match():
    body = request.get_json(force=True)
    dim_name = body.get("dimension")
    threshold = body.get("threshold")

    if dim_name not in config.DIMENSIONS:
        return jsonify({"ok": False, "error": f"Неизвестное измерение: {dim_name}"}), 400

    if threshold is None:
        return jsonify({"ok": False, "error": "Не указан threshold"}), 400

    threshold = float(threshold)
    config.save_threshold(dim_name, threshold)

    try:
        golden_records = db_ops.get_records(dim_name, is_reference=True)
        candidate_records = db_ops.get_records(dim_name, is_reference=False)
    except Exception as e:
        return jsonify({"ok": False, "error": f"Ошибка БД: {e}"}), 500

    if not golden_records or not candidate_records:
        return jsonify({
            "ok": True,
            "dimension": dim_name,
            "threshold": threshold,
            "groups": [],
            "stats": {
                "golden_count": len(golden_records),
                "candidate_count": len(candidate_records),
                "total_matches": 0,
            },
        })

    matcher = get_matcher()
    matcher.prepare_golden(golden_records)
    rejected = db_ops.get_rejected_pairs(dim_name)
    best_matches = matcher.match_all(candidate_records, threshold=threshold, rejected=rejected,
                                    dimension=dim_name)

    grouped: dict[str, dict] = {}
    total_matches = len(best_matches)
    for best in best_matches:
        key = best["golden_name"]
        if key not in grouped:
            grouped[key] = {
                "golden_id": best["golden_id"],
                "golden_name": best["golden_name"],
                "candidates": [],
            }
        grouped[key]["candidates"].append({
            "id": best["candidate_id"],
            "name": best["candidate_name"],
            "score": best["final_score"],
            "sem_score": best["sem_score"],
            "fuzz_score": best["fuzz_score"],
            "token_sort": best["token_sort"],
            "jaccard": best["jaccard"],
            "l1_score": best["l1_score"],
            "via": best["via"],
        })

    for g in grouped.values():
        g["candidates"].sort(key=lambda c: c["score"], reverse=True)

    groups = sorted(grouped.values(), key=lambda g: len(g["candidates"]), reverse=True)

    return jsonify({
        "ok": True,
        "dimension": dim_name,
        "threshold": threshold,
        "groups": groups,
        "stats": {
            "golden_count": len(golden_records),
            "candidate_count": len(candidate_records),
            "total_matches": total_matches,
        },
    })


def _pair_payload(items: list[dict]) -> list[dict]:
    """Пара из интерфейса: id, оценка и её слагаемые (сохраняются в link_decision.features)."""
    out = []
    for m in items:
        feats = {k: m[k] for k in ("sem_score", "l1_score", "via", "token_sort") if m.get(k) is not None}
        out.append({
            "candidate_id": m["candidate_id"],
            "golden_id": m["golden_id"],
            "score": m.get("score"),
            "features": feats or None,
        })
    return out


@app.route("/api/apply", methods=["POST"])
def api_apply():
    body = request.get_json(force=True)
    dim_name = body.get("dimension")
    merges = body.get("merges", [])
    rejections = body.get("rejections", [])

    if dim_name not in config.DIMENSIONS:
        return jsonify({"ok": False, "error": f"Неизвестное измерение: {dim_name}"}), 400

    if not merges and not rejections:
        return jsonify({"ok": False, "error": "Нет решений для сохранения."}), 400

    relation_type = config.DIMENSIONS[dim_name]["relation_type"]
    run_config = {
        "scheme": "cascade: l1_v1 >= l1.min_score OR cosine >= threshold",
        "model": config.SEMANTIC_MODEL_NAME,
        "threshold": body.get("threshold"),
        "l1": dataclasses.asdict(lexical.SETTINGS.get(dim_name, lexical.Settings())),
        "top_k": config.TOP_K,
    }

    try:
        res = db_ops.apply_decisions(
            dim_name, relation_type, _pair_payload(merges), _pair_payload(rejections), run_config
        )
    except Exception as e:
        return jsonify({"ok": False, "error": f"Ошибка при применении: {e}"}), 500

    return jsonify({"ok": True, **res})


@app.route("/api/decisions", methods=["GET"])
def api_decisions():
    dim_name = request.args.get("dimension") or None
    if dim_name is not None and dim_name not in config.DIMENSIONS:
        return jsonify({"ok": False, "error": f"Неизвестное измерение: {dim_name}"}), 400
    limit = min(max(_parse_int(request.args.get("limit"), 100), 1), 500)
    offset = max(_parse_int(request.args.get("offset"), 0), 0)
    try:
        rows, total = db_ops.list_decisions(dim_name, limit=limit, offset=offset)
    except Exception as e:
        return jsonify({"ok": False, "error": f"Ошибка БД: {e}"}), 500
    return jsonify({"ok": True, "rows": rows, "total": total, "limit": limit, "offset": offset})


@app.route("/api/decisions/revert", methods=["POST"])
def api_decisions_revert():
    body = request.get_json(force=True)
    decision_id = _parse_int(body.get("id"))
    if decision_id is None:
        return jsonify({"ok": False, "error": "Не указан id."}), 400
    try:
        res = db_ops.revert_decision(decision_id)
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 409
    except Exception as e:
        return jsonify({"ok": False, "error": f"Ошибка при отмене: {e}"}), 500
    return jsonify({"ok": True, **res})


def _parse_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@app.route("/api/records", methods=["GET"])
def api_records():
    dim_name = request.args.get("dimension")
    if dim_name not in config.DIMENSIONS:
        return jsonify({"ok": False, "error": f"Неизвестное измерение: {dim_name}"}), 400

    relation_type = config.DIMENSIONS[dim_name]["relation_type"]
    limit = min(max(_parse_int(request.args.get("limit"), 100), 1), 500)
    offset = max(_parse_int(request.args.get("offset"), 0), 0)

    try:
        rows, total = db_ops.list_records(
            dim_name,
            relation_type,
            search=request.args.get("search", "").strip(),
            ref_filter=request.args.get("ref", "all"),
            min_cnt=max(_parse_int(request.args.get("min"), 0), 0),
            max_cnt=_parse_int(request.args.get("max"), None),
            sort=request.args.get("sort", "mentions"),
            direction=request.args.get("dir", "desc"),
            limit=limit,
            offset=offset,
        )
    except Exception as e:
        return jsonify({"ok": False, "error": f"Ошибка БД: {e}"}), 500

    return jsonify({"ok": True, "rows": rows, "total": total, "limit": limit, "offset": offset})


@app.route("/api/records/verify", methods=["POST"])
def api_records_verify():
    body = request.get_json(force=True)
    dim_name = body.get("dimension")
    ids = body.get("ids", [])
    value = body.get("value")

    if dim_name not in config.DIMENSIONS:
        return jsonify({"ok": False, "error": f"Неизвестное измерение: {dim_name}"}), 400
    if not ids:
        return jsonify({"ok": False, "error": "Пустой список записей."}), 400
    if not isinstance(value, bool):
        return jsonify({"ok": False, "error": "Не указан value (bool)."}), 400

    try:
        updated = db_ops.set_reference(dim_name, ids, value)
    except Exception as e:
        return jsonify({"ok": False, "error": f"Ошибка БД: {e}"}), 500

    return jsonify({"ok": True, "updated": updated})


@app.route("/api/records/rename", methods=["POST"])
def api_records_rename():
    body = request.get_json(force=True)
    dim_name = body.get("dimension")
    record_id = body.get("id")
    new_name = (body.get("name") or "").strip()

    if dim_name not in config.DIMENSIONS:
        return jsonify({"ok": False, "error": f"Неизвестное измерение: {dim_name}"}), 400
    if record_id is None:
        return jsonify({"ok": False, "error": "Не указан id."}), 400
    if not new_name:
        return jsonify({"ok": False, "error": "Пустое название."}), 400

    try:
        db_ops.rename_record(dim_name, record_id, new_name)
    except IntegrityError:
        return jsonify({"ok": False, "error": f"Запись «{new_name}» уже существует."}), 409
    except Exception as e:
        return jsonify({"ok": False, "error": f"Ошибка БД: {e}"}), 500

    return jsonify({"ok": True})


@app.route("/api/records/delete", methods=["POST"])
def api_records_delete():
    body = request.get_json(force=True)
    dim_name = body.get("dimension")
    ids = body.get("ids", [])

    if dim_name not in config.DIMENSIONS:
        return jsonify({"ok": False, "error": f"Неизвестное измерение: {dim_name}"}), 400
    if not ids:
        return jsonify({"ok": False, "error": "Пустой список записей."}), 400

    relation_type = config.DIMENSIONS[dim_name]["relation_type"]
    try:
        deleted = db_ops.delete_records(dim_name, relation_type, ids)
    except ValueError as e:
        return jsonify({"ok": False, "error": str(e)}), 409
    except Exception as e:
        return jsonify({"ok": False, "error": f"Ошибка при удалении: {e}"}), 500

    return jsonify({"ok": True, "deleted": deleted})


if __name__ == "__main__":
    app.run(host=config.WEB_HOST, port=config.WEB_PORT, debug=True)
