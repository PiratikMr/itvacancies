package org.example.getmatch.implement

import org.example.SparkEnv
import org.example.core.etl.model.Vacancy
import org.scalatest.flatspec.AnyFlatSpec
import org.scalatest.matchers.should.Matchers

class GetMatchTransformerTest extends AnyFlatSpec with SparkEnv with Matchers {

  import spark.implicits._

  private val transformer = new GetMatchTransformer(null, null)

  private def run(json: String): Vacancy = {
    val rows = transformer.toRows(spark, Seq(json).toDS())
    transformer.transform(spark, rows).collect().head
  }

  "GetMatchTransformer" should "read skills, locations and work format from the current API (skills_objects, location_requirements)" in {
    val v = run(
      """{"id": 1, "position": "Data Engineer", "published_at": "2026-12-05T10:00:00", "url": "/vacancies/1",
        | "company": {"name": "Acme"},
        | "skills_objects": [{"name": "Python", "slug": "python"}, {"name": " SQL ", "slug": "sql"}, {"name": "", "slug": "x"}],
        | "location_requirements": [
        |   {"city": "Москва", "country": "Россия", "format": "remote"},
        |   {"city": "Москва", "country": "Россия", "format": "hybrid"},
        |   {"city": "", "country": "Россия", "format": "office"},
        |   {"city": "Весь мир", "country": "", "format": "relocation_company"}
        | ]}""".stripMargin.replace("\n", " "))

    v.skills shouldBe Seq("Python", "SQL")
    v.schedules.toSet shouldBe Set("Удалённо", "Гибрид", "На месте работодателя")
    v.locations.map(l => (l.location, l.country)).toSet shouldBe Set((Some("Москва"), Some("Россия")), (None, Some("Россия")))
  }

  it should "keep reading the legacy fields (stack, display_locations, remote_options) when they are present" in {
    val v = run(
      """{"id": 2, "position": "Go Developer", "published_at": "2026-03-05T10:00:00", "url": "/vacancies/2",
        | "company": {"name": "Acme"}, "stack": ["Go / Kafka", "Docker"], "remote_options": "anywhere",
        | "display_locations": [{"city": "Казань", "country": "Россия"}],
        | "skills_objects": [{"name": "Ignored"}]}""".stripMargin.replace("\n", " "))

    v.skills shouldBe Seq("Go", "Kafka", "Docker")
    v.schedules shouldBe Seq("Удаленная работа")
    v.locations.map(l => (l.location, l.country)) shouldBe Seq((Some("Казань"), Some("Россия")))
  }
}
