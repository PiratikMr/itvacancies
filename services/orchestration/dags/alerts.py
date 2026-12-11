"""Письмо о падении задачи: карточка запуска, ошибка, хвост лога и лог вложением."""
from __future__ import annotations

import glob
import html
import logging
import os
import re

from airflow.utils.email import send_email

log = logging.getLogger(__name__)

LOG_DIR = "/opt/airflow/logs"
LOG_TAIL_LINES = 120
MAX_LOG_CHARS = 20_000
MAX_ATTACH_BYTES = 2 * 1024 * 1024

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _log_path(ti) -> str | None:
    """Путь к логу попытки по шаблону Airflow."""
    pattern = os.path.join(
        LOG_DIR,
        f"dag_id={ti.dag_id}",
        f"run_id={ti.run_id}",
        f"task_id={ti.task_id}",
        "attempt=*.log",
    )
    paths = sorted(glob.glob(pattern))
    return paths[-1] if paths else None


def _read_log(ti) -> str:
    path = _log_path(ti)
    if not path:
        return ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return ANSI.sub("", f.read())
    except OSError:
        return ""


def _recipients(ti) -> list[str]:
    to = getattr(ti, "email", None) or []
    if isinstance(to, str):
        return [to]
    return [address for address in to if address]


def _duration(ti) -> str:
    try:
        if ti.start_date and ti.end_date:
            return str(ti.end_date - ti.start_date).split(".")[0]
    except Exception:  # noqa: BLE001
        pass
    return "—"


def render_body(context: dict, log_text: str) -> str:
    """HTML письма. Вынесено отдельно, чтобы можно было проверить без отправки."""
    ti = context["ti"]
    dag_run = context.get("dag_run")
    exception = context.get("exception")

    rows = [
        ("DAG", ti.dag_id),
        ("Задача", ti.task_id),
        ("Запуск", ti.run_id),
        ("Логическая дата", str(getattr(dag_run, "logical_date", "—"))),
        ("Попытка", f"{ti.try_number} из {ti.max_tries}"),
        ("Длительность", _duration(ti)),
        ("Хост", getattr(ti, "hostname", "") or "—"),
        ("Оператор", getattr(context.get("task"), "task_type", "—")),
    ]
    table = "".join(
        f"<tr><td style='padding:2px 12px 2px 0;color:#666'>{html.escape(k)}</td>"
        f"<td style='padding:2px 0'><code>{html.escape(str(v))}</code></td></tr>"
        for k, v in rows
    )

    error = html.escape(str(exception) if exception else "исключение не передано")

    tail = log_text[-MAX_LOG_CHARS:] if log_text else "лог задачи не найден"
    tail = html.escape(tail)

    return f"""
    <html><body style="font-family:-apple-system,Segoe UI,Roboto,sans-serif;font-size:14px">
      <h3 style="margin:0 0 12px">Упала задача <code>{html.escape(ti.dag_id)}.{html.escape(ti.task_id)}</code></h3>
      <table style="border-collapse:collapse;margin-bottom:12px">{table}</table>
      <p style="margin:8px 0"><a href="{html.escape(ti.log_url)}">Открыть лог в Airflow</a></p>
      <h4 style="margin:16px 0 6px">Ошибка</h4>
      <pre style="background:#f6f8fa;padding:10px;border-radius:6px;white-space:pre-wrap">{error}</pre>
      <h4 style="margin:16px 0 6px">Хвост лога (последние строки)</h4>
      <pre style="background:#f6f8fa;padding:10px;border-radius:6px;white-space:pre-wrap;font-size:12px">{tail}</pre>
    </body></html>
    """


def notify_failure(context: dict) -> None:
    """on_failure_callback: шлёт письмо с логом вместо стандартной заглушки Airflow."""
    ti = context["ti"]
    to = _recipients(ti)
    if not to:
        log.warning("Некому отправлять письмо о падении %s.%s: пустой список email", ti.dag_id, ti.task_id)
        return

    log_text = _read_log(ti)
    exception = context.get("exception")
    short_error = (str(exception).splitlines() or ["ошибка"])[0][:120]

    retry_note = " (будет повтор)" if ti.try_number < ti.max_tries else ""
    subject = f"[A.S.H] {ti.dag_id}.{ti.task_id} упал{retry_note}: {short_error}"

    files = None
    if log_text and len(log_text.encode("utf-8")) <= MAX_ATTACH_BYTES:
        files = [(f"{ti.dag_id}.{ti.task_id}.log", log_text.encode("utf-8"))]

    try:
        send_email(to=to, subject=subject, html_content=render_body(context, log_text), files=files)
    except Exception:  # noqa: BLE001
        log.exception("Не удалось отправить письмо о падении %s.%s", ti.dag_id, ti.task_id)
