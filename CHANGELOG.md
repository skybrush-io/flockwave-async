# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [4.0.0] - 2026-12-23

### Breaking changes

- Retry policies are now immutable and propose the timeouts of each attempt with
  `propose_timeouts()`. They can be shared freely, including between concurrent
  `run_with_retries()` calls. The `notify_*` methods of `RetryPolicy` were removed.

- `AdaptiveExponentialBackoffPolicy` was replaced by `RTTEstimator` and
  `TCPRetransmissionTimeout`. Pass a `TCPRetransmissionTimeout`, or any other
  `AdaptiveTimeout`, to `run_with_retries()` with the `adaptive_timeout=...` keyword
  argument to adapt the timeouts to the round-trip time of a link.

### Fixed

- Adaptive timeouts now keep a backed-off timeout until a valid round-trip time
  sample arrives, as RFC 6298 requires. Before, a round-trip time above the
  initial timeout made every operation time out once.

## [3.0.0] - 2026-05-08

### Breaking changes

- `delayed()` now always returns an asynchronous function. The `ensure_async=...`
  parameter was removed.

- `delayed()` no longer supports delaying coroutines.

- The decorator syntax of `@delayed` was removed.

- Removed deprecated `allow_late_submissions=...` keyword argument from the
  constructor of `Scheduler`.

### Added

- `delayed_sync()` was added to provide a way to create a delayed function that is
  synchronous.

## [2.2.1] - 2025-07-29

### Added

- Added `run_with_retries()` and related retry policies to encapsulate common
  logic for performing an operation and retrying it as needed if it times out.

## [2.1.1] - 2025-07-24

### Changed

- `race()`, `gather()` and `delayed()` were re-written using `anyio` so they
  can be used even in projects that do not use Trio. This should not be a
  breaking change for users of this library, hence the patch version bump.

## [2.1.0] - 2025-07-24

### Added

- Added `gather()` to collect the results of multiple asynchronous tasks
  simultaneously.

## [2.0.1] - 2025-04-20

This is the release that serves as a basis for changelog entries above. Refer
to the commit logs for changes affecting this version and earlier versions.
