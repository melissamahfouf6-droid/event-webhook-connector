# Part of Event Webhook Connector. LGPL-3.0.

import json
import time
import uuid
from datetime import timedelta

import psycopg2
import requests

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.event_webhook_connector.services.policy import (
    TIMESTAMP_SKEW_SECONDS,
    MAX_BODY_BYTES,
    backoff_seconds,
    is_success_status,
    is_transient_status,
)
from odoo.addons.event_webhook_connector.services.signing import (
    canonical_json,
    sign,
    verify,
)

class IntegrationEventLog(models.Model):
    _name = 'integration.event.log'
    _description = 'Integration Event Log'
    _inherit = ['mail.thread']
    _order = 'id desc'

    name = fields.Char(required=True, default='New', copy=False, readonly=True)
    direction = fields.Selection(
        [('outbound', 'Outbound'), ('inbound', 'Inbound')],
        required=True,
        index=True,
        readonly=True,
    )
    status = fields.Selection(
        [
            ('queued', 'Queued'),
            ('retry', 'Retry'),
            ('sent', 'Sent'),
            ('dead_letter', 'Dead letter'),
        ],
        required=True,
        default='queued',
        index=True,
        tracking=True,
        readonly=True,
    )
    event_code = fields.Char(required=True, readonly=True, index=True)
    endpoint_id = fields.Many2one('integration.endpoint', readonly=True, check_company=True)
    subscription_id = fields.Many2one('integration.subscription', readonly=True, check_company=True)
    company_id = fields.Many2one('res.company', required=True, index=True, readonly=True)
    res_model = fields.Char(readonly=True, index=True)
    res_id = fields.Integer(readonly=True)
    payload = fields.Text(required=True, readonly=True)
    idempotency_key = fields.Char(required=True, readonly=True, index=True)
    signed_timestamp = fields.Char(readonly=True)
    signature = fields.Char(readonly=True)
    attempt_count = fields.Integer(readonly=True, default=0)
    max_attempts = fields.Integer(readonly=True, default=5)
    next_attempt_at = fields.Datetime(index=True, readonly=True)
    last_http_status = fields.Integer(readonly=True)
    last_error = fields.Text(readonly=True)
    response_body = fields.Text(readonly=True)
    dead_letter_reason = fields.Text(readonly=True, tracking=True)

    _inbound_idempotency_key = models.UniqueIndex(
        "(company_id, idempotency_key) WHERE direction = 'inbound'",
        'This inbound Idempotency-Key was already accepted.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', 'New') in (False, 'New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('integration.event.log') or 'New'
        return super().create(vals_list)

    @api.model
    def _queue_outbound(self, subscription, record, company, extra):
        occurred = fields.Datetime.now()
        occurred_at = occurred.isoformat() if hasattr(occurred, 'isoformat') else str(occurred)
        payload = {
            'event': subscription.event_code,
            'occurred_at': occurred_at,
            'model': record._name,
            'record_id': record.id,
            'company_id': company.id,
            'data': extra,
        }
        body = canonical_json(payload)
        timestamp = str(int(time.time()))
        secret = subscription.endpoint_id._signing_secret_value()
        digest = sign(secret, timestamp, body.encode('utf-8')) if secret else ''
        return self.sudo().create({
            'direction': 'outbound',
            'status': 'queued',
            'event_code': subscription.event_code,
            'endpoint_id': subscription.endpoint_id.id,
            'subscription_id': subscription.id,
            'company_id': company.id,
            'res_model': record._name,
            'res_id': record.id,
            'payload': body,
            'idempotency_key': str(uuid.uuid4()),
            'signed_timestamp': timestamp,
            'signature': digest,
            'max_attempts': subscription.endpoint_id.max_attempts,
            'next_attempt_at': fields.Datetime.now(),
        })

    @api.model
    def _accept_inbound(self, raw_body, signature_header, timestamp, idempotency_key, content_type):
        """Validate one inbound call and persist it once. No downstream work runs here."""
        media_type = (content_type or '').split(';', 1)[0].strip().lower()
        if media_type != 'application/json':
            return self._reject(415, 'unsupported_media_type')
        if len(raw_body or b'') > MAX_BODY_BYTES:
            return self._reject(413, 'payload_too_large')
        key = (idempotency_key or '').strip()
        if not key or len(key) > 128:
            return self._reject(400, 'missing_idempotency_key')
        if not self._timestamp_is_fresh(timestamp):
            return self._reject(401, 'stale_timestamp')
        endpoint = self._match_inbound_endpoint(raw_body or b'', signature_header, timestamp)
        if not endpoint:
            return self._reject(401, 'invalid_signature')
        existing = self.sudo().search([
            ('direction', '=', 'inbound'),
            ('company_id', '=', endpoint.company_id.id),
            ('idempotency_key', '=', key),
        ], limit=1)
        if existing:
            return self._duplicate_response(existing)
        digest = signature_header.strip()
        if digest.lower().startswith('sha256='):
            digest = digest.split('=', 1)[1].strip()
        try:
            body_text = (raw_body or b'').decode('utf-8')
        except UnicodeDecodeError:
            return self._reject(400, 'invalid_payload')
        vals = {
            'direction': 'inbound',
            'status': 'queued',
            'event_code': 'inbound.webhook',
            'endpoint_id': endpoint.id,
            'company_id': endpoint.company_id.id,
            'payload': body_text,
            'idempotency_key': key,
            'signed_timestamp': timestamp.strip(),
            'signature': digest,
            'max_attempts': endpoint.max_attempts,
            'next_attempt_at': fields.Datetime.now(),
        }
        try:
            with self.env.cr.savepoint():
                log = self.sudo().create(vals)
                log.flush_recordset()
        except psycopg2.Error:
            existing = self.sudo().search([
                ('direction', '=', 'inbound'),
                ('company_id', '=', endpoint.company_id.id),
                ('idempotency_key', '=', key),
            ], limit=1)
            if existing:
                return self._duplicate_response(existing)
            raise
        return {
            'http_status': 202,
            'payload': {
                'status': 'queued',
                'event_id': log.id,
                'idempotency_key': key,
            },
        }

    @api.model
    def _reject(self, status, code):
        return {'http_status': status, 'payload': {'error': code}}

    @api.model
    def _duplicate_response(self, log):
        return {
            'http_status': 200,
            'payload': {
                'status': 'duplicate',
                'event_id': log.id,
                'idempotency_key': log.idempotency_key,
            },
        }

    @api.model
    def _timestamp_is_fresh(self, timestamp):
        try:
            stamp = int(str(timestamp).strip())
        except (TypeError, ValueError):
            return False
        return abs(time.time() - stamp) <= TIMESTAMP_SKEW_SECONDS

    @api.model
    def _match_inbound_endpoint(self, raw_body, signature_header, timestamp):
        endpoints = self.env['integration.endpoint'].sudo().search([
            ('active', '=', True),
            ('direction', 'in', ('inbound', 'both')),
        ])
        for endpoint in endpoints:
            secret = endpoint._signing_secret_value()
            if secret and verify(secret, timestamp.strip(), raw_body, signature_header or ''):
                return endpoint
        return self.env['integration.endpoint']

    @api.model
    def _cron_process_queue(self, limit=50):
        """Deliver due rows. This runs in the scheduled worker, not in the user request."""
        now = fields.Datetime.now()
        candidates = self.sudo().search([
            ('status', 'in', ('queued', 'retry')),
            '|', ('next_attempt_at', '=', False), ('next_attempt_at', '<=', now),
        ], limit=limit, order='id')
        if not candidates:
            return
        self.env.cr.execute(
            'SELECT id FROM integration_event_log WHERE id IN %s FOR UPDATE SKIP LOCKED',
            (tuple(candidates.ids),),
        )
        locked_ids = [row[0] for row in self.env.cr.fetchall()]
        for log in self.sudo().browse(locked_ids):
            with self.env.cr.savepoint():
                if log.direction == 'inbound':
                    log._apply_inbound()
                else:
                    log._deliver_outbound()

    def _deliver_outbound(self):
        self.ensure_one()
        endpoint = self.endpoint_id
        secret = endpoint._signing_secret_value()
        if not secret:
            self._move_to_dead_letter('The signing secret is not configured.')
            return
        raw = (self.payload or '').encode('utf-8')
        digest = sign(secret, self.signed_timestamp, raw)
        headers = {
            'Content-Type': 'application/json',
            'X-Webhook-Signature': f'sha256={digest}',
            'X-Webhook-Timestamp': self.signed_timestamp,
            'X-Webhook-Event': self.event_code,
            'Idempotency-Key': self.idempotency_key,
            'User-Agent': 'Odoo-EventWebhook/19.0',
        }
        try:
            response = requests.post(
                endpoint.url,
                data=raw,
                headers=headers,
                timeout=endpoint.timeout,
            )
        except requests.Timeout:
            self._register_failure(None, 'The remote endpoint timed out.', transient=True)
            return
        except requests.ConnectionError:
            self._register_failure(None, 'The remote endpoint could not be reached.', transient=True)
            return
        body = (response.text or '')[:2000]
        if is_success_status(response.status_code):
            self.write({
                'status': 'sent',
                'signature': digest,
                'last_http_status': response.status_code,
                'response_body': body,
                'last_error': False,
            })
            self.message_post(body=self.env._(
                'Delivered %(event)s to %(url)s with HTTP %(status)s.',
                event=self.event_code,
                url=endpoint.url,
                status=response.status_code,
            ))
            return
        transient = is_transient_status(response.status_code)
        self._register_failure(
            response.status_code,
            self.env._('The remote endpoint returned HTTP %s.', response.status_code),
            transient=transient,
            response_body=body,
        )

    def _apply_inbound(self):
        """Worker-side inbound handling. Invalid JSON is permanent."""
        self.ensure_one()
        try:
            json.loads(self.payload or '')
        except json.JSONDecodeError:
            self._move_to_dead_letter('The inbound payload is not valid JSON.')
            return
        self.write({'status': 'sent', 'last_error': False})
        self.message_post(body=self.env._('Inbound payload stored for %s.', self.idempotency_key))

    def _register_failure(self, status_code, message, transient, response_body=None):
        self.ensure_one()
        attempts = self.attempt_count + 1
        vals = {
            'attempt_count': attempts,
            'last_error': message,
            'last_http_status': status_code or 0,
        }
        if response_body is not None:
            vals['response_body'] = response_body
        if transient and attempts < self.max_attempts:
            delay = backoff_seconds(attempts)
            vals.update({
                'status': 'retry',
                'next_attempt_at': fields.Datetime.now() + timedelta(seconds=delay),
            })
            self.write(vals)
            self.message_post(body=self.env._(
                'Attempt %(attempt)s failed (%(reason)s). The worker retries in %(seconds)s seconds.',
                attempt=attempts,
                reason=message,
                seconds=delay,
            ))
            return
        vals.update({
            'status': 'dead_letter',
            'dead_letter_reason': message,
        })
        self.write(vals)
        self.message_post(body=self.env._('Moved to dead letter: %s', message))

    def _move_to_dead_letter(self, message):
        self.write({
            'status': 'dead_letter',
            'dead_letter_reason': message,
            'last_error': message,
            'attempt_count': self.attempt_count + 1,
        })
        self.message_post(body=self.env._('Moved to dead letter: %s', message))

    def action_retry_now(self):
        """Requeue failed rows for the worker. The button does not call the remote host."""
        self._check_manager()
        self.check_access('write')
        eligible = self.filtered(lambda log: log.status in ('dead_letter', 'retry'))
        if len(eligible) != len(self):
            raise UserError(self.env._('Retry Now is available for retry and dead-letter rows.'))
        now = fields.Datetime.now()
        for log in eligible:
            previous = log.attempt_count
            log.write({
                'status': 'queued',
                'next_attempt_at': now,
                'attempt_count': 0,
                'dead_letter_reason': False,
                'last_error': False,
            })
            log.message_post(body=self.env._(
                'Retry Now requeued this event after %(previous)s failed attempts.',
                previous=previous,
            ))
        return True

    def _check_manager(self):
        if self.env.su:
            return
        if not self.env.user.has_group('event_webhook_connector.group_integration_manager'):
            raise AccessError(self.env._('Only an integration manager can retry a webhook.'))
