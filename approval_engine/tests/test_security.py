from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .common import ApprovalEngineCase


@tagged("post_install", "-at_install")
class TestApprovalSecurity(ApprovalEngineCase):
    """Access rights, record rules and multi-company behaviour."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_b = cls.env["res.company"].create({"name": "AET Company B"})

    def _pending_request(self):
        self._archive(self.company)
        return self._request()

    # ------------------------------------------------------------------
    # access rights
    # ------------------------------------------------------------------

    def test_internal_users_cannot_change_requests_directly(self):
        request = self._pending_request()
        for user in (self.requester, self.approver1):
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    request.with_user(user).write({"state": "approved"})
                with self.assertRaises(AccessError):
                    request.line_ids[0].with_user(user).write({"state": "approved"})
                with self.assertRaises(AccessError):
                    request.with_user(user).unlink()
                with self.assertRaises(AccessError):
                    self.env["approval.engine.request"].with_user(user).create({
                        "rule_id": self.rule.id, "res_model": "res.partner", "res_id": self.person.id,
                    })
        self.assertEqual(request.state, "pending")

    def test_managers_cannot_create_or_delete_requests(self):
        request = self._pending_request()
        Request = self.env["approval.engine.request"].with_user(self.manager)
        with self.assertRaises(AccessError):
            Request.create({"rule_id": self.rule.id, "res_model": "res.partner", "res_id": self.person.id})
        with self.assertRaises(AccessError):
            request.with_user(self.manager).unlink()
        with self.assertRaises(AccessError):
            request.line_ids.with_user(self.manager).unlink()

    def test_only_managers_configure_levels(self):
        level = self.rule.level_ids[0]
        with self.assertRaises(AccessError):
            level.with_user(self.requester).write({"user_ids": [Command.link(self.requester.id)]})
        with self.assertRaises(AccessError):
            self.env["approval.engine.level"].with_user(self.requester).create({
                "rule_id": self.rule.id, "name": "Sneaky", "user_ids": [Command.set(self.requester.ids)],
            })
        with self.assertRaises(AccessError):
            self.rule.with_user(self.requester).unlink()
        with self.assertRaises(AccessError):
            self.env["approval.engine.rule"].with_user(self.requester).create({
                "name": "Mine", "model_id": self.partner_model.id, "method_name": "action_unarchive",
            })
        level.with_user(self.manager).write({"name": "Sales manager"})
        self.assertEqual(level.name, "Sales manager")
        self.assertEqual(self.rule.with_user(self.requester).level_ids, self.rule.level_ids,
                         "Internal users can read the rules.")

    def test_unused_rule_can_be_deleted_by_a_manager(self):
        self.rule.with_user(self.manager).unlink()
        self.assertFalse(self.rule.exists())

    def test_outsiders_cannot_decide(self):
        request = self._pending_request()
        with self.assertRaises(AccessError):
            request.with_user(self.outsider).action_approve()
        with self.assertRaises(AccessError):
            request.with_user(self.outsider).action_reject("No")
        with self.assertRaises(AccessError):
            request.with_user(self.outsider).action_cancel()
        self.assertEqual(request.state, "pending")

    def test_reject_wizard_checks_the_caller(self):
        request = self._pending_request()
        wizard = self.env["approval.engine.reject.wizard"].with_user(self.approver2).create({
            "request_id": request.id, "reason": "Not my level yet",
        })
        with self.assertRaises(UserError):
            wizard.action_reject()
        wizard = self.env["approval.engine.reject.wizard"].with_user(self.outsider).create({
            "request_id": request.id, "reason": "Not my business",
        })
        with self.assertRaises(AccessError):
            wizard.action_reject()
        self.assertEqual(request.state, "pending")

    def test_request_levels_follow_the_request_visibility(self):
        request = self._pending_request()
        Line = self.env["approval.engine.request.line"]
        for user, visible in ((self.requester, True), (self.approver2, True),
                              (self.manager, True), (self.outsider, False)):
            with self.subTest(user=user.login):
                self.assertEqual(bool(Line.with_user(user).search([("request_id", "=", request.id)])), visible)
        with self.assertRaises(AccessError):
            request.line_ids[0].with_user(self.outsider).read(["state"])

    # ------------------------------------------------------------------
    # multi-company
    # ------------------------------------------------------------------

    def test_rules_follow_the_multi_company_rules(self):
        rule_b = self.env["approval.engine.rule"].create({
            "name": "Company B only", "model_id": self.partner_model.id, "method_name": "action_unarchive",
            "company_id": self.company_b.id,
            "level_ids": [Command.create({"name": "B", "user_ids": [Command.set(self.approver1.ids)]})],
        })
        shared = self.env["approval.engine.rule"].create({
            "name": "Every company", "model_id": self.partner_model.id, "method_name": "action_unarchive",
            "company_id": False,
            "level_ids": [Command.create({"name": "All", "user_ids": [Command.set(self.approver1.ids)]})],
        })
        visible = self.env["approval.engine.rule"].with_user(self.manager).search([])
        self.assertNotIn(rule_b, visible)
        self.assertIn(shared, visible)
        self.assertIn(self.rule, visible)
        self.manager.company_ids = [Command.link(self.company_b.id)]
        self.assertIn(rule_b, self.env["approval.engine.rule"].with_user(self.manager).search([]))

    def test_requests_follow_the_multi_company_rules(self):
        self.rule.company_id = False
        self.requester.company_ids = [Command.link(self.company_b.id)]
        self.approver1.company_ids = [Command.link(self.company_b.id)]
        self.approver2.company_ids = [Command.link(self.company_b.id)]
        partner_b = self.env["res.partner"].create({
            "name": "B Corp Test", "is_company": True, "company_id": self.company_b.id,
        })
        self._archive(partner_b)
        request = self._request(partner_b)
        self.assertEqual(request.company_id, self.company_b)
        Request = self.env["approval.engine.request"]
        self.assertNotIn(request, Request.with_user(self.manager).search([]),
                         "Administrators of company A don't see the requests of company B.")
        self.manager.company_ids = [Command.link(self.company_b.id)]
        self.assertNotIn(request, Request.with_user(self.manager).with_context(
            allowed_company_ids=[self.main_company.id]).search([]))
        self.assertIn(request, Request.with_user(self.manager).with_context(
            allowed_company_ids=[self.main_company.id, self.company_b.id]).search([]))

    def test_new_rules_are_limited_to_the_current_company(self):
        rule = self.env["approval.engine.rule"].with_user(self.manager).with_context(
            allowed_company_ids=[self.main_company.id]).create({
                "name": "Default company", "model_id": self.partner_model.id, "method_name": "action_unarchive",
            })
        self.assertEqual(rule.company_id, self.main_company)

    def test_company_rule_uses_the_current_company_for_shared_documents(self):
        self.rule.company_id = self.main_company
        self.requester.company_ids = [Command.link(self.company_b.id)]
        self.assertFalse(self.company.company_id)
        self._archive(self.company.with_context(allowed_company_ids=[self.company_b.id]))
        self.assertFalse(self.company.active, "The rule of company A doesn't apply in company B.")
        self.assertFalse(self._request())
        self.company.sudo().action_unarchive()
        self._archive(self.company.with_context(allowed_company_ids=[self.main_company.id]))
        self.assertTrue(self.company.active)
        self.assertEqual(self._request().company_id, self.main_company)

    def test_company_rule_uses_the_document_company(self):
        self.rule.company_id = self.main_company
        self.requester.company_ids = [Command.link(self.company_b.id)]
        partner_b = self.env["res.partner"].create({
            "name": "B Corp Test", "is_company": True, "company_id": self.company_b.id,
        })
        allowed = [self.main_company.id, self.company_b.id]
        self._archive(partner_b.with_context(allowed_company_ids=allowed))
        self.assertFalse(partner_b.active, "A document of company B is not concerned by a rule of company A.")
        self._archive(self.company.with_context(allowed_company_ids=allowed))
        self.assertTrue(self.company.active)

    def test_rule_without_company_applies_to_every_company(self):
        self.rule.company_id = False
        approver_b = new_test_user(self.env, login="aet_approver_b", groups="base.group_user",
                                   company_id=self.company_b.id, company_ids=[Command.set(self.company_b.ids)])
        self.rule.level_ids[0].user_ids = approver_b
        self.requester.company_ids = [Command.link(self.company_b.id)]
        self._archive(self.company.with_context(allowed_company_ids=[self.company_b.id]))
        request = self._request()
        self.assertEqual(request.company_id, self.company_b)
        self.assertTrue(self.company.active)
        self.assertTrue(request.with_user(approver_b).can_review)
