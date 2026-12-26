# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import xml.etree.ElementTree as ElementTree

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from odoo.addons.l10n_cl_dte_base.tests.common import DteTestCase

SYNTHETIC_RUT = "76086428-5"


class CafTestCase(DteTestCase):
    """Build synthetic CAF files signed with keys generated for the test."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.caf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        # A second key builds a distinct CAF file with the same folio range.
        cls.other_caf_key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
        cls.company.partner_id.vat = SYNTHETIC_RUT

    def build_caf_xml(
        self,
        document_code="33",
        folio_start=100,
        folio_end=110,
        issuer_vat=SYNTHETIC_RUT,
        date_from="2026-03-01",
        key=None,
    ):
        key = key or self.caf_key
        numbers = key.public_key().public_numbers()
        authorization = ElementTree.Element("AUTORIZACION")
        caf = ElementTree.SubElement(authorization, "CAF", version="1.0")
        data = ElementTree.SubElement(caf, "DA")
        for tag, text in (
            ("RE", issuer_vat),
            ("RS", "Synthetic Test Issuer"),
            ("TD", str(document_code)),
        ):
            ElementTree.SubElement(data, tag).text = text
        folio_range = ElementTree.SubElement(data, "RNG")
        ElementTree.SubElement(folio_range, "D").text = str(folio_start)
        ElementTree.SubElement(folio_range, "H").text = str(folio_end)
        ElementTree.SubElement(data, "FA").text = str(date_from)
        public_key = ElementTree.SubElement(data, "RSAPK")
        ElementTree.SubElement(public_key, "M").text = self._b64_int(numbers.n)
        ElementTree.SubElement(public_key, "E").text = self._b64_int(numbers.e)
        ElementTree.SubElement(data, "IDK").text = "100"
        signature = ElementTree.SubElement(caf, "FRMA", algoritmo="SHA1withRSA")
        signature.text = base64.b64encode(b"synthetic, not an SII signature").decode()
        ElementTree.SubElement(authorization, "RSASK").text = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ).decode()
        ElementTree.SubElement(authorization, "RSAPUBK").text = (
            key.public_key()
            .public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            .decode()
        )
        return ElementTree.tostring(
            authorization, encoding="ISO-8859-1", xml_declaration=True
        )

    def create_caf(self, company=None, caf_bytes=None, user=None, **values):
        """Register a draft CAF whose record values match its file."""
        company = company or self.company
        file_values = {
            key: values.pop(key)
            for key in ("document_code", "folio_start", "folio_end", "date_from")
            if key in values
        }
        caf_bytes = caf_bytes or self.build_caf_xml(**file_values)
        defaults = {
            "document_code": "33",
            "folio_start": 100,
            "folio_end": 110,
            "date_from": "2026-03-01",
        }
        defaults.update(file_values)
        return (
            self.env["l10n_cl.caf.authorization"]
            .with_user(user or self.dte_manager)
            .with_company(company)
            .create(
                {
                    "name": "Synthetic CAF",
                    "company_id": company.id,
                    "issuer_vat": SYNTHETIC_RUT,
                    "caf_file": base64.b64encode(caf_bytes),
                    **defaults,
                    **values,
                }
            )
        )

    @staticmethod
    def _b64_int(value):
        return base64.b64encode(
            value.to_bytes((value.bit_length() + 7) // 8, "big")
        ).decode()
