package org.example.core.etl.utils

import org.apache.spark.sql.functions.{col, split}
import org.example.SparkEnv
import org.scalatest.flatspec.AnyFlatSpec
import org.scalatest.matchers.should.Matchers
import org.scalatest.prop.TableDrivenPropertyChecks

class VacancySanitizerTest extends AnyFlatSpec with SparkEnv with Matchers with TableDrivenPropertyChecks {

  import spark.implicits._

  "SkillSeparators" should "keep slash compounds and split real lists" in {
    val cases = Table(
      ("raw", "expected"),
      ("CI/CD", Seq("CI/CD")),
      ("TCP/IP", Seq("TCP/IP")),
      ("A/B тесты", Seq("A/B тесты")),
      ("Windows 10/11", Seq("Windows 10/11")),
      ("Frontend / Backend", Seq("Frontend", "Backend")),
      ("Java, Kotlin; Scala", Seq("Java", " Kotlin", " Scala")),
      ("Docker•Kubernetes", Seq("Docker", "Kubernetes"))
    )
    forAll(cases) { (raw, expected) =>
      val got = Seq(raw).toDF("s").select(split(col("s"), VacancySanitizer.SkillSeparators)).as[Seq[String]].head()
      got shouldBe expected
    }
  }
}
