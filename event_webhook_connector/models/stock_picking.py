# Part of Event Webhook Connector. LGPL-3.0.

from odoo import models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    def _action_done(self):
        result = super()._action_done()
        done = self.filtered(lambda picking: picking.state == 'done')
        done._integration_emit(
            'stock.picking.done',
            'on_state',
            data=lambda picking: {
                'name': picking.name or '',
                'state': picking.state or '',
                'origin': picking.origin or '',
                'partner': picking.partner_id.name or '',
            },
        )
        return result
