package org.example.habrcareer.implement

import org.apache.spark.sql.{Dataset, SparkSession}
import org.example.core.adapter.web.WebAdapter
import org.example.core.adapter.web.impl.sttp.model.HttpError
import org.example.core.etl.Extractor

class HabrExtractor(
                     apiBaseUrl: String,
                     vacsPageLimit: Int,
                     vacsPerPage: Int,
                     netRepartition: Int,
                     rawPartition: Int
                   ) extends Extractor {

  override def extract(spark: SparkSession, webService: WebAdapter): Dataset[String] = {
    import spark.implicits._

    val totalVacs: Int = math.min(vacsPageLimit * vacsPerPage, {
      val body: String = webService.readBodyOrNone(
        HabrExtractor.vacanciesURL(apiBaseUrl, 1, 0)
      ).getOrElse(s"""{"totalPages":0}""")
      """"totalPages"\s*:\s*(\d+)""".r.findFirstMatchIn(body).get.group(1).toInt
    })

    val urlsDS: Dataset[String] = (0 to (totalVacs / vacsPerPage))
      .map(page => HabrExtractor.vacanciesURL(apiBaseUrl, vacsPerPage, page))
      .toDS()
      .repartition(netRepartition)

    urlsDS.mapPartitions(part => part.flatMap(url => {
      webService.readBodyOrNone(url)
    })).repartition(rawPartition)
  }

  /** Снятая вакансия отдаёт 410 или 404. */
  override def filterActiveVacancies(spark: SparkSession, activeIds: Dataset[String], webService: WebAdapter): Dataset[String] = {
    import spark.implicits._

    val _apiBaseUrl = apiBaseUrl
    val _netRepartition = netRepartition

    activeIds.repartition(_netRepartition).mapPartitions(part => part.flatMap(id =>
      webService.execute(HabrExtractor.vacancyURL(_apiBaseUrl, id)) match {
        case Left(HttpError(410, _)) => Some(id)
        case Left(HttpError(404, _)) => Some(id)
        case _ => None
      }
    ))
  }
}

private object HabrExtractor {
  private def vacanciesURL(apiBaseUrl: String, perPage: Int, page: Int): String =
    s"$apiBaseUrl/frontend/vacancies?sort=date&type=all&per_page=$perPage&page=$page"

  /** Страница вакансии на основном домене, API на /api. */
  private def vacancyURL(apiBaseUrl: String, id: String): String =
    s"${apiBaseUrl.stripSuffix("/api")}/vacancies/$id"
}