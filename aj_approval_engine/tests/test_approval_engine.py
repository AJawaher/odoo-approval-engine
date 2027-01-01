from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestApprovalEngine(TransactionCase):
    """The tests guard ``res.partner.action_archive`` (available in every
    database) the same way a real rule guards ``sale.order.action_confirm``."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.requester = new_test_user(cls.env, login="ae_requester",
                                      groups="base.group_user,base.group_partner_manager")
        cls.approver1 = new_test_user(cls.env, login="ae_approver1", groups="base.group_user")
        cls.approver2 = new_test_user(cls.env, login="ae_approver2", groups="base.group_user")
        cls.outsider = new_test_user(cls.env, login="ae_outsider", groups="base.group_user")
        cls.manager = new_test_user(cls.env, login="ae_manager",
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
        # The patch lives on the registry class: remove it after these tests.
        cls.addClassCleanup(cls.env["approval.engine.rule"]._unregister_hook)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _archive(self, partner, user=None):
        return partner.with_user(user or self.requester).action_archive()

    def _request(self, partner=None):
        return self.env["approval.engine.request"].search(
            [("res_model", "=", "res.partner"), ("res_id", "=", (partner or self.company).id)],
            order="id desc", limit=1)

    def _approve(self, request, user):
        request.with_user(user).action_approve()

    # ------------------------------------------------------------------
    # guard
    # ------------------------------------------------------------------

    def test_guarded_button_creates_request_instead_of_running(self):
        result = self._archive(self.company)
        self.assertTrue(self.company.active, "The button must not run before approval.")
        self.assertEqual(result["tag"], "display_notification")
        self.assertEqual(result["params"]["next"]["tag"], "soft_reload")
        request = self._request()
        self.assertEqual(request.state, "pending")
        self.assertEqual(request.requested_by, self.requester)
        self.assertEqual(request.line_ids.mapped("state"), ["pending", "waiting"])
        self.assertEqual(request.current_approver_ids, self.approver1)
        self.assertTrue(request.name.startswith("APR/"))
        activity = request.activity_ids
        self.assertEqual(activity.user_id, self.approver1)
        self.assertIn(request.name, self.company.message_ids[0].body)

    def test_records_outside_the_filter_run_directly(self):
        self._archive(self.person)
        self.assertFalse(self.person.active)
        self.assertFalse(self._request(self.person))

    def test_mixed_recordset_runs_only_allowed_records(self):
        (self.company | self.person).with_user(self.requester).action_archive()
        self.assertFalse(self.person.active)
        self.assertTrue(self.company.active)

    def test_second_click_while_pending_reuses_the_request(self):
        self._archive(self.company)
        result = self._archive(self.company)
        self.assertEqual(self.env["approval.engine.request"].search_count(
            [("res_id", "=", self.company.id), ("rule_id", "=", self.rule.id)]), 1)
        self.assertIn("still waiting", result["params"]["message"])

    def test_no_context_key_skips_the_guard(self):
        """Regression: the context comes from the client, so no key may skip the guard."""
        self.company.with_user(self.requester).with_context(approval_engine_bypass=True).action_archive()
        self.assertTrue(self.company.active)
        self.assertEqual(self._request().state, "pending")

    def test_superuser_code_is_not_guarded(self):
        self.company.with_user(self.requester).sudo().action_archive()
        self.assertFalse(self.company.active)
        self.assertFalse(self._request())

    def test_changed_document_needs_a_new_approval(self):
        """Regression: an approval given for level 1 only doesn't cover a document
        that now also needs level 2."""
        self.rule.auto_execute = False
        self.rule.level_ids[1].domain = "[('name', 'ilike', 'holding')]"
        self._archive(self.company)
        first = self._request()
        self._approve(first, self.approver1)
        self.assertEqual(first.state, "approved")
        self.company.name = "ACME Holding Test"
        self._archive(self.company)
        self.assertTrue(self.company.active)
        self.assertEqual(first.state, "cancelled")
        second = self._request()
        self.assertNotEqual(second, first)
        self.assertEqual(second.line_ids.mapped("name"), ["Level 1", "Level 2"])

    def test_request_dropped_when_no_longer_needed(self):
        """Regression: a pending request must not run the button later, once the
        document went through without it."""
        self._archive(self.company)
        request = self._request()
        self.company.is_company = False
        self._archive(self.company)
        self.assertFalse(self.company.active)
        self.assertEqual(request.state, "cancelled")
        with self.assertRaises(UserError):
            self._approve(request, self.approver1)

    def test_activity_summary_uses_the_approver_language(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(["aj_approval_engine"], ["fr_FR"], overwrite=True)
        self.approver1.lang = "fr_FR"
        self._archive(self.company)
        summary = self._request().activity_ids.summary
        self.assertTrue(summary.startswith("Approuver"), summary)

    def test_level_names_follow_the_level(self):
        self._archive(self.company)
        request = self._request()
        self.rule.level_ids[0].name = "Finance"
        self.assertEqual(request.line_ids[0].name, "Finance")
        self.rule.level_ids[0].unlink()
        request.line_ids.invalidate_recordset(["name"])
        self.assertEqual(request.line_ids[0].name, "Level 1")

    # ------------------------------------------------------------------
    # decisions
    # ------------------------------------------------------------------

    def test_full_approval_runs_the_button(self):
        self._archive(self.company)
        request = self._request()
        self._approve(request, self.approver1)
        self.assertEqual(request.state, "pending")
        self.assertEqual(request.current_line_id.name, "Level 2")
        self.assertEqual(request.activity_ids.user_id, self.approver2)
        self.assertTrue(self.company.active)
        self._approve(request, self.approver2)
        self.assertEqual(request.state, "approved")
        self.assertTrue(request.executed)
        self.assertFalse(self.company.active)
        self.assertFalse(request.activity_ids)

    def test_approval_is_valid_for_one_run(self):
        self._archive(self.company)
        request = self._request()
        self._approve(request, self.approver1)
        self._approve(request, self.approver2)
        self.company.action_unarchive()
        self._archive(self.company)
        self.assertTrue(self.company.active, "A consumed approval must not be reused.")
        self.assertNotEqual(self._request(), request)

    def test_reject_with_reason_then_new_request(self):
        self._archive(self.company)
        request = self._request()
        wizard_action = request.with_user(self.approver1).action_open_reject_wizard()
        wizard = Form(self.env[wizard_action["res_model"]].with_user(self.approver1)
                      .with_context(wizard_action["context"]))
        wizard.reason = "Customer still has open orders"
        wizard.save().action_reject()
        self.assertEqual(request.state, "rejected")
        self.assertEqual(request.reject_reason, "Customer still has open orders")
        self.assertEqual(request.line_ids.mapped("state"), ["rejected", "cancelled"])
        self.assertTrue(self.company.active)
        self._archive(self.company)
        self.assertNotEqual(self._request(), request)
        self.assertEqual(self._request().state, "pending")

    def test_only_current_approvers_can_decide(self):
        self._archive(self.company)
        request = self._request()
        for user in (self.approver2, self.outsider, self.requester):
            with self.subTest(user=user.login), self.assertRaises(UserError):
                self._approve(request.sudo(), user)
        self.assertFalse(request.with_user(self.approver2).can_review)
        self.assertTrue(request.with_user(self.approver1).can_review)

    def test_requester_cannot_be_the_only_approver(self):
        self.rule.level_ids[0].user_ids = self.requester
        with self.assertRaises(UserError):
            self._archive(self.company)

    def test_self_approval_when_allowed(self):
        self.rule.write({"allow_self_approval": True})
        self.rule.level_ids.write({"user_ids": [Command.set(self.requester.ids)]})
        self._archive(self.company)
        request = self._request()
        self._approve(request, self.requester)
        self._approve(request, self.requester)
        self.assertEqual(request.state, "approved")
        self.assertFalse(self.company.active)

    def test_all_approvers_mode(self):
        self.rule.level_ids[0].write({
            "approval_mode": "all",
            "user_ids": [Command.set((self.approver1 | self.approver2).ids)],
        })
        self._archive(self.company)
        request = self._request()
        self._approve(request, self.approver1)
        self.assertEqual(request.current_line_id.name, "Level 1")
        self.assertEqual(request.current_approver_ids, self.approver2)
        with self.assertRaises(UserError):
            self._approve(request.sudo(), self.approver1)
        self._approve(request, self.approver2)
        self.assertEqual(request.current_line_id.name, "Level 2")

    def test_level_condition_skips_level(self):
        self.rule.level_ids[1].domain = "[('name', 'ilike', 'holding')]"
        self._archive(self.company)
        request = self._request()
        self.assertEqual(len(request.line_ids), 1)
        self._approve(request, self.approver1)
        self.assertEqual(request.state, "approved")
        self.assertFalse(self.company.active)

    def test_approver_from_a_document_field(self):
        self.company.user_id = self.approver2
        self.rule.level_ids[0].write({
            "approver_type": "field",
            "user_field_id": self.env["ir.model.fields"]._get("res.partner", "user_id").id,
        })
        self._archive(self.company)
        self.assertEqual(self._request().current_approver_ids, self.approver2)

    def test_approver_from_a_group(self):
        group = self.env["res.groups"].create({"name": "AE test approvers", "user_ids": [Command.set(self.approver2.ids)]})
        self.rule.level_ids[0].write({"approver_type": "group", "group_id": group.id})
        self._archive(self.company)
        self.assertEqual(self._request().current_approver_ids, self.approver2)

    def test_dialog_keeps_the_approval_until_finished(self):
        """Regression: a button that opens a dialog (like the backorder wizard of a
        transfer) must not consume the approval before the dialog calls it again."""
        guarded = vars(self.env.registry["res.partner"])["action_archive"]
        dialog = {"type": "ir.actions.act_window", "res_model": "res.partner", "target": "new"}
        with patch.object(guarded, "origin", lambda records, *args, **kwargs: dialog):
            self._archive(self.company)
            request = self._request()
            self._approve(request, self.approver1)
            self._approve(request, self.approver2)
            self.assertEqual(request.state, "approved")
            self.assertFalse(request.executed)
            self.assertIn("dialog", request.message_ids[0].body)
        self._archive(self.company)  # the dialog runs the button again
        self.assertFalse(self.company.active)
        self.assertTrue(request.executed)

    def test_auto_run_uses_the_requester_context(self):
        """Regression: the button runs with the requester's companies, not the approver's."""
        other = self.env["res.company"].create({"name": "AE Other Company"})
        self.approver2.company_ids = [Command.link(other.id)]
        self._archive(self.company)
        request = self._request()
        self._approve(request, self.approver1)
        request.with_user(self.approver2).with_context(allowed_company_ids=[other.id]).action_approve()
        self.assertTrue(request.executed)
        self.assertFalse(self.company.active)

    def test_without_auto_execute_the_requester_runs_it_again(self):
        self.rule.auto_execute = False
        self._archive(self.company)
        request = self._request()
        self._approve(request, self.approver1)
        self._approve(request, self.approver2)
        self.assertEqual(request.state, "approved")
        self.assertTrue(self.company.active)
        self.assertFalse(request.executed)
        self._archive(self.company)
        self.assertFalse(self.company.active)
        self.assertTrue(request.executed)

    def test_failed_auto_execution_keeps_the_approval(self):
        # Archiving the contact of an active user is refused by Odoo.
        partner = self.approver1.partner_id
        partner.is_company = True
        self.rule.level_ids[0].user_ids = self.approver2
        self.rule.level_ids[1].unlink()
        self._archive(partner)
        request = self._request(partner)
        self._approve(request, self.approver2)
        self.assertEqual(request.state, "approved")
        self.assertFalse(request.executed)
        self.assertTrue(partner.active)
        self.assertIn("failed", request.message_ids[0].body)

    def test_cancel_by_requester_only(self):
        self._archive(self.company)
        request = self._request()
        with self.assertRaises(UserError):
            request.with_user(self.approver1).action_cancel()
        request.with_user(self.requester).action_cancel()
        self.assertEqual(request.state, "cancelled")
        self.assertFalse(request.activity_ids)

    # ------------------------------------------------------------------
    # configuration and security
    # ------------------------------------------------------------------

    def test_invalid_methods_are_refused(self):
        Rule = self.env["approval.engine.rule"]
        for method in ("write", "unlink", "sudo", "with_context", "exists", "message_post",
                       "activity_schedule", "_private_method", "does_not_exist", "not valid"):
            with self.subTest(method=method), self.assertRaises(ValidationError):
                Rule.create({"name": "Bad", "model_id": self.partner_model.id, "method_name": method})
        for model in ("mail.thread", "approval.engine.request"):
            with self.subTest(model=model), self.assertRaises(ValidationError):
                Rule.create({"name": "Bad", "model_id": self.env["ir.model"]._get_id(model),
                             "method_name": "action_archive"})

    def test_used_rule_cannot_be_deleted(self):
        self._archive(self.company)
        with self.assertRaises(UserError):
            self.rule.unlink()

    def test_invalid_filter_is_refused(self):
        with self.assertRaises(ValidationError):
            self.env["approval.engine.rule"].create({
                "name": "Bad filter", "model_id": self.partner_model.id,
                "method_name": "action_archive", "domain": "[('no_such_field', '=', 1)]",
            })

    def test_level_needs_its_approvers(self):
        with self.assertRaises(ValidationError):
            self.env["approval.engine.level"].create({
                "rule_id": self.rule.id, "name": "Empty", "approver_type": "users",
            })
        with self.assertRaises(ValidationError):
            self.env["approval.engine.level"].create({
                "rule_id": self.rule.id, "name": "Empty group", "approver_type": "group",
            })

    def test_users_see_only_their_requests(self):
        self._archive(self.company)
        request = self._request()
        Request = self.env["approval.engine.request"]
        self.assertIn(request, Request.with_user(self.requester).search([]))
        self.assertIn(request, Request.with_user(self.approver2).search([]))
        self.assertNotIn(request, Request.with_user(self.outsider).search([]))
        self.assertIn(request, Request.with_user(self.manager).search([]))

    def test_only_managers_configure_rules(self):
        from odoo.exceptions import AccessError
        with self.assertRaises(AccessError):
            self.rule.with_user(self.requester).write({"name": "Hacked"})
        self.rule.with_user(self.manager).write({"name": "Renamed"})
        self.assertEqual(self.rule.name, "Renamed")

    def test_archived_rule_stops_guarding(self):
        self.rule.active = False
        self._archive(self.company)
        self.assertFalse(self.company.active)

    def test_rolled_back_rule_change_keeps_guarding(self):
        """Regression: archiving a rule in a transaction that is rolled back must
        not leave the worker without the guard."""
        try:
            with self.env.cr.savepoint():
                self.rule.active = False
                raise RuntimeError("simulated failure after the change")
        except RuntimeError:
            pass
        self.env.invalidate_all()
        self.assertTrue(self.rule.active)
        self._archive(self.company)
        self.assertTrue(self.company.active)
        self.assertEqual(self._request().state, "pending")
