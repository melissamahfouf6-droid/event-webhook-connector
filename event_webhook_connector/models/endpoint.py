# Part of Event Webhook Connector. LGPL-3.0.

import os

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


class IntegrationEndpoint(models.Model):
    _name = 'integration.endpoint'
    _description = 'Integration Endpoint'
    _order = 'name, id'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    direction = fields.Selection(
        [('outbound', 'Outbound'), ('inbound', 'Inbound'), ('both', 'Outbound and inbound')],
        required=True,
        default='outbound',
    )
    url = fields.Char(string='Delivery URL')
    company_id = fields.Many2one(
        'res.company',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    timeout = fields.Integer(default=10, required=True)
    max_attempts = fields.Integer(default=5, required=True)
    signing_secret = fields.Char(
        string='Signing Secret',
        copy=False,
        groups='event_webhook_connector.group_integration_manager',
    )
    secret_is_set = fields.Boolean(compute='_compute_secret_is_set')

    @api.depends('signing_secret')
    def _compute_secret_is_set(self):
        env_secret = os.environ.get('INTEGRATION_WEBHOOK_SECRET')
        for endpoint in self:
            stored = endpoint.sudo().signing_secret
            endpoint.secret_is_set = bool(stored or env_secret)

    def _signing_secret_value(self):
        """Return the secret for signing. Callers must already be authorized."""
        self.ensure_one()
        stored = self.sudo().signing_secret
        if stored:
            return stored
        return os.environ.get('INTEGRATION_WEBHOOK_SECRET') or ''

    @api.constrains('url', 'direction')
    def _check_url(self):
        for endpoint in self:
            if endpoint.direction == 'inbound':
                continue
            url = endpoint.url or ''
            if not url.startswith(('https://', 'http://')):
                raise ValidationError(self.env._(
                    'The delivery URL must start with https:// or http://.'
                ))

    @api.constrains('timeout', 'max_attempts')
    def _check_delivery_limits(self):
        for endpoint in self:
            if endpoint.timeout < 1 or endpoint.timeout > 30:
                raise ValidationError(self.env._('The HTTP timeout must be between 1 and 30 seconds.'))
            if endpoint.max_attempts < 1 or endpoint.max_attempts > 10:
                raise ValidationError(self.env._('The attempt budget must be between 1 and 10.'))

    def action_open_secret_wizard(self):
        self.ensure_one()
        self._check_manager()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._('Set signing secret'),
            'res_model': 'integration.endpoint.secret.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_endpoint_id': self.id},
        }

    def _check_manager(self):
        if self.env.su:
            return
        if not self.env.user.has_group('event_webhook_connector.group_integration_manager'):
            raise AccessError(self.env._('Only an integration manager can change a signing secret.'))
