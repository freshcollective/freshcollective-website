"""FC-API-12 Phase 1 — a stalled email send cannot sit on the pool.

What was actually wrong, stated precisely, because the first reading of
this was wrong: the Resend SDK **does** ship a timeout and **does**
apply it. The defect was the value. Its default is 30 seconds, which is
also ``pool_timeout`` — and ``notification_service`` sends email while
holding a database session. So a stalled send could occupy a connection
for exactly as long as another request was willing to queue for one,
which is the shape of a QueuePool exhaustion.

This pins the bound, and pins the two things a bound must not break:
a successful send still succeeds, and a timed-out send is reported as
a rejection rather than raising or silently retrying.

Run with::

    cd backend
    .venv/bin/python -m pytest tests/test_resend_timeout.py
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.comms.providers.base import RenderedPayload
from app.comms.providers.resend import (
    ResendProvider,
    reset_timeout_configuration_for_tests,
)
from app.core.config import settings


@pytest.fixture(autouse=True)
def _fresh_configuration():
    reset_timeout_configuration_for_tests()
    yield
    reset_timeout_configuration_for_tests()


@pytest.fixture
def payload() -> RenderedPayload:
    # An RFC-reserved recipient: the delivery guard refuses anything
    # else from a test process, and this file must never reach Resend.
    return RenderedPayload(
        to="someone@example.com",
        subject="Test",
        body_text="Body",
        body_html="<p>Body</p>",
        metadata={},
    )


class TestTheBound:
    def test_the_configured_timeout_is_below_the_pool_timeout(self):
        """The whole point. A send that stalls must fail and release its
        connection with room to spare, rather than racing the pool."""
        from app.core.database import engine

        assert settings.resend_timeout_seconds < engine.pool._timeout

    def test_the_sdk_client_is_replaced_with_a_bounded_one(self, payload):
        import resend

        with patch.object(settings, "resend_api_key", "re_test_key"), \
             patch.object(settings, "email_from", "FC <noreply@example.com>"), \
             patch("resend.Emails.send", return_value={"id": "abc"}):
            ResendProvider().send(payload)

        assert resend.default_http_client._timeout == settings.resend_timeout_seconds

    def test_the_sdk_default_would_have_been_the_pool_timeout(self):
        """Evidence for the premise above, read from the installed SDK
        rather than asserted from memory: left alone, the client really
        does sit on 30 seconds."""
        from resend.http_client_requests import RequestsClient

        assert RequestsClient()._timeout == 30

    def test_the_timeout_is_actually_passed_to_the_transport(self):
        """A constructor argument that never reaches ``requests`` would
        be decoration. This asserts the value arrives where it bites."""
        from resend.http_client_requests import RequestsClient

        client = RequestsClient(timeout=settings.resend_timeout_seconds)
        with patch("requests.request") as req:
            req.return_value.content = b"{}"
            req.return_value.status_code = 200
            req.return_value.headers = {"content-type": "application/json"}
            client.request(method="post", url="https://example.invalid", headers={})
        assert req.call_args.kwargs["timeout"] == settings.resend_timeout_seconds


class TestDeliveryIsUnchanged:
    def test_a_successful_send_is_still_accepted(self, payload):
        with patch.object(settings, "resend_api_key", "re_test_key"), \
             patch.object(settings, "email_from", "FC <noreply@example.com>"), \
             patch("resend.Emails.send", return_value={"id": "msg_123"}) as send:
            result = ResendProvider().send(payload)

        assert result.accepted is True
        assert result.provider_message_id == "msg_123"
        assert send.call_count == 1

    def test_configuration_happens_once_not_once_per_send(self, payload):
        """Swapping the client on every message would allocate for no
        benefit on the hottest path in the comms layer."""
        with patch.object(settings, "resend_api_key", "re_test_key"), \
             patch.object(settings, "email_from", "FC <noreply@example.com>"), \
             patch("resend.Emails.send", return_value={"id": "x"}), \
             patch(
                 "resend.http_client_requests.RequestsClient",
                 wraps=__import__(
                     "resend.http_client_requests", fromlist=["RequestsClient"],
                 ).RequestsClient,
             ) as ctor:
            provider = ResendProvider()
            provider.send(payload)
            provider.send(payload)
            provider.send(payload)

        assert ctor.call_count == 1


class TestTimeoutHandling:
    def test_a_timeout_is_reported_as_a_rejection_not_an_exception(
        self, payload,
    ):
        """The caller holds a DB session. An exception escaping here
        would propagate through the notification loop; a rejected
        result lets it record the failure and move on."""
        import requests

        with patch.object(settings, "resend_api_key", "re_test_key"), \
             patch.object(settings, "email_from", "FC <noreply@example.com>"), \
             patch(
                 "resend.Emails.send",
                 side_effect=requests.exceptions.ReadTimeout("timed out"),
             ):
            result = ResendProvider().send(payload)

        assert result.accepted is False
        assert result.error_class == "ReadTimeout"
        assert "timed out" in (result.error_detail or "")

    def test_a_timeout_does_not_retry_inside_the_provider(self, payload):
        """No uncontrolled retries, and no duplicate emails: one call in,
        one call out. Retry policy belongs to the dispatch layer, which
        carries the idempotency key."""
        import requests

        with patch.object(settings, "resend_api_key", "re_test_key"), \
             patch.object(settings, "email_from", "FC <noreply@example.com>"), \
             patch(
                 "resend.Emails.send",
                 side_effect=requests.exceptions.ReadTimeout("timed out"),
             ) as send:
            ResendProvider().send(payload)

        assert send.call_count == 1

    def test_the_idempotency_key_still_rides_along(self, payload):
        """A retry of the *same* intent must not produce a second email.
        The timeout work must not have disturbed that."""
        payload.metadata["idempotency_key"] = "intent_abc"
        with patch.object(settings, "resend_api_key", "re_test_key"), \
             patch.object(settings, "email_from", "FC <noreply@example.com>"), \
             patch("resend.Emails.send", return_value={"id": "x"}) as send:
            ResendProvider().send(payload)

        assert send.call_args.args[1] == {"idempotency_key": "intent_abc"}


class TestConfigurationFailureIsSurvivable:
    def test_a_failure_to_configure_still_sends(self, payload, caplog):
        """Delivery outranks the bound. A send on the SDK's own default
        is better than no send at all."""
        with patch.object(settings, "resend_api_key", "re_test_key"), \
             patch.object(settings, "email_from", "FC <noreply@example.com>"), \
             patch(
                 "resend.http_client_requests.RequestsClient",
                 side_effect=RuntimeError("cannot build client"),
             ), \
             patch("resend.Emails.send", return_value={"id": "x"}):
            result = ResendProvider().send(payload)

        assert result.accepted is True

    def test_a_failed_configuration_is_retried_on_the_next_send(self, payload):
        """Not latched: one bad attempt must not leave the process
        unbounded for its whole life."""
        import resend

        with patch.object(settings, "resend_api_key", "re_test_key"), \
             patch.object(settings, "email_from", "FC <noreply@example.com>"), \
             patch("resend.Emails.send", return_value={"id": "x"}):
            with patch(
                "resend.http_client_requests.RequestsClient",
                side_effect=RuntimeError("transient"),
            ):
                ResendProvider().send(payload)
            # Second send, configuration now able to succeed.
            ResendProvider().send(payload)

        assert resend.default_http_client._timeout == settings.resend_timeout_seconds
