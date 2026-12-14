{
    "name": "Silae Connector",
    "version": "19.0.1.0.0",
    "category": "Human Resources",
    "summary": "Connecteur générique vers l'API REST Silae Paie",
    "description": """
Socle générique de connexion à l'API Silae Paie :
- configuration des backends (mock / test / production)
- client API (OAuth2 client credentials + clé APIM, retry, gestion ApiErrors)
- journal des appels
Aucune logique métier projet : les intégrations spécifiques vont dans des modules dédiés.
    """,
    "author": "Prelium",
    "website": "https://www.prelium.fr",
    "license": "LGPL-3",
    "depends": ["base", "mail", "hr_holidays"],
    "external_dependencies": {"python": ["requests"]},
    "data": [
        "security/ir.model.access.csv",
        "data/ir_cron.xml",
        "views/silae_backend_views.xml",
        "views/silae_call_log_views.xml",
        "views/menus.xml",
        "views/silae_payslip_views.xml",
        "views/silae_payroll_import_views.xml",
        "views/silae_payroll_menus.xml",
        "views/silae_leave_views.xml",
        "views/silae_variable_views.xml",
    ],
    "installable": True,
    "application": False,
}
