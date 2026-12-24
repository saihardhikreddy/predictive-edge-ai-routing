import unittest

from simulation.link_predictor import LinkPredictor, calibration, metrics


class LinkPredictorTest(unittest.TestCase):
    def test_metrics_auc_extremes(self):
        self.assertEqual(metrics([(0.9, 1), (0.8, 1), (0.2, 0), (0.3, 0)])["auc"], 1.0)
        self.assertEqual(metrics([(0.1, 1), (0.2, 1), (0.9, 0), (0.8, 0)])["auc"], 0.0)

    def test_learns_that_fading_links_break(self):
        lp = LinkPredictor()
        t = 0.0
        # many episodes: a stable peer at -60 dBm, and a peer that fades from -70 by 4 dB/s then vanishes
        for ep in range(60):
            for k in range(8):
                heard = {"stable": -60.0}
                if k < 6:
                    heard["fade"] = -70.0 - 4.0 * k
                lp.observe(t, heard)
                t += 1.0
        lp.observe(t, {"stable": -60.0, "fade": -70.0}); t += 1
        lp.observe(t, {"stable": -60.0, "fade": -74.0}); t += 1
        lp.observe(t, {"stable": -60.0, "fade": -78.0})
        self.assertLess(lp.predict("fade", t), lp.predict("stable", t))
        d = metrics(lp.scored["trend"])
        self.assertGreater(d["auc"], 0.8)

    def test_no_prediction_sees_its_own_future(self):
        lp = LinkPredictor()
        lp.observe(0.0, {"a": -60.0})
        lp.observe(1.0, {"a": -60.0})
        self.assertTrue(lp.pending)  # waiting for its label
        self.assertEqual(len(lp.scored["trend"]), 0)

    def test_metrics_score_breaks_as_the_positive_class(self):
        # Two links that broke (y=0) and two that survived; one break is caught, one missed.
        d = metrics([(0.2, 0), (0.7, 0), (0.9, 1), (0.4, 1)])
        self.assertEqual(d["n"], 4)
        self.assertAlmostEqual(d["break_rate"], 0.5)
        self.assertAlmostEqual(d["precision"], 0.5)   # p < 0.5: (0.2, break) right, (0.4, survived) wrong
        self.assertAlmostEqual(d["recall"], 0.5)      # (0.7, break) missed
        self.assertAlmostEqual(d["f1"], 0.5)
        self.assertAlmostEqual(d["brier"], (0.04 + 0.49 + 0.01 + 0.36) / 4)
        # Surviving links ranked above breaking ones in 3 of the 4 pairs.
        self.assertAlmostEqual(d["auc"], 0.75)

    def test_metrics_edge_cases(self):
        self.assertEqual(metrics([]), {})
        self.assertEqual(metrics([(0.5, 0), (0.5, 1)])["auc"], 0.5)   # a tie counts half
        only_survivors = metrics([(0.9, 1), (0.8, 1)])
        self.assertNotEqual(only_survivors["auc"], only_survivors["auc"])  # nan: no breaks to rank
        self.assertEqual(only_survivors["recall"], 0.0)
        # p of exactly 0 or 1 on the wrong side is clamped, not log(0)
        self.assertLess(metrics([(1.0, 0), (0.0, 1)])["log_loss"], 15)

    def test_a_link_lost_inside_the_horizon_is_labelled_broken(self):
        lp = LinkPredictor(horizon_s=3.0)
        for t in range(3):
            lp.observe(float(t), {"a": -60.0})
        lp.observe(3.0, {})                       # gone at t=3, inside 1 + 3
        lp.observe(10.0, {})                      # past every horizon: all labels resolved
        self.assertFalse(lp.pending)
        self.assertEqual(lp.resolved, 2)          # the predictions made at t=1 and t=2
        self.assertEqual(lp.survived, 0)

    def test_calibration_bins(self):
        bins = calibration([(0.1, 0), (0.15, 0), (0.9, 1), (0.95, 1)], bins=5)
        self.assertEqual(len(bins), 2)


if __name__ == "__main__":
    unittest.main()
