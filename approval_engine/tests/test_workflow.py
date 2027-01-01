from unittest.mock import patch

from psycopg2.errors import SerializationFailure

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import new_test_user, tagged

from .common import ApprovalEngineCase


@tagged("post_install", "-at_install")
class TestApprovalWorkflow(ApprovalEngineCase):
    """Workflow edge cases of the guard and of the approval decisions."""

    def _guarded(self):
        return vars(self.env.registry["res.partner"])["action_archive"]

    # ------------------------------------------------------------------
    # guard
    # ------------------------------------------------------------------

    def test_two_rules_on_the_same_button_need_both_approvals(self):
        approver3 = new_test_user(self.env, login="aet_approver3", groups="base.group_user")
        second_rule = self.env["approval.engine.rule"].create({
            "name": "Archive companies (compliance)",
            "sequence": 20,
            "model_id": self.partner_model.id,
            "method_name": "action_archive",
            "domain": "[('is_company', '=', True)]",
            "level_ids": [Command.create({"name": "Compliance", "user_ids": [Command.set(approver3.ids)]})],
        })
        self._archive(self.company)
        first = self._request(rule=self.rule)
        self.assertEqual(first.state, "pending")
        self.assertFalse(self._request(rule=second_rule), "The rules are checked one after the other.")

        self._approve_all(first)
        self.assertEqual(first.state, "approved")
        self.assertFalse(first.executed)
        self.assertTrue(self.company.active, "The second rule still blocks the button.")
        second = self._request(rule=second_rule)
        self.assertEqual(second.state, "pending")
        self.assertEqual(second.requested_by, self.requester, "The automatic run is made as the requester.")

        self._approve(second, approver3)
        self.assertFalse(self.company.active)
        self.assertTrue(first.executed)
        self.assertTrue(second.executed)

    def test_several_documents_get_one_request_each(self):
        other = self.env["res.partner"].create({"name": "Globex Test", "is_company": True})
        result = (self.company | other).with_user(self.requester).action_archive()
        requests = self._request(self.company) | self._request(other)
        self.assertEqual(len(requests), 2)
        self.assertEqual(set(requests.mapped("state")), {"pending"})
        message = result["params"]["message"]
        for request in requests:
            self.assertIn(request.name, message)
            self.assertIn(request.res_name, message)
        self.assertIn(self.approver1.name, message)
        self.assertTrue(self.company.active)
        self.assertTrue(other.active)

    def test_dialog_of_the_allowed_records_follows_the_notification(self):
        dialog = {"type": "ir.actions.act_window", "res_model": "res.partner", "target": "new"}
        with patch.object(self._guarded(), "origin", lambda records, *args, **kwargs: dialog):
            result = (self.company | self.person).with_user(self.requester).action_archive()
        self.assertEqual(result["tag"], "display_notification")
        self.assertEqual(result["params"]["next"], dialog)

    def test_rule_without_applicable_level_runs_directly(self):
        self.rule.level_ids.write({"domain": "[('name', '=', 'no such partner')]"})
        self._archive(self.company)
        self.assertFalse(self.company.active)
        self.assertFalse(self._request())

    def test_rule_filter_can_use_the_clicking_user(self):
        self.rule.domain = "[('is_company', '=', True), ('user_id', '=', uid)]"
        mine = self.env["res.partner"].create({"name": "Mine Test", "is_company": True,
                                               "user_id": self.requester.id})
        self._archive(mine)
        self.assertTrue(mine.active)
        self.assertEqual(self._request(mine).state, "pending")
        self._archive(self.company)
        self.assertFalse(self.company.active, "Documents of other salespeople are not concerned.")

    def test_portal_users_are_not_guarded(self):
        portal = new_test_user(self.env, login="aet_portal", groups="base.group_portal")
        calls = []

        def origin(records, *args, **kwargs):
            calls.append(records)
            return True

        Rule = self.env["approval.engine.rule"]
        Rule.with_user(portal)._approval_guard(self.company.with_user(portal), "action_archive", origin, (), {})
        self.assertEqual(len(calls), 1, "Portal users go through the standard flow.")
        self.assertFalse(self._request())
        Rule.with_user(self.requester)._approval_guard(
            self.company.with_user(self.requester), "action_archive", origin, (), {})
        self.assertEqual(len(calls), 1, "Internal users are guarded.")
        self.assertEqual(self._request().state, "pending")

    def test_document_changed_during_approval_needs_a_new_approval(self):
        self.rule.level_ids[1].domain = "[('name', 'ilike', 'holding')]"
        self._archive(self.company)
        first = self._request()
        self.assertEqual(len(first.line_ids), 1)
        self.company.name = "ACME Holding Test"
        self._approve(first, self.approver1)
        self.assertTrue(self.company.active, "The automatic run must not use an outdated approval.")
        self.assertEqual(first.state, "cancelled")
        self.assertFalse(first.executed)
        self.assertIn("changed in the meantime", " ".join(first.message_ids.mapped("body")))
        second = self._request()
        self.assertNotEqual(second, first)
        self.assertEqual(second.state, "pending")
        self.assertEqual(second.line_ids.mapped("name"), ["Level 1", "Level 2"])

    # ------------------------------------------------------------------
    # approvers
    # ------------------------------------------------------------------

    def test_archived_and_portal_users_are_not_approvers(self):
        archived = new_test_user(self.env, login="aet_archived", groups="base.group_user")
        portal = new_test_user(self.env, login="aet_portal2", groups="base.group_portal")
        archived.active = False
        self.rule.level_ids[0].user_ids = self.approver1 | archived | portal
        self._archive(self.company)
        self.assertEqual(self._request().line_ids[0].approver_ids, self.approver1)

    def test_level_without_usable_approver_refuses_the_click(self):
        self.approver1.active = False
        with self.assertRaisesRegex(UserError, "no available approver"):
            self._archive(self.company)
        self.assertTrue(self.company.active)

    def test_empty_document_user_field_refuses_the_click(self):
        self.rule.level_ids[0].write({
            "approver_type": "field",
            "user_field_id": self.env["ir.model.fields"]._get("res.partner", "user_id").id,
        })
        self.assertFalse(self.company.user_id)
        with self.assertRaisesRegex(UserError, "Level 1"):
            self._archive(self.company)
        self.assertFalse(self._request())

    def test_approvers_are_copied_when_requested(self):
        self._archive(self.company)
        request = self._request()
        self.rule.level_ids[0].user_ids = self.approver2
        self.assertEqual(request.current_approver_ids, self.approver1)
        self._approve(request, self.approver1)
        self.assertEqual(request.current_line_id.name, "Level 2")

    # ------------------------------------------------------------------
    # decisions
    # ------------------------------------------------------------------

    def test_all_approvers_mode_closes_only_the_approver_activity(self):
        self.rule.level_ids[0].write({
            "approval_mode": "all",
            "user_ids": [Command.set((self.approver1 | self.outsider).ids)],
        })
        self._archive(self.company)
        request = self._request()
        self.assertEqual(request.activity_ids.user_id, self.approver1 | self.outsider)
        self._approve(request, self.approver1)
        self.assertEqual(request.activity_ids.user_id, self.outsider)
        self.assertEqual(request.line_ids[0].state, "pending")
        self.assertEqual(request.line_ids[0].approved_by_ids, self.approver1)
        self.assertFalse(request.with_user(self.approver1).can_review)
        self._approve(request, self.outsider)
        self.assertEqual(request.line_ids[0].state, "approved")
        self.assertEqual(request.line_ids[0].decided_by, self.outsider)
        self.assertEqual(request.activity_ids.user_id, self.approver2)

    def test_approval_records_decision_and_comment(self):
        self._archive(self.company)
        request = self._request()
        request.with_user(self.approver1).action_approve(comment="Fine for me")
        line = request.line_ids[0]
        self.assertEqual(line.state, "approved")
        self.assertEqual(line.decided_by, self.approver1)
        self.assertEqual(line.comment, "Fine for me")
        self.assertTrue(line.decision_date)
        self.assertEqual(request.line_ids[1].state, "pending")

    def test_reject_at_second_level_is_reported_everywhere(self):
        self._archive(self.company)
        request = self._request()
        self._approve(request, self.approver1)
        request.with_user(self.approver2).action_reject("Open invoices")
        self.assertEqual(request.state, "rejected")
        self.assertTrue(request.date_done)
        self.assertEqual(request.line_ids.mapped("state"), ["approved", "rejected"])
        self.assertEqual(request.line_ids[1].decided_by, self.approver2)
        self.assertEqual(request.line_ids[1].comment, "Open invoices")
        self.assertFalse(request.activity_ids)
        self.assertFalse(request.current_approver_ids)
        notification = request.message_ids[0]
        self.assertIn("Open invoices", notification.body)
        self.assertIn(self.requester.partner_id, notification.partner_ids)
        self.assertIn("Open invoices", self.company.message_ids[0].body)
        self.assertTrue(self.company.active)
        with self.assertRaises(UserError):
            self._approve(request, self.approver2)

    def test_self_approval_refused_once_disabled(self):
        self.rule.allow_self_approval = True
        self.rule.level_ids[0].user_ids = self.requester | self.approver1
        self._archive(self.company)
        request = self._request()
        self.assertIn(self.requester, request.current_approver_ids)
        self.rule.allow_self_approval = False
        self.assertFalse(request.with_user(self.requester).can_review)
        with self.assertRaisesRegex(UserError, "own request"):
            self._approve(request, self.requester)
        self._approve(request, self.approver1)
        self.assertEqual(request.current_line_id.name, "Level 2")

    def test_approval_manager_can_cancel_any_pending_request(self):
        self._archive(self.company)
        request = self._request()
        request.with_user(self.manager).action_cancel()
        self.assertEqual(request.state, "cancelled")
        self.assertTrue(request.date_done)
        self.assertEqual(set(request.line_ids.mapped("state")), {"cancelled"})
        self.assertIn(request.name, self.company.message_ids[0].body)
        self.assertIn("cancelled", self.company.message_ids[0].body)
        with self.assertRaisesRegex(UserError, "Only pending"):
            request.with_user(self.requester).action_cancel()
        self._archive(self.company)
        self.assertEqual(self._request().state, "pending", "A cancelled request is not reused.")

    def test_approved_request_cannot_be_cancelled(self):
        self.rule.auto_execute = False
        self._archive(self.company)
        request = self._request()
        self._approve_all(request)
        with self.assertRaises(UserError):
            request.with_user(self.requester).action_cancel()
        self.assertEqual(request.state, "approved")

    # ------------------------------------------------------------------
    # automatic run
    # ------------------------------------------------------------------

    def test_automatic_run_uses_requester_and_request_company(self):
        self.rule.company_id = False
        other = self.env["res.company"].create({"name": "AET Other Company"})
        for user in (self.requester, self.approver1, self.approver2):
            user.company_ids = [Command.link(other.id)]
        self.requester.lang = "en_US"
        self.company.company_id = other
        self._archive(self.company)
        request = self._request()
        self.assertEqual(request.company_id, other)
        calls = []

        def origin(records, *args, **kwargs):
            calls.append((records.env.uid, records.env.su, records.env.company, records.env.lang))
            return True

        with patch.object(self._guarded(), "origin", origin):
            self._approve_all(request)
        self.assertEqual(calls, [(self.requester.id, False, other, "en_US")])
        self.assertTrue(request.executed)

    def test_concurrency_errors_of_the_automatic_run_are_retried(self):
        """A serialization failure must reach Odoo's retry loop, not be reported
        as a failed run on a request that stays approved."""
        self._archive(self.company)
        request = self._request()
        self._approve(request, self.approver1)

        def origin(records, *args, **kwargs):
            raise SerializationFailure("could not serialize access due to concurrent update")

        with patch.object(self._guarded(), "origin", origin), self.assertRaises(SerializationFailure):
            self._approve(request, self.approver2)
        self.assertFalse(any("failed" in body for body in request.message_ids.mapped("body")))

    def test_automatic_run_falls_back_to_requester_company(self):
        self.rule.company_id = False
        other = self.env["res.company"].create({"name": "AET Other Company"})
        for user in (self.requester, self.approver1, self.approver2):
            user.company_ids = [Command.link(other.id)]
        self._archive(self.company.with_context(allowed_company_ids=[other.id, self.main_company.id]))
        request = self._request()
        self.assertEqual(request.company_id, other, "A contact without company uses the current company.")
        self.requester.company_ids = [Command.unlink(other.id)]
        calls = []

        def origin(records, *args, **kwargs):
            calls.append(records.env.company)
            return True

        with patch.object(self._guarded(), "origin", origin):
            self._approve_all(request)
        self.assertEqual(calls, [self.main_company])
        self.assertEqual(self.requester.company_id, self.main_company)
