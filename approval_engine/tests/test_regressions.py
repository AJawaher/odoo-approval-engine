from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from .common import ApprovalEngineCase


@tagged("post_install", "-at_install")
class TestRegressions(ApprovalEngineCase):
    """Regression tests for bugs found by the test-coverage pass, all fixed. Each
    docstring gives the expected behaviour and, after "Actual", the former bug."""

    def setUp(self):
        super().setUp()
        Rule = self.env["approval.engine.rule"]
        Rule._unregister_hook()
        Rule._patch_guarded_methods()
        self.addCleanup(setattr, self.registry, "registry_invalidated", self.registry.registry_invalidated)

    def test_archived_rule_cancels_the_pending_requests_of_documents_that_go_through(self):
        """Contract (README, security design): "If the document no longer needs
        approval and goes through, its pending request is cancelled. It can no
        longer be approved or run the button later."

        Actual: when the rule is archived, ``_approval_guard`` returns early
        (``if not rules: return origin(...)``) without the clean-up done further
        down, so the request of a document that went through stays pending."""
        self._archive(self.company)
        request = self._request()
        self.rule.active = False
        self._archive(self.company)
        self.assertFalse(self.company.active)
        self.assertEqual(request.state, "cancelled")

    def test_stale_request_of_an_archived_rule_does_not_run_the_button_again(self):
        """Consequence of the previous bug: the stale request can still be
        approved, and its final approval runs the guarded button a second time
        (for a sales order: a second ``action_confirm``)."""
        guarded = vars(self.env.registry["res.partner"])["action_archive"]
        runs = []

        def origin(records, *args, **kwargs):
            runs.append(records.ids)
            return True

        with patch.object(guarded, "origin", origin):
            self._archive(self.company)
            request = self._request()
            self.rule.active = False
            self._archive(self.company)  # goes through: first run
            self.assertEqual(request.state, "cancelled")
            with self.assertRaises(UserError):
                self._approve(request, self.approver1)
        self.assertEqual(runs, [self.company.ids], "The button must run once.")

    def test_button_name_with_spaces_is_refused_or_guarded(self):
        """Confirmed: ``_check_method_name`` validates ``method_name.strip()`` but
        the raw value is stored and used. A rule created by import or RPC with
        ``"action_archive "`` passes the check, is never patched (a warning is
        logged) and never matches in the guard: the button runs without approval.
        Only the form strips the value (onchange)."""
        self.rule.active = False
        try:
            self.env["approval.engine.rule"].create({
                "name": "Archive companies (imported)",
                "model_id": self.partner_model.id,
                "method_name": "action_archive ",
                "domain": "[('is_company', '=', True)]",
                "level_ids": [Command.create({"name": "Level", "user_ids": [Command.set(self.approver1.ids)]})],
            })
        except ValidationError:
            return  # refusing the value is a valid fix
        self._archive(self.company)
        self.assertTrue(self.company.active, "An accepted rule must guard its button.")

    def test_changing_the_rule_model_revalidates_its_levels(self):
        """Confirmed: the level checks (user field of the document model, valid
        condition) only run when the level changes, not when its rule changes
        model. The levels are left with a user field and a condition of the old
        model, and the button click then crashes in ``filtered_domain``."""
        rule = self.env["approval.engine.rule"].create({
            "name": "Archive salesperson companies",
            "model_id": self.partner_model.id,
            "method_name": "action_unarchive",
            "level_ids": [Command.create({
                "name": "Salesperson",
                "approver_type": "field",
                "user_field_id": self.env["ir.model.fields"]._get("res.partner", "user_id").id,
                "domain": "[('is_company', '=', True)]",
            })],
        })
        try:
            rule.write({"model_id": self.env["ir.model"]._get_id("res.partner.category")})
        except ValidationError:
            return  # refusing the change is a valid fix
        category = self.env["res.partner.category"].create({"name": "AET Tag", "active": False})
        try:
            category.with_user(self.requester).action_unarchive()
        except Exception as error:  # any crash is the bug
            self.fail(f"The levels were not revalidated, and the click crashes: {error!r}")

    def test_imported_rule_guards_its_button(self):
        """Suspected: with the ``import_file`` context (CSV import), ``_update_registry``
        does not patch the button nor tell the other workers to reload. The rule
        is saved and active but guards nothing until the server restarts (or
        until another rule is saved in the same worker)."""
        self.env["approval.engine.rule"].with_context(import_file=True).create({
            "name": "Unarchive companies",
            "model_id": self.partner_model.id,
            "method_name": "action_unarchive",
            "domain": "[('is_company', '=', True)]",
            "level_ids": [Command.create({"name": "Level", "user_ids": [Command.set(self.approver1.ids)]})],
        })
        self.company.sudo().action_archive()
        self.company.with_user(self.requester).action_unarchive()
        self.assertFalse(self.company.active, "The imported rule must guard the button.")

    def test_approvers_can_open_the_requests_they_must_decide(self):
        """Multi-company: only users of the document's company are approvers.
        Actual (before): a request of company B was sent, with a To-Do, to an
        approver without access to company B, who could neither open nor approve it."""
        self.rule.company_id = False  # a rule for every company
        company_b = self.env["res.company"].create({"name": "AET Company B"})
        self.requester.company_ids = [Command.link(company_b.id)]
        partner_b = self.env["res.partner"].create({
            "name": "B Corp Test", "is_company": True, "company_id": company_b.id,
        })
        with self.assertRaisesRegex(UserError, "no available approver"):
            self._archive(partner_b)  # nobody of company B can approve
        (self.approver1 | self.approver2).company_ids = [Command.link(company_b.id)]
        self._archive(partner_b)
        request = self._request(partner_b)
        self.assertEqual(request.company_id, company_b)
        self.assertEqual(request.activity_ids.user_id, self.approver1)
        self.assertIn(request, self.env["approval.engine.request"].with_user(self.approver1).search([]))
