# Part of Event Webhook Connector. LGPL-3.0.

{
    'name': 'Event Webhook Connector',
    'version': '19.0.1.0.0',
    'category': 'Extra Tools',
    'summary': 'Signed outbound events and idempotent inbound webhooks',
    'author': 'Melissa Mahfouf',
    'license': 'LGPL-3',
    'depends': ['crm', 'stock', 'mail'],
    'data': [
        'security/integration_security.xml',
        'security/ir.model.access.csv',
        'data/ir_sequence.xml',
        'data/ir_cron.xml',
        'data/integration_subscription_data.xml',
        'views/integration_endpoint_views.xml',
        'views/integration_subscription_views.xml',
        'views/integration_event_log_views.xml',
        'wizards/retry_wizard_views.xml',
        'wizards/secret_wizard_views.xml',
        'views/integration_menus.xml',
    ],
    'installable': True,
    'application': True,
}
