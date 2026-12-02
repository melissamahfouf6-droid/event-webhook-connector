# Part of Event Webhook Connector. LGPL-3.0.

from odoo import fields, models
from odoo.exceptions import ValidationError


class IntegrationEndpointSecretWizard(models.TransientModel):
    _name = 'integration.endpoint.secret.wizard'
    _description = 'Set Integration Signing Secret'

    endpoint_id = fields.Many2one('integration.endpoint', required=True)
    signing_secret = fields.Char(
        required=True,
        groups='event_webhook_connector.group_integration_manager',
    )

    def action_save(self):
        self.ensure_one()
        self.endpoint_id._check_manager()
        secret = (self.signing_secret or '').strip()
        if len(secret) < 16:
            raise ValidationError(self.env._('Use a signing secret of at least 16 characters.'))
        self.endpoint_id.sudo().write({'signing_secret': secret})
        self.unlink()
        return {'type': 'ir.actions.act_window_close'}
