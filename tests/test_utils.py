from flockwave.concurrency import RTTEstimator


class TestRTTEstimator:
    def test_no_estimate_before_first_sample(self):
        estimator = RTTEstimator()
        assert estimator.srtt is None
        assert estimator.rttvar is None

    def test_samples_update_estimate(self):
        """Adds samples and checks SRTT and RTTVAR against the formulas of
        RFC 6298.
        """
        estimator = RTTEstimator()

        estimator.add_sample(0.5)
        assert estimator.srtt == 0.5
        assert estimator.rttvar == 0.25

        # RTTVAR = 0.75 * 0.25 + 0.25 * abs(0.5 - 0.5) = 0.1875
        # SRTT = 0.875 * 0.5 + 0.125 * 0.5 = 0.5
        estimator.add_sample(0.5)
        assert estimator.srtt == 0.5
        assert estimator.rttvar == 0.1875

        # RTTVAR = 0.75 * 0.1875 + 0.25 * abs(0.5 - 2.0) = 0.515625
        # SRTT = 0.875 * 0.5 + 0.125 * 2.0 = 0.6875
        estimator.add_sample(2.0)
        assert estimator.srtt == 0.6875
        assert estimator.rttvar == 0.515625
