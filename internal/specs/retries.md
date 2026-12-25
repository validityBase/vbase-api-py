# API Client Retries

## Scope

`VBaseAPIClient` provides default retries for transient failures while
preserving the API operation's state-change semantics.

## Default Policy

- Three attempts in total.
- Linear waits of two seconds before attempt two and four seconds before attempt
  three.
- Retry `requests` connection and timeout failures, including known transient
  TLS disconnects, but exclude certificate-verification and protocol-version
  failures even when wrapped by a proxy error. Unknown TLS errors are not
  retried by default.
- Retry HTTP `408`, `429`, `500`, `502`, `503`, and `504`.
- Honor a valid integer-seconds or HTTP-date `Retry-After` for eligible retries
  when it is longer than the configured wait. Delays over five minutes, or
  delays that reach a finite stamp deadline, return the original API error.
- Return the final failure as `VBaseAPIError`. For HTTP failures, preserve
  the server's error code, `Retry-After` header, and commitment receipt when
  present.
- Callers can supply a standard `tenacity.Retrying` controller. The
  `default_retrying()` factory returns a new controller with the default policy,
  and callers can use `Retrying.copy()` to override selected strategies.
- Retryable HTTP statuses are configured separately on `VBaseAPIClient` because
  Tenacity does not model HTTP responses. For retry-safe operations, the client
  enforces the HTTP allowlist and transport-safety boundary before the caller's
  Tenacity predicate, and sets `reraise=True` on a copy of the supplied
  controller while clearing any `retry_error_callback`. The caller's object is
  not modified, and final request failures remain `VBaseAPIError` instances
  rather than being replaced by a callback result.

## Operation Safety

- `get_collections`, `get_current_user`, and `get_user` are retry-safe reads.
- `verify_stamps` is a retry-safe read even though its transport method is
  `POST`.
- `create_stamp` is retried when `idempotent=True`, the input is replayable, and
  `idempotency_window` is either non-positive (unlimited) or greater than ten
  seconds.
- A stamp or upload error carrying a commitment receipt is terminal even if its
  HTTP status would otherwise qualify for retry. Preserve the original receipt,
  error code, and `Retry-After` for the caller.
- Positive finite windows use a monotonic elapsed-time deadline. Immediately
  before waiting, the client checks the current time plus the selected delay;
  a retry is not scheduled if that reaches or exceeds the window, even if a
  custom Tenacity hook replaces the stop strategy.
  This client-side bound does not prove that the server's receipt-age window
  still covers the first submission; finite-window retries are best-effort.
- Positive idempotency windows of ten seconds or less are sent once.
- `create_stamp(idempotent=False)` is sent once because the current API has no
  request identity that can distinguish a retry from a second intended stamp.
- `create_collection` sends one POST. A matching collection may predate that
  POST, and an empty list cannot rule out an in-flight write. Without a
  server-side operation identity, an uncertain result must surface to the
  caller rather than being treated as success or replayed.
- `upload_stamped_file` is retry-safe because the server returns the existing
  file association for duplicate uploads.

## Multipart Inputs

When retries are enabled, path inputs and caller-owned seekable streams are
read once from the beginning or initial stream offset into a temporary
snapshot, which spills large inputs to disk. Every attempt replays the same
bytes and multipart filename, following Requests' filename inference for
streams. With a plain `stop_after_attempt(1)` controller and default hooks,
uploads are sent directly without requiring temporary storage; the Tenacity
controller still runs. Custom hooks and stop subclasses retain a snapshot.
An unsnapshotted input is never resent, even if the retry policy changes.
The client does not close caller-owned streams. The temporary snapshot is
closed even if reading the source is interrupted. Automatic retry is disabled
for non-seekable streams because their content cannot be replayed safely.

## Non-Retryable Failures

Client errors such as HTTP `400`, `401`, `403`, `404`, and ordinary `409`
responses are returned immediately. Response parsing and model validation
errors are also not retried.

Supporting guaranteed retries for non-idempotent stamps requires a separate
server contract, such as a persisted request idempotency key. That behavior is
outside this client-only policy.
