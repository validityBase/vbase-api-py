"""Default Tenacity retry policy for the vBase API client."""

import ssl

import requests
from tenacity import Retrying, retry_if_exception, stop_after_attempt
from tenacity.wait import wait_incrementing
from urllib3.exceptions import SSLError as Urllib3SSLError

try:
    from urllib3.util.ssl_match_hostname import (
        CertificateError as Urllib3CertificateError,
    )
except ModuleNotFoundError:
    from urllib3.packages.ssl_match_hostname import (
        CertificateError as Urllib3CertificateError,
    )

DEFAULT_RETRY_STATUS_CODES = (408, 429, 500, 502, 503, 504)


def is_retryable_transport_error(error: BaseException) -> bool:
    """Retry transport failures, but only known transient TLS disconnects."""
    if not isinstance(
        error, (requests.exceptions.ConnectionError, requests.exceptions.Timeout)
    ):
        return False

    pending = [error]
    seen = set()
    ssl_failure = False
    transient_tls_disconnect = False
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, (ssl.SSLCertVerificationError, Urllib3CertificateError)):
            return False
        message = str(current).lower()
        if any(
            marker in message
            for marker in (
                "certificate verify failed",
                "certificate_verify_failed",
                "hostname mismatch",
                "doesn't match",
                "wrong_version_number",
            )
        ):
            return False
        if isinstance(
            current,
            (ssl.SSLError, requests.exceptions.SSLError, Urllib3SSLError),
        ):
            ssl_failure = True
            transient_tls_disconnect |= isinstance(current, ssl.SSLEOFError) or any(
                marker in message
                for marker in (
                    "eof occurred in violation of protocol",
                    "unexpected_eof_while_reading",
                    "ssl_error_syscall",
                    "connection reset by peer",
                )
            )
        pending.extend(
            related
            for related in (
                current.__cause__,
                getattr(current, "reason", None),
                getattr(current, "original_error", None),
                *current.args,
            )
            if isinstance(related, BaseException)
        )
    return not ssl_failure or transient_tls_disconnect


def default_retrying() -> Retrying:
    """Return the default retry controller for retry-safe API operations."""
    return Retrying(
        stop=stop_after_attempt(3),
        wait=wait_incrementing(start=2, increment=2, max=30),
        retry=retry_if_exception(is_retryable_transport_error),
        reraise=True,
    )
