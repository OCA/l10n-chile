# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from freezegun import freeze_time
from psycopg2 import IntegrityError

from odoo.tools import mute_logger

from .common import CafTestCase

# Each environment gets its own CAF file. The authorization date differs, so
# the files have different digests and can coexist in one company tree.
SIGNED_ON = {
    "demo": "2026-03-01",
    "certification": "2026-03-02",
    "production": "2026-03-03",
}


@freeze_time("2026-03-10")
class TestCafFolioEnvironment(CafTestCase):
    """Folio numbering is independent in each SII environment."""

    def reserve(self, environment, folio_start, folio_end, key):
        self.company.dte_sii_environment = environment
        caf = self.create_caf(
            folio_start=folio_start,
            folio_end=folio_end,
            date_from=SIGNED_ON[environment],
        )
        caf.action_validate_authorization()
        document = self.create_document()
        return caf.action_reserve_folio(document, key), document

    def test_certification_caf_starts_at_its_first_folio_after_demo(self):
        demo, _demo_document = self.reserve("demo", 100, 103, "demo-first")

        folio, document = self.reserve("certification", 100, 103, "cert-first")

        self.assertEqual(demo.number, 100)
        self.assertEqual(folio.number, 100)
        self.assertEqual(folio.sii_environment, "certification")
        self.assertEqual(document.folio, 100)
        self.assertEqual(document.sii_environment, "certification")

    def test_production_caf_reuses_a_range_used_up_in_certification(self):
        certification, _document = self.reserve("certification", 1, 1, "cert-only")

        folio, document = self.reserve("production", 1, 1, "prod-only")

        self.assertEqual(folio.number, 1)
        self.assertEqual(document.folio, 1)
        self.assertEqual(certification.authorization_id.folio_available_count, 0)
        self.assertEqual(folio.authorization_id.folio_available_count, 0)

    def test_folio_stays_unique_within_one_environment(self):
        folio, _document = self.reserve("demo", 100, 103, "demo-unique")
        other = self.create_document()
        with (
            mute_logger("odoo.sql_db"),
            self.assertRaises(IntegrityError) as error,
            self.env.cr.savepoint(),
        ):
            self.env.cr.execute(
                "INSERT INTO l10n_cl_caf_folio (authorization_id, company_id, "
                "issuer_company_id, document_code, sii_environment, number, "
                "document_id, reservation_key, state) "
                "SELECT authorization_id, company_id, issuer_company_id, "
                "document_code, sii_environment, number, %s, 'dup-key', "
                "'reserved' FROM l10n_cl_caf_folio WHERE id = %s",
                [other.id, folio.id],
            )
        self.assertEqual(
            error.exception.diag.constraint_name,
            "l10n_cl_caf_folio_folio_issuer_number_uniq",
        )
