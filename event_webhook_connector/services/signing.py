# Part of Event Webhook Connector. LGPL-3.0.

"""HMAC-SHA256 signatures for outbound and inbound webhook bodies.

The signed message is ``{unix_timestamp}.{raw_body}``. The header value is
``sha256={hex digest}``. The same timestamp and body are reused on retries so
a receiver can treat the replay as the same delivery.
"""

import hashlib
import hmac
import json


def canonical_json(payload):
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def payload_message(timestamp, body):
    return timestamp.encode('ascii') + b'.' + body


def sign(secret, timestamp, body):
    digest = hmac.new(secret.encode('utf-8'), payload_message(timestamp, body), hashlib.sha256)
    return digest.hexdigest()


def verify(secret, timestamp, body, header):
    if not secret or not header or not timestamp:
        return False
    provided = header.strip()
    if provided.lower().startswith('sha256='):
        provided = provided.split('=', 1)[1].strip()
    expected = sign(secret, timestamp, body)
    if len(provided) != len(expected):
        return False
    return hmac.compare_digest(expected, provided)
