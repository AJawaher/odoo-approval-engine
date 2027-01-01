{
    "name": "Approval Engine",
    "version": "19.0.1.0.0",
    "category": "Productivity",
    "summary": "No-code, multi-level approvals on any button of any model "
               "(sales orders, purchase orders, invoices...)",
    "description": """
Add an approval step in front of any button, without writing code.

* Configure a rule: document model, the button to guard (for example
  ``action_confirm`` on sales orders) and an optional filter
  (for example "amount above 10,000").
* Define approval levels: specific users, members of a group, or a user
  field of the document (salesperson, buyer...), each level with an optional
  condition and an "any" or "all approvers" mode.
* When a user clicks the guarded button, an approval request is created
  instead, approvers get an activity, and the button runs automatically
  once the last level approves.
""",
    "author": "Jawaher Amara",
    "website": "https://github.com/AJawaher/odoo-approval-engine",
    "license": "LGPL-3",
    "images": ["static/description/banner.png"],
    "depends": ["mail"],
    "data": [
        "security/approval_security.xml",
        "security/ir.model.access.csv",
        "data/ir_sequence_data.xml",
        "wizard/approval_reject_wizard_views.xml",
        "views/approval_rule_views.xml",
        "views/approval_request_views.xml",
        "views/approval_menus.xml",
    ],
    "application": True,
    "installable": True,
}
