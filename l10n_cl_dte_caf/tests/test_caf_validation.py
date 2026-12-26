# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import xml.etree.ElementTree as ElementTree
from contextlib import nullcontext
from datetime import date
from unittest.mock import MagicMock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from freezegun import freeze_time

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.modules.registry import Registry
from odoo.sql_db import db_connect
from odoo.tests.common import new_test_user

from ..models.caf_authorization import sii_expiry_date
from .common import CafTestCase


@freeze_time("2026-03-10")
class TestCafValidation(CafTestCase):
    def test_validate_activates_caf(self):
        caf = self.create_caf()
        caf.action_validate_authorization()
        self.assertEqual(caf.state, "validated")
        self.assertEqual(caf.validated_by, self.dte_manager)
        self.assertTrue(caf.validated_at)
        self.assertEqual(caf.caf_key_id, "100")
        # Code 33 grants VAT credit: valid for six months from FA.
        self.assertEqual(caf.date_to, date(2026, 8, 31))
        self.assertTrue(caf.action_validate_authorization())

    def test_frma_is_not_authenticated(self):
        root = ElementTree.fromstring(self.build_caf_xml())
        root.find("CAF/FRMA").text = "Zm9yZ2Vk"
        caf = self.create_caf(caf_bytes=ElementTree.tostring(root))
        caf.action_validate_authorization()
        self.assertEqual(caf.state, "validated")

    def test_record_must_match_file(self):
        # Each case uses its own folio range so every file is a distinct CAF.
        cases = (
            ({}, {"document_code": "34"}),
            ({}, {"folio_end": 19}),
            ({}, {"date_from": "2026-03-02"}),
            ({}, {"issuer_vat": "12345678-5"}),
            ({"issuer_vat": "12345678-5"}, {}),
        )
        for index, (file_values, record_values) in enumerate(cases):
            folios = {"folio_start": 10 * index + 1, "folio_end": 10 * index + 5}
            caf_bytes = self.build_caf_xml(**folios, **file_values)
            with self.subTest(file=file_values, record=record_values):
                caf = self.create_caf(
                    caf_bytes=caf_bytes, **{**folios, **record_values}
                )
                with self.assertRaises(ValidationError):
                    caf.action_validate_authorization()

    def test_malformed_files_rejected(self):
        valid = self.build_caf_xml()
        wrong_root = valid.replace(b"AUTORIZACION", b"AUTH")
        root = ElementTree.fromstring(valid)
        root.find("CAF/FRMA").set("algoritmo", "SHA256withRSA")
        wrong_algorithm = ElementTree.tostring(root)
        root = ElementTree.fromstring(valid)
        root.find("CAF/DA/IDK").text = ""
        missing_value = ElementTree.tostring(root)
        other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        root = ElementTree.fromstring(valid)
        root.find("RSAPUBK").text = ElementTree.fromstring(
            self.build_caf_xml(key=other_key)
        ).findtext("RSAPUBK")
        mismatched_pair = ElementTree.tostring(root)
        for caf_bytes in (
            b"not xml",
            b'<!DOCTYPE x [<!ENTITY e "x">]><AUTORIZACION/>',
            wrong_root,
            wrong_algorithm,
            missing_value,
            mismatched_pair,
        ):
            with self.subTest(caf=caf_bytes[:20]), self.env.cr.savepoint():
                caf = self.create_caf(caf_bytes=caf_bytes)
                with self.assertRaises(ValidationError):
                    caf.action_validate_authorization()

    def test_invalid_caf_content_rejected(self):
        ec_key = ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        cases = (
            ("CAF/FRMA", None, "DA or FRMA section is missing"),
            ("RSASK", None, "must include its RSA key pair"),
            ("CAF/DA/RSAPK/M", "%%%", "invalid encoded key material"),
            ("RSASK", ec_key.decode(), "Only RSA CAF key pairs"),
            ("CAF/DA/RNG/D", "abc", "folio values must be integers"),
            ("CAF/DA/RNG/D", "0", "folio values must be positive"),
            ("CAF/DA/FA", "2026-13-01", "authorization date is invalid"),
        )
        for path, text, message in cases:
            root = ElementTree.fromstring(self.build_caf_xml())
            element = root.find(path)
            if text is None:
                parent = root.find(path.rpartition("/")[0]) if "/" in path else root
                parent.remove(element)
            else:
                element.text = text
            with self.subTest(path=path, text=text), self.env.cr.savepoint():
                caf = self.create_caf(caf_bytes=ElementTree.tostring(root))
                with self.assertRaisesRegex(ValidationError, message):
                    caf.action_validate_authorization()

    def test_sii_validity_period(self):
        expired = self.create_caf(date_from="2025-09-10")
        with self.assertRaises(ValidationError):
            expired.action_validate_authorization()
        last_day = self.create_caf(
            date_from="2025-09-11", folio_start=200, folio_end=210
        )
        last_day.action_validate_authorization()
        self.assertEqual(last_day.date_to, date(2026, 3, 10))
        future = self.create_caf(date_from="2026-03-11", folio_start=300, folio_end=310)
        with self.assertRaises(ValidationError):
            future.action_validate_authorization()

    def test_sii_expiry_counts_calendar_months(self):
        for authorization_date, expiry in (
            (date(2026, 1, 15), date(2026, 7, 14)),
            (date(2026, 3, 1), date(2026, 8, 31)),
            (date(2025, 8, 31), date(2026, 2, 27)),
            (date(2027, 8, 31), date(2028, 2, 28)),
        ):
            with self.subTest(authorization_date=authorization_date):
                self.assertEqual(sii_expiry_date("33", authorization_date), expiry)
        self.assertIsNone(sii_expiry_date("39", date(2026, 1, 15)))

    def test_validation_metadata_rejected_on_create(self):
        for values in (
            {"caf_key_id": "100"},
            {"validated_at": "2026-03-10 10:00:00"},
            {"validated_by": self.dte_manager.id},
        ):
            with self.subTest(values=values), self.env.cr.savepoint():
                with self.assertRaisesRegex(ValidationError, "validation metadata"):
                    self.create_caf(**values)

    def test_user_expiry_and_codes_without_vat_credit(self):
        earlier = self.create_caf(date_to="2026-04-01")
        earlier.action_validate_authorization()
        self.assertEqual(earlier.date_to, date(2026, 4, 1))
        boleta = self.create_caf(document_code="39", date_from="2025-01-01")
        boleta.action_validate_authorization()
        self.assertFalse(boleta.date_to)
        past = self.create_caf(document_code="52", date_to="2026-03-09")
        with self.assertRaises(ValidationError):
            past.action_validate_authorization()

    def test_overlapping_range_rejected(self):
        self.create_caf().action_validate_authorization()
        overlapping = self.create_caf(folio_start=105, folio_end=115)
        with self.assertRaises(ValidationError):
            overlapping.action_validate_authorization()
        self.create_caf(folio_start=111, folio_end=120).action_validate_authorization()
        self.create_caf(document_code="61").action_validate_authorization()

    def test_revoked_caf_frees_its_range(self):
        caf = self.create_caf()
        caf.action_validate_authorization()
        caf.action_revoke_authorization()
        self.assertEqual(caf.state, "revoked")
        with self.assertRaises(UserError):
            caf.action_revoke_authorization()
        with self.assertRaises(UserError):
            caf.action_validate_authorization()
        replacement = self.create_caf(folio_start=100, folio_end=105)
        replacement.action_validate_authorization()

    def test_validated_caf_is_immutable(self):
        caf = self.create_caf()
        caf.action_validate_authorization()
        for values in ({"name": "Changed"}, {"validated_by": False}):
            with self.subTest(values=values), self.assertRaises(UserError):
                caf.write(values)

    def test_parent_and_branch_share_rut(self):
        branch = self.env["res.company"].create(
            {"name": "CAF test branch", "parent_id": self.company.id}
        )
        self.assertFalse(branch.vat)
        self.dte_manager.sudo().write({"company_ids": [(4, branch.id)]})
        parent_caf = self.create_caf()
        branch_caf = self.create_caf(
            company=branch, caf_bytes=self.build_caf_xml(key=self.other_caf_key)
        )
        parent_caf.action_validate_authorization()
        with self.assertRaises(ValidationError):
            branch_caf.action_validate_authorization()
        other_range = self.create_caf(company=branch, folio_start=111, folio_end=120)
        other_range.action_validate_authorization()
        self.assertEqual(other_range.state, "validated")

    def test_branch_managers_share_folio_ranges(self):
        branch = self.env["res.company"].create(
            {"name": "CAF test branch", "parent_id": self.company.id}
        )
        groups = "base.group_user,l10n_cl_dte_base.group_dte_manager"
        parent_manager = new_test_user(
            self.env,
            login="caf-parent-manager",
            groups=groups,
            company_id=self.company.id,
            company_ids=[(6, 0, self.company.ids)],
        )
        branch_manager = new_test_user(
            self.env,
            login="caf-branch-manager",
            groups=groups,
            company_id=branch.id,
            company_ids=[(6, 0, branch.ids)],
        )
        parent_caf = self.create_caf(user=parent_manager)
        # The same range from a distinct file: the same file is rejected.
        branch_caf = self.create_caf(
            company=branch,
            caf_bytes=self.build_caf_xml(key=self.other_caf_key),
            user=branch_manager,
        )
        # The branch manager cannot read the parent's CAF, yet its validation
        # must still see that the range is already active.
        self.assertFalse(
            self.env["l10n_cl.caf.authorization"]
            .with_user(branch_manager)
            .search([("id", "=", parent_caf.id)])
        )
        parent_caf.action_validate_authorization()
        with self.assertRaises(ValidationError):
            branch_caf.action_validate_authorization()
        self.assertEqual(branch_caf.state, "draft")

    def test_concurrent_validation_waits_for_range_lock(self):
        branch = self.env["res.company"].create(
            {"name": "CAF test branch", "parent_id": self.company.id}
        )
        self.dte_manager.sudo().write({"company_ids": [(4, branch.id)]})
        caf = self.create_caf()
        branch_caf = self.create_caf(company=branch, folio_start=111, folio_end=120)
        other_type = self.create_caf(document_code="61")
        caf.action_validate_authorization()
        # This transaction now holds the range lock until it ends. Another
        # database transaction validating the same root company and document
        # type, from the parent or a branch, has to wait for it.
        with db_connect(self.env.cr.dbname).cursor() as other_cr:
            for record, available in (
                (caf, False),
                (branch_caf, False),
                (other_type, True),
            ):
                other_cr.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                    [record._range_lock_key()],
                )
                with self.subTest(document_code=record.document_code):
                    self.assertEqual(other_cr.fetchone()[0], available)

    def test_range_committed_by_concurrent_validation_rejected(self):
        caf = self.create_caf()
        # Simulate a validation of the same range committed by another
        # transaction after this one took its snapshot: only the fresh cursor
        # can see it.
        fresh_cr = MagicMock()
        fresh_cr.fetchone.return_value = (1,)
        with (
            patch.object(Registry, "cursor", return_value=nullcontext(fresh_cr)),
            self.assertRaisesRegex(ValidationError, "overlaps"),
        ):
            caf.action_validate_authorization()
        self.assertEqual(caf.state, "draft")

    def test_only_manager_validates(self):
        caf = self.create_caf()
        with self.assertRaises(AccessError):
            caf.with_user(self.dte_user).action_validate_authorization()
        self.assertEqual(caf.state, "draft")

    def test_menu_visible_to_invoicing_dte_manager(self):
        invoicing_manager = new_test_user(
            self.env,
            login="caf-invoicing-manager",
            groups="account.group_account_invoice,l10n_cl_dte_base.group_dte_manager",
            company_id=self.company.id,
            company_ids=[(6, 0, self.company.ids)],
        )
        self.assertFalse(invoicing_manager.has_group("account.group_account_manager"))
        menu = self.env.ref("l10n_cl_dte_caf.l10n_cl_caf_authorization_menu")
        visible = (
            self.env["ir.ui.menu"].with_user(invoicing_manager)._visible_menu_ids()
        )
        # The web client only reaches a menu through visible ancestors.
        while menu:
            self.assertIn(menu.id, visible, menu.complete_name)
            menu = menu.parent_id
