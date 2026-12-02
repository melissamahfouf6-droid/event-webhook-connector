# Part of Event Webhook Connector. LGPL-3.0.

from odoo import models


class Base(models.AbstractModel):
    _inherit = 'base'

    def _integration_emit(self, event_code, trigger, data=None):
        """Queue webhook deliveries for this recordset. No HTTP call happens here."""
        if not self or self.env.context.get('integration_webhook_off'):
            return self.env['integration.event.log']
        if 'integration.subscription' not in self.env.registry:
            return self.env['integration.event.log']
        return self.env['integration.subscription'].sudo()._enqueue(
            self, event_code, trigger, data,
        )
