from odoo import Command
from odoo.tests import TransactionCase, new_test_user


class ApprovalEngineCase(TransactionCase):
    """Shared setup: a two-level rule guarding ``res.partner.action_archive`` on
    company contacts, like ``test_approval_engine`` does."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.main_company = cls.env.ref("base.main_company")
        cls.requester = new_test_user(cls.env, login="aet_requester",
                                      groups="base.group_user,base.group_partner_manager")
        cls.approver1 = new_test_user(cls.env, login="aet_approver1", groups="base.group_user")
        cls.approver2 = new_test_user(cls.env, login="aet_approver2", groups="base.group_user")
        cls.outsider = new_test_user(cls.env, login="aet_outsider",
                                     groups="base.group_user,base.group_partner_manager")
        cls.manager = new_test_user(cls.env, login="aet_manager",
                                    groups="base.group_user,aj_approval_engine.group_approval_manager")
        cls.partner_model = cls.env["ir.model"]._get("res.partner")
        cls.rule = cls.env["approval.engine.rule"].create({
            "name": "Archive companies",
            "model_id": cls.partner_model.id,
            "method_name": "action_archive",
            "domain": "[('is_company', '=', True)]",
            "level_ids": [
                Command.create({"name": "Level 1", "user_ids": [Command.set(cls.approver1.ids)]}),
                Command.create({"name": "Level 2", "user_ids": [Command.set(cls.approver2.ids)]}),
            ],
        })
        cls.company = cls.env["res.partner"].create({"name": "ACME Test", "is_company": True})
        cls.person = cls.env["res.partner"].create({"name": "Jane Test"})
        # The patches live on the registry classes: remove them after these tests.
        cls.addClassCleanup(cls.env["approval.engine.rule"]._unregister_hook)

    def _archive(self, partner, user=None):
        return partner.with_user(user or self.requester).action_archive()

    def _request(self, partner=None, rule=None):
        domain = [("res_model", "=", "res.partner"), ("res_id", "=", (partner or self.company).id)]
        if rule:
            domain.append(("rule_id", "=", rule.id))
        return self.env["approval.engine.request"].search(domain, order="id desc", limit=1)

    def _approve(self, request, user):
        return request.with_user(user).action_approve()

    def _approve_all(self, request):
        self._approve(request, self.approver1)
        self._approve(request, self.approver2)
