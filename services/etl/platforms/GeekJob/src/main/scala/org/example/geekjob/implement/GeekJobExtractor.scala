package org.example.geekjob.implement

import org.apache.spark.sql.{Dataset, SparkSession}
import org.example.core.adapter.web.WebAdapter
import org.example.core.etl.Extractor

/** Листинг отдаёт JSON: /vacancies/{page}?format=json, по 100 вакансий. */
class GeekJobExtractor(apiBaseUrl: String,
                       pageLimit: Int,
                       netPartition: Int,
                       rawPartitions: Int) extends Extractor {

  override def extract(spark: SparkSession, webAdapter: WebAdapter): Dataset[String] = {

    import spark.implicits._

    spark.createDataset((1 to pageLimit).map(page => GeekJobExtractor.listURL(apiBaseUrl, page)))
      .repartition(netPartition)
      .mapPartitions(part => part.flatMap(url => webAdapter.readBodyOrNone(url)))
      .repartition(rawPartitions)
  }

  /** Снятая вакансия содержит пометку "перемещена в архив". */
  override def filterActiveVacancies(spark: SparkSession, activeIds: Dataset[String], webAdapter: WebAdapter): Dataset[String] = {
    import spark.implicits._

    val _apiBaseUrl = apiBaseUrl

    activeIds.repartition(netPartition).mapPartitions(part => part.flatMap(id =>
      webAdapter.readBodyOrNone(GeekJobExtractor.vacURL(_apiBaseUrl, id)) match {
        case Some(body) if body.contains("Эта вакансия была перемещена в архив.") => Some(id)
        case _ => None
      }
    ))
  }
}

private object GeekJobExtractor {

  private def listURL(apiBaseUrl: String, page: Int): String = s"$apiBaseUrl/vacancies/$page?format=json"

  private def vacURL(apiBaseUrl: String, code: String): String = s"$apiBaseUrl/vacancy/$code"
}
