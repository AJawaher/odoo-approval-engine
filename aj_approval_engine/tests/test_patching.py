from odoo import Command
from odoo.exceptions import ValidationError
from odoo.service.model import call_kw
from odoo.tests import tagged

from .common import ApprovalEngineCase

LOGGER = "odoo.addons.aj_approval_engine.models.approval_rule"


@tagged("post_install", "-at_install")
class TestGuardPatching(ApprovalEngineCase):
    """How the rules wrap the button methods of the registry classes, and which
    configurations are refused."""

    def setUp(self):
        super().setUp()
        # Start each test with the patches of the rules in the database only.
        Rule = self.env["approval.engine.rule"]
        Rule._unregister_hook()
        Rule._patch_guarded_methods()
        self.addCleanup(setattr, self.registry, "registry_invalidated", self.registry.registry_invalidated)
        self.registry.registry_invalidated = False

    def _guard(self, method_name, model="res.partner"):
        return vars(self.env.registry[model]).get(method_name)

    def _is_guarded(self, method_name, model="res.partner"):
        return getattr(self._guard(method_name, model), "_approval_engine_guard", False)

    def _new_rule(self, method_name, **values):
        return self.env["approval.engine.rule"].create({
            "name": f"Rule {method_name}",
            "model_id": self.partner_model.id,
            "method_name": method_name,
            "domain": "[('is_company', '=', True)]",
            "level_ids": [Command.create({"name": "Level", "user_ids": [Command.set(self.approver1.ids)]})],
            **values,
        })

    # ------------------------------------------------------------------
    # patching
    # ------------------------------------------------------------------

    def test_new_rule_guards_its_button_at_once_and_reloads_the_other_workers(self):
        self.assertFalse(self._is_guarded("action_unarchive"))
        self._new_rule("action_unarchive")
        self.assertTrue(self._is_guarded("action_unarchive"))
        self.assertTrue(self.registry.registry_invalidated)
        self.company.sudo().action_archive()
        self.company.with_user(self.requester).action_unarchive()
        self.assertFalse(self.company.active, "The new rule guards the button without a restart.")
        self.assertEqual(self._request().state, "pending")

    def test_rule_on_an_already_guarded_button_adds_no_patch(self):
        guard = self._guard("action_archive")
        self._new_rule("action_archive", name="Second rule")
        self.assertIs(self._guard("action_archive"), guard, "The button is wrapped only once.")
        self.assertFalse(self.registry.registry_invalidated, "No reload is needed.")
        self.assertEqual(self.env["approval.engine.rule"]._patch_guarded_methods(), 0)

    def test_changing_the_button_guards_the_new_one(self):
        self.rule.write({"method_name": "action_unarchive"})
        self.assertTrue(self._is_guarded("action_unarchive"))
        self.assertTrue(self.registry.registry_invalidated)
        self._archive(self.company)
        self.assertFalse(self.company.active, "The old button is no longer guarded.")
        self.company.with_user(self.requester).action_unarchive()
        self.assertFalse(self.company.active)

    def test_other_changes_need_no_patch(self):
        self.rule.write({"name": "Renamed", "domain": "[]", "auto_execute": False})
        self.assertFalse(self.registry.registry_invalidated)

    def test_archived_rules_are_patched_too(self):
        """Patches are add-only: an archived rule keeps its (inactive) guard, so
        that reactivating it, or rolling it back, needs no patch."""
        self.rule.active = False
        self.env["approval.engine.rule"]._unregister_hook()
        self.assertFalse(self._is_guarded("action_archive"))
        self.assertEqual(self.env["approval.engine.rule"]._patch_guarded_methods(), 1)
        self.assertTrue(self._is_guarded("action_archive"))
        self._archive(self.company)
        self.assertFalse(self.company.active, "A guard without an active rule does nothing.")
        self.company.sudo().action_unarchive()
        self.rule.active = True
        self._archive(self.company)
        self.assertTrue(self.company.active)

    def test_register_hook_restores_the_guards(self):
        Rule = self.env["approval.engine.rule"]
        Rule._unregister_hook()
        self.assertFalse(self._is_guarded("action_archive"))
        self._archive(self.company)
        self.assertFalse(self.company.active, "Without its guard, the original method runs.")
        self.company.sudo().action_unarchive()
        Rule._register_hook()
        self.assertTrue(self._is_guarded("action_archive"))
        self._archive(self.company)
        self.assertTrue(self.company.active)

    def test_api_model_method_keeps_its_calling_convention(self):
        rule = self._new_rule("find_or_create", domain="[]")
        self.assertTrue(rule)
        guard = self._guard("find_or_create")
        self.assertTrue(guard._approval_engine_guard)
        self.assertTrue(guard._api_model, "RPC calls of @api.model methods send no ids.")
        partner_ids = call_kw(self.env["res.partner"].with_user(self.requester), "find_or_create",
                              ["aet.new@example.com"], {})
        partner = self.env["res.partner"].browse(partner_ids)
        self.assertEqual(partner.email, "aet.new@example.com")

    def test_rule_with_a_missing_method_is_skipped(self):
        rule = self._new_rule("action_unarchive")
        self.env["approval.engine.rule"]._unregister_hook()
        self.env.flush_all()
        self.env.cr.execute("UPDATE approval_engine_rule SET method_name = %s WHERE id = %s",
                            ["aet_no_such_method", rule.id])
        self.env.invalidate_all()
        with self.assertLogs(LOGGER, "WARNING") as logs:
            patched = self.env["approval.engine.rule"]._patch_guarded_methods()
        self.assertEqual(patched, 1, "The other rules are still patched.")
        self.assertIn("aet_no_such_method", logs.output[0])
        self.assertTrue(self._is_guarded("action_archive"))

    def test_rule_with_a_missing_model_is_skipped(self):
        rule = self._new_rule("action_unarchive")
        self.env["approval.engine.rule"]._unregister_hook()
        self.env.flush_all()
        self.env.cr.execute("UPDATE approval_engine_rule SET model_name = %s WHERE id = %s",
                            ["aet.missing.model", rule.id])
        self.env.invalidate_all()
        with self.assertLogs(LOGGER, "WARNING") as logs:
            patched = self.env["approval.engine.rule"]._patch_guarded_methods()
        self.assertEqual(patched, 1)
        self.assertIn("aet.missing.model", logs.output[0])

    # ------------------------------------------------------------------
    # configuration checks
    # ------------------------------------------------------------------

    def test_transient_and_engine_models_cannot_be_guarded(self):
        for model in ("base.language.install", "approval.engine.reject.wizard", "approval.engine.rule"):
            with self.subTest(model=model), self.assertRaisesRegex(ValidationError, "cannot be guarded"):
                self.env["approval.engine.rule"].create({
                    "name": "Bad", "model_id": self.env["ir.model"]._get_id(model), "method_name": "action_archive",
                })

    def test_archiving_buttons_are_the_only_allowed_orm_methods(self):
        for method in ("action_archive", "action_unarchive"):
            with self.subTest(method=method):
                self.assertTrue(self._new_rule(method))
        for method in ("copy", "read", "name_create", "message_subscribe", "activity_feedback"):
            with self.subTest(method=method), self.assertRaisesRegex(ValidationError, "cannot be guarded"):
                self._new_rule(method)

    def test_method_must_exist_on_the_model(self):
        with self.assertRaisesRegex(ValidationError, "has no method named 'action_confirm'"):
            self._new_rule("action_confirm")

    def test_user_field_must_belong_to_the_document_model(self):
        foreign_field = self.env["ir.model.fields"]._get("res.users", "create_uid")
        with self.assertRaisesRegex(ValidationError, "user field"):
            self.rule.level_ids[0].write({"approver_type": "field", "user_field_id": foreign_field.id})
        not_a_user = self.env["ir.model.fields"]._get("res.partner", "parent_id")
        with self.assertRaisesRegex(ValidationError, "user field"):
            self.rule.level_ids[0].write({"approver_type": "field", "user_field_id": not_a_user.id})
        with self.assertRaisesRegex(ValidationError, "user field"):
            self.rule.level_ids[0].write({"approver_type": "field", "user_field_id": False})

    def test_invalid_level_condition_is_refused(self):
        for domain in ("[('no_such_field', '=', 1)]", "[('name', '=',", "not a domain"):
            with self.subTest(domain=domain), self.assertRaisesRegex(ValidationError, "Level 1"):
                self.rule.level_ids[0].domain = domain

    def test_filters_can_use_dates(self):
        self.rule.domain = ("[('is_company', '=', True), "
                            "('create_date', '>=', (context_today() - relativedelta(days=1)).strftime('%Y-%m-%d'))]")
        old = self.env["res.partner"].create({"name": "Old Corp Test", "is_company": True})
        self.env.cr.execute("UPDATE res_partner SET create_date = '2000-01-01' WHERE id = %s", [old.id])
        old.invalidate_recordset(["create_date"])
        self._archive(old)
        self.assertFalse(old.active, "Only recent companies need approval here.")
        self._archive(self.company)
        self.assertTrue(self.company.active)
