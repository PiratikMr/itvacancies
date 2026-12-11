package org.example.core.etl

import org.apache.spark.sql.{Dataset, SparkSession}
import org.example.core.adapter.web.WebAdapter

trait Extractor {

  def extract(spark: SparkSession, webService: WebAdapter): Dataset[String]

  /** Id снятых вакансий; нужен только для UpdatePolicy.CheckLiveness. */
  def filterActiveVacancies(spark: SparkSession, activeIds: Dataset[String], webService: WebAdapter): Dataset[String] =
    throw new UnsupportedOperationException(
      "Площадка не умеет проверять вакансии по одной - используйте UpdatePolicy.ExpireAfter"
    )

}
