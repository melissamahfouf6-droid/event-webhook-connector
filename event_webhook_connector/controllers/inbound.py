# Part of Event Webhook Connector. LGPL-3.0.

from odoo import http
from odoo.http import request


class InboundWebhookController(http.Controller):

    @http.route(
        '/api/v1/webhooks/inbound',
        type='http',
        auth='public',
        methods=['POST'],
        csrf=False,
        save_session=False,
    )
    def inbound(self):
        incoming = request.httprequest
        outcome = request.env['integration.event.log'].sudo()._accept_inbound(
            incoming.get_data(cache=True, as_text=False) or b'',
            incoming.headers.get('X-Webhook-Signature', ''),
            incoming.headers.get('X-Webhook-Timestamp', ''),
            incoming.headers.get('Idempotency-Key', ''),
            incoming.headers.get('Content-Type', ''),
        )
        return request.make_json_response(outcome['payload'], status=outcome['http_status'])
