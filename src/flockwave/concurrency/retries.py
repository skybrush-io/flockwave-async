"""Retry policies and a helper function to execute a fallible operation with
retries.

The module separates two concerns with different lifetimes:

- A `RetryPolicy` is an immutable description of the timeouts of the attempts of
  a single operation. Policies have no state and can be shared freely.

- An `AdaptiveTimeout` adapts the timeout of the first attempt of operations on a
  single link to the outcome of earlier attempts. `TCPRetransmissionTimeout`
  implements the algorithm of TCP: it derives the timeout from the estimate of an
  `RTTEstimator`, and keeps a backed-off timeout until a valid round-trip time
  sample arrives (RFC 6298).

`run_with_retries()` ties them together. Use one `AdaptiveTimeout` for each link,
shared by every operation on that link. For operations where the concept of a
link does not make sense, use `None` as the adaptive timeout.
"""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import TypeVar

from anyio import current_time, fail_after

from .utils import RTTEstimator

__all__ = (
    "AdaptiveTimeout",
    "ExponentialBackoffPolicy",
    "FixedRetryPolicy",
    "RetryPolicy",
    "run_with_retries",
    "TCPRetransmissionTimeout",
)


@dataclass(frozen=True)
class RetryPolicy(ABC):
    """Immutable description of the timeouts of the attempts of an operation.

    Policies have no state. You can share the same policy between any number of
    operations, including concurrent ones.
    """

    @abstractmethod
    def propose_timeouts(self, initial: float | None = None) -> Iterator[float]:
        """Proposes the timeout of each attempt of a single operation.

        Each call returns a new iterator that holds the state of one operation.
        The operation gives up when the iterator is exhausted.

        Args:
            initial: the timeout of the first attempt, typically the value of an
                `AdaptiveTimeout`. ``None`` means that the policy chooses the first
                timeout on its own.

        Yields:
            the timeout of each attempt, in seconds
        """
        ...


@dataclass(frozen=True)
class FixedRetryPolicy(RetryPolicy):
    """A retry policy that retries the operation a fixed number of times with the
    same timeout for each attempt.
    """

    timeout: float
    """The timeout of each attempt, in seconds, if no initial timeout is provided
    to the call to `propose_timeouts()`.
    """

    max_retries: int
    """The maximum number of retries after the first attempt."""

    def propose_timeouts(self, initial: float | None = None) -> Iterator[float]:
        timeout = self.timeout if initial is None else initial
        for _ in range(self.max_retries + 1):
            yield timeout


@dataclass(frozen=True)
class ExponentialBackoffPolicy(RetryPolicy):
    """A retry policy that multiplies the timeout by a constant factor after each
    attempt, optionally capped by a maximum timeout value.
    """

    timeout: float
    """The timeout of the first attempt, in seconds, if no initial timeout is provided
    in the call to `propose_timeouts()`.
    """

    max_retries: int | None = None
    """The number of retries after the first attempt; ``None`` means unlimited
    retries.
    """

    scale_factor: float = 2.0
    """The factor by which the timeout is multiplied after each attempt."""

    max_timeout: float | None = None
    """The maximum timeout of any attempt, in seconds, including the first one.
    ``None`` means no upper limit.
    """

    def propose_timeouts(self, initial: float | None = None) -> Iterator[float]:
        timeout = self._clamp(self.timeout if initial is None else initial)
        retries = 0
        while True:
            yield timeout
            if self.max_retries is not None and retries >= self.max_retries:
                return
            retries += 1
            timeout = self._clamp(timeout * self.scale_factor)

    def _clamp(self, timeout: float) -> float:
        return (
            min(timeout, self.max_timeout) if self.max_timeout is not None else timeout
        )


class AdaptiveTimeout(ABC):
    """Interface of objects that adapt the timeout of the first attempt of
    operations on a single link to the outcome of earlier attempts.

    `run_with_retries()` reads `value` before the first attempt of an operation,
    calls `notify_attempt()` before each attempt and calls `notify_success()` when
    the operation succeeds. Several operations may use the same object at the
    same time.
    """

    @property
    @abstractmethod
    def value(self) -> float | None:
        """The timeout of the first attempt of the next operation, in seconds;
        ``None`` lets the retry policy choose it.
        """
        ...

    @abstractmethod
    def notify_attempt(self, timeout: float) -> None:
        """Notifies the object that a new attempt of an operation is about to
        start.

        Args:
            timeout: the timeout of the attempt, in seconds
        """
        ...

    @abstractmethod
    def notify_success(self, rtt: float, *, retries: int) -> None:
        """Notifies the object that an operation finished successfully.

        Args:
            rtt: the time elapsed between the start of the first attempt and the
                reply, in seconds
            retries: the number of retries that the operation needed
        """
        ...


class TCPRetransmissionTimeout(AdaptiveTimeout):
    """Derives the timeout of the first attempt of operations on a single link
    from an `RTTEstimator`, as described in sections 2 and 5 of RFC 6298.

    The timeout is SRTT + max(G, K * RTTVAR), limited to the range from
    `min_timeout` to `max_timeout`, where G is the clock granularity.

    When an attempt with a longer timeout starts, typically a retry after a
    timeout, its timeout becomes the value of this object. It stays in effect
    until an operation without retries provides a valid round-trip time sample.
    Without this rule, a round-trip time above the first timeout would make every
    operation time out once, and retried operations never provide samples.
    Several concurrent attempts raise the value to the longest of their timeouts
    instead of compounding.

    Share one instance between every operation on the same link, and use separate
    instances for separate links.
    """

    estimator: RTTEstimator
    """The estimator of the round-trip time of the link."""

    min_timeout: float
    """The minimum timeout derived from the estimator, in seconds."""

    max_timeout: float | None
    """The maximum timeout, in seconds; ``None`` means no limit."""

    k: float
    """The multiplier of RTTVAR in the timeout formula."""

    granularity: float
    """The clock granularity, in seconds."""

    _backed_off: float | None
    """The longest timeout of the attempts since the last valid sample, if it is
    longer than the timeout derived from the estimator.
    """

    def __init__(
        self,
        *,
        min_timeout: float = 0.0,
        max_timeout: float | None = None,
        k: float = 4.0,
        granularity: float = 0.001,
        estimator: RTTEstimator | None = None,
    ):
        """Constructor.

        Args:
            min_timeout: the minimum timeout derived from the estimator, in
                seconds
            max_timeout: the maximum timeout, in seconds; ``None`` means no limit
            k: the multiplier of RTTVAR in the timeout formula
            granularity: the clock granularity, in seconds
            estimator: the estimator of the round-trip time of the link; ``None``
                creates a new one
        """
        self.estimator = estimator if estimator is not None else RTTEstimator()
        self.min_timeout = min_timeout
        self.max_timeout = max_timeout
        self.k = k
        self.granularity = granularity
        self._backed_off = None

    @property
    def value(self) -> float | None:
        """The timeout of the first attempt of the next operation, in seconds;
        ``None`` if there were no attempts and no samples yet.
        """
        if self._backed_off is not None:
            return self._backed_off
        return self._get_estimated_timeout()

    def notify_attempt(self, timeout: float) -> None:
        """Notifies the object that a new attempt of an operation is about to
        start.

        Args:
            timeout: the timeout of the attempt, in seconds
        """
        current = self.value
        if current is None or timeout > current:
            self._backed_off = self._clamp(timeout)

    def notify_success(self, rtt: float, *, retries: int) -> None:
        """Notifies the object that an operation finished successfully.

        Following Karn's algorithm, only operations without retries provide valid
        round-trip time samples: the reply of a retried operation cannot be
        matched to the attempt that triggered it. A valid sample updates the
        estimator and replaces any backed-off timeout with the estimate.

        Args:
            rtt: the time elapsed between the start of the first attempt and the
                reply, in seconds
            retries: the number of retries that the operation needed
        """
        if retries == 0:
            self.estimator.add_sample(rtt)
            self._backed_off = None

    def _clamp(self, timeout: float) -> float:
        if self.max_timeout is not None:
            timeout = min(timeout, self.max_timeout)
        return timeout

    def _get_estimated_timeout(self) -> float | None:
        srtt, rttvar = self.estimator.srtt, self.estimator.rttvar
        if srtt is None or rttvar is None:
            return None
        timeout = srtt + max(self.granularity, self.k * rttvar)
        return self._clamp(max(timeout, self.min_timeout))


T = TypeVar("T")


async def run_with_retries(
    func: Callable[[], Awaitable[T]],
    policy: RetryPolicy,
    *,
    adaptive_timeout: AdaptiveTimeout | None = None,
) -> T:
    """Runs an async function with retries according to the given policy.

    The function may be called concurrently with the same policy and the same
    adaptive timeout. Each call has its own retry budget.

    Args:
        func: The async function to run.
        policy: The retry policy that proposes the timeout of each attempt.
        adaptive_timeout: The adaptive timeout of the link that the function
            communicates over. When given, it provides the timeout of the first
            attempt and learns from every attempt and every success.

    Returns:
        The result of the function if it succeeds.

    Raises:
        TimeoutError: If the function fails after all retries.
    """
    initial = adaptive_timeout.value if adaptive_timeout is not None else None
    retries = 0
    error: TimeoutError | None = None

    start = current_time()
    for timeout in policy.propose_timeouts(initial):
        if adaptive_timeout is not None:
            adaptive_timeout.notify_attempt(timeout)
        try:
            with fail_after(timeout):
                result = await func()
        except TimeoutError as ex:
            error = ex
            retries += 1
        else:
            if adaptive_timeout is not None:
                adaptive_timeout.notify_success(current_time() - start, retries=retries)
            return result

    raise error or TimeoutError("The retry policy proposed no attempts")
