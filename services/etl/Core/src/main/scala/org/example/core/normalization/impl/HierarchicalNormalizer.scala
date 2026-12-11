package org.example.core.normalization.impl

import org.apache.spark.sql.functions._
import org.apache.spark.sql.{DataFrame, Dataset, SparkSession}
import org.example.core.adapter.database.DataBaseAdapter
import org.example.core.config.database.{DimCountryDef, DimLocationDef, MappingCountryDef, MappingLocationDef}
import org.example.core.config.model.structures.FuzzyMatchSettings
import org.example.core.etl.model.{Vacancy, VacancyColumns}
import org.example.core.normalization.api.BaseNormalizer
import org.example.core.normalization.impl.HierarchicalNormalizer._
import org.example.core.normalization.model.NormalizationColumns._
import org.example.core.normalization.model.NormalizersEnum.LOCATIONS
import org.example.core.normalization.model.{MatchLogPart, NormCandidate, NormalizationOutput}
import org.example.core.normalization.service.NormalizeService
import org.example.core.util.CheckpointSupport._

class HierarchicalNormalizer(spark: SparkSession,
                             dbAdapter: DataBaseAdapter,
                             childSettings: FuzzyMatchSettings,
                             parentSettings: FuzzyMatchSettings,
                             runId: Option[Long] = None) extends BaseNormalizer {

  import spark.implicits._

  private val countryNormalizeService = new NormalizeService(spark, dbAdapter, parentSettings, DimCountryDef, MappingCountryDef, runId = runId)
  private val locationNormalizeService = new NormalizeService(spark, dbAdapter, childSettings, DimLocationDef, MappingLocationDef, runId = runId)

  override def process(vacancies: Dataset[Vacancy], withCreate: Boolean): NormalizationOutput = {
    val rawData = vacancies.toDF()
      .select(
        col(VacancyColumns.EXTERNAL_ID),
        posexplode_outer(col(VacancyColumns.LOCATIONS)).as(Seq(POS, LOC_STRUCT))
      )
      .filter(col(LOC_STRUCT).isNotNull)
      .withColumn(UNIQUE_ID, concat(col(VacancyColumns.EXTERNAL_ID), lit("_"), col(POS)))
      .cache()

    val countriesData = rawData.select(
      col(UNIQUE_ID).as(ENTITY_ID),
      col(LOC_STRUCT).getField(VacancyColumns.COUNTRY).cast("string").as(RAW_VALUE),
      lit(null).cast("string").as(PARENT_ID)
    ).filter(col(RAW_VALUE).isNotNull).as[NormCandidate]

    val normalizedCountries = countryNormalizeService.mapSimple(countriesData, withCreate)

    // Площадка может не передать страну (Хабр) или город (GetMatch): страну берём
    // из известных локаций города, а без города локацией становится страна.
    val locationsData = rawData
      .join(normalizedCountries.matches.toDF(), col(UNIQUE_ID) === col(ENTITY_ID), "left")
      .join(loadKnownCityCountries(), lower(trim(cityCol)) === col(KNOWN_CITY), "left")
      .select(
        col(VacancyColumns.EXTERNAL_ID).as(ENTITY_ID), // Сразу берем внешний ID
        coalesce(
          nullif(trim(cityCol), lit("")),
          col(LOC_STRUCT).getField(VacancyColumns.COUNTRY).cast("string")
        ).as(RAW_VALUE),
        coalesce(col(MAPPED_ID), col(KNOWN_COUNTRY), lit(UNKNOWN_COUNTRY_ID)).cast("string").as(PARENT_ID)
      ).filter(col(RAW_VALUE).isNotNull).as[NormCandidate]

    val normalizedLocations = locationNormalizeService.mapSimple(locationsData, withCreate)

    val countryLog = normalizedCountries.log.toDF()
      .join(rawData.select(col(UNIQUE_ID), col(VacancyColumns.EXTERNAL_ID)), col(ENTITY_ID) === col(UNIQUE_ID))
      .select(
        col(VacancyColumns.EXTERNAL_ID).as(ENTITY_ID),
        col(MAPPING_ID),
        col(RAW_VALUE),
        col(SCORE),
        col(METHOD)
      )
      .distinct()
      .reliableCheckpoint()

    val mappings = normalizedLocations.matches.toDF()
      .groupBy(ENTITY_ID)
      .agg(collect_list(MAPPED_ID).as(LOCATIONS.mappedIdCol))

    rawData.unpersist(blocking = false)

    NormalizationOutput(
      mappings = mappings,
      matchLogs = Seq(
        MatchLogPart(MappingCountryDef.matchLogDef, countryLog),
        MatchLogPart(MappingLocationDef.matchLogDef, normalizedLocations.log.toDF())
      )
    )
  }

  /** Известные пары город-страна для площадок, которые страну не передают. */
  private def loadKnownCityCountries(): DataFrame =
    dbAdapter.loadQuery(
      spark,
      s"""
         |SELECT lower(trim(${DimLocationDef.entityName})) as $KNOWN_CITY,
         |       min(${DimLocationDef.parentId.get}) as $KNOWN_COUNTRY
         |FROM ${DimLocationDef.meta.tableName}
         |WHERE ${DimLocationDef.parentId.get} <> $UNKNOWN_COUNTRY_ID
         |GROUP BY 1
         |HAVING count(DISTINCT ${DimLocationDef.parentId.get}) = 1
         |""".stripMargin
    )
}

object HierarchicalNormalizer {
  private val POS = "pos"
  private val LOC_STRUCT = "loc_struct"
  private val UNIQUE_ID = "uniqueId"
  private val KNOWN_CITY = "known_city_key"
  private val KNOWN_COUNTRY = "known_country_id"
  private val UNKNOWN_COUNTRY_ID = 0L

  /** Город из локации площадки; null, если города нет. */
  private def cityCol = col(LOC_STRUCT).getField(VacancyColumns.LOCATION).cast("string")
}
