# Part of Event Webhook Connector. LGPL-3.0.

from odoo import fields, models


class IntegrationEventRetryWizard(models.TransientModel):
    _name = 'integration.event.retry.wizard'
    _description = 'Retry Integration Events'

    log_ids = fields.Many2many(
        'integration.event.log',
        string='Events',
        required=True,
        default=lambda self: self.env.context.get('active_ids'),
    )

    def action_retry(self):
        self.ensure_one()
        self.log_ids.action_retry_now()
        return {'type': 'ir.actions.act_window_close'}
