# Changelog

All notable changes are documented here, following
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Earlier releases were not tracked in this file; see the
[commit history](https://github.com/validityBase/vbase-api-py/commits/main/)
for prior changes.

## [Unreleased]

### Added

- Expose API error codes, `Retry-After`, and commitment receipts on
  `VBaseAPIError` as keyword-only attributes without changing existing
  exception construction. `Retry-After` is also preserved when the error body
  is not a JSON object.

### Fixed

- Fix `get_user()` address lookups to return `PublicUserProfile` with the three
  public profile fields. `get_current_user()` continues to return private
  `AccountSettings` (VDT-916).

- Preserve RFC 9457 error messages and codes on `VBaseAPIError` while
  continuing to support legacy JSON error responses.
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
