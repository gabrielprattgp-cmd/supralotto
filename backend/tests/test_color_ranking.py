import random
import unittest

from services.color_ranking import rank_color_combinations


COLORS = "RBGYWP"


def round_data(dice, picks=(None, None, None), strategy=""):
    return {"dice": tuple(dice), "picks": picks, "strategy": strategy}


class ColorRankingTests(unittest.TestCase):
    def test_short_history_keeps_measured_fair_prior(self):
        sets, metrics = rank_color_combinations([round_data("RBG")], COLORS)
        self.assertEqual(56, metrics["candidate_count"])
        self.assertEqual(3, len(set(sets)))
        self.assertEqual("fair", metrics["strategy"])
        self.assertAlmostEqual(6 / 216, metrics["primary_probability"], places=6)
        self.assertIsNone(metrics["holdout"]["fair"]["set1_interval95"])

    def test_holdout_does_not_promote_models(self):
        history = [round_data("RRR")] * 800
        sets, first = rank_color_combinations(history, COLORS)
        _, changed = rank_color_combinations(history[:600] + [round_data("BBB")] * 200, COLORS)
        self.assertEqual(tuple("RRR"), sets[0])
        self.assertNotEqual("fair", first["strategy"])
        self.assertEqual(first["strategy"], changed["strategy"])
        self.assertNotEqual(first["holdout"], changed["holdout"])
        self.assertGreater(first["holdout"]["ensemble"]["set1"], first["holdout"]["fair"]["set1"])

    def test_old_and_new_records_score_exact_partial_and_miss(self):
        records = [
            round_data("RGB", tuple("BGR"), "exact-v1:fair:0:BGR:BPW:BPY"),
            round_data("PPW", tuple("BPW"), "exact-v2:ensemble:1:BPW:PPW:BPY"),
            round_data("RRR", tuple("BPW")),
        ]
        _, metrics = rank_color_combinations(records, COLORS)
        self.assertEqual({"rounds": 3, "exact": 1, "partial": 1, "miss": 1}, metrics["rolling"][5])
        self.assertEqual(1, metrics["live"]["set1_hits"])
        self.assertEqual(2, metrics["live"]["top3_hits"])

    def test_seeded_fair_sample_reports_all_strategies(self):
        rng = random.Random(71)
        rounds = [round_data(rng.choices(COLORS, k=3)) for _ in range(1000)]
        _, metrics = rank_color_combinations(rounds, COLORS)
        self.assertEqual("fair", metrics["strategy"])
        self.assertEqual(250, metrics["holdout_rounds"])
        for method in ("position", "ensemble"):
            result = metrics["holdout"][method]
            self.assertGreaterEqual(result["top3"], result["set1"])
            self.assertLessEqual(result["primary_brier"], 1)
            lower, upper = result["set1_interval95"]
            self.assertLessEqual(lower, result["set1"] / 250)
            self.assertGreaterEqual(upper, result["set1"] / 250)


if __name__ == "__main__":
    unittest.main()
