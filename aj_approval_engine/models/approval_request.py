import logging

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.service.model import PG_CONCURRENCY_EXCEPTIONS_TO_RETRY

from .approval_rule import is_window_action

_logger = logging.getLogger(__name__)

TODO_ACTIVITY = "mail.mail_activity_data_todo"


class ApprovalRequest(models.Model):
    _name = "approval.engine.request"
    _description = "Approval Request"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"

    name = fields.Char(string="Reference", required=True, readonly=True, copy=False, default="/")
    # cascade: when the guarded model is uninstalled, its rules and their requests
    # go with it. Deleting a used rule by hand is refused by the rule itself.
    rule_id = fields.Many2one("approval.engine.rule", required=True, readonly=True, ondelete="cascade", index=True)
    res_model = fields.Char(string="Document Model", required=True, readonly=True, index=True)
    res_id = fields.Many2oneReference(string="Document ID", model_field="res_model", required=True,
                                      readonly=True, index=True)
    res_name = fields.Char(string="Document", readonly=True)
    requested_by = fields.Many2one("res.users", required=True, readonly=True, index=True,
                                   default=lambda self: self.env.user)
    company_id = fields.Many2one("res.company", readonly=True, index=True)
    state = fields.Selection(
        string="Status",
        selection=[
            ("pending", "To Approve"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
            ("cancelled", "Cancelled"),
        ],
        default="pending",
        required=True,
        readonly=True,
        tracking=True,
        index=True,
    )
    executed = fields.Boolean(
        readonly=True,
        help="The guarded button was run after this approval. An approval is valid for one run.",
    )
    line_ids = fields.One2many("approval.engine.request.line", "request_id", string="Levels", readonly=True)
    current_line_id = fields.Many2one("approval.engine.request.line", string="Current Level",
                                      compute="_compute_current_line", store=True)
    current_approver_ids = fields.Many2many(
        "res.users", "approval_engine_request_current_approver_rel", "request_id", "user_id",
        string="Current Approvers", compute="_compute_current_line", store=True,
    )
    can_review = fields.Boolean(compute="_compute_can_review")
    is_requester = fields.Boolean(compute="_compute_can_review")
    date_done = fields.Datetime(string="Decision Date", readonly=True)
    reject_reason = fields.Text(string="Rejection Reason", readonly=True)

    _one_open_request = models.UniqueIndex(
        "(rule_id, res_id) WHERE state = 'pending'",
        "This document already has a pending approval request for this rule.",
    )

    @api.depends("state", "line_ids.state", "line_ids.approver_ids", "line_ids.approved_by_ids")
    def _compute_current_line(self):
        for request in self:
            line = request.line_ids.filtered(lambda line: line.state == "pending")[:1] if request.state == "pending" else False
            request.current_line_id = line
            request.current_approver_ids = (line.approver_ids - line.approved_by_ids) if line else False

    @api.depends_context("uid")
    @api.depends("current_approver_ids", "requested_by", "state")
    def _compute_can_review(self):
        user = self.env.user
        for request in self:
            request.is_requester = request.requested_by == user
            request.can_review = (
                request.state == "pending"
                and user in request.current_approver_ids
                and (request.rule_id.allow_self_approval or request.requested_by != user)
            )

    # ------------------------------------------------------------------
    # Creation (called by the guard, in sudo)
    # ------------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "/") == "/":
                vals["name"] = self.env["ir.sequence"].next_by_code("approval.engine.request") or "/"
        return super().create(vals_list)

    @api.model
    def _create_for(self, rule, record, levels):
        requester = self.env.user
        lines = []
        for index, level in enumerate(levels):
            approvers = level._get_approvers(record)
            if not rule.allow_self_approval:
                approvers -= requester
            if not approvers:
                raise UserError(_(
                    "%(document)s needs approval, but level '%(level)s' of rule '%(rule)s' has "
                    "no available approver (an active internal user of the document's company, "
                    "other than you). Ask an administrator to update the rule.",
                    document=record.display_name, level=level.name, rule=rule.name,
                ))
            lines.append({
                "level_id": level.id,
                "sequence": index,
                "level_name": level.name,
                "approval_mode": level.approval_mode,
                "approver_ids": [fields.Command.set(approvers.ids)],
                "state": "pending" if index == 0 else "waiting",
            })
        company = record.company_id if "company_id" in record._fields else False
        request = self.create({
            "rule_id": rule.id,
            "res_model": record._name,
            "res_id": record.id,
            "res_name": record.display_name,
            "requested_by": requester.id,
            "company_id": (company or self.env.company).id,
            "line_ids": [fields.Command.create(line) for line in lines],
        })
        request.message_subscribe(partner_ids=requester.partner_id.ids)
        request._schedule_review_activities()
        request._post_on_document(Markup(_("Approval requested: %(request)s (%(rule)s).")) % {
            "request": request._link(), "rule": rule.name,
        })
        return request

    # ------------------------------------------------------------------
    # Decisions
    # ------------------------------------------------------------------

    def _check_can_review(self):
        self.ensure_one()
        if self.state != "pending":
            raise UserError(_("Request %s is not waiting for approval.", self.name))
        user = self.env.user
        line = self.current_line_id
        if user not in line.approver_ids:
            raise UserError(_("You are not an approver of level '%(level)s' of request %(request)s.",
                              level=line.name, request=self.name))
        if user in line.approved_by_ids:
            raise UserError(_("You already approved level '%s'.", line.name))
        if self.requested_by == user and not self.rule_id.allow_self_approval:
            raise UserError(_("You cannot approve your own request %s.", self.name))
        return line

    def action_approve(self, comment=False):
        user = self.env.user
        for request in self:
            line = request._check_can_review().sudo()
            request = request.sudo()
            request.activity_feedback([TODO_ACTIVITY], user_id=user.id)
            if line.approval_mode == "all" and (line.approver_ids - line.approved_by_ids - user):
                line.approved_by_ids = [fields.Command.link(user.id)]
                request.message_post(body=_("%(user)s approved level '%(level)s'; waiting for the other approvers.",
                                            user=user.name, level=line.name))
                continue
            line.write({
                "state": "approved",
                "approved_by_ids": [fields.Command.link(user.id)],
                "decided_by": user.id,
                "decision_date": fields.Datetime.now(),
                "comment": comment,
            })
            request.activity_unlink([TODO_ACTIVITY])
            request.message_post(body=_("%(user)s approved level '%(level)s'.", user=user.name, level=line.name))
            next_line = request.line_ids.filtered(lambda line: line.state == "waiting")[:1]
            if next_line:
                next_line.state = "pending"
                request._schedule_review_activities()
            else:
                request._finalize_approval()
        return True

    def action_reject(self, reason):
        user = self.env.user
        for request in self:
            line = request._check_can_review().sudo()
            request = request.sudo()
            line.write({
                "state": "rejected",
                "decided_by": user.id,
                "decision_date": fields.Datetime.now(),
                "comment": reason,
            })
            request.line_ids.filtered(lambda line: line.state == "waiting").state = "cancelled"
            request.write({"state": "rejected", "reject_reason": reason, "date_done": fields.Datetime.now()})
            request.activity_unlink([TODO_ACTIVITY])
            body = Markup(_("%(request)s was rejected by %(user)s: %(reason)s")) % {
                "request": request._link(), "user": user.name, "reason": reason,
            }
            request.message_post(body=body, partner_ids=request.requested_by.partner_id.ids,
                                 subtype_xmlid="mail.mt_comment")
            request._post_on_document(body)
        return True

    def action_cancel(self):
        for request in self:
            if request.state != "pending":
                raise UserError(_("Only pending requests can be cancelled."))
            if request.requested_by != self.env.user and not self.env.user.has_group(
                    "aj_approval_engine.group_approval_manager"):
                raise UserError(_("Only the requester or an approval manager can cancel %s.", request.name))
            request.sudo()._close(Markup(_("Approval request %s was cancelled.")) % request._link())
        return True

    def _close(self, body):
        """Cancel the requests (pending or approved but not run) and say why."""
        for request in self:
            request.line_ids.filtered(lambda line: line.state in ("waiting", "pending")).state = "cancelled"
            request.write({"state": "cancelled", "date_done": fields.Datetime.now()})
            request.activity_unlink([TODO_ACTIVITY])
            request.message_post(body=body)
            request._post_on_document(body)

    def _covers(self, levels):
        """Whether this request was made for (at least) these levels."""
        self.ensure_one()
        return set(levels.ids) <= set(self.line_ids.level_id.ids)

    def _supersede(self):
        for request in self:
            request._close(Markup(_(
                "%(request)s no longer matches the document, which changed since it was requested: "
                "a new approval is needed.")) % {"request": request._link()})

    def _cancel_unneeded(self):
        for request in self:
            request._close(Markup(_(
                "%(request)s was cancelled: the document went through without needing this approval."
            )) % {"request": request._link()})

    def action_open_reject_wizard(self):
        self.ensure_one()
        self._check_can_review()
        return {
            "type": "ir.actions.act_window",
            "name": _("Reject %s", self.name),
            "res_model": "approval.engine.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_request_id": self.id},
        }

    def action_open_document(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": self.res_model,
            "res_id": self.res_id,
            "view_mode": "form",
            "views": [(False, "form")],
        }

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _finalize_approval(self):
        self.ensure_one()
        self.write({"state": "approved", "date_done": fields.Datetime.now()})
        body = Markup(_("%(request)s is fully approved.")) % {"request": self._link()}
        self.message_post(body=body, partner_ids=self.requested_by.partner_id.ids, subtype_xmlid="mail.mt_comment")
        self._post_on_document(body)
        if self.rule_id.auto_execute:
            self._execute_guarded_method()

    def _execute_guarded_method(self):
        """Run the guarded button as the requester, in the requester's own context
        (not the approver's companies, defaults or active ids). A failure, for
        example a missing mandatory field, must not undo the approval itself."""
        self.ensure_one()
        requester = self.requested_by
        company = self.company_id if self.company_id in requester.company_ids else requester.company_id
        env = self.env(user=requester.id, su=False, context={
            "lang": requester.lang, "tz": requester.tz, "allowed_company_ids": company.ids,
        })
        record = env[self.res_model].browse(self.res_id)
        method = self.rule_id.method_name
        try:
            with self.env.cr.savepoint():
                result = getattr(record, method)()
        except PG_CONCURRENCY_EXCEPTIONS_TO_RETRY:
            raise  # let Odoo retry the whole transaction
        except Exception as error:  # reported to the users, never swallowed silently
            _logger.info("Approval %s: running %s on %s failed: %s", self.name, method, record, error)
            self.message_post(body=_(
                "Approved, but running the button automatically failed: %(error)s. "
                "The requester can click the button again.", error=str(error)))
            return
        self.invalidate_recordset(["state", "executed"])
        if self.executed:
            return
        if is_window_action(result):
            self.message_post(body=_(
                "Approved. The button opens a dialog that needs an answer: the requester can "
                "finish it from the document."))
        elif self.state == "cancelled":
            self.message_post(body=_(
                "Approved, but the document changed in the meantime and needs a new approval."))

    def _schedule_review_activities(self):
        for request in self:
            line = request.current_line_id
            for user in line.approver_ids - line.approved_by_ids:
                # written in the language of each approver
                localized = request.with_context(lang=user.lang)
                request.activity_schedule(
                    TODO_ACTIVITY,
                    user_id=user.id,
                    summary=localized.env._("Approve %(document)s (%(level)s)", document=request.res_name,
                                            level=line.with_context(lang=user.lang).name),
                )

    def _link(self):
        self.ensure_one()
        return Markup('<a href="#" data-oe-model="%s" data-oe-id="%s">%s</a>') % (self._name, self.id, self.name)

    def _post_on_document(self, body):
        self.ensure_one()
        record = self.env[self.res_model].sudo().browse(self.res_id).exists()
        if record and hasattr(record, "message_post"):
            record.message_post(body=Markup("<p>%s</p>") % body, subtype_xmlid="mail.mt_note")
