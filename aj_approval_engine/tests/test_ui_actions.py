from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import Form, tagged
from odoo.tools.safe_eval import safe_eval

from .common import ApprovalEngineCase


@tagged("post_install", "-at_install")
class TestApprovalUiActions(ApprovalEngineCase):
    """What the buttons, smart buttons, flags and menus of the views rely on."""

    def test_rule_form_strips_the_button_name(self):
        form = Form(self.env["approval.engine.rule"].with_user(self.manager))
        form.name = "Unarchive companies"
        form.model_id = self.partner_model
        form.method_name = "  action_unarchive  "
        self.assertEqual(form.method_name, "action_unarchive")
        with form.level_ids.new() as level:
            level.name = "Manager"
            level.user_ids.add(self.approver1)
        rule = form.save()
        self.assertEqual(rule.method_name, "action_unarchive")
        self.assertEqual(rule.level_ids.user_ids, self.approver1)

    def test_request_smart_button(self):
        self.assertEqual(self.rule.request_count, 0)
        self._archive(self.company)
        self.rule.invalidate_recordset(["request_count"])
        self.assertEqual(self.rule.request_count, 1)
        action = self.rule.with_user(self.manager).action_view_requests()
        self.assertEqual(action["res_model"], "approval.engine.request")
        self.assertEqual(action["context"], {}, "The default 'Pending' filter must not hide closed requests.")
        self._request().with_user(self.requester).action_cancel()
        self.assertEqual(self.env["approval.engine.request"].search(action["domain"]), self._request())

    def test_open_document_button(self):
        self._archive(self.company)
        action = self._request().with_user(self.requester).action_open_document()
        self.assertEqual(action["type"], "ir.actions.act_window")
        self.assertEqual((action["res_model"], action["res_id"]), ("res.partner", self.company.id))
        self.assertEqual(action["views"], [(False, "form")])

    def test_reject_button_only_for_current_approvers(self):
        self._archive(self.company)
        request = self._request()
        for user in (self.approver2, self.requester):
            with self.subTest(user=user.login), self.assertRaises(UserError):
                request.with_user(user).action_open_reject_wizard()
        action = request.with_user(self.approver1).action_open_reject_wizard()
        self.assertEqual(action["target"], "new")
        self.assertEqual(action["context"], {"default_request_id": request.id})

    def test_reject_dialog_requires_a_reason(self):
        self._archive(self.company)
        request = self._request()
        wizard = Form(self.env["approval.engine.reject.wizard"].with_user(self.approver1)
                      .with_context(default_request_id=request.id))
        with self.assertRaises(AssertionError):
            wizard.save()
        self.assertEqual(request.state, "pending")

    def test_button_flags_follow_the_progress(self):
        self._archive(self.company)
        request = self._request()

        def flags(user):
            request.invalidate_recordset(["can_review", "is_requester"])
            as_user = request.with_user(user)
            return as_user.can_review, as_user.is_requester

        self.assertEqual(flags(self.requester), (False, True))
        self.assertEqual(flags(self.approver1), (True, False))
        self.assertEqual(flags(self.approver2), (False, False))
        self._approve(request, self.approver1)
        self.assertEqual(flags(self.approver1), (False, False))
        self.assertEqual(flags(self.approver2), (True, False))
        self._approve(request, self.approver2)
        self.assertEqual(flags(self.approver2), (False, False))
        self.assertEqual(flags(self.requester), (False, True))

    def test_to_approve_menu_lists_the_current_level_only(self):
        self._archive(self.company)
        request = self._request()
        Request = self.env["approval.engine.request"]
        arch = etree.fromstring(self.env.ref("aj_approval_engine.approval_request_view_search").arch)
        filters = {node.get("name"): node.get("domain") for node in arch.iter("filter")}

        def listed(user, name="to_approve"):
            return Request.with_user(user).search(safe_eval(filters[name], {"uid": user.id}))

        self.assertEqual(listed(self.approver1), request)
        self.assertFalse(listed(self.approver2))
        self._approve(request, self.approver1)
        self.assertFalse(listed(self.approver1))
        self.assertEqual(listed(self.approver2), request)
        self.assertEqual(listed(self.requester, "my_requests"), request)
        self.assertFalse(listed(self.approver2, "my_requests"))

    def test_views_load_for_internal_users(self):
        for model in ("approval.engine.request", "approval.engine.rule"):
            with self.subTest(model=model):
                views = self.env[model].with_user(self.approver1).get_views(
                    [(False, "list"), (False, "form"), (False, "search")])
                self.assertEqual(set(views["views"]), {"list", "form", "search"})
        for xmlid in ("aj_approval_engine.action_approval_request_to_approve",
                      "aj_approval_engine.action_approval_request_mine"):
            with self.subTest(action=xmlid):
                action = self.env["ir.actions.act_window"].with_user(self.approver1)._for_xml_id(xmlid)
                self.assertEqual(action["res_model"], "approval.engine.request")
