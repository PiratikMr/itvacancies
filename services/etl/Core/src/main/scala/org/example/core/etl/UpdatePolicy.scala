package org.example.core.etl

/**
 * Как площадка проверяет, что вакансия ещё открыта. Логика у площадок разная, поэтому режим
 * выбирает сама площадка в своём Main, а не общий ETL-пайплайн.
 */
sealed trait UpdatePolicy

object UpdatePolicy {

  /** Опросить до `limit` открытых вакансий и закрыть те, что сняты (HTTP на каждую). */
  case class CheckLiveness(limit: Int) extends UpdatePolicy

  /**
   * Площадка не умеет проверять отдельную вакансию: закрываем до `limit` открытых вакансий
   * старше `days` дней одним запросом, без обращения к сайту.
   */
  case class ExpireAfter(days: Int, limit: Int) extends UpdatePolicy
}
