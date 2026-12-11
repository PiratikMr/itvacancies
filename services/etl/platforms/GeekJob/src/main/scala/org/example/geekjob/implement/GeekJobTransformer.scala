package org.example.geekjob.implement

import org.apache.spark.sql._
import org.apache.spark.sql.functions._
import org.apache.spark.sql.types._
import org.example.core.adapter.database.DataBaseAdapter
import org.example.core.config.model.structures.FuzzyMatcherConf
import org.example.core.etl.Transformer
import org.example.core.etl.model.{Language, NormalizationResult, Vacancy, VacancyColumns}
import org.example.core.normalization.api.NormalizationTask.Exact
import org.example.core.normalization.model.NormalizersEnum._
import org.example.core.normalization.service.NormalizationOrchestrator

/** Разбор JSON-листинга GeekJob. */
class GeekJobTransformer(currDate: String,
                         dbAdapter: DataBaseAdapter,
                         fuzzyConf: FuzzyMatcherConf) extends Transformer {

  override def toRows(spark: SparkSession, rawDS: Dataset[String]): DataFrame =
    spark.read.json(rawDS)
      .select(explode(col("data")).as("v"))
      .select(col("v.*"))
      .filter(col("link").isNotNull)

  override def transform(spark: SparkSession, df: DataFrame): Dataset[Vacancy] = {
    import spark.implicits._

    val cyrillic = "[А-Яа-яЁё]"

    df.select(
        regexp_extract(col("link"), "([0-9a-f]{24})\\s*$", 1).as(VacancyColumns.EXTERNAL_ID),
        lit("GeekJob").as(VacancyColumns.PLATFORM),
        col("company").as(VacancyColumns.EMPLOYER),
        currencyCol.as(VacancyColumns.CURRENCY),
        lit(null).cast(StringType).as(VacancyColumns.EXPERIENCE),

        col("salary.details.min").cast(DoubleType).as(VacancyColumns.SALARY_FROM),
        col("salary.details.max").cast(DoubleType).as(VacancyColumns.SALARY_TO),
        lit(null).cast(DoubleType).as(VacancyColumns.LATITUDE),
        lit(null).cast(DoubleType).as(VacancyColumns.LONGITUDE),

        to_timestamp(col("date"), "yyyy-MM-dd").as(VacancyColumns.PUBLISHED_AT),
        col("position").as(VacancyColumns.TITLE),
        col("description").as(VacancyColumns.DESCRIPTION),
        col("link").as(VacancyColumns.URL),

        schedulesCol.as(VacancyColumns.SCHEDULES),
        employmentsCol.as(VacancyColumns.EMPLOYMENTS),
        locationsCol.as(VacancyColumns.LOCATIONS),

        // Кириллица в keywords это сферы, латиница это навыки.
        filter(coalesce(col("keywords"), typedLit(Seq.empty[String])), k => k.rlike(cyrillic))
          .as(VacancyColumns.FIELDS),
        filter(coalesce(col("keywords"), typedLit(Seq.empty[String])), k => !k.rlike(cyrillic))
          .as(VacancyColumns.SKILLS),
        coalesce(col("experience"), typedLit(Seq.empty[String])).as(VacancyColumns.GRADES),
        typedLit(Seq.empty[Language]).as(VacancyColumns.LANGUAGES)
      )
      .filter(length(col(VacancyColumns.EXTERNAL_ID)) === 24)
      .filter(col(VacancyColumns.PUBLISHED_AT).isNotNull)
      .as[Vacancy]
  }

  override def normalize(spark: SparkSession, transformedData: Dataset[Vacancy]): NormalizationResult = {

    new NormalizationOrchestrator(spark, dbAdapter, fuzzyConf)
      .normalize(Seq(
        CURRENCY,
        EMPLOYER,
        FIELDS,
        LOCATIONS,
        PLATFORM,
        SKILLS,
        GRADES,
        Exact(EMPLOYMENTS),
        Exact(SCHEDULES)
      ), transformedData)
  }

  private def currencyCol: Column = {
    val cur = col("salary.details.cur")
    when(cur === "₽", lit("RUB"))
      .when(cur === "$", lit("USD"))
      .when(cur === "€", lit("EUR"))
      .when(cur === "₸", lit("KZT"))
      .when(cur === "£", lit("GBP"))
      .otherwise(lit(null).cast(StringType))
  }

  private def schedulesCol: Column = array_compact(
    array(
      when(col("jobFormat.remote") === true, lit("Удалённо")).otherwise(lit(null).cast(StringType)),
      when(col("jobFormat.inhouse") === true, lit("На\u00A0месте работодателя")).otherwise(lit(null).cast(StringType))
    )
  )

  private def employmentsCol: Column = array_compact(
    array(
      when(col("jobFormat.parttime") === true, lit("Частичная")).otherwise(lit(null).cast(StringType))
    )
  )

  /** "Москва, Россия" даёт город и страну, "Россия" только страну. */
  private def locationsCol: Column = functions.transform(
    array_compact(array(nullif(trim(col("location")), lit("")))),
    (loc: Column) => {
      val parts = split(loc, ",\\s*")
      struct(
        when(size(parts) > 1, trim(element_at(parts, 1)))
          .otherwise(lit(null).cast(StringType)).as(VacancyColumns.LOCATION),
        trim(element_at(parts, -1)).as(VacancyColumns.COUNTRY)
      )
    }
  )
}
