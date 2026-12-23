"""Utility classes for the other modules of the package."""

__all__ = ("RTTEstimator",)


class RTTEstimator:
    """Estimates the round-trip time of a single link from measured samples, as
    described in section 2 of RFC 6298.

    The estimator keeps a smoothed round-trip time (SRTT) and its variation
    (RTTVAR). The first sample initializes SRTT to the sample and RTTVAR to half
    of it. Each further sample updates them as follows:

        RTTVAR = (1 - beta) * RTTVAR + beta * abs(SRTT - RTT)
        SRTT = (1 - alpha) * SRTT + alpha * RTT

    The default values of the smoothing factors are the same as in TCP.
    """

    alpha: float
    """The smoothing factor of the SRTT estimate."""

    beta: float
    """The smoothing factor of the RTTVAR estimate."""

    srtt: float | None
    """The smoothed round-trip time, in seconds; ``None`` until the first sample."""

    rttvar: float | None
    """The variation of the round-trip time, in seconds; ``None`` until the first
    sample.
    """

    def __init__(self, *, alpha: float = 1 / 8, beta: float = 1 / 4):
        self.alpha = alpha
        self.beta = beta
        self.srtt = None
        self.rttvar = None

    def add_sample(self, rtt: float) -> None:
        """Updates the estimate with a measured round-trip time.

        Args:
            rtt: the measured round-trip time, in seconds
        """
        if self.srtt is None or self.rttvar is None:
            self.srtt = rtt
            self.rttvar = rtt / 2
        else:
            self.rttvar = (1 - self.beta) * self.rttvar + self.beta * abs(
                self.srtt - rtt
            )
            self.srtt = (1 - self.alpha) * self.srtt + self.alpha * rtt
