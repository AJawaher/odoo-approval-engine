from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.safe_eval import safe_eval


class ApprovalLevel(models.Model):
    _name = "approval.engine.level"
    _description = "Approval Level"
    _order = "sequence, id"

    rule_id = fields.Many2one("approval.engine.rule", required=True, ondelete="cascade", index=True)
    model_name = fields.Char(related="rule_id.model_name", string="Model Name")
    sequence = fields.Integer(default=10)
    name = fields.Char(required=True, translate=True)
    approver_type = fields.Selection(
        [
            ("users", "Specific users"),
            ("group", "Members of a group"),
            ("field", "User on the document"),
        ],
        string="Approver Type",
        required=True,
        default="users",
    )
    user_ids = fields.Many2many(
        "res.users", "approval_engine_level_user_rel", "level_id", "user_id",
        string="Users", domain=[("share", "=", False)],
    )
    group_id = fields.Many2one("res.groups", string="Group")
    user_field_id = fields.Many2one(
        "ir.model.fields",
        string="User Field",
        ondelete="cascade",
        domain="[('model', '=', model_name), ('ttype', '=', 'many2one'), ('relation', '=', 'res.users')]",
        help="A field of the document that holds a user, for example the salesperson.",
    )
    approval_mode = fields.Selection(
        [("any", "Any approver"), ("all", "All approvers")],
        required=True,
        default="any",
        help="Any approver: the first approval validates the level. "
             "All approvers: every approver of the level must approve.",
    )
    domain = fields.Char(
        string="Required When",
        default="[]",
        help="This level is only required for documents matching this filter, "
             "for example an amount above a threshold.",
    )

    @api.constrains("approver_type", "user_ids", "group_id", "user_field_id")
    def _check_approvers(self):
        for level in self:
            if level.approver_type == "users" and not level.user_ids:
                raise ValidationError(_("Level '%s': select at least one user.", level.name))
            if level.approver_type == "group" and not level.group_id:
                raise ValidationError(_("Level '%s': select a group.", level.name))
            if level.approver_type == "field":
                field = level.user_field_id
                if not field or field.model != level.model_name or field.relation != "res.users":
                    raise ValidationError(_(
                        "Level '%s': select a user field of the document model.", level.name))

    @api.constrains("domain")
    def _check_domain(self):
        for level in self:
            try:
                self.env[level.model_name].search_count(level._get_domain(), limit=1)
            except Exception as error:
                raise ValidationError(_("The condition of level '%(level)s' is not valid: %(error)s",
                                        level=level.name, error=error)) from error

    def _get_domain(self):
        self.ensure_one()
        return safe_eval(self.domain or "[]", self.rule_id._get_eval_context())

    def _applies_to(self, record):
        self.ensure_one()
        return bool(record.sudo().filtered_domain(self._get_domain()))

    def _get_approvers(self, record):
        """Internal, active users who can approve this level for ``record``."""
        self.ensure_one()
        if self.approver_type == "users":
            users = self.user_ids
        elif self.approver_type == "group":
            users = self.group_id.all_user_ids
        else:
            users = record.sudo()[self.user_field_id.name]
        # only users who can open the request: it belongs to the document's company
        company_field = record._fields.get("company_id")
        company = record.sudo().company_id if company_field and company_field.comodel_name == "res.company" else None
        return users.filtered(lambda user: user.active and not user.share
                              and (not company or company in user.company_ids))
