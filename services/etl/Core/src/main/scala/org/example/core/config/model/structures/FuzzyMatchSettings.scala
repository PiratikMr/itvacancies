package org.example.core.config.model.structures

case class FuzzyMatchSettings(
                               minScoreThreshold: Double,

                               numberPenalty: Double,
                               ngramWeight: Double,
                               levenshteinWeight: Double,
                               ngramSize: Int,
                               // true: совпадение чисел повышает оценку (поведение v0)
                               numberBonus: Boolean = false,
                               // true: пары с разными короткими словами не совпадают
                               shortTokenGuard: Boolean = true
                             )
