from odoo import fields, models


class ApprovalRejectWizard(models.TransientModel):
    _name = "approval.engine.reject.wizard"
    _description = "Reject an Approval Request"

    request_id = fields.Many2one("approval.engine.request", required=True)
    reason = fields.Text(required=True)

    def action_reject(self):
        self.ensure_one()
        self.request_id.action_reject(self.reason)
        return {"type": "ir.actions.act_window_close"}
