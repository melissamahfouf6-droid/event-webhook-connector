# Part of Event Webhook Connector. LGPL-3.0.

from odoo import api, fields, models


class IntegrationSubscription(models.Model):
    _name = 'integration.subscription'
    _description = 'Integration Event Subscription'
    _order = 'event_code, id'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    endpoint_id = fields.Many2one(
        'integration.endpoint',
        required=True,
        ondelete='restrict',
        check_company=True,
    )
    company_id = fields.Many2one(
        'res.company',
        default=lambda self: self.env.company,
        index=True,
    )
    model_id = fields.Many2one('ir.model', required=True, ondelete='cascade')
    model_name = fields.Char(related='model_id.model', store=True, index=True)
    trigger = fields.Selection(
        [
            ('on_create', 'On create'),
            ('on_write', 'On write'),
            ('on_state', 'On state'),
        ],
        required=True,
        default='on_write',
    )
    event_code = fields.Char(required=True, index=True)

    @api.model
    def _enqueue(self, records, event_code, trigger, data_builder):
        if not records:
            return self.env['integration.event.log']
        subscriptions = self.search([
            ('active', '=', True),
            ('event_code', '=', event_code),
            ('trigger', '=', trigger),
            ('model_name', '=', records._name),
            ('endpoint_id.active', '=', True),
            ('endpoint_id.direction', 'in', ('outbound', 'both')),
        ])
        logs = self.env['integration.event.log']
        for record in records:
            if not isinstance(record.id, int):
                continue
            company = self._company_of(record)
            extra = data_builder(record) if data_builder else {}
            for subscription in subscriptions:
                if subscription.company_id and subscription.company_id != company:
                    continue
                logs |= self.env['integration.event.log']._queue_outbound(
                    subscription, record, company, extra,
                )
        return logs

    @api.model
    def _company_of(self, record):
        company = record._fields.get('company_id') and record.company_id
        return company or self.env.company
