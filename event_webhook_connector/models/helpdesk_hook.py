# Part of Event Webhook Connector. LGPL-3.0.

from odoo import api, models


class IntegrationHelpdeskHook(models.AbstractModel):
    """Attach a create hook when Enterprise Helpdesk is installed.

    Community Odoo 19 does not ship ``helpdesk``. The subscription
    ``helpdesk.ticket.created`` starts working as soon as that model exists.
    """

    _name = 'integration.helpdesk.hook'
    _description = 'Optional Helpdesk Ticket Hook'

    def _register_hook(self):
        super()._register_hook()
        if 'helpdesk.ticket' not in self.env.registry:
            return
        model_cls = self.env.registry['helpdesk.ticket']
        if getattr(model_cls, '_integration_create_wrapped', False):
            return
        original_create = model_cls.create

        @api.model_create_multi
        def integration_create(self, vals_list):
            records = original_create(self, vals_list)
            records._integration_emit(
                'helpdesk.ticket.created',
                'on_create',
                data=lambda ticket: {
                    'name': ticket.display_name or '',
                },
            )
            return records

        model_cls.create = integration_create
        model_cls._integration_create_wrapped = True
