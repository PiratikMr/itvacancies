package org.example.core.config.model.structures

import org.example.core.normalization.model.NormalizersEnum.NormalizerType

case class FuzzyMatcherConf(
                             private val configs: Map[NormalizerType, FuzzyMatchSettings]
                           ) {

  def get(normalizerType: NormalizerType): FuzzyMatchSettings = {
    configs(normalizerType)
  }

  /** Веса и пороги справочников в JSON для normalization_run.config. */
  def toJson: String = configs.toSeq
    .map { case (t, s) => t.toString.toLowerCase -> s }
    .sortBy(_._1)
    .map { case (name, s) =>
      s""""$name":{"minScoreThreshold":${s.minScoreThreshold},"numberPenalty":${s.numberPenalty},""" +
        s""""ngramWeight":${s.ngramWeight},"levenshteinWeight":${s.levenshteinWeight},"ngramSize":${s.ngramSize}}"""
    }
    .mkString("{", ",", "}")

}
