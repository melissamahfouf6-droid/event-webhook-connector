# Part of Event Webhook Connector. LGPL-3.0.

from odoo import models


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    def write(self, vals):
        previous = {}
        if 'stage_id' in vals and not self.env.context.get('integration_webhook_off'):
            previous = {lead.id: lead.stage_id for lead in self}
        result = super().write(vals)
        if previous:
            changed = self.filtered(lambda lead: previous.get(lead.id) != lead.stage_id)
            changed._integration_emit(
                'crm.lead.stage_changed',
                'on_write',
                data=lambda lead: {
                    'name': lead.name or '',
                    'type': lead.type or '',
                    'stage': lead.stage_id.name or '',
                    'previous_stage': previous[lead.id].name or '',
                    'email': lead.email_from or '',
                },
            )
        return result
