# Changelog

All notable changes are documented here, following
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Earlier releases were not tracked in this file; see the
[commit history](https://github.com/validityBase/vbase-api-py/commits/main/)
for prior changes.

## [Unreleased]

### Added

- Add configurable Tenacity retries for transient API failures. See the
  [retry configuration](README.md#retries) for operation-specific behavior.
- Return uncertain `create_collection` writes without replaying them. Stamp
  retries preserve receipt-bearing errors and replay a snapshot of file bytes
  and multipart filename. A plain one-attempt controller with default hooks
  sends uploads without temporary storage. Eligible retries honor the server's
  `Retry-After` delay up to five minutes.
- Expose API error codes, `Retry-After`, and commitment receipts on
  `VBaseAPIError` as keyword-only attributes without changing existing
  exception construction. `Retry-After` is also preserved when the error body
  is not a JSON object.

### Fixed

- Preserve RFC 9457 error messages and codes on `VBaseAPIError` while
  continuing to support legacy JSON error responses.
- Wrap exhausted transport failures in `VBaseAPIError`, retaining the Requests
  exception as `__cause__`; callers handling transport errors should catch the
  public client exception.
- Correct the `VBaseAPIClient`, `create_stamp`, and `upload_stamped_file`
  docstrings and examples: call `get_collections`, check `file_object` before
  reading it, state that `create_stamp` takes exactly one content source and
  which error each invalid call raises, and show `data_cid` as `0x` plus a
  file's SHA3-256 hex digest
  ([#58](https://github.com/validityBase/vbase-api-py/pull/58)).

## [0.2.0] - 2026-11-11

### Changed

- Require Python 3.11 or newer; Python 3.8–3.10 are no longer supported
  ([#51](https://github.com/validityBase/vbase-api-py/pull/51)).

## [0.1.5] - 2026-11-10

### Deprecated

- `VerificationResult.display_timezone` is retained for compatibility. Use the
  timezone information in each receipt's `timestamp` instead.

### Fixed

- Accept stamp verification responses without `display_timezone`, returning
  `None` for the legacy attribute while preserving values from older APIs.

## [0.1.4] - 2026-10-26

### Added

- Compatibility test matrix for Python 3.8, 3.11, and 3.12.
