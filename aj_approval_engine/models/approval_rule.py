import logging

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.safe_eval import datetime as safe_datetime, safe_eval

_logger = logging.getLogger(__name__)

# ORM methods (create, write, sudo, read, ...) and the methods of the chatter
# mixins are used by Odoo itself: guarding them would break Odoo, or recurse.
# Archiving is the only generic method that is a real button.
ALLOWED_BASE_METHODS = frozenset({"action_archive", "action_unarchive"})
PROTECTED_MIXINS = ("mail.thread", "mail.activity.mixin")


def is_window_action(result):
    """A button that opens a dialog (for example the backorder wizard of a
    transfer) has not finished its job yet."""
    return isinstance(result, dict) and result.get("type") == "ir.actions.act_window"


class ApprovalRule(models.Model):
    _name = "approval.engine.rule"
    _description = "Approval Rule"
    _order = "sequence, id"

    name = fields.Char(required=True, translate=True)
    active = fields.Boolean(default=True)
    sequence = fields.Integer(default=10)
    company_id = fields.Many2one(
        "res.company",
        default=lambda self: self.env.company,
        help="Leave empty to apply the rule to every company.",
    )
    model_id = fields.Many2one(
        "ir.model",
        string="Document Model",
        required=True,
        ondelete="cascade",
        domain=[("transient", "=", False), ("model", "not like", "approval.engine.")],
    )
    model_name = fields.Char(related="model_id.model", store=True, index=True, string="Model Name")
    method_name = fields.Char(
        string="Guarded Button",
        required=True,
        help="Technical name of the button method that needs approval, for example "
             "action_confirm (sales order), button_confirm (purchase order) or "
             "action_post (invoice). Enable developer mode and hover a button to see it.",
    )
    domain = fields.Char(
        string="Applies To",
        default="[]",
        help="Only documents matching this filter need approval.",
    )
    level_ids = fields.One2many("approval.engine.level", "rule_id", string="Approval Levels", copy=True)
    auto_execute = fields.Boolean(
        string="Run the Button After Approval",
        default=True,
        help="When the last level approves, run the button automatically on behalf of "
             "the requester. Otherwise the requester clicks it again.",
    )
    allow_self_approval = fields.Boolean(
        help="Allow the requester to approve their own request when they are also an approver.",
    )
    request_ids = fields.One2many("approval.engine.request", "rule_id", string="Requests")
    request_count = fields.Integer(compute="_compute_request_count")

    # ------------------------------------------------------------------
    # Compute and constraints
    # ------------------------------------------------------------------

    def _compute_request_count(self):
        groups = self.env["approval.engine.request"]._read_group(
            [("rule_id", "in", self.ids)], ["rule_id"], ["__count"]
        )
        counts = {rule.id: count for rule, count in groups}
        for rule in self:
            rule.request_count = counts.get(rule.id, 0)

    def _is_protected_method(self, name):
        if name in ALLOWED_BASE_METHODS:
            return False
        if hasattr(models.BaseModel, name):
            return True
        return any(
            mixin in self.env.registry and hasattr(self.env.registry[mixin], name)
            for mixin in PROTECTED_MIXINS
        )

    @api.constrains("model_id", "method_name")
    def _check_method_name(self):
        for rule in self:
            name = (rule.method_name or "").strip()
            if not name.isidentifier() or name.startswith("_") or self._is_protected_method(name):
                raise ValidationError(_(
                    "'%(method)s' cannot be guarded. Choose a public button method, "
                    "such as action_confirm.", method=name,
                ))
            model = self.env.get(rule.model_name)
            if model is None or model._abstract or model._transient or rule.model_name.startswith("approval.engine."):
                raise ValidationError(_("The model %(model)s cannot be guarded.", model=rule.model_id.name))
            if not callable(getattr(model, name, None)):
                raise ValidationError(_(
                    "The model %(model)s has no method named '%(method)s'.",
                    model=rule.model_id.name, method=name,
                ))

    @api.constrains("domain", "model_id")
    def _check_domain(self):
        for rule in self:
            model = self.env.get(rule.model_name)
            if model is None or model._abstract:
                continue  # refused by _check_method_name
            try:
                model.sudo().search_count(rule._get_domain(), limit=1)
            except Exception as error:  # any evaluation error is a user error here
                raise ValidationError(_("The filter of rule '%(rule)s' is not valid: %(error)s",
                                        rule=rule.name, error=error)) from error

    @api.constrains("model_id")
    def _check_levels_follow_the_model(self):
        """The levels' user field and condition belong to the rule's model: check
        them again when the rule moves to another model."""
        self.level_ids._check_approvers()
        self.level_ids._check_domain()

    @api.onchange("method_name")
    def _onchange_method_name(self):
        if self.method_name:
            self.method_name = self.method_name.strip()

    # ------------------------------------------------------------------
    # CRUD: keep the model patches in sync with the rules
    # ------------------------------------------------------------------

    @staticmethod
    def _clean_vals(vals):
        # imports and RPC calls skip the onchange: "action_confirm " must still guard
        if isinstance(vals.get("method_name"), str):
            vals["method_name"] = vals["method_name"].strip()
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        rules = super().create([self._clean_vals(vals) for vals in vals_list])
        rules._update_registry()
        return rules

    def write(self, vals):
        result = super().write(self._clean_vals(vals))
        if {"model_id", "method_name", "active"} & set(vals):
            self._update_registry()
        return result

    @api.ondelete(at_uninstall=False)
    def _unlink_except_used(self):
        if self.sudo().request_ids:
            raise UserError(_("Rules that already have approval requests cannot be deleted: archive them instead."))

    def _update_registry(self):
        """Patch the methods of new rules, and tell the other workers to reload.

        Patches are only ever added here, never removed: the guard reads the active
        rules from the database at each call, so a patch without an active rule is a
        no-op. Removing patches on archive/unlink would be unsafe, because a rollback
        of that transaction would restore the rule but not the patch. For the same
        reason, archiving or deleting a rule needs no reload of the other workers.
        Imported rules are patched too: a rule that guards nothing until the next
        restart would be a silent hole."""
        if self.env.registry.ready and self._patch_guarded_methods():
            self.env.registry.registry_invalidated = True

    # ------------------------------------------------------------------
    # Registry hooks: wrap the guarded button methods
    # ------------------------------------------------------------------

    def _register_hook(self):
        super()._register_hook()
        self._patch_guarded_methods()

    def _patch_guarded_methods(self):
        """Wrap the method of every rule (archived ones included) that is not
        wrapped yet in this worker. Returns the number of new patches."""

        def make_guard():
            # The wrapper is built in its own function so that each patched method
            # gets its own closure (see base_automation for the same pattern).
            def guarded(records, *args, **kwargs):
                return records.env["approval.engine.rule"]._approval_guard(
                    records, guarded.method_name, guarded.origin, args, kwargs
                )
            guarded._approval_engine_guard = True
            return guarded

        patched = set()
        new_patches = 0
        for rule in self.sudo().with_context(active_test=False).search([]):
            key = (rule.model_name, rule.method_name)
            if key in patched:
                continue
            if self.env.get(rule.model_name) is None:
                _logger.warning("Approval rule %s (id %s) targets the missing model %s.",
                                rule.name, rule.id, rule.model_name)
                continue
            model_class = self.env.registry[rule.model_name]
            if getattr(vars(model_class).get(rule.method_name), "_approval_engine_guard", False):
                patched.add(key)  # already patched in this worker
                continue
            origin = getattr(model_class, rule.method_name, None)
            if not callable(origin):
                _logger.warning("Approval rule %s (id %s): %s has no method %s.",
                                rule.name, rule.id, rule.model_name, rule.method_name)
                continue
            guarded = make_guard()
            guarded.origin = origin
            guarded.method_name = rule.method_name
            if getattr(origin, "_api_model", False):
                guarded._api_model = True
            setattr(model_class, rule.method_name, guarded)
            patched.add(key)
            new_patches += 1
        return new_patches

    def _unregister_hook(self):
        super()._unregister_hook()
        for model_class in self.env.registry.values():
            for attr, value in list(vars(model_class).items()):
                if getattr(value, "_approval_engine_guard", False):
                    delattr(model_class, attr)

    # ------------------------------------------------------------------
    # The guard itself
    # ------------------------------------------------------------------

    @api.model
    def _approval_guard(self, records, method_name, origin, args, kwargs):
        """Run ``origin`` on the records that need no (more) approval, and create
        approval requests for the others.

        There is deliberately no context key to skip the guard: the context comes
        from the client. Code running as superuser (sudo, crons) and portal or
        public users (online signature, payment confirmation) are not guarded:
        approvals concern what internal users decide."""
        if not records or self.env.su or self.env.user.share:
            return origin(records, *args, **kwargs)
        rules = self.sudo().search([
            ("model_name", "=", records._name), ("method_name", "=", method_name),
        ])
        if not rules:
            # No active rule (any more): the button runs, and the requests left by
            # an archived rule must not be approved later and run it a second time.
            result = origin(records, *args, **kwargs)
            if not is_window_action(result):
                stale = self.env["approval.engine.request"].sudo().with_context(active_test=False).search([
                    ("rule_id.model_name", "=", records._name), ("rule_id.method_name", "=", method_name),
                    ("res_model", "=", records._name), ("res_id", "in", records.ids),
                    ("state", "in", ("pending", "approved")), ("executed", "=", False),
                ])
                stale.filtered(lambda r: r.state == "approved").write({"executed": True})
                stale.filtered(lambda r: r.state == "pending")._cancel_unneeded()
            return result

        Request = self.env["approval.engine.request"].sudo()
        open_requests = {}
        for request in Request.search([
            ("rule_id", "in", rules.ids), ("res_model", "=", records._name), ("res_id", "in", records.ids),
            ("state", "in", ("pending", "approved")), ("executed", "=", False),
        ], order="id"):
            open_requests[request.rule_id.id, request.res_id] = request  # the latest wins

        blocked = records.browse()
        created = waiting = Request.browse()
        for record in records:
            for rule in rules:
                if not rule._applies_to(record):
                    continue
                levels = rule.level_ids.filtered(lambda level, record=record: level._applies_to(record))
                if not levels:
                    continue
                request = open_requests.get((rule.id, record.id), Request)
                if request and not request._covers(levels):
                    # The document changed since the request (for example a higher
                    # amount): the approval no longer matches the levels it needs now.
                    request._supersede()
                    request = Request
                if request.state == "approved":
                    continue
                if request.state == "pending":
                    waiting |= request
                else:
                    created |= Request._create_for(rule, record, levels)
                blocked |= record
                break

        allowed = records - blocked
        result = origin(allowed, *args, **kwargs) if allowed else None
        if allowed and not is_window_action(result):
            # An approval is valid for one execution: consume the approvals of the
            # records that went through, and drop the requests they no longer need.
            # A button that opens a dialog has not finished: its approval stays valid
            # until the dialog calls the button again.
            done = Request.browse([
                request.id for (_rule_id, res_id), request in open_requests.items()
                if res_id in allowed.ids and request.exists()
            ])
            done.filtered(lambda r: r.state == "approved").write({"executed": True})
            done.filtered(lambda r: r.state == "pending")._cancel_unneeded()
        if not blocked:
            return result
        return self._approval_notification(created, waiting, result)

    @api.model
    def _approval_notification(self, created, waiting, result):
        messages = []
        for request in created:
            messages.append(_(
                "%(document)s needs approval: request %(request)s was sent to %(approvers)s.",
                document=request.res_name,
                request=request.name,
                approvers=", ".join(request.current_line_id.approver_ids.mapped("name")),
            ))
        for request in waiting:
            messages.append(_(
                "%(document)s is still waiting for approval (%(request)s, level: %(level)s).",
                document=request.res_name,
                request=request.name,
                level=request.current_line_id.name,
            ))
        follow_up = result if isinstance(result, dict) else {"type": "ir.actions.client", "tag": "soft_reload"}
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Approval required"),
                "message": "\n".join(messages),
                "type": "warning",
                "sticky": False,
                "next": follow_up,
            },
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_eval_context(self):
        return {
            "uid": self.env.uid,
            "user": self.env.user,
            "datetime": safe_datetime,
            "relativedelta": relativedelta,
            "context_today": lambda: fields.Date.context_today(self),
        }

    def _get_domain(self):
        self.ensure_one()
        return safe_eval(self.domain or "[]", self._get_eval_context())

    def _applies_to(self, record):
        """Whether this rule concerns ``record`` (company and filter)."""
        self.ensure_one()
        if self.company_id:
            record_company = record.company_id if "company_id" in record._fields else False
            if (record_company or self.env.company) != self.company_id:
                return False
        return bool(record.sudo().filtered_domain(self._get_domain()))

    def action_view_requests(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("aj_approval_engine.action_approval_request_all")
        action["domain"] = [("rule_id", "=", self.id)]
        action["context"] = {}
        return action
