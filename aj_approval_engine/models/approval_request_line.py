from odoo import api, fields, models


class ApprovalRequestLine(models.Model):
    """One level of a request. Mode and approvers are copied from the level when
    the request is created, so later configuration changes don't alter requests
    already in progress. The name follows the level (it is translatable, and each
    user reads it in their language), with a copy kept in case the level is deleted."""

    _name = "approval.engine.request.line"
    _description = "Approval Request Level"
    _order = "sequence, id"

    request_id = fields.Many2one("approval.engine.request", required=True, ondelete="cascade", index=True)
    level_id = fields.Many2one("approval.engine.level", string="Level Template", ondelete="set null")
    sequence = fields.Integer()
    level_name = fields.Char(string="Level Name When Requested", required=True)
    name = fields.Char(string="Level", compute="_compute_name")
    approval_mode = fields.Selection(
        [("any", "Any approver"), ("all", "All approvers")], required=True, default="any",
    )
    approver_ids = fields.Many2many(
        "res.users", "approval_engine_line_approver_rel", "line_id", "user_id", string="Approvers",
    )
    approved_by_ids = fields.Many2many(
        "res.users", "approval_engine_line_approved_rel", "line_id", "user_id", string="Approved By",
    )
    state = fields.Selection(
        string="Status",
        selection=[
            ("waiting", "Waiting"),
            ("pending", "To Approve"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
            ("cancelled", "Cancelled"),
        ],
        default="waiting",
        required=True,
    )
    decided_by = fields.Many2one("res.users", string="Decided By")
    decision_date = fields.Datetime()
    comment = fields.Text()

    @api.depends_context("lang")
    @api.depends("level_id.name", "level_name")
    def _compute_name(self):
        for line in self:
            line.name = line.level_id.sudo().name or line.level_name
