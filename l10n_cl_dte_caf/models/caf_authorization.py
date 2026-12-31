# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import binascii
import hashlib
from datetime import date, timedelta

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from dateutil.relativedelta import relativedelta
from lxml import etree
from stdnum.cl import rut

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import format_date

_MAX_CAF_BYTES = 1024 * 1024
# Res. Ex. SII N° 58 of 2017: a CAF of documents that grant VAT credit is valid
# for six months from its authorization date (FA), and the SII rejects documents
# with folios of an expired CAF. The resolution does not list document codes;
# EXPIRING_DOCUMENT_CODES are the electronic documents that grant VAT credit.
# The last usable day is taken as the day before FA plus six calendar months,
# the conservative reading of when the period ends.
CAF_VALIDITY_MONTHS = 6
EXPIRING_DOCUMENT_CODES = frozenset({"33", "43", "46", "56", "61"})
# Set only by action_validate_authorization, never by create() or write().
_VALIDATION_FIELDS = frozenset({"caf_key_id", "validated_at", "validated_by"})
_PROTECTED_FIELDS = _VALIDATION_FIELDS | {"state", "caf_digest", "is_synthetic"}


def sii_expiry_date(document_code, authorization_date):
    """Return the last day the SII accepts folios of a CAF, or None."""
    if str(document_code) not in EXPIRING_DOCUMENT_CODES or not authorization_date:
        return None
    return (
        authorization_date
        + relativedelta(months=CAF_VALIDITY_MONTHS)
        - timedelta(days=1)
    )


class CafAuthorization(models.Model):
    _name = "l10n_cl.caf.authorization"
    _description = "SII Folio Authorization (CAF)"
    _order = "date_from desc, id desc"
    _check_company_auto = True
    _sql_constraints = [
        (
            "caf_company_digest_uniq",
            "unique(company_id, caf_digest)",
            "This CAF file is already registered for the company.",
        ),
    ]

    name = fields.Char(required=True, copy=False)
    company_id = fields.Many2one(
        "res.company", required=True, index=True, default=lambda self: self.env.company
    )
    sii_environment = fields.Selection(
        [
            ("demo", "Demo / Simulated"),
            ("certification", "Certification"),
            ("production", "Production"),
        ],
        required=True,
        index=True,
        default=lambda self: self.env.company.dte_sii_environment,
        groups="l10n_cl_dte_base.group_dte_manager",
    )
    is_synthetic = fields.Boolean(
        string="Synthetic Demo Data",
        readonly=True,
        copy=False,
        help="Identifies a CAF generated locally for the simulated Demo mode.",
    )
    document_code = fields.Char(required=True, index=True)
    issuer_vat = fields.Char(required=True, index=True)
    folio_start = fields.Integer(required=True)
    folio_end = fields.Integer(required=True)
    date_from = fields.Date(required=True)
    date_to = fields.Date(
        help="Last day the folios of this CAF can be used. For documents that "
        "grant VAT credit (33, 43, 46, 56 and 61), validation sets it at the "
        "latest to the day before six months after the authorization date, "
        "because the SII rejects folios of a CAF older than six months.",
    )
    caf_file = fields.Binary(
        required=True,
        attachment=True,
        copy=False,
        groups="l10n_cl_dte_base.group_dte_manager",
    )
    caf_filename = fields.Char(groups="l10n_cl_dte_base.group_dte_manager")
    caf_digest = fields.Char(required=True, index=True, copy=False, readonly=True)

    caf_key_id = fields.Char(string="CAF Key ID", readonly=True, copy=False)
    state = fields.Selection(
        [("draft", "Draft"), ("validated", "Validated"), ("revoked", "Revoked")],
        default="draft",
        required=True,
        index=True,
        copy=False,
    )
    validated_at = fields.Datetime(readonly=True, copy=False)
    validated_by = fields.Many2one("res.users", readonly=True, copy=False)

    @api.constrains("folio_start", "folio_end", "date_from", "date_to")
    def _check_registration_range(self):
        for caf in self:
            if caf.folio_start <= 0 or caf.folio_end < caf.folio_start:
                raise ValidationError(self.env._("CAF folio range is invalid."))
            if caf.date_to and caf.date_to < caf.date_from:
                raise ValidationError(self.env._("CAF validity period is invalid."))

    @api.constrains("is_synthetic", "sii_environment")
    def _check_synthetic_environment(self):
        for caf in self:
            if caf.is_synthetic and caf.sii_environment != "demo":
                raise ValidationError(
                    self.env._("Synthetic CAF authorizations can only use Demo.")
                )

    @api.constrains("document_code")
    def _check_document_code(self):
        for caf in self:
            if not (caf.document_code or "").isdigit():
                raise ValidationError(
                    self.env._("CAF document code must contain only digits.")
                )

    @api.model
    def _check_duplicate_digest(self, company_id, digest, exclude_id=False):
        """Reject a CAF file already registered in the company tree.

        Branches report to the SII with the RUT of their root company, so a CAF
        file belongs to one company of that tree. The search ignores record
        rules: a branch user must not register a file of its root company.
        """
        root = self.env["res.company"].sudo().browse(company_id).root_id
        if self.sudo().search_count(
            [
                ("company_id", "child_of", root.id),
                ("caf_digest", "=", digest),
                ("id", "!=", exclude_id),
            ],
            limit=1,
        ):
            raise ValidationError(
                self.env._(
                    "This CAF file is already registered for the company or "
                    "another company sharing its RUT."
                )
            )

    @api.model_create_multi
    def create(self, vals_list):
        self._check_manager()
        normalized = []
        for vals in vals_list:
            vals = vals.copy()
            company = (
                self.env["res.company"]
                .browse(vals.get("company_id") or self.env.company.id)
                .exists()
            )
            if not company:
                raise ValidationError(self.env._("A valid CAF company is required."))
            vals["company_id"] = company.id
            if isinstance(vals.get("document_code"), str):
                vals["document_code"] = vals["document_code"].strip()
            vals.setdefault("sii_environment", company.dte_sii_environment)
            if _VALIDATION_FIELDS.intersection(vals):
                raise ValidationError(
                    self.env._("CAF validation metadata cannot be set on creation.")
                )
            if vals.get("state", "draft") != "draft":
                raise ValidationError(
                    self.env._("A CAF must be created in draft state.")
                )
            vals["state"] = "draft"
            vals["caf_digest"] = hashlib.sha256(
                self._decode_content(vals.get("caf_file"))
            ).hexdigest()
            self._check_duplicate_digest(company.id, vals["caf_digest"])
            normalized.append(vals)
        return super().create(normalized)

    def write(self, vals):
        self._check_manager()
        if _PROTECTED_FIELDS.intersection(vals):
            raise UserError(
                self.env._("CAF state and integrity metadata are protected.")
            )
        if any(caf.state != "draft" for caf in self):
            raise UserError(self.env._("A validated CAF is immutable."))
        values = vals.copy()
        if isinstance(values.get("document_code"), str):
            values["document_code"] = values["document_code"].strip()
        if "caf_file" in values:
            values["caf_digest"] = hashlib.sha256(
                self._decode_content(values["caf_file"])
            ).hexdigest()
        if "caf_file" in values or "company_id" in values:
            for caf in self:
                self._check_duplicate_digest(
                    values.get("company_id", caf.company_id.id),
                    values.get("caf_digest", caf.caf_digest),
                    caf.id,
                )
        return super().write(values)

    def unlink(self):  # pylint: disable=method-required-super
        raise AccessError(self.env._("CAF authorizations cannot be deleted."))

    def copy(self, default=None):  # pylint: disable=method-required-super
        raise AccessError(self.env._("CAF authorizations cannot be duplicated."))

    def action_validate_authorization(self):
        """Check the CAF file against this record and activate its folio range.

        The SII signature over the DA section (FRMA) is not verified locally;
        the CAF is trusted because it is downloaded from the SII. Validation checks
        the file structure, that the RSA key pair matches the DA, that the DA
        matches the record and the company RUT, the SII validity period and
        that no other active CAF of the same root company or its branches
        covers the same folios.
        """
        self.ensure_one()
        self._check_manager()
        # Lock first so the state, the file and the overlap are all checked
        # while no concurrent validation of the same range can commit.
        self._lock_range()
        if self.state == "validated":
            return True
        if self.state != "draft":
            raise UserError(self.env._("Only a draft CAF can be validated."))
        metadata = self._parse_caf(self._decode_content(self.caf_file))
        self._check_metadata_matches(metadata)
        expiry = self._check_validity_period(metadata)
        self._check_no_active_range_overlap()
        super().write(
            {
                "state": "validated",
                "validated_at": fields.Datetime.now(),
                "validated_by": self.env.uid,
                "caf_key_id": metadata["key_id"],
                "date_to": expiry,
            }
        )
        return True

    def action_revoke_authorization(self):
        """Withdraw a validated CAF so its folios are no longer used."""
        self.ensure_one()
        self._check_manager()
        if self.state != "validated":
            raise UserError(self.env._("Only a validated CAF can be revoked."))
        self._lock_range()
        super().write({"state": "revoked"})
        return True

    def _parse_caf(self, content):
        """Return the DA values of a CAF file after its structural checks."""
        self.ensure_one()
        self._check_caf_integrity(content)
        parser = etree.XMLParser(
            resolve_entities=False,
            load_dtd=False,
            no_network=True,
            huge_tree=False,
            remove_comments=True,
            remove_pis=True,
        )
        try:
            root = etree.fromstring(content, parser)
        except etree.XMLSyntaxError as error:
            raise ValidationError(
                self.env._("The CAF file is not well-formed XML.")
            ) from error
        if root.getroottree().docinfo.doctype:
            raise ValidationError(
                self.env._("DTD and entity declarations are not allowed in a CAF.")
            )
        if root.tag != "AUTORIZACION":
            raise ValidationError(
                self.env._("The CAF root element must be AUTORIZACION.")
            )
        data = root.find("CAF/DA")
        signature = root.find("CAF/FRMA")
        if data is None or signature is None:
            raise ValidationError(self.env._("The CAF DA or FRMA section is missing."))
        values = {
            "issuer_vat": data.findtext("RE"),
            "document_code": data.findtext("TD"),
            "folio_start": data.findtext("RNG/D"),
            "folio_end": data.findtext("RNG/H"),
            "date_from": data.findtext("FA"),
            "key_id": data.findtext("IDK"),
            "modulus": data.findtext("RSAPK/M"),
            "exponent": data.findtext("RSAPK/E"),
        }
        if any(not (value or "").strip() for value in values.values()):
            raise ValidationError(self.env._("The CAF is missing required DA values."))
        if signature.get("algoritmo") != "SHA1withRSA":
            raise ValidationError(
                self.env._("Unsupported CAF signature algorithm: %s")
                % signature.get("algoritmo")
            )
        self._check_key_pair(root, values["modulus"], values["exponent"])
        return {
            "issuer_vat": self._normalize_vat(values["issuer_vat"]),
            "document_code": values["document_code"].strip(),
            "folio_start": self._parse_positive_int(values["folio_start"]),
            "folio_end": self._parse_positive_int(values["folio_end"]),
            "date_from": self._parse_date(values["date_from"]),
            "key_id": values["key_id"].strip(),
        }

    def _check_key_pair(self, root, modulus, exponent):
        """Check that RSASK, RSAPUBK and the DA public key are one RSA pair."""
        private_key_text = root.findtext("RSASK")
        public_key_text = root.findtext("RSAPUBK")
        if not private_key_text or not public_key_text:
            raise ValidationError(self.env._("The CAF must include its RSA key pair."))
        try:
            modulus_bytes = base64.b64decode(modulus, validate=True)
            exponent_bytes = base64.b64decode(exponent, validate=True)
            private_key = serialization.load_pem_private_key(
                private_key_text.strip().encode(), password=None
            )
            public_key = serialization.load_pem_public_key(
                public_key_text.strip().encode()
            )
        except (binascii.Error, TypeError, ValueError) as error:
            raise ValidationError(
                self.env._("The CAF contains invalid encoded key material.")
            ) from error
        if not isinstance(private_key, rsa.RSAPrivateKey) or not isinstance(
            public_key, rsa.RSAPublicKey
        ):
            raise ValidationError(self.env._("Only RSA CAF key pairs are supported."))
        private_numbers = private_key.public_key().public_numbers()
        public_numbers = public_key.public_numbers()
        da_numbers = (
            int.from_bytes(modulus_bytes, "big"),
            int.from_bytes(exponent_bytes, "big"),
        )
        if not (
            (private_numbers.n, private_numbers.e)
            == (public_numbers.n, public_numbers.e)
            == da_numbers
        ):
            raise ValidationError(
                self.env._("The CAF RSA key pair does not match its DA.")
            )

    def _check_metadata_matches(self, metadata):
        """Compare the DA with the record and with the company RUT."""
        self.ensure_one()
        company_vat = self._normalize_vat(self._get_issuer_company().vat)
        issuer_vat = metadata["issuer_vat"]
        if not rut.is_valid(issuer_vat) or issuer_vat != company_vat:
            raise ValidationError(
                self.env._("The CAF issuer RUT does not match the company.")
            )
        if self._normalize_vat(self.issuer_vat) != issuer_vat:
            raise ValidationError(
                self.env._("The CAF issuer RUT does not match its DA.")
            )
        if self.document_code != metadata["document_code"]:
            raise ValidationError(
                self.env._("The CAF document type does not match its DA.")
            )
        if (self.folio_start, self.folio_end) != (
            metadata["folio_start"],
            metadata["folio_end"],
        ):
            raise ValidationError(
                self.env._("The CAF folio range does not match its DA.")
            )
        if self.date_from != metadata["date_from"]:
            raise ValidationError(
                self.env._("The CAF authorization date does not match its DA.")
            )

    def _check_validity_period(self, metadata):
        """Reject future or expired CAFs and return the effective expiry."""
        self.ensure_one()
        today = fields.Date.context_today(self)
        if metadata["date_from"] > today:
            raise ValidationError(
                self.env._("The CAF authorization date is in the future.")
            )
        sii_expiry = sii_expiry_date(metadata["document_code"], metadata["date_from"])
        if sii_expiry and sii_expiry < today:
            raise ValidationError(
                self.env._(
                    "This CAF expired on %(date)s. The SII accepts folios of "
                    "documents that grant VAT credit only for six months after "
                    "the CAF authorization date. Request a new CAF."
                )
                % {"date": format_date(self.env, sii_expiry)}
            )
        if self.date_to and self.date_to < today:
            raise ValidationError(self.env._("The CAF has expired."))
        if sii_expiry and (not self.date_to or sii_expiry < self.date_to):
            return sii_expiry
        return self.date_to

    def _check_no_active_range_overlap(self):
        """Reject a folio range already active in the same company tree.

        Branches report to the SII with the RUT of their root company, so the
        check spans the root company and all its branches, not only this
        company. The caller must hold the range lock (see ``_lock_range``).
        """
        self.ensure_one()
        company_ids = self._get_issuer_company_tree().ids
        domain = [
            ("id", "!=", self.id),
            ("company_id", "in", company_ids),
            ("document_code", "=", self.document_code),
            ("sii_environment", "=", self.sii_environment),
            ("state", "=", "validated"),
            ("folio_start", "<=", self.folio_end),
            ("folio_end", ">=", self.folio_start),
        ]
        overlap_message = self.env._(
            "The CAF folio range overlaps another active authorization of this "
            "company or its branches."
        )
        if self.sudo().search_count(domain, limit=1):
            raise ValidationError(overlap_message)
        # A concurrent validation may have committed while this transaction
        # waited for the advisory lock. Its repeatable-read snapshot cannot see
        # that row, so check again through a fresh cursor.
        with self.env.registry.cursor() as fresh_cr:
            fresh_cr.execute(
                """SELECT 1
                     FROM l10n_cl_caf_authorization
                    WHERE id != %s
                      AND company_id IN %s
                      AND document_code = %s
                      AND sii_environment = %s
                      AND state = 'validated'
                      AND folio_start <= %s
                      AND folio_end >= %s
                    LIMIT 1""",
                [
                    self.id,
                    tuple(company_ids),
                    self.document_code,
                    self.sii_environment,
                    self.folio_end,
                    self.folio_start,
                ],
            )
            if fresh_cr.fetchone():
                raise ValidationError(overlap_message)

    def _lock_range(self):
        """Serialize validation per root company and document type."""
        self.ensure_one()
        self.flush_recordset()
        self.env.cr.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            [self._range_lock_key()],
        )
        self.env.cr.execute(
            "SELECT id FROM l10n_cl_caf_authorization WHERE id = %s FOR UPDATE",
            [self.id],
        )
        self.invalidate_recordset()

    def _range_lock_key(self):
        """Return the advisory lock key shared by a root company and branches."""
        self.ensure_one()
        return f"l10n_cl_dte_caf:{self._get_issuer_company().id}:{self.document_code}"

    def _get_issuer_company(self):
        """Return the company whose RUT the SII knows: the root of a branch."""
        self.ensure_one()
        return self.company_id.sudo().root_id

    def _get_issuer_company_tree(self):
        return (
            self.env["res.company"]
            .sudo()
            .search([("id", "child_of", self._get_issuer_company().id)])
        )

    @api.model
    def _normalize_vat(self, value):
        return rut.compact((value or "").upper().removeprefix("CL"))

    @api.model
    def _parse_positive_int(self, value):
        try:
            parsed = int(value)
        except (TypeError, ValueError) as error:
            raise ValidationError(
                self.env._("CAF folio values must be integers.")
            ) from error
        if parsed <= 0:
            raise ValidationError(self.env._("CAF folio values must be positive."))
        return parsed

    @api.model
    def _parse_date(self, value):
        try:
            return date.fromisoformat(value.strip())
        except (AttributeError, TypeError, ValueError) as error:
            raise ValidationError(
                self.env._("The CAF authorization date is invalid.")
            ) from error

    def _check_caf_integrity(self, content=None):
        self.ensure_one()
        if content is None:
            self.invalidate_recordset(["caf_file"])
            content = self._decode_content(self.caf_file)
        if hashlib.sha256(content).hexdigest() != self.caf_digest:
            raise ValidationError(
                self.env._(
                    "The stored CAF content does not match its registered SHA-256."
                )
            )

    @api.model
    def _decode_content(self, encoded_content):
        if not encoded_content:
            raise ValidationError(self.env._("CAF file content is required."))
        if not isinstance(encoded_content, str | bytes):
            raise ValidationError(self.env._("CAF file content must be valid base64."))
        if len(encoded_content) > 4 * ((_MAX_CAF_BYTES + 2) // 3):
            raise ValidationError(self.env._("CAF content exceeds the size limit."))
        try:
            content = base64.b64decode(encoded_content, validate=True)
        except (binascii.Error, TypeError, ValueError) as error:
            raise ValidationError(
                self.env._("CAF file content must be valid base64.")
            ) from error
        if len(content) > _MAX_CAF_BYTES:
            raise ValidationError(self.env._("CAF content exceeds the size limit."))
        return content

    def _check_manager(self):
        self.env["l10n_cl.electronic.document"]._check_dte_manager(
            self.env._("Only a DTE manager can manage CAF authorizations.")
        )
