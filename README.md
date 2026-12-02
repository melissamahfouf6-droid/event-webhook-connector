# Event Webhook Connector

Odoo 19 addon `event_webhook_connector`. It queues signed outbound events when a CRM lead changes stage, a stock picking is completed, or (when Enterprise Helpdesk is installed) a helpdesk ticket is created. It also accepts inbound webhooks on `POST /api/v1/webhooks/inbound`, verifies the HMAC, and stores each `Idempotency-Key` once.

The business transaction only inserts a row in `integration.event.log`. HTTP runs in the scheduled worker `Integration: deliver webhook queue`, once a minute. A user request never waits on the remote host.

## Signature

The signed bytes are `{unix timestamp}.{raw JSON body}`. The header is `X-Webhook-Signature: sha256={hex}`. HMAC-SHA256 uses the endpoint signing secret. Retries send the original timestamp and body, so the signature stays the same and the receiver can deduplicate on `Idempotency-Key`.

The payload keeps the record id, the event code, and the fields captured at enqueue time. The JSON is canonical (`sort_keys`, compact separators) and is stored as the exact string that will be sent.

## Outbound flow

```mermaid
sequenceDiagram
    participant User
    participant Txn as Business transaction
    participant Queue as integration.event.log
    participant Worker as Scheduled worker
    participant Remote as Remote endpoint

    User->>Txn: Change a lead stage, validate a picking, or create a ticket
    Txn->>Queue: Insert status queued, payload, timestamp, idempotency key
    Txn-->>User: Normal Odoo response
    Worker->>Queue: Lock due rows (FOR UPDATE SKIP LOCKED)
    Worker->>Remote: POST the stored body and HMAC header
    alt HTTP 2xx
        Remote-->>Worker: Success
        Worker->>Queue: status sent
    else HTTP 408, 429, 5xx, timeout, or connection error
        Worker->>Queue: status retry, next_attempt_at = now + backoff
    else Other HTTP 4xx, or no signing secret
        Worker->>Queue: status dead_letter
    end
```

Built-in hooks:

| Event code | When it is queued |
| --- | --- |
| `crm.lead.stage_changed` | `stage_id` on `crm.lead` changes |
| `stock.picking.done` | `stock.picking._action_done` leaves the picking in `done` |
| `helpdesk.ticket.created` | `helpdesk.ticket` is created. The hook attaches when that model is installed. |

Subscriptions under **Integration → Configuration** choose the endpoint, model, trigger, and event code. Inactive sample rows ship for the CRM and stock events. Turn them on after the URL and secret are set.

## Inbound flow

```mermaid
sequenceDiagram
    participant Sender
    participant HTTP as POST /api/v1/webhooks/inbound
    participant Queue as integration.event.log
    participant Worker as Scheduled worker

    Sender->>HTTP: JSON body, signature, timestamp, Idempotency-Key
    HTTP->>HTTP: Check media type, size, timestamp skew, HMAC
    alt New key
        HTTP->>Queue: Insert status queued
        HTTP-->>Sender: 202 queued
    else Same company and Idempotency-Key
        HTTP-->>Sender: 200 duplicate, original event id
    else Bad signature or stale timestamp
        HTTP-->>Sender: 401, no row
    end
    Worker->>Queue: Parse JSON and mark sent
```

The unique index is `models.UniqueIndex` on `(company_id, idempotency_key)` for inbound rows. That is the Odoo 19 form of a partial unique index. A concurrent duplicate hits the index, the request rolls back to a savepoint, and the response is still `200` with the original event id.

Timestamp skew is 300 seconds. Bodies larger than 256 KiB are rejected with `413`. The controller does not apply the payload. The worker does, so the HTTP worker stays on a short insert.

## Retry policy

| Attempt after a transient failure | Wait |
| --- | --- |
| 1 | 60 seconds |
| 2 | 120 seconds |
| 3 | 240 seconds |
| 4 | 480 seconds |
| 5 and later | 960 seconds, capped at 3600 |

The default budget is 5 attempts. The next transient failure after the budget, and any non-transient HTTP status (for example `400`), sets `dead_letter`. **Retry Now** on the log, or the list action of the same name, puts the row back to `queued`, clears the attempt budget, and sets `next_attempt_at` to now. The click does not open an HTTP connection. The worker sends it.

Transient statuses are `408`, `429`, `500`, `502`, `503`, `504`, any other `5xx`, timeouts, and connection errors.

## Secrets

The signing secret is a field on `integration.endpoint` limited to **Integration / Manager** (`group_integration_manager`). It is not on the form. Managers set it with **Set signing secret**, and the wizard row is deleted after the write. Integration users can see that a secret is set. They cannot read the value: `read(['signing_secret'])` raises `AccessError`. Internal users who are not in the integration groups have no access to the models (`ir.model.access.csv`).

`INTEGRATION_WEBHOOK_SECRET` is used only when the endpoint field is empty, so a deployment can inject the secret without writing it into a data file. A stored value wins. Payloads, chatter, and error text do not include the secret.

## Sample curl

From the host, the compose server listens on port `8076`. Replace the secret with the inbound endpoint secret (at least 16 characters). The signed message is the timestamp, a dot, and the raw body.

```bash
SECRET='replace-with-a-long-secret'
BODY='{"event":"crm.lead.stage_changed","record_id":15}'
TS=$(date +%s)
SIG=$(printf '%s.%s' "$TS" "$BODY" | openssl dgst -sha256 -hmac "$SECRET" | awk '{print $2}')

curl -sS -D - http://localhost:8076/api/v1/webhooks/inbound \
  -H 'Content-Type: application/json' \
  -H "X-Webhook-Timestamp: $TS" \
  -H "X-Webhook-Signature: sha256=$SIG" \
  -H 'Idempotency-Key: 6f1c0b7e-2a4d-4e1a-9c3a-0b5d8e7f1a22' \
  --data-binary "$BODY"
```

The first call returns `202` and `{"status":"queued",...}`. The same command again returns `200` and `{"status":"duplicate","event_id":...}` and does not create a second log. A wrong signature returns `401` and `{"error":"invalid_signature"}`.

Create an endpoint with direction **Inbound** or **Outbound and inbound**, set the secret, and leave it active before sending the curl. Outbound delivery uses the same headers against the endpoint URL.

## Local setup

```bash
docker compose up
```

Sign in as `admin` / `admin`. Open **Integration**, set a signing secret, then activate the sample subscription or create your own. The database name is `webhook`.

Run the addon tests in a separate database:

```bash
docker compose --profile test run --rm odoo-test
```

The test command runs this addon's tests, not the whole Odoo suite. The test server listens inside the container only.

## Tests

`event_webhook_connector/tests/test_webhook.py` covers:

- a CRM stage change and a done receipt enqueue a log and do not call HTTP in that transaction
- HMAC stability across retries, `503` backoff, `429` retry, timeout retry, and `400` dead letter
- **Retry Now** from the wizard, then a later worker pass marking the row sent
- `AccessError` when an integration user reads `signing_secret`, and when a plain internal user reads endpoints
- inbound duplicate `Idempotency-Key` (`202` then `200`) and invalid signature (`401`) through the model and through `HttpCase` on `POST /api/v1/webhooks/inbound`

## Layout

```text
event_webhook_connector/
  models/          endpoints, subscriptions, queue, CRM, stock, optional Helpdesk
  services/        HMAC and the backoff policy
  controllers/     POST /api/v1/webhooks/inbound
  wizards/         Retry Now, set signing secret
  security/        groups and ir.model.access.csv
  views/
  tests/test_webhook.py
```
