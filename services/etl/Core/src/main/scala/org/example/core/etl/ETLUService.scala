package org.example.core.etl

import com.typesafe.scalalogging.LazyLogging
import org.apache.spark.sql.functions.{coalesce, col, current_timestamp, lit}
import org.apache.spark.sql.{DataFrame, Dataset, SparkSession}
import org.example.core.adapter.database.DataBaseAdapter
import org.example.core.adapter.storage.StorageAdapter
import org.example.core.adapter.web.WebAdapter
import org.example.core.etl.impl.{VacancyLoader, VacancyUpdater}
import org.example.core.etl.model.ETLParts.{Extract, TransformLoad, Update}
import org.example.core.etl.model.{ETLParts, NormalizationResult, VacancyColumns}
import org.example.core.etl.utils.VacancySanitizer
import org.example.core.util.CheckpointSupport._

import scala.util.{Failure, Success}

class ETLUService(
                   spark: SparkSession,
                   dbAdapter: DataBaseAdapter,
                   storageAdapter: StorageAdapter,
                   webAdapter: WebAdapter
                 ) extends LazyLogging {


  private val vacancyUpdater = new VacancyUpdater(spark, dbAdapter)

  private def extract(extractor: Extractor, folderName: String): Unit = {
    val rawDS = extractor.extract(spark, webAdapter)
    storageAdapter.writeText(rawDS, folderName)
  }

  private def transform(transformer: Transformer, folderName: String): NormalizationResult = {
    val rawDS: Dataset[String] = storageAdapter.readText(spark, folderName)
    val rawDF: DataFrame = transformer.toRows(spark, rawDS)

    val transformedDs = transformer.transform(spark, rawDF)
      .dropDuplicates(VacancyColumns.EXTERNAL_ID)
      .reliableCheckpoint()

    val finalTransformedDs = VacancySanitizer.applySanitize(transformedDs)

    val normalized = transformer.normalize(spark, finalTransformedDs)

    normalized.copy(
      vacancies = normalized.vacancies
        .dropDuplicates(VacancyColumns.EXTERNAL_ID)
        .reliableCheckpoint()
    )
  }

  private def runUpdate(policy: UpdatePolicy, extractor: Extractor, platformName: String): Unit = policy match {

    case UpdatePolicy.CheckLiveness(limit) =>
      val activeIds = vacancyUpdater.getOpenVacancies(limit, platformName)
        .reliableCheckpoint()

      val unActiveIds = extractor.filterActiveVacancies(spark, activeIds, webAdapter)
        .reliableCheckpoint()

      saveLiveness(activeIds, unActiveIds, platformName)

      vacancyUpdater.closeVacancies(unActiveIds, platformName)

    case UpdatePolicy.ExpireAfter(days, limit) =>
      vacancyUpdater.closeExpiredVacancies(days, limit, platformName)
  }


  private def saveLiveness(checkedIds: Dataset[String], unActiveIds: Dataset[String], platformName: String): Unit = {

    val unActiveDf = unActiveIds.toDF(VacancyColumns.EXTERNAL_ID)
      .dropDuplicates(VacancyColumns.EXTERNAL_ID)
      .withColumn(ETLUService.IS_ALIVE, lit(false))

    val livenessDf = checkedIds.toDF(VacancyColumns.EXTERNAL_ID)
      .join(unActiveDf, Seq(VacancyColumns.EXTERNAL_ID), "left")
      .withColumn(ETLUService.IS_ALIVE, coalesce(col(ETLUService.IS_ALIVE), lit(true)))
      .withColumn(VacancyColumns.PLATFORM, lit(platformName))
      .withColumn(ETLUService.CHECKED_AT, current_timestamp())

    storageAdapter.write(livenessDf, ETLUService.ALIVE_FOLDER, withDate = true)
  }


  def run(
           etlPart: String,
           extractor: Extractor,
           transformer: Transformer,
           loader: Option[Loader] = None,
           update: Option[UpdatePolicy] = None,
           platformName: String,
           folderName: String = "Vacancies"
         ): Unit = {

    ETLParts.parse(etlPart) match {
      case Success(Extract) =>
        extract(extractor, folderName)

      case Success(TransformLoad) =>
        val df = transform(transformer, folderName)
        loader.getOrElse(new VacancyLoader(dbAdapter)).load(spark, df)

      case Success(Update) =>
        update match {
          case Some(policy) => runUpdate(policy, extractor, platformName)
          case None =>
            logger.error("Ошибка запуска ETL: для процесса Update не передана политика обновления")
        }

      case Failure(e) =>

        logger.error(s"Ошибка запуска ETL: ${e.getMessage}")

        throw e
    }
  }
}

object ETLUService {

  private val ALIVE_FOLDER = "Alive"

  private val IS_ALIVE = "isAlive"
  private val CHECKED_AT = "checkedAt"
}
