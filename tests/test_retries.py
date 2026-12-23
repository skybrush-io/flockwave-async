from dataclasses import FrozenInstanceError
from itertools import islice

from anyio import create_task_group, current_time, sleep
from pytest import approx, mark, raises

from flockwave.concurrency import (
    AdaptiveTimeout,
    ExponentialBackoffPolicy,
    FixedRetryPolicy,
    RTTEstimator,
    TCPRetransmissionTimeout,
    run_with_retries,
)


class LatentFunction:
    """A function that succeeds after a fixed latency and counts its attempts."""

    def __init__(self, latency: float):
        self.latency = latency
        self.attempts = 0

    async def __call__(self):
        self.attempts += 1
        await sleep(self.latency)
        return "Success"


class FunctionWithFixedFailureCount:
    """A function that fails a fixed number of times before succeeding."""

    def __init__(self, fail_count: int):
        self.fail_count = fail_count
        self.current_fail = 0

    async def __call__(self):
        if self.current_fail < self.fail_count:
            self.current_fail += 1
            raise TimeoutError()
        return "Success"


async def fallible_function():
    """A function that never finishes within any reasonable timeout."""
    await sleep(1000)


async def successful_function():
    """A function that succeeds immediately."""
    return "Success"


class TestFixedRetryPolicy:
    def test_proposes_same_timeout_for_each_attempt(self):
        policy = FixedRetryPolicy(timeout=0.5, max_retries=5)
        assert list(policy.propose_timeouts()) == [0.5] * 6

    def test_first_timeout_replaces_timeout_of_every_attempt(self):
        policy = FixedRetryPolicy(timeout=0.5, max_retries=2)
        assert list(policy.propose_timeouts(0.2)) == [0.2] * 3

    def test_is_immutable(self):
        policy = FixedRetryPolicy(timeout=0.5, max_retries=2)
        with raises(FrozenInstanceError):
            policy.timeout = 1.0  # ty:ignore[invalid-assignment]


class TestExponentialBackoffPolicy:
    def test_proposes_exponential_backoff(self):
        policy = ExponentialBackoffPolicy(timeout=1.0, max_retries=3)
        assert list(policy.propose_timeouts()) == [1.0, 2.0, 4.0, 8.0]

    def test_max_timeout(self):
        policy = ExponentialBackoffPolicy(timeout=1.0, max_retries=3, max_timeout=7.0)
        assert list(policy.propose_timeouts()) == [1.0, 2.0, 4.0, 7.0]

    def test_scale_factor(self):
        policy = ExponentialBackoffPolicy(
            timeout=1.0, max_retries=3, max_timeout=17.0, scale_factor=3.0
        )
        assert list(policy.propose_timeouts()) == [1.0, 3.0, 9.0, 17.0]

    def test_first_timeout_starts_sequence_and_is_limited(self):
        policy = ExponentialBackoffPolicy(timeout=1.0, max_retries=3, max_timeout=7.0)
        assert list(policy.propose_timeouts(0.5)) == [0.5, 1.0, 2.0, 4.0]
        assert list(policy.propose_timeouts(10.0)) == [7.0] * 4

    def test_unlimited_retries(self):
        policy = ExponentialBackoffPolicy(timeout=1.0, max_timeout=4.0)
        timeouts = list(islice(policy.propose_timeouts(), 10))
        assert timeouts == [1.0, 2.0] + [4.0] * 8

    def test_operations_are_independent(self):
        """Interleaves two operations of the same policy.

        Tests that each call of `propose_timeouts()` has its own state.
        """
        policy = ExponentialBackoffPolicy(timeout=1.0, max_retries=2)
        first, second = policy.propose_timeouts(), policy.propose_timeouts()
        assert [next(first), next(second), next(first), next(second)] == [
            1.0,
            1.0,
            2.0,
            2.0,
        ]


class TestTCPRetransmissionTimeout:
    def test_no_value_before_attempts_and_samples(self):
        assert TCPRetransmissionTimeout().value is None

    def test_value_derived_from_estimate(self):
        """Feeds valid samples and checks the timeout against the formula
        SRTT + max(G, K * RTTVAR) of RFC 6298.
        """
        rto = TCPRetransmissionTimeout()

        rto.notify_success(0.5, retries=0)
        assert rto.value == 0.5 + 4 * 0.25

        rto.notify_success(0.5, retries=0)
        assert rto.value == 0.5 + 4 * 0.1875

        rto.notify_success(2.0, retries=0)
        assert rto.value == 0.6875 + 4 * 0.515625

    def test_value_is_limited(self):
        rto = TCPRetransmissionTimeout(min_timeout=1.0, max_timeout=2.0)
        rto.notify_success(0.01, retries=0)
        assert rto.value == 1.0

        rto = TCPRetransmissionTimeout(min_timeout=1.0, max_timeout=2.0)
        rto.notify_success(5.0, retries=0)
        assert rto.value == 2.0

    def test_longer_attempt_backs_off(self):
        """Starts attempts with longer and shorter timeouts than the current
        value.

        Tests that only a longer timeout raises the value, up to the maximum.
        """
        rto = TCPRetransmissionTimeout(max_timeout=3.0)
        rto.notify_success(0.1, retries=0)
        estimated = rto.value

        rto.notify_attempt(0.1)
        assert rto.value == estimated

        rto.notify_attempt(0.8)
        assert rto.value == 0.8

        rto.notify_attempt(0.4)
        assert rto.value == 0.8

        rto.notify_attempt(10.0)
        assert rto.value == 3.0

    def test_karn_algorithm(self):
        """Reports a success with retries and one without.

        Tests that only the success without retries updates the estimate and
        replaces the backed-off timeout.
        """
        rto = TCPRetransmissionTimeout()
        rto.notify_attempt(0.8)

        rto.notify_success(0.1, retries=1)
        assert rto.estimator.srtt is None
        assert rto.value == 0.8

        rto.notify_success(0.1, retries=0)
        assert rto.estimator.srtt == 0.1
        assert rto.value == approx(0.1 + 4 * 0.05)

    def test_uses_given_estimator(self):
        estimator = RTTEstimator()
        rto = TCPRetransmissionTimeout(estimator=estimator)
        rto.notify_success(0.2, retries=0)
        assert rto.estimator is estimator
        assert estimator.srtt == 0.2


class TestRunWithRetries:
    async def test_successful_run(self, autojump_clock):
        policy = FixedRetryPolicy(timeout=0.5, max_retries=3)
        function = LatentFunction(0.1)
        assert await run_with_retries(function, policy) == "Success"
        assert function.attempts == 1

    async def test_fixed_failures(self, autojump_clock):
        """Runs two operations that fail twice before succeeding, with a policy
        that allows exactly two retries.

        Tests that both operations succeed, which means that each of them gets its
        own retry budget.
        """
        policy = FixedRetryPolicy(timeout=0.5, max_retries=2)
        for _ in range(2):
            function = FunctionWithFixedFailureCount(2)
            assert await run_with_retries(function, policy) == "Success"
            assert function.current_fail == 2

    async def test_failure_after_all_retries(self, autojump_clock):
        policy = FixedRetryPolicy(timeout=0.5, max_retries=2)
        function = LatentFunction(1.0)
        with raises(TimeoutError):
            await run_with_retries(function, policy)
        assert function.attempts == 3

    async def test_policy_without_attempts(self):
        policy = FixedRetryPolicy(timeout=0.5, max_retries=-1)
        with raises(TimeoutError):
            await run_with_retries(successful_function, policy)


class TestRunWithTCPRetransmissionTimeout:
    """Tests `run_with_retries()` with a `TCPRetransmissionTimeout`, as RFC 6298
    describes it.
    """

    @staticmethod
    def create_policy_and_rto() -> tuple[
        ExponentialBackoffPolicy, TCPRetransmissionTimeout
    ]:
        policy = ExponentialBackoffPolicy(timeout=0.1, max_retries=10, max_timeout=3)
        return policy, TCPRetransmissionTimeout(min_timeout=0.05, max_timeout=3)

    async def test_backoff_persists_until_valid_rtt_sample(self, autojump_clock):
        """Runs operations one after another on a link whose round-trip time is
        longer than the first timeout of the policy.

        Tests that the first operation backs off and that the next operation
        starts with the backed-off timeout. It succeeds at the first attempt and
        provides the first valid round-trip time sample.
        """
        policy, rto = self.create_policy_and_rto()
        attempts = []
        for _ in range(5):
            function = LatentFunction(0.15)
            await run_with_retries(function, policy, adaptive_timeout=rto)
            attempts.append(function.attempts)

        assert attempts == [2, 1, 1, 1, 1]
        rttvar = rto.estimator.rttvar
        assert rttvar is not None
        assert rto.estimator.srtt == approx(0.15)
        assert rto.value == approx(0.15 + 4 * rttvar)

    async def test_valid_rtt_sample_collapses_backoff(self, autojump_clock):
        """Backs off the timeout on a slow link, and runs a fast operation
        afterwards.

        Tests that the first valid sample replaces the backed-off timeout with the
        estimate from the sample.
        """
        policy, rto = self.create_policy_and_rto()
        await run_with_retries(LatentFunction(0.75), policy, adaptive_timeout=rto)
        assert rto.value == 0.8

        await run_with_retries(LatentFunction(0.01), policy, adaptive_timeout=rto)

        # SRTT + 4 * RTTVAR = 0.01 + 4 * 0.005, raised to the minimum
        assert rto.value == rto.min_timeout

    async def test_concurrent_timeouts_do_not_compound(self, autojump_clock):
        """Starts several operations at the same time on a slow link. Each of
        them times out once.

        Tests that the timeout backs off to the longest timeout that any operation
        needed, instead of doubling once per operation.
        """
        policy, rto = self.create_policy_and_rto()
        async with create_task_group() as tg:
            for _ in range(5):
                tg.start_soon(
                    lambda: run_with_retries(
                        LatentFunction(0.15), policy, adaptive_timeout=rto
                    )
                )

        assert rto.value == 0.2

    @mark.parametrize("use_rto", [False, True])
    async def test_operations_keep_their_own_retry_budget(
        self, autojump_clock, use_rto: bool
    ):
        """Runs an operation that never succeeds while other operations keep
        starting and succeeding with the same policy.

        Tests that the other operations cannot reset the retry budget of the
        failing operation. It must give up after one retry.
        """
        policy = FixedRetryPolicy(timeout=0.01, max_retries=1)
        rto = TCPRetransmissionTimeout() if use_rto else None
        failed_at = None

        async def fail():
            nonlocal failed_at
            with raises(TimeoutError):
                await run_with_retries(fallible_function, policy, adaptive_timeout=rto)
            failed_at = current_time()

        async with create_task_group() as tg:
            tg.start_soon(fail)
            for _ in range(10):
                tg.start_soon(
                    lambda: run_with_retries(
                        successful_function, policy, adaptive_timeout=rto
                    )
                )
                await sleep(0.005)

        assert failed_at is not None
        assert failed_at < 0.021


class RecordingAdaptiveTimeout(AdaptiveTimeout):
    """An adaptive timeout with a fixed value that records how it is used."""

    def __init__(self, value: float | None):
        self._value = value
        self.reads = 0
        self.attempts: list[float] = []
        self.successes: list[tuple[float, int]] = []

    @property
    def value(self) -> float | None:
        self.reads += 1
        return self._value

    def notify_attempt(self, timeout: float) -> None:
        self.attempts.append(timeout)

    def notify_success(self, rtt: float, *, retries: int) -> None:
        self.successes.append((rtt, retries))


class TestRunWithCustomAdaptiveTimeout:
    """Tests `run_with_retries()` with an `AdaptiveTimeout` that is not the TCP
    algorithm.
    """

    async def test_interface_contract(self, autojump_clock):
        """Runs an operation that fails twice before succeeding, with a custom
        adaptive timeout.

        Tests that `run_with_retries()` reads the value once to start the policy,
        reports every attempt with its timeout before it starts, and reports the
        success with the number of retries.
        """
        policy = ExponentialBackoffPolicy(timeout=1.0, max_retries=5)
        adaptive_timeout = RecordingAdaptiveTimeout(0.25)

        function = FunctionWithFixedFailureCount(2)
        await run_with_retries(function, policy, adaptive_timeout=adaptive_timeout)

        assert adaptive_timeout.reads == 1
        assert adaptive_timeout.attempts == [0.25, 0.5, 1.0]
        assert adaptive_timeout.successes == [(0.0, 2)]

    async def test_none_value_lets_policy_choose(self, autojump_clock):
        """Runs an operation with a custom adaptive timeout that has no value.

        Tests that the policy chooses the timeout of the first attempt.
        """
        policy = ExponentialBackoffPolicy(timeout=1.0, max_retries=5)
        adaptive_timeout = RecordingAdaptiveTimeout(None)

        await run_with_retries(
            successful_function, policy, adaptive_timeout=adaptive_timeout
        )

        assert adaptive_timeout.attempts == [1.0]
        assert adaptive_timeout.successes == [(0.0, 0)]
