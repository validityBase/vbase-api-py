"""Unit tests for vBase API retry behavior."""

import json
import ssl
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, call, patch

import requests
from tenacity import (
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_fixed,
    wait_none,
)

from vbase_api import VBaseAPIClient, VBaseAPIError, default_retrying
from vbase_api.retry import Urllib3CertificateError


def make_response(status_code, payload, reason=None):
    """Build a requests response suitable for client unit tests."""
    response = requests.Response()
    response.status_code = status_code
    response.reason = reason or ("OK" if status_code < 400 else "Error")
    response.url = "https://example.test/api/v1/test"
    response.headers["Content-Type"] = "application/json"
    response._content = json.dumps(payload).encode("utf-8")
    request = requests.Request("GET", response.url)
    response.request = request.prepare()
    return response


def collection_payload(name="Reports"):
    return {
        "id": 1,
        "name": name,
        "cid": "0xcollection",
        "is_pinned": True,
        "is_public": False,
        "created_at": "2026-08-10T12:00:00Z",
        "description": "Test collection",
    }


def receipt_payload():
    return {
        "transaction_hash": "0xtx",
        "user_address": "0xuser",
        "set_cid": "0xcollection",
        "object_cid": "0xobject",
        "timestamp": "2026-08-10T12:00:00Z",
        "chain_id": 137,
    }


def read_upload(upload):
    """Read either a multipart tuple or a caller-owned stream."""
    return (upload[1] if isinstance(upload, tuple) else upload).read()


def immediate_retrying(max_attempts=3):
    """Return the default retry controller without test delays."""
    return default_retrying().copy(
        stop=stop_after_attempt(max_attempts),
        wait=wait_none(),
    )


class NonSeekableStream(BytesIO):
    """Simulate an upload stream that cannot be rewound."""

    def seekable(self):
        return False

    def seek(self, *_args):
        raise OSError("stream is not seekable")


class DefaultRetryingTests(unittest.TestCase):
    def test_uses_two_second_linear_backoff_defaults(self):
        sleep = Mock()
        operation = Mock(
            side_effect=[
                requests.exceptions.ConnectionError("connection reset"),
                requests.exceptions.Timeout("request timed out"),
                "success",
            ]
        )
        retrying = default_retrying().copy(sleep=sleep)

        self.assertEqual(retrying(operation), "success")
        self.assertEqual(operation.call_count, 3)
        sleep.assert_has_calls([call(2.0), call(4.0)])

    def test_returns_independent_retry_controllers(self):
        self.assertIsNot(default_retrying(), default_retrying())


class VBaseAPIClientRetryTests(unittest.TestCase):
    def setUp(self):
        self.client = VBaseAPIClient(
            api_key="test-token",
            base_url="https://example.test",
            retrying=immediate_retrying(),
        )
        self.client.session.request = Mock()

    def tearDown(self):
        self.client.close()

    def test_get_retries_transient_http_response(self):
        self.client.session.request.side_effect = [
            make_response(503, {"error": "temporarily unavailable"}),
            make_response(200, [collection_payload()]),
        ]

        collections = self.client.get_collections()

        self.assertEqual([collection.name for collection in collections], ["Reports"])
        self.assertEqual(self.client.session.request.call_count, 2)

    def test_malformed_success_json_raises_public_error_without_retry(self):
        operations = (
            ("get_collections", lambda: self.client.get_collections()),
            ("verify_stamps", lambda: self.client.verify_stamps(["0xobject"])),
            ("get_current_user", lambda: self.client.get_current_user()),
            ("get_user", lambda: self.client.get_user("0xuser")),
            ("create_stamp", lambda: self.client.create_stamp(data_cid="0xobject")),
        )
        for name, operation in operations:
            with self.subTest(operation=name):
                response = make_response(200, {})
                response._content = b"not-json"
                self.client.session.request.reset_mock(return_value=True)
                self.client.session.request.return_value = response

                with self.assertRaises(VBaseAPIError) as context:
                    operation()

                self.assertIsInstance(context.exception.__cause__, ValueError)
                self.assertEqual(self.client.session.request.call_count, 1)

    def test_legacy_json_decoder_value_error_is_wrapped(self):
        response = make_response(200, [])
        response.json = Mock(side_effect=ValueError("malformed JSON"))
        self.client.session.request.return_value = response

        with self.assertRaises(VBaseAPIError) as context:
            self.client.get_collections()

        self.assertEqual(context.exception.status_code, 200)
        self.assertIsInstance(context.exception.__cause__, ValueError)
        self.client.session.request.assert_called_once()

    def test_standard_retrying_object_controls_attempts(self):
        retrying = Retrying(
            stop=stop_after_attempt(2),
            wait=wait_none(),
            retry=lambda retry_state: False,
            retry_error_callback=lambda retry_state: "fallback",
        )
        client = VBaseAPIClient(
            api_key="test-token",
            base_url="https://example.test",
            retrying=retrying,
        )
        client.session.request = Mock(
            side_effect=[
                make_response(503, {"error": "temporarily unavailable"}),
                make_response(503, {"error": "still unavailable"}),
            ]
        )
        self.addCleanup(client.close)

        with self.assertRaises(VBaseAPIError) as context:
            client.get_collections()

        self.assertEqual(context.exception.status_code, 503)
        self.assertEqual(client.session.request.call_count, 2)
        self.assertFalse(retrying.reraise)
        self.assertIsNotNone(retrying.retry_error_callback)

    def test_retryable_http_statuses_can_be_overridden(self):
        client = VBaseAPIClient(
            api_key="test-token",
            base_url="https://example.test",
            retrying=immediate_retrying(),
            retry_status_codes=(500,),
        )
        client.session.request = Mock(
            side_effect=[
                make_response(503, {"error": "temporarily unavailable"}),
                make_response(200, []),
            ]
        )
        self.addCleanup(client.close)

        with self.assertRaises(VBaseAPIError) as context:
            client.get_collections()

        self.assertEqual(context.exception.status_code, 503)
        self.assertEqual(client.session.request.call_count, 1)

    def test_retryable_http_statuses_must_be_errors(self):
        with self.assertRaisesRegex(ValueError, "HTTP error status codes"):
            VBaseAPIClient(
                api_key="test-token",
                retry_status_codes=(200,),
            )

    def test_get_does_not_retry_client_error(self):
        self.client.session.request.side_effect = [
            make_response(400, {"error": "invalid filter"}),
            make_response(200, []),
        ]

        with self.assertRaises(VBaseAPIError) as context:
            self.client.get_collections()

        self.assertEqual(context.exception.status_code, 400)
        self.assertEqual(self.client.session.request.call_count, 1)

    def test_verify_retries_transport_failure_even_though_it_uses_post(self):
        self.client.session.request.side_effect = [
            requests.exceptions.ConnectionError("connection reset"),
            make_response(
                200,
                {"display_timezone": "UTC", "stamp_list": []},
            ),
        ]

        result = self.client.verify_stamps(["0xobject"])

        self.assertEqual(result.stamp_list, [])
        self.assertEqual(self.client.session.request.call_count, 2)
        self.assertEqual(self.client.session.request.call_args.args[0], "POST")

    def test_unlimited_window_idempotent_stamp_retries_transient_failure(self):
        self.client.session.request.side_effect = [
            make_response(503, {"error": "temporarily unavailable"}),
            make_response(200, {"commitment_receipt": receipt_payload()}),
        ]

        result = self.client.create_stamp(
            data="payload", idempotent=True, idempotency_window=0
        )

        self.assertEqual(result.commitment_receipt.object_cid, "0xobject")
        self.assertEqual(self.client.session.request.call_count, 2)

    def test_non_idempotent_stamp_is_not_retried(self):
        self.client.session.request.side_effect = [
            requests.exceptions.ConnectionError("connection reset"),
            make_response(201, {"commitment_receipt": receipt_payload()}),
        ]

        with self.assertRaises(VBaseAPIError):
            self.client.create_stamp(data="payload", idempotent=False)

        self.assertEqual(self.client.session.request.call_count, 1)

    def test_default_finite_window_stamp_retries_transient_failure(self):
        self.client.session.request.side_effect = [
            requests.exceptions.ConnectionError("connection reset"),
            make_response(200, {"commitment_receipt": receipt_payload()}),
        ]

        result = self.client.create_stamp(data="payload", idempotent=True)

        self.assertEqual(result.commitment_receipt.object_cid, "0xobject")
        self.assertEqual(self.client.session.request.call_count, 2)

    def test_small_finite_window_stamp_is_not_retried(self):
        self.client.session.request.side_effect = [
            requests.exceptions.ConnectionError("connection reset"),
            make_response(200, {"commitment_receipt": receipt_payload()}),
        ]

        with self.assertRaises(VBaseAPIError):
            self.client.create_stamp(
                data="payload", idempotent=True, idempotency_window=10
            )

        self.assertEqual(self.client.session.request.call_count, 1)

    def test_finite_window_stops_before_delay_would_exceed_window(self):
        client = VBaseAPIClient(
            api_key="test-token",
            base_url="https://example.test",
            retrying=Retrying(
                stop=lambda retry_state: retry_state.attempt_number >= 3,
                wait=wait_fixed(12),
                retry=retry_if_exception_type(requests.exceptions.ConnectionError),
                reraise=True,
            ),
        )
        client.session.request = Mock(
            side_effect=[
                requests.exceptions.ConnectionError("connection reset"),
                make_response(200, {"commitment_receipt": receipt_payload()}),
            ]
        )
        self.addCleanup(client.close)

        with self.assertRaises(VBaseAPIError):
            client.create_stamp(data="payload", idempotent=True, idempotency_window=11)

        self.assertEqual(client.session.request.call_count, 1)

    def test_uncertain_collection_write_is_not_replayed_or_reconciled(self):
        for failure in (
            make_response(503, {"error": "temporarily unavailable"}),
            requests.exceptions.ConnectionError("response lost"),
        ):
            with self.subTest(failure=failure):
                self.client.session.request.reset_mock(side_effect=True)
                self.client.session.request.side_effect = [
                    failure,
                    make_response(201, collection_payload()),
                ]

                with self.assertRaises(VBaseAPIError):
                    self.client.create_collection("Reports", "Test collection")

                self.client.session.request.assert_called_once()
                self.assertEqual(self.client.session.request.call_args.args[0], "POST")

    def test_collection_conflict_remains_an_error_with_broad_controller(self):
        client = VBaseAPIClient(
            api_key="test-token",
            base_url="https://example.test",
            retrying=Retrying(stop=stop_after_attempt(2), wait=wait_none()),
            retry_status_codes=(),
        )
        self.addCleanup(client.close)
        client.session.request = Mock(
            side_effect=[
                make_response(409, {"error": "Collection already exists"}),
                make_response(200, [collection_payload()]),
            ]
        )

        with self.assertRaises(VBaseAPIError) as context:
            client.create_collection("Reports", "Test collection")

        self.assertEqual(context.exception.status_code, 409)
        client.session.request.assert_called_once()

    def test_broad_controller_cannot_retry_non_transient_error(self):
        self.client.retrying = Retrying(stop=stop_after_attempt(2), wait=wait_none())
        self.client.session.request.side_effect = [
            make_response(409, {"error": "conflict"}),
            make_response(200, []),
        ]

        with self.assertRaises(VBaseAPIError) as context:
            self.client.get_collections()

        self.assertEqual(context.exception.status_code, 409)
        self.client.session.request.assert_called_once()

    def test_broad_controller_cannot_replay_stamp_after_decoding_failure(self):
        self.client.retrying = Retrying(stop=stop_after_attempt(2), wait=wait_none())
        response = make_response(201, {})
        response._content = b"not-json"
        self.client.session.request.side_effect = [
            response,
            make_response(200, {"commitment_receipt": receipt_payload()}),
        ]

        with self.assertRaises(VBaseAPIError) as context:
            self.client.create_stamp(data="payload")

        self.assertEqual(context.exception.status_code, 201)
        self.client.session.request.assert_called_once()

    def test_receipt_bearing_stamp_error_is_not_retried(self):
        receipt = receipt_payload()
        response = make_response(
            503,
            {
                "error": "commitment confirmed; storage unavailable",
                "error_code": "operation_guard_unavailable",
                "commitment_receipt": receipt,
            },
        )
        response.headers["Retry-After"] = "120"
        self.client.session.request.side_effect = [
            response,
            make_response(409, {"error": "conflict"}),
        ]

        with self.assertRaises(VBaseAPIError) as context:
            self.client.create_stamp(data="payload")

        self.assertEqual(context.exception.status_code, 503)
        self.assertEqual(context.exception.error_code, "operation_guard_unavailable")
        self.assertEqual(context.exception.commitment_receipt, receipt)
        self.assertEqual(context.exception.retry_after, "120")
        self.client.session.request.assert_called_once()

    def test_retry_after_controls_wait(self):
        sleep = Mock()
        self.client.retrying = self.client.retrying.copy(sleep=sleep)
        response = make_response(429, {"error": "rate limited"})
        response.headers["Retry-After"] = "30"
        self.client.session.request.side_effect = [response, make_response(200, [])]

        self.assertEqual(self.client.get_collections(), [])

        sleep.assert_called_once_with(30.0)
        self.assertEqual(self.client.session.request.call_count, 2)

    def test_retry_after_http_date_controls_wait(self):
        sleep = Mock()
        self.client.retrying = self.client.retrying.copy(sleep=sleep)
        response = make_response(429, {"error": "rate limited"})
        response.headers["Retry-After"] = format_datetime(
            datetime.now(timezone.utc) + timedelta(seconds=60), usegmt=True
        )
        self.client.session.request.side_effect = [response, make_response(200, [])]

        self.assertEqual(self.client.get_collections(), [])

        self.assertGreaterEqual(sleep.call_args.args[0], 58)
        self.assertLessEqual(sleep.call_args.args[0], 60)

    def test_retry_after_asctime_date_controls_wait(self):
        sleep = Mock()
        self.client.retrying = self.client.retrying.copy(sleep=sleep)
        response = make_response(429, {"error": "rate limited"})
        response.headers["Retry-After"] = (
            datetime.now(timezone.utc) + timedelta(seconds=60)
        ).strftime("%a %b %d %H:%M:%S %Y")
        self.client.session.request.side_effect = [response, make_response(200, [])]

        self.assertEqual(self.client.get_collections(), [])
        self.assertGreaterEqual(sleep.call_args.args[0], 58)
        self.assertLessEqual(sleep.call_args.args[0], 60)

    def test_invalid_retry_after_does_not_parse_as_float(self):
        sleep = Mock()
        self.client.retrying = self.client.retrying.copy(sleep=sleep)
        response = make_response(429, {"error": "rate limited"})
        response.headers["Retry-After"] = "1e2"
        self.client.session.request.side_effect = [response, make_response(200, [])]

        self.assertEqual(self.client.get_collections(), [])
        sleep.assert_called_once_with(0.0)

    def test_excessive_retry_after_preserves_public_error(self):
        sleep = Mock()
        self.client.retrying = self.client.retrying.copy(sleep=sleep)
        response = make_response(429, {"error": "rate limited"})
        response.headers["Retry-After"] = "9" * 5000
        self.client.session.request.return_value = response

        with self.assertRaises(VBaseAPIError) as context:
            self.client.get_collections()

        self.assertEqual(context.exception.status_code, 429)
        self.assertEqual(context.exception.retry_after, "9" * 5000)
        self.client.session.request.assert_called_once()
        sleep.assert_not_called()

    def test_retry_after_cannot_outlast_stamp_window(self):
        sleep = Mock()
        self.client.retrying = self.client.retrying.copy(sleep=sleep)
        response = make_response(429, {"error": "rate limited"})
        response.headers["Retry-After"] = "30"
        self.client.session.request.side_effect = [
            response,
            make_response(200, {"commitment_receipt": receipt_payload()}),
        ]

        with self.assertRaises(VBaseAPIError) as context:
            self.client.create_stamp(data="payload", idempotency_window=11)

        self.assertEqual(context.exception.status_code, 429)
        self.client.session.request.assert_called_once()
        sleep.assert_not_called()

    def test_after_hook_cannot_remove_stamp_window(self):
        def extend_stop(retry_state):
            retry_state.retry_object.stop = stop_after_attempt(2)

        self.client.retrying = Retrying(
            stop=stop_after_attempt(1), wait=wait_none(), after=extend_stop
        )
        response = make_response(503, {"error": "temporarily unavailable"})
        response.headers["Retry-After"] = "12"
        self.client.session.request.side_effect = [
            response,
            make_response(409, {"error": "conflict"}),
        ]

        with self.assertRaises(VBaseAPIError) as context:
            self.client.create_stamp(data="payload", idempotency_window=11)

        self.assertEqual(context.exception.status_code, 503)
        self.assertEqual(context.exception.retry_after, "12")
        self.client.session.request.assert_called_once()

    def test_slow_after_hook_cannot_schedule_stamp_past_window(self):
        for failure in ("http", "timeout"):
            with self.subTest(failure=failure):
                clock = [0.0]
                sleeps = []

                def monotonic():
                    return clock[0]

                def sleep(seconds):
                    sleeps.append(seconds)
                    clock[0] += seconds

                def slow_after(retry_state):
                    clock[0] += 2
                    retry_state.retry_object.stop = stop_after_attempt(2)

                self.client.retrying = Retrying(
                    stop=stop_after_attempt(1),
                    wait=wait_fixed(2),
                    sleep=sleep,
                    after=slow_after,
                )
                response = make_response(503, {"error": "temporarily unavailable"})
                response.headers["Retry-After"] = "2"
                self.client.session.request.reset_mock(side_effect=True)

                def send_request(_method, _url, **_kwargs):
                    if self.client.session.request.call_count == 1:
                        clock[0] += 8
                        if failure == "timeout":
                            raise requests.exceptions.ReadTimeout("timed out")
                        return response
                    return make_response(409, {"error": "conflict"})

                self.client.session.request.side_effect = send_request
                with patch("vbase_api.vbase_api_client.time.monotonic", monotonic):
                    with self.assertRaises(VBaseAPIError) as context:
                        self.client.create_stamp(data="payload", idempotency_window=11)

                self.assertEqual(
                    context.exception.status_code, 503 if failure == "http" else None
                )
                if failure == "http":
                    self.assertEqual(context.exception.retry_after, "2")
                else:
                    self.assertIsInstance(
                        context.exception.__cause__, requests.exceptions.ReadTimeout
                    )
                self.client.session.request.assert_called_once()
                self.assertEqual(sleeps, [])

    def test_certificate_failure_is_not_retried(self):
        self.client.session.request.side_effect = [
            requests.exceptions.SSLError("certificate verify failed"),
            make_response(200, []),
        ]

        with self.assertRaises(VBaseAPIError):
            self.client.get_collections()

        self.client.session.request.assert_called_once()

    def test_proxy_certificate_failure_is_not_retried(self):
        certificate_error = ssl.SSLCertVerificationError("certificate verify failed")
        proxy_error = requests.exceptions.ProxyError(
            "proxy TLS failure", certificate_error
        )
        self.client.session.request.side_effect = [proxy_error, make_response(200, [])]

        with self.assertRaises(VBaseAPIError):
            self.client.get_collections()

        self.client.session.request.assert_called_once()

    def test_backup_timeout_retries_inside_primary_certificate_handler(self):
        self.client.session.request.side_effect = [
            requests.exceptions.Timeout("backup timed out"),
            make_response(200, []),
        ]

        try:
            raise requests.exceptions.SSLError("certificate verify failed")
        except requests.exceptions.SSLError:
            self.assertEqual(self.client.get_collections(), [])

        self.assertEqual(self.client.session.request.call_count, 2)

    def test_urllib3_hostname_mismatch_is_not_retried(self):
        for error_type in (
            requests.exceptions.SSLError,
            requests.exceptions.ProxyError,
        ):
            with self.subTest(error_type=error_type):
                mismatch = Urllib3CertificateError(
                    "hostname 'api.example' doesn't match 'other.example'"
                )
                self.client.session.request.reset_mock(side_effect=True)
                self.client.session.request.side_effect = [
                    error_type("TLS failure", mismatch),
                    make_response(200, []),
                ]

                with self.assertRaises(VBaseAPIError):
                    self.client.get_collections()

                self.client.session.request.assert_called_once()

    def test_wrong_tls_version_is_not_retried(self):
        self.client.session.request.side_effect = [
            requests.exceptions.SSLError("[SSL: WRONG_VERSION_NUMBER] wrong version"),
            make_response(200, []),
        ]

        with self.assertRaises(VBaseAPIError):
            self.client.get_collections()

        self.client.session.request.assert_called_once()

    def test_transient_tls_eof_is_retried(self):
        self.client.session.request.side_effect = [
            requests.exceptions.SSLError("EOF occurred in violation of protocol"),
            make_response(200, []),
        ]

        self.assertEqual(self.client.get_collections(), [])
        self.assertEqual(self.client.session.request.call_count, 2)

    def test_typed_tls_eof_is_retried_regardless_of_message(self):
        self.client.session.request.side_effect = [
            requests.exceptions.SSLError(
                "TLS failed", ssl.SSLEOFError(8, "unexpected EOF while reading")
            ),
            make_response(200, []),
        ]

        self.assertEqual(self.client.get_collections(), [])
        self.assertEqual(self.client.session.request.call_count, 2)

    def test_none_wait_strategy_retries_without_type_error(self):
        self.client.retrying = Retrying(stop=stop_after_attempt(2), wait=None)
        self.client.session.request.side_effect = [
            make_response(503, {"error": "unavailable"}),
            make_response(200, []),
        ]

        self.assertEqual(self.client.get_collections(), [])
        self.assertEqual(self.client.session.request.call_count, 2)

    def test_file_upload_reopens_path_for_retry(self):
        uploaded_bodies = []

        def send_request(method, url, **kwargs):
            del method, url
            upload = kwargs["files"]["file"]
            uploaded_bodies.append(read_upload(upload))
            if len(uploaded_bodies) == 1:
                raise requests.exceptions.ConnectionError("connection reset")
            return make_response(
                201,
                {
                    "commitment_receipt": receipt_payload(),
                    "file_object": {
                        "file_name": "payload.bin",
                        "file_path": "stamped/payload.bin",
                    },
                },
            )

        self.client.session.request.side_effect = send_request

        with tempfile.TemporaryDirectory() as temp_directory:
            file_path = Path(temp_directory) / "payload.bin"
            file_path.write_bytes(b"same bytes on every attempt")
            result = self.client.upload_stamped_file("Reports", file_path)

        self.assertEqual(result.file_object.file_name, "payload.bin")
        self.assertEqual(
            uploaded_bodies,
            [b"same bytes on every attempt", b"same bytes on every attempt"],
        )

    def test_stamp_replays_original_bytes_when_path_changes(self):
        uploaded_bodies = []

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "payload.bin"
            path.write_bytes(b"original")

            def send_request(_method, _url, **kwargs):
                upload = kwargs["files"]["file"]
                self.assertEqual(upload[0], "payload.bin")
                uploaded_bodies.append(read_upload(upload))
                if len(uploaded_bodies) == 1:
                    path.write_bytes(b"changed")
                    raise requests.exceptions.ConnectionError("response lost")
                return make_response(201, {"commitment_receipt": receipt_payload()})

            self.client.session.request.side_effect = send_request
            self.client.create_stamp(file=path, idempotency_window=0)

        self.assertEqual(uploaded_bodies, [b"original", b"original"])

    def test_stamp_replays_original_bytes_when_stream_changes(self):
        uploaded_bodies = []
        with BytesIO(b"original") as stream:

            def send_request(_method, _url, **kwargs):
                uploaded_bodies.append(read_upload(kwargs["files"]["file"]))
                if len(uploaded_bodies) == 1:
                    stream.seek(0)
                    stream.write(b"modified")
                    raise requests.exceptions.ConnectionError("response lost")
                return make_response(201, {"commitment_receipt": receipt_payload()})

            self.client.session.request.side_effect = send_request
            self.client.create_stamp(file=stream, idempotency_window=0)
            self.assertFalse(stream.closed)

        self.assertEqual(uploaded_bodies, [b"original", b"original"])

    def test_upload_replays_original_bytes_when_path_changes(self):
        uploaded_bodies = []

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "payload.bin"
            path.write_bytes(b"original")

            def send_request(_method, _url, **kwargs):
                uploaded_bodies.append(read_upload(kwargs["files"]["file"]))
                if len(uploaded_bodies) == 1:
                    path.write_bytes(b"changed")
                    raise requests.exceptions.ConnectionError("response lost")
                return make_response(
                    201,
                    {
                        "commitment_receipt": receipt_payload(),
                        "file_object": {
                            "file_name": "payload.bin",
                            "file_path": "stamped/payload.bin",
                        },
                    },
                )

            self.client.session.request.side_effect = send_request
            self.client.upload_stamped_file("Reports", path)

        self.assertEqual(uploaded_bodies, [b"original", b"original"])

    def test_seekable_stream_replays_from_initial_offset_and_stays_open(self):
        for method in ("create_stamp", "upload_stamped_file"):
            with self.subTest(method=method), BytesIO(b"prefix:payload") as stream:
                stream.seek(len(b"prefix:"))
                uploaded_bodies = []

                def send_request(_method, _url, **kwargs):
                    uploaded_bodies.append(read_upload(kwargs["files"]["file"]))
                    if len(uploaded_bodies) == 1:
                        raise requests.exceptions.ConnectionError("connection reset")
                    return make_response(
                        201,
                        {
                            "commitment_receipt": receipt_payload(),
                            "file_object": {
                                "file_name": "payload.bin",
                                "file_path": "stamped/payload.bin",
                            },
                        },
                    )

                self.client.session.request.side_effect = send_request
                getattr(self.client, method)(collection_name="Reports", file=stream)

                self.assertEqual(uploaded_bodies, [b"payload", b"payload"])
                self.assertFalse(stream.closed)

    def test_stream_multipart_filename_is_preserved_across_attempts(self):
        for method in ("create_stamp", "upload_stamped_file"):
            for initial_name, expected in (
                ("<stdin>", b'filename="file"'),
                (b"/tmp/report.csv", b'filename="report.csv"'),
                ("/tmp/first.csv", b'filename="first.csv"'),
            ):
                with self.subTest(method=method, initial_name=initial_name):
                    stream = BytesIO(b"payload")
                    stream.name = initial_name
                    encoded_bodies = []

                    def send_request(_method, _url, **kwargs):
                        prepared = requests.Request(
                            "POST", "https://example.test", files=kwargs["files"]
                        ).prepare()
                        encoded_bodies.append(prepared.body)
                        if len(encoded_bodies) == 1:
                            stream.name = "/tmp/second.csv"
                            raise requests.exceptions.ConnectionError("response lost")
                        return make_response(
                            201,
                            {
                                "commitment_receipt": receipt_payload(),
                                "file_object": {
                                    "file_name": "report.csv",
                                    "file_path": "stamped/report.csv",
                                },
                            },
                        )

                    self.client.session.request.reset_mock(side_effect=True)
                    self.client.session.request.side_effect = send_request
                    getattr(self.client, method)(collection_name="Reports", file=stream)
                    self.assertEqual(len(encoded_bodies), 2)
                    for body in encoded_bodies:
                        self.assertIn(expected, body)
                        self.assertNotIn(b'filename="second.csv"', body)
                    self.assertFalse(stream.closed)
                    stream.close()

    def test_one_attempt_upload_does_not_require_temporary_storage(self):
        client = VBaseAPIClient(
            api_key="test-token",
            base_url="https://example.test",
            retrying=immediate_retrying(max_attempts=1),
        )
        self.addCleanup(client.close)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "payload.bin"
            path.write_bytes(b"payload")
            client.session.request = Mock(
                return_value=make_response(
                    201,
                    {
                        "commitment_receipt": receipt_payload(),
                        "file_object": {
                            "file_name": "payload.bin",
                            "file_path": "stamped/payload.bin",
                        },
                    },
                )
            )
            with patch(
                "vbase_api.vbase_api_client.tempfile.SpooledTemporaryFile",
                side_effect=OSError("temporary storage unavailable"),
            ):
                client.create_stamp(file=path)
                client.upload_stamped_file("Reports", path)

            self.assertEqual(client.session.request.call_count, 2)

    def test_one_attempt_stamp_and_upload_run_tenacity_before_hook(self):
        hook = Mock(side_effect=RuntimeError("blocked by caller"))
        client = VBaseAPIClient(
            api_key="test-token",
            base_url="https://example.test",
            retrying=Retrying(stop=stop_after_attempt(1), before=hook),
        )
        self.addCleanup(client.close)
        client.session.request = Mock()
        with BytesIO(b"payload") as stream:
            operations = (
                lambda: client.create_stamp(data_cid="0xobject"),
                lambda: client.create_stamp(file=stream),
                lambda: client.upload_stamped_file("Reports", stream),
            )
            for operation in operations:
                with self.assertRaisesRegex(RuntimeError, "blocked by caller"):
                    operation()

        self.assertEqual(hook.call_count, 3)
        client.session.request.assert_not_called()

    def test_after_hook_cannot_replay_changed_file(self):
        def extend_stop(retry_state):
            retry_state.retry_object.stop = stop_after_attempt(2)

        for method in ("create_stamp", "upload_stamped_file"):
            with (
                self.subTest(method=method),
                tempfile.TemporaryDirectory() as directory,
            ):
                path = Path(directory) / "payload.bin"
                path.write_bytes(b"alpha")
                client = VBaseAPIClient(
                    api_key="test-token",
                    base_url="https://example.test",
                    retrying=Retrying(
                        stop=stop_after_attempt(1),
                        wait=wait_none(),
                        after=extend_stop,
                    ),
                )
                self.addCleanup(client.close)
                bodies = []

                def send_request(_method, _url, **kwargs):
                    bodies.append(read_upload(kwargs["files"]["file"]))
                    if len(bodies) == 1:
                        path.write_bytes(b"bravo")
                        raise requests.exceptions.ConnectionError("response lost")
                    return make_response(
                        201,
                        {
                            "commitment_receipt": receipt_payload(),
                            "file_object": {
                                "file_name": "payload.bin",
                                "file_path": "stamped/payload.bin",
                            },
                        },
                    )

                client.session.request = Mock(side_effect=send_request)
                getattr(client, method)(collection_name="Reports", file=path)
                self.assertEqual(bodies, [b"alpha", b"alpha"])

    def test_custom_one_attempt_stop_uses_snapshot(self):
        class TwoAttemptStop(stop_after_attempt):
            def __call__(self, retry_state):
                return retry_state.attempt_number >= 2

        client = VBaseAPIClient(
            api_key="test-token",
            base_url="https://example.test",
            retrying=Retrying(stop=TwoAttemptStop(1), wait=wait_none()),
        )
        self.addCleanup(client.close)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "payload.bin"
            path.write_bytes(b"alpha")
            bodies = []

            def send_request(_method, _url, **kwargs):
                bodies.append(read_upload(kwargs["files"]["file"]))
                if len(bodies) == 1:
                    path.write_bytes(b"bravo")
                    raise requests.exceptions.ConnectionError("response lost")
                return make_response(201, {"commitment_receipt": receipt_payload()})

            client.session.request = Mock(side_effect=send_request)
            client.create_stamp(file=path)

        self.assertEqual(bodies, [b"alpha", b"alpha"])

    def test_snapshot_closes_on_keyboard_interrupt(self):
        class InterruptedStream(BytesIO):
            def read(self, *_args):
                raise KeyboardInterrupt()

        snapshot = BytesIO()
        with InterruptedStream(b"payload") as stream:
            with patch(
                "vbase_api.vbase_api_client.tempfile.SpooledTemporaryFile",
                return_value=snapshot,
            ):
                with self.assertRaises(KeyboardInterrupt):
                    self.client.create_stamp(file=stream)
            self.assertFalse(stream.closed)

        self.assertTrue(snapshot.closed)
        self.client.session.request.assert_not_called()

    def test_non_seekable_stream_is_sent_once_and_stays_open(self):
        for method in ("create_stamp", "upload_stamped_file"):
            with self.subTest(method=method), NonSeekableStream(b"payload") as stream:
                self.client.session.request.reset_mock()

                def send_request(_method, _url, **kwargs):
                    self.assertEqual(kwargs["files"]["file"].read(), b"payload")
                    raise requests.exceptions.ConnectionError("connection reset")

                self.client.session.request.side_effect = send_request
                with self.assertRaises(VBaseAPIError):
                    getattr(self.client, method)(collection_name="Reports", file=stream)

                self.client.session.request.assert_called_once()
                self.assertFalse(stream.closed)

    def test_retry_can_be_disabled(self):
        client = VBaseAPIClient(
            api_key="test-token",
            base_url="https://example.test",
            retrying=immediate_retrying(max_attempts=1),
        )
        client.session.request = Mock(
            side_effect=[
                make_response(503, {"error": "temporarily unavailable"}),
                make_response(200, []),
            ]
        )
        self.addCleanup(client.close)

        with self.assertRaises(VBaseAPIError) as context:
            client.get_collections()

        self.assertEqual(context.exception.status_code, 503)
        self.assertEqual(client.session.request.call_count, 1)

    def test_retry_attempt_limit_is_respected(self):
        receipt = receipt_payload()
        response = make_response(
            503,
            {
                "error": "temporarily unavailable",
                "error_code": "operation_guard_unavailable",
                "commitment_receipt": receipt,
            },
        )
        response.headers["Retry-After"] = "5"
        self.client.session.request.return_value = response
        self.client.retrying = self.client.retrying.copy(sleep=Mock())

        with self.assertRaises(VBaseAPIError) as context:
            self.client.get_collections()

        self.assertEqual(context.exception.status_code, 503)
        self.assertEqual(context.exception.error_code, "operation_guard_unavailable")
        self.assertEqual(context.exception.retry_after, "5")
        self.assertEqual(context.exception.commitment_receipt, receipt)
        self.assertEqual(self.client.session.request.call_count, 3)


if __name__ == "__main__":
    unittest.main()
