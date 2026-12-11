package org.example.core.normalization.engine.similarity.impl

import org.apache.spark.sql.functions.col
import org.example.SparkEnv
import org.example.core.config.model.structures.FuzzyMatchSettings
import org.scalatest.flatspec.AnyFlatSpec
import org.scalatest.matchers.should.Matchers
import org.scalatest.prop.TableDrivenPropertyChecks

/**
 * Эталонные значения посчитаны Python-переносом (research/ash_research: level1.score — v0,
 * algos.l1_v1 — текущая версия), который сверен с оценками ETL в базе (tests/test_level1_parity.py).
 */
class DefaultSimilarityStrategyTest extends AnyFlatSpec with SparkEnv with Matchers with TableDrivenPropertyChecks {

  import spark.implicits._

  private val skillV1 = FuzzyMatchSettings(0.85, 1.0, 0.5, 0.5, 2)
  private val skillV0 = skillV1.copy(numberBonus = true, shortTokenGuard = false)

  private def score(settings: FuzzyMatchSettings, a: String, b: String): Double = {
    val s = new DefaultSimilarityStrategy(settings)
    Seq((a, b)).toDF("a", "b")
      .select(s.calculateScore(s.buildFeatures(col("a")), s.buildFeatures(col("b"))))
      .as[Double].head()
  }

  "DefaultSimilarityStrategy" should "match the Python port for v0 and v1" in {
    val cases = Table(
      ("a", "b", "v0", "v1"),
      ("_2d_ _арт_", "_2_ _кс_", 0.975, 0.0),                                        // бонус за «2»
      ("_плк_ _программирован_", "_плис_ _программирован_", 0.892419, 0.0),         // короткие слова
      ("_adod_ _indesign_", "_adob_ _indesign_", 0.908088, 0.908088),               // опечатка остаётся
      ("_14_ _postgresql_", "_15_ _postgresql_", 0.0, 0.0),                         // разные версии
      ("_платформ_ _рахработк_", "_платформ_ _разработк_", 0.927273, 0.927273)
    )
    forAll(cases) { (a, b, v0, v1) =>
      score(skillV0, a, b) shouldBe v0 +- 1e-5
      score(skillV1, a, b) shouldBe v1 +- 1e-5
    }
  }

  "ScoringAlgorithms.shortTokenConflict" should "ignore digits and one-edit typos" in {
    val df = Seq(
      ("_1с_ _8_", "_1с_ _9_", false),
      ("_adod_ _x_", "_adob_ _x_", false),
      ("_b_ _тест_", "_web_ _тест_", true)
    ).toDF("a", "b", "expected")
    val got = df.select(
      ScoringAlgorithms.shortTokenConflict(ScoringAlgorithms.words(col("a")), ScoringAlgorithms.words(col("b"))),
      col("expected")
    ).as[(Boolean, Boolean)].collect()
    got.foreach { case (g, e) => g shouldBe e }
  }
}
