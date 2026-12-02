# Part of Event Webhook Connector. LGPL-3.0.

import time
import uuid
from unittest.mock import Mock, patch

import requests

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Command
from odoo.tests import HttpCase, TransactionCase, tagged

from odoo.addons.event_webhook_connector.services.policy import backoff_seconds
from odoo.addons.event_webhook_connector.services.signing import sign


SECRET = 'test-secret-value-1'


def signed_headers(secret, body, key, timestamp=None):
    timestamp = timestamp or str(int(time.time()))
    digest = sign(secret, timestamp, body)
    return {
        'Content-Type': 'application/json',
        'X-Webhook-Signature': f'sha256={digest}',
        'X-Webhook-Timestamp': timestamp,
        'Idempotency-Key': key,
    }


@tagged('post_install', '-at_install')
class TestWebhookDispatcher(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.reader = cls.env['res.users'].create({
            'name': 'Integration Reader',
            'login': 'integration.reader.webhook',
            'email': 'integration.reader.webhook@example.com',
            'company_id': cls.env.company.id,
            'company_ids': [Command.set(cls.env.company.ids)],
            'group_ids': [Command.set([cls.env.ref('event_webhook_connector.group_integration_user').id])],
        })
        cls.staff = cls.env['res.users'].create({
            'name': 'Plain Staff',
            'login': 'plain.staff.webhook',
            'email': 'plain.staff.webhook@example.com',
            'company_id': cls.env.company.id,
            'company_ids': [Command.set(cls.env.company.ids)],
            'group_ids': [Command.set([cls.env.ref('base.group_user').id])],
        })
        cls.sales_user = cls.env['res.users'].create({
            'name': 'Nora Sales',
            'login': 'nora.sales.webhook',
            'email': 'nora.sales.webhook@example.com',
            'company_id': cls.env.company.id,
            'company_ids': [Command.set(cls.env.company.ids)],
            'group_ids': [Command.set([cls.env.ref('sales_team.group_sale_salesman').id])],
        })

    def _endpoint(self, direction='outbound', attempts=5, secret=SECRET):
        values = {
            'name': f'{direction} receiver',
            'direction': direction,
            'timeout': 2,
            'max_attempts': attempts,
            'signing_secret': secret,
        }
        if direction != 'inbound':
            values['url'] = 'https://example.invalid/hooks/odoo'
        return self.env['integration.endpoint'].create(values)

    def _subscription(self, event_code, model_name, trigger, attempts=5):
        endpoint = self._endpoint(attempts=attempts)
        model = self.env['ir.model']._get(model_name)
        subscription = self.env['integration.subscription'].create({
            'name': event_code,
            'endpoint_id': endpoint.id,
            'model_id': model.id,
            'trigger': trigger,
            'event_code': event_code,
        })
        return endpoint, subscription

    def test_backoff_doubles_until_the_cap(self):
        self.assertEqual(backoff_seconds(1), 60)
        self.assertEqual(backoff_seconds(2), 120)
        self.assertEqual(backoff_seconds(3), 240)
        self.assertEqual(backoff_seconds(7), 3600)

    def test_stage_change_queues_without_calling_the_remote_host(self):
        endpoint, _subscription = self._subscription('crm.lead.stage_changed', 'crm.lead', 'on_write')
        stage = self.env['crm.stage'].create({'name': 'Qualified'})
        lead = self.env['crm.lead'].create({
            'name': 'Harbor inquiry',
            'user_id': self.sales_user.id,
        })
        with patch('odoo.addons.event_webhook_connector.models.event_log.requests.post') as mocked:
            lead.with_user(self.sales_user).write({'stage_id': stage.id})
            mocked.assert_not_called()
        log = self.env['integration.event.log'].search([
            ('res_model', '=', 'crm.lead'),
            ('res_id', '=', lead.id),
        ])
        self.assertEqual(len(log), 1)
        self.assertEqual(log.status, 'queued')
        self.assertEqual(log.event_code, 'crm.lead.stage_changed')
        self.assertNotIn(SECRET, log.payload)
        self.assertIn('Qualified', log.payload)
        self.assertTrue(log.signature)
        with self.assertRaises(AccessError):
            endpoint.with_user(self.sales_user).read(['signing_secret'])

    def test_done_picking_queues_an_outbound_event(self):
        self._subscription('stock.picking.done', 'stock.picking', 'on_state')
        product = self.env['product.product'].create({
            'name': 'Webhook Cable',
            'is_storable': True,
        })
        warehouse = self.env['stock.warehouse'].search([
            ('company_id', '=', self.env.company.id),
        ], limit=1)
        supplier = self.env.ref('stock.stock_location_suppliers')
        picking = self.env['stock.picking'].create({
            'picking_type_id': warehouse.in_type_id.id,
            'location_id': supplier.id,
            'location_dest_id': warehouse.lot_stock_id.id,
            'move_ids': [Command.create({
                'description_picking': 'Webhook Cable',
                'product_id': product.id,
                'product_uom_qty': 1,
                'product_uom': product.uom_id.id,
                'location_id': supplier.id,
                'location_dest_id': warehouse.lot_stock_id.id,
            })],
        })
        picking.action_confirm()
        picking.move_ids.write({'quantity': 1, 'picked': True})
        with patch('odoo.addons.event_webhook_connector.models.event_log.requests.post') as mocked:
            picking.with_context(skip_backorder=True).button_validate()
            mocked.assert_not_called()
        self.assertEqual(picking.state, 'done')
        log = self.env['integration.event.log'].search([
            ('res_model', '=', 'stock.picking'),
            ('res_id', '=', picking.id),
            ('event_code', '=', 'stock.picking.done'),
        ])
        self.assertEqual(len(log), 1)
        self.assertEqual(log.status, 'queued')
        self.assertIn(picking.name, log.payload)

    def test_transient_failure_retries_then_dead_letters(self):
        _endpoint, _subscription = self._subscription(
            'crm.lead.stage_changed', 'crm.lead', 'on_write', attempts=2,
        )
        stage = self.env['crm.stage'].create({'name': 'Won'})
        lead = self.env['crm.lead'].create({'name': 'Pier inquiry'})
        lead.write({'stage_id': stage.id})
        log = self.env['integration.event.log'].search([
            ('res_id', '=', lead.id),
            ('event_code', '=', 'crm.lead.stage_changed'),
        ])
        unavailable = Mock(status_code=503, text='unavailable')
        with patch('odoo.addons.event_webhook_connector.models.event_log.requests.post', return_value=unavailable) as mocked:
            self.env['integration.event.log']._cron_process_queue()
            self.assertEqual(log.status, 'retry')
            self.assertEqual(log.attempt_count, 1)
            self.assertEqual(log.last_http_status, 503)
            first_signature = mocked.call_args.kwargs['headers']['X-Webhook-Signature']
            self.assertGreater(log.next_attempt_at, fields.Datetime.now())
            log.next_attempt_at = fields.Datetime.now()
            self.env['integration.event.log']._cron_process_queue()
            second_signature = mocked.call_args.kwargs['headers']['X-Webhook-Signature']
        self.assertEqual(first_signature, second_signature)
        self.assertEqual(log.status, 'dead_letter')
        self.assertIn('503', log.dead_letter_reason)
        raw = log.payload.encode('utf-8')
        self.assertEqual(first_signature, 'sha256=' + sign(SECRET, log.signed_timestamp, raw))

        log.action_retry_now()
        self.assertEqual(log.status, 'queued')
        self.assertEqual(log.attempt_count, 0)
        self.assertFalse(log.dead_letter_reason)
        accepted = Mock(status_code=200, text='ok')
        with patch('odoo.addons.event_webhook_connector.models.event_log.requests.post', return_value=accepted):
            self.env['integration.event.log']._cron_process_queue()
        self.assertEqual(log.status, 'sent')
        self.assertNotIn(SECRET, log.response_body or '')

    def test_timeout_retries_and_client_error_is_dead_letter(self):
        self._subscription('crm.lead.stage_changed', 'crm.lead', 'on_write', attempts=3)
        stage = self.env['crm.stage'].create({'name': 'Hold'})
        lead = self.env['crm.lead'].create({'name': 'Timeout inquiry'})
        lead.write({'stage_id': stage.id})
        log = self.env['integration.event.log'].search([('res_id', '=', lead.id)])
        with patch(
            'odoo.addons.event_webhook_connector.models.event_log.requests.post',
            side_effect=requests.Timeout('slow'),
        ):
            self.env['integration.event.log']._cron_process_queue()
        self.assertEqual(log.status, 'retry')
        self.assertEqual(log.last_error, 'The remote endpoint timed out.')

        rejected = Mock(status_code=400, text='bad request')
        log.next_attempt_at = fields.Datetime.now()
        with patch('odoo.addons.event_webhook_connector.models.event_log.requests.post', return_value=rejected):
            self.env['integration.event.log']._cron_process_queue()
        self.assertEqual(log.status, 'dead_letter')
        self.assertEqual(log.last_http_status, 400)

    def test_rate_limit_is_transient(self):
        self._subscription('crm.lead.stage_changed', 'crm.lead', 'on_write')
        stage = self.env['crm.stage'].create({'name': 'Review'})
        lead = self.env['crm.lead'].create({'name': 'Rate limit inquiry'})
        lead.write({'stage_id': stage.id})
        log = self.env['integration.event.log'].search([('res_id', '=', lead.id)])
        limited = Mock(status_code=429, text='slow down')
        with patch('odoo.addons.event_webhook_connector.models.event_log.requests.post', return_value=limited):
            self.env['integration.event.log']._cron_process_queue()
        self.assertEqual(log.status, 'retry')
        self.assertEqual(log.last_http_status, 429)

    def test_retry_wizard_requeues_a_dead_letter(self):
        self._subscription('crm.lead.stage_changed', 'crm.lead', 'on_write', attempts=1)
        stage = self.env['crm.stage'].create({'name': 'Lost'})
        lead = self.env['crm.lead'].create({'name': 'Wizard inquiry'})
        lead.write({'stage_id': stage.id})
        log = self.env['integration.event.log'].search([('res_id', '=', lead.id)])
        failed = Mock(status_code=500, text='down')
        with patch('odoo.addons.event_webhook_connector.models.event_log.requests.post', return_value=failed):
            self.env['integration.event.log']._cron_process_queue()
        self.assertEqual(log.status, 'dead_letter')
        wizard = self.env['integration.event.retry.wizard'].create({
            'log_ids': [Command.set(log.ids)],
        })
        wizard.action_retry()
        self.assertEqual(log.status, 'queued')

    def test_signing_secret_stays_hidden(self):
        endpoint = self._endpoint()
        wizard = self.env['integration.endpoint.secret.wizard'].create({
            'endpoint_id': endpoint.id,
            'signing_secret': 'rotated-secret-value',
        })
        wizard.action_save()
        self.assertEqual(endpoint.sudo().signing_secret, 'rotated-secret-value')
        self.assertTrue(endpoint.with_user(self.reader).secret_is_set)
        self.assertNotIn('signing_secret', endpoint.with_user(self.reader).fields_get())
        with self.assertRaises(AccessError):
            endpoint.with_user(self.reader).read(['signing_secret'])
        with self.assertRaises(AccessError):
            self.env['integration.endpoint'].with_user(self.staff).search([])
        with self.assertRaises(ValidationError):
            self.env['integration.endpoint.secret.wizard'].create({
                'endpoint_id': endpoint.id,
                'signing_secret': 'short',
            }).action_save()

    def test_inbound_dedup_and_bad_signature(self):
        self._endpoint(direction='inbound')
        body = b'{"event":"crm.lead.stage_changed","record_id":15}'
        key = str(uuid.uuid4())
        rejected = self.env['integration.event.log']._accept_inbound(
            body,
            'sha256=' + ('ab' * 32),
            str(int(time.time())),
            key,
            'application/json',
        )
        self.assertEqual(rejected['http_status'], 401)
        self.assertEqual(rejected['payload']['error'], 'invalid_signature')
        self.assertFalse(self.env['integration.event.log'].search([('idempotency_key', '=', key)]))

        headers = signed_headers(SECRET, body, key)
        accepted = self.env['integration.event.log']._accept_inbound(
            body,
            headers['X-Webhook-Signature'],
            headers['X-Webhook-Timestamp'],
            key,
            'application/json',
        )
        self.assertEqual(accepted['http_status'], 202)
        replay = self.env['integration.event.log']._accept_inbound(
            body,
            headers['X-Webhook-Signature'],
            headers['X-Webhook-Timestamp'],
            key,
            'application/json',
        )
        self.assertEqual(replay['http_status'], 200)
        self.assertEqual(replay['payload']['status'], 'duplicate')
        self.assertEqual(replay['payload']['event_id'], accepted['payload']['event_id'])
        self.assertEqual(self.env['integration.event.log'].search_count([('idempotency_key', '=', key)]), 1)
        self.assertNotIn(SECRET, str(replay['payload']))

        stale = self.env['integration.event.log']._accept_inbound(
            body,
            signed_headers(SECRET, body, str(uuid.uuid4()), timestamp='1')['X-Webhook-Signature'],
            '1',
            str(uuid.uuid4()),
            'application/json',
        )
        self.assertEqual(stale['http_status'], 401)
        self.assertEqual(stale['payload']['error'], 'stale_timestamp')


@tagged('post_install', '-at_install')
class TestInboundWebhookHttp(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.endpoint = cls.env['integration.endpoint'].create({
            'name': 'Inbound HTTP',
            'direction': 'inbound',
            'signing_secret': SECRET,
            'timeout': 2,
            'max_attempts': 5,
        })

    def test_http_duplicate_key_and_invalid_signature(self):
        body = b'{"source":"partner-bus","message":"ticket opened"}'
        key = str(uuid.uuid4())
        headers = signed_headers(SECRET, body, key)
        first = self.url_open('/api/v1/webhooks/inbound', data=body, headers=headers)
        self.assertEqual(first.status_code, 202)
        first_payload = first.json()
        self.assertEqual(first_payload['status'], 'queued')
        self.assertNotIn(SECRET, first.text)

        replay = self.url_open('/api/v1/webhooks/inbound', data=body, headers=headers)
        self.assertEqual(replay.status_code, 200)
        replay_payload = replay.json()
        self.assertEqual(replay_payload['status'], 'duplicate')
        self.assertEqual(replay_payload['event_id'], first_payload['event_id'])
        self.env.invalidate_all()
        self.assertEqual(self.env['integration.event.log'].search_count([
            ('idempotency_key', '=', key),
        ]), 1)

        bad = dict(headers)
        bad['X-Webhook-Signature'] = 'sha256=' + ('cd' * 32)
        bad['Idempotency-Key'] = str(uuid.uuid4())
        rejected = self.url_open('/api/v1/webhooks/inbound', data=body, headers=bad)
        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(rejected.json()['error'], 'invalid_signature')
        self.env.invalidate_all()
        self.assertFalse(self.env['integration.event.log'].search([
            ('idempotency_key', '=', bad['Idempotency-Key']),
        ]))
