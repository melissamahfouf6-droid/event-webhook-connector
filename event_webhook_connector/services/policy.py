# Part of Event Webhook Connector. LGPL-3.0.

"""Retry policy for the integration worker.

Transient failures wait ``60 * 2^(attempt-1)`` seconds, capped at one hour.
HTTP 408, 429, and 5xx are transient. Other 4xx responses are permanent and
go straight to the dead-letter status. Timeouts and connection errors are
transient. A manual Retry Now starts a new attempt budget.
"""

BACKOFF_BASE_SECONDS = 60
BACKOFF_CAP_SECONDS = 3600
TIMESTAMP_SKEW_SECONDS = 300
MAX_BODY_BYTES = 262144
TRANSIENT_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})


def backoff_seconds(failed_attempts):
    exponent = max(int(failed_attempts), 1) - 1
    return min(BACKOFF_BASE_SECONDS * (2 ** exponent), BACKOFF_CAP_SECONDS)


def is_transient_status(status_code):
    if status_code is None:
        return True
    if status_code in TRANSIENT_STATUS_CODES:
        return True
    return status_code >= 500


def is_success_status(status_code):
    return status_code is not None and 200 <= status_code < 300
