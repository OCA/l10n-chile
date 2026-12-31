# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import uuid
from unittest.mock import patch

from freezegun import freeze_time
from psycopg2 import IntegrityError, errorcodes, errors

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import new_test_user
from odoo.tools import mute_logger

from .common import CafTestCase


@freeze_time("2026-03-10")
class TestCafFolio(CafTestCase):
    def validated_caf(self, **values):
        caf = self.create_caf(**values)
        caf.action_validate_authorization()
        return caf

    def create_company_document(self, company):
        self.dte_manager.sudo().company_ids = [(4, company.id)]
        return (
            self.env["l10n_cl.electronic.document"]
            .with_user(self.dte_manager)
            .with_company(company)
            .create(
                {
                    "name": "Synthetic DTE",
                    "company_id": company.id,
                    "sii_environment": company.dte_sii_environment,
                    "document_code": "33",
                    "source_key": f"folio-{uuid.uuid4().hex}",
                }
            )
        )

    def queue_document(self, document):
        """Take a numbered document through preparation up to queued."""
        snapshot = self.create_artifact(document, "source_snapshot")
        document.action_record_source_snapshot(snapshot.id)
        for state, role in (
            ("prepared", "unsigned_xml"),
            ("signed", "signed_xml"),
            ("queued", "sii_request"),
        ):
            evidence = self.create_artifact(document, role)
            document.action_record_transition(
                state, f"dte_{state}", artifact_id=evidence.id
            )

    def test_reservation_numbers_the_document(self):
        caf = self.validated_caf()
        document = self.create_document()

        folio = caf.action_reserve_folio(document, "reservation-1")

        self.assertEqual(folio.number, 100)
        self.assertEqual(folio.state, "reserved")
        self.assertEqual(folio.issuer_company_id, self.company.root_id)
        self.assertEqual(document.folio, 100)
        self.assertEqual(document.preparation_state, "numbered")
        evidence = document.sudo().artifact_ids
        self.assertEqual(evidence.role, "caf_source")
        self.assertEqual(
            base64.b64decode(evidence.content), base64.b64decode(caf.caf_file)
        )
        self.assertTrue(
            {"caf_validated", "folio_reserved"}
            <= set(document.event_ids.mapped("event_code"))
        )
        self.assertEqual(caf.folio_available_count, 10)

    def test_same_key_returns_the_same_folio(self):
        caf = self.validated_caf()
        document = self.create_document()
        first = caf.action_reserve_folio(document, "same-key")

        self.assertEqual(caf.action_reserve_folio(document, " same-key "), first)
        self.assertEqual(len(caf.folio_ids), 1)
        with self.assertRaisesRegex(ValidationError, "another DTE"):
            caf.action_reserve_folio(self.create_document(), "same-key")
        with self.assertRaisesRegex(ValidationError, "already has a folio"):
            caf.action_reserve_folio(document, "other-key")

    def test_distinct_documents_get_consecutive_folios(self):
        caf = self.validated_caf()
        numbers = [
            caf.action_reserve_folio(self.create_document(), f"key-{index}").number
            for index in range(3)
        ]
        self.assertEqual(numbers, [100, 101, 102])

    def test_exhausted_caf_rejects_reservation(self):
        caf = self.validated_caf(folio_start=130, folio_end=130)
        caf.action_reserve_folio(self.create_document(), "only-folio")
        self.assertEqual(caf.folio_available_count, 0)
        another = self.create_document()
        events = another.event_ids

        with self.assertRaisesRegex(UserError, "no available folios"):
            caf.action_reserve_folio(another, "no-folio-left")
        self.assertEqual(another.preparation_state, "draft")
        self.assertEqual(another.event_ids, events)

    def test_consumed_or_voided_folio_is_not_reused(self):
        caf = self.validated_caf(folio_start=140, folio_end=143)
        voided = caf.action_reserve_folio(self.create_document(), "void-key")
        with self.assertRaises(ValidationError):
            voided.action_void("  ")
        voided.action_void("Synthetic cancellation")
        with self.assertRaises(UserError):
            voided.action_void("Again")
        signed_document = self.create_document()
        consumed = caf.action_reserve_folio(signed_document, "consume-key")
        with self.assertRaisesRegex(UserError, "signed"):
            consumed.action_consume()
        self.queue_document(signed_document)
        consumed.action_consume()
        self.assertTrue(consumed.action_consume())
        with self.assertRaises(UserError):
            voided.action_consume()

        next_folio = caf.action_reserve_folio(self.create_document(), "next-key")

        self.assertEqual((voided.number, consumed.number), (140, 141))
        self.assertEqual(next_folio.number, 142)
        self.assertEqual((voided.state, consumed.state), ("void", "issued"))
        self.assertEqual(voided.void_reason, "Synthetic cancellation")
        self.assertTrue(consumed.issued_at)

    def test_revoked_range_keeps_its_folios_across_branches(self):
        branch = self.env["res.company"].create(
            {"name": "CAF folio branch", "parent_id": self.company.id}
        )
        self.dte_manager.sudo().company_ids = [(4, branch.id)]
        parent_caf = self.validated_caf()
        for index in range(2):
            parent_caf.action_reserve_folio(self.create_document(), f"parent-{index}")
        parent_caf.action_revoke_authorization()
        # A CAF of the same range in a branch, which reports with the same RUT.
        branch_caf = self.create_caf(
            company=branch, caf_bytes=self.build_caf_xml(key=self.other_caf_key)
        )
        branch_caf.action_validate_authorization()
        branch_document = self.create_company_document(branch)

        folio = branch_caf.action_reserve_folio(branch_document, "branch-0")

        self.assertEqual(folio.number, 102)
        self.assertEqual(folio.issuer_company_id, self.company)
        self.assertEqual(branch_caf.folio_available_count, 8)

    def test_new_caf_fills_folios_before_a_revoked_range(self):
        revoked = self.validated_caf()
        revoked.action_reserve_folio(self.create_document(), "revoked-100")
        revoked.action_revoke_authorization()
        wider = self.validated_caf(folio_start=98, folio_end=110)

        numbers = [
            wider.action_reserve_folio(self.create_document(), f"wider-{n}").number
            for n in range(3)
        ]

        # 100 stays taken by the revoked CAF.
        self.assertEqual(numbers, [98, 99, 101])

    def test_non_draft_document_rejected(self):
        caf = self.validated_caf()
        document = self.create_document()
        document.action_record_transition(
            "authorized",
            "caf_validated",
            artifact_id=self.create_artifact(document, "caf_source").id,
        )
        with self.assertRaisesRegex(UserError, "draft DTE"):
            caf.action_reserve_folio(document, "not-draft")

    def test_reservation_preconditions(self):
        caf = self.validated_caf()
        with self.assertRaisesRegex(ValidationError, "document types"):
            caf.action_reserve_folio(self.create_document(document_code="34"), "key")
        for key in ("", "   ", None, "x" * 257):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                caf.action_reserve_folio(self.create_document(), key)
        other_company = self.env["res.company"].create({"name": "Other CAF company"})
        foreign = self.create_company_document(other_company)
        with self.assertRaisesRegex(ValidationError, "share a company"):
            caf.action_reserve_folio(foreign, "foreign")
        numbered = self.create_document()
        self.validated_caf(folio_start=200, folio_end=210).action_reserve_folio(
            numbered, "other-caf"
        )
        with self.assertRaisesRegex(ValidationError, "already has a folio"):
            caf.action_reserve_folio(numbered, "second")
        # The company moved to certification after this demo CAF was validated.
        self.company.dte_sii_environment = "certification"
        with self.assertRaisesRegex(ValidationError, "environments"):
            caf.action_reserve_folio(self.create_document(), "environment")

    def test_only_active_unexpired_caf_reserves(self):
        draft = self.create_caf(folio_start=300, folio_end=310)
        with self.assertRaisesRegex(UserError, "validated"):
            draft.action_reserve_folio(self.create_document(), "draft-caf")
        revoked = self.validated_caf(folio_start=320, folio_end=330)
        revoked.action_revoke_authorization()
        with self.assertRaisesRegex(UserError, "validated"):
            revoked.action_reserve_folio(self.create_document(), "revoked-caf")
        self.assertEqual(revoked.folio_available_count, 0)
        caf = self.validated_caf()
        with freeze_time("2026-09-01"):
            with self.assertRaisesRegex(UserError, "expired"):
                caf.action_reserve_folio(self.create_document(), "expired-caf")

    def test_tampered_caf_cannot_reserve(self):
        caf = self.validated_caf()
        self.env.cr.execute(
            "UPDATE l10n_cl_caf_authorization SET caf_digest = %s WHERE id = %s",
            ["0" * 64, caf.id],
        )
        caf.invalidate_recordset(["caf_digest"])
        document = self.create_document()
        with self.assertRaisesRegex(ValidationError, "SHA-256"):
            caf.action_reserve_folio(document, "tampered")
        self.assertEqual(document.preparation_state, "draft")

    def test_only_manager_reserves_and_consumes(self):
        caf = self.validated_caf()
        folio = caf.action_reserve_folio(self.create_document(), "manager-key")
        document = self.create_document()
        with self.assertRaises(AccessError):
            caf.with_user(self.dte_user).action_reserve_folio(document, "user-key")
        user_folio = folio.with_user(self.dte_user)
        self.assertEqual(user_folio.number, 100)
        for action in (user_folio.action_consume, lambda: user_folio.action_void("x")):
            with self.assertRaises(AccessError):
                action()

    def test_folio_records_are_immutable(self):
        caf = self.validated_caf()
        folio = caf.action_reserve_folio(self.create_document(), "immutable")
        folio_model = self.env["l10n_cl.caf.folio"].with_user(self.dte_manager)
        with self.assertRaises(AccessError):
            folio_model.create({"authorization_id": caf.id, "number": 101})
        with self.assertRaises(UserError):
            folio.write({"number": 105})
        with self.assertRaises(AccessError):
            folio.unlink()
        with self.assertRaises(AccessError):
            folio.copy()
        with self.assertRaises(ValidationError):
            folio_model.sudo()._create_reserved(
                {
                    "authorization_id": caf.id,
                    "issuer_company_id": self.company.id,
                    "number": 999,
                    "document_id": self.create_document().id,
                    "reservation_key": "outside",
                }
            )

    @mute_logger("odoo.sql_db")
    def test_concurrent_reservation_asks_for_a_full_retry(self):
        caf = self.validated_caf(folio_start=150, folio_end=152)
        caf.action_reserve_folio(self.create_document(), "race-first")
        second = self.create_document()
        # A concurrent transaction committed the number this one computed.
        with (
            patch.object(type(caf), "_next_available_folio", return_value=150),
            self.assertRaises(errors.SerializationFailure) as caught,
        ):
            caf.action_reserve_folio(second, "race-second")
        # Odoo retries the request by this code, and queue_job the job.
        self.assertEqual(caught.exception.pgcode, errorcodes.SERIALIZATION_FAILURE)
        self.assertIn("retry", caught.exception.pgerror)
        self.assertEqual(second.preparation_state, "draft")

    @mute_logger("odoo.sql_db")
    def test_other_integrity_errors_are_not_retried(self):
        caf = self.validated_caf()
        caf.action_reserve_folio(self.create_document(), "taken-key")
        second = self.create_document()
        # Force the reservation-key unique constraint to fail on insert.
        folio_class = type(self.env["l10n_cl.caf.folio"])
        with (
            patch.object(
                folio_class, "search", return_value=self.env["l10n_cl.caf.folio"]
            ),
            patch.object(folio_class, "search_count", return_value=0),
            self.assertRaises(IntegrityError) as caught,
        ):
            caf.action_reserve_folio(second, "taken-key")
        self.assertEqual(
            caught.exception.diag.constraint_name,
            "l10n_cl_caf_folio_folio_reservation_key_uniq",
        )
        self.assertNotIsInstance(caught.exception, errors.SerializationFailure)

    def test_menu_visible_to_invoicing_dte_user(self):
        invoicing_user = new_test_user(
            self.env,
            login="caf-folio-invoicing-user",
            groups="account.group_account_invoice,l10n_cl_dte_base.group_dte_user",
            company_id=self.company.id,
            company_ids=[(6, 0, self.company.ids)],
        )
        menu = self.env.ref("l10n_cl_dte_caf.l10n_cl_caf_folio_menu")
        visible = self.env["ir.ui.menu"].with_user(invoicing_user)._visible_menu_ids()
        # The web client only reaches a menu through visible ancestors.
        while menu:
            self.assertIn(menu.id, visible, menu.complete_name)
            menu = menu.parent_id
