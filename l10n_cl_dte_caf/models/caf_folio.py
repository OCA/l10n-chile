# Copyright 2026 Fernando San Martin Woerner <fsanmartin@iternova.cl>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from psycopg2 import IntegrityError, errorcodes, errors

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_MAX_RESERVATION_KEY = 256
_MAX_VOID_REASON = 4000


class ConcurrentReservationError(errors.SerializationFailure):
    """A concurrent reservation took the folio; retry the whole transaction.

    Odoo retries a request, and queue_job a job, only on PostgreSQL concurrency
    errors, which it recognizes by their code. An error built in Python has no
    code, so this one carries the serialization failure code.
    """

    pgcode = errorcodes.SERIALIZATION_FAILURE

    @property
    def pgerror(self):
        return str(self.args[0]) if self.args else ""


class CafFolio(models.Model):
    _name = "l10n_cl.caf.folio"
    _description = "Reserved DTE Folio"
    _order = "number desc, id desc"
    _check_company_auto = True
    _sql_constraints = [
        (
            "folio_issuer_number_uniq",
            "unique(issuer_company_id, sii_environment, document_code, number)",
            "This folio is already reserved for the issuer RUT, SII environment "
            "and document type.",
        ),
        (
            "folio_document_uniq",
            "unique(document_id)",
            "A document can reserve only one folio.",
        ),
        (
            "folio_reservation_key_uniq",
            "unique(reservation_key)",
            "This reservation key has already been used.",
        ),
    ]

    authorization_id = fields.Many2one(
        "l10n_cl.caf.authorization",
        string="CAF",
        required=True,
        index=True,
        readonly=True,
        ondelete="restrict",
    )
    company_id = fields.Many2one(
        related="authorization_id.company_id", store=True, index=True
    )
    # Branches report to the SII with the RUT of their root company, so folio
    # numbers are unique per root company, not per company.
    issuer_company_id = fields.Many2one(
        "res.company",
        string="Issuer Company",
        required=True,
        index=True,
        readonly=True,
        ondelete="restrict",
    )
    document_code = fields.Char(
        related="authorization_id.document_code", store=True, index=True
    )
    sii_environment = fields.Selection(
        related="authorization_id.sii_environment", store=True, index=True
    )
    number = fields.Integer(required=True, index=True, readonly=True, copy=False)
    document_id = fields.Many2one(
        "l10n_cl.electronic.document",
        string="DTE",
        required=True,
        index=True,
        readonly=True,
        ondelete="restrict",
        copy=False,
        check_company=True,
    )
    reservation_key = fields.Char(
        required=True,
        index=True,
        readonly=True,
        copy=False,
        groups="l10n_cl_dte_base.group_dte_manager",
    )
    state = fields.Selection(
        [("reserved", "Reserved"), ("issued", "Issued"), ("void", "Voided")],
        required=True,
        default="reserved",
        index=True,
        readonly=True,
        copy=False,
    )
    reserved_at = fields.Datetime(default=fields.Datetime.now, readonly=True)
    reserved_by = fields.Many2one(
        "res.users", default=lambda self: self.env.user, readonly=True
    )
    issued_at = fields.Datetime(readonly=True, copy=False)
    voided_at = fields.Datetime(readonly=True, copy=False)
    void_reason = fields.Text(readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):  # pylint: disable=method-required-super
        raise AccessError(
            self.env._("Folios can only be created by reserving them from a CAF.")
        )

    def write(self, vals):  # pylint: disable=method-required-super
        raise UserError(self.env._("Reserved folios are immutable."))

    def unlink(self):  # pylint: disable=method-required-super
        raise AccessError(self.env._("A reserved folio cannot be deleted."))

    def copy(self, default=None):  # pylint: disable=method-required-super
        raise AccessError(self.env._("A reserved folio cannot be duplicated."))

    @api.constrains("number", "authorization_id")
    def _check_folio_range(self):
        for folio in self:
            caf = folio.authorization_id
            if not caf.folio_start <= folio.number <= caf.folio_end:
                raise ValidationError(
                    self.env._("The folio must be inside the range of its CAF.")
                )

    def action_consume(self):
        """Mark the folio as used once its DTE has been signed."""
        self.ensure_one()
        self._check_manager()
        if self.state == "issued":
            return True
        if self.state != "reserved" or self.document_id.preparation_state not in {
            "signed",
            "queued",
        }:
            raise UserError(
                self.env._("A folio can be consumed only after its DTE is signed.")
            )
        super().write({"state": "issued", "issued_at": fields.Datetime.now()})
        return True

    def action_void(self, reason):
        """Void a reserved folio that will not be used. It is never reused."""
        self.ensure_one()
        self._check_manager()
        if self.state != "reserved":
            raise UserError(self.env._("Only a reserved folio can be voided."))
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError(self.env._("A reason is required to void a folio."))
        super().write(
            {
                "state": "void",
                "voided_at": fields.Datetime.now(),
                "void_reason": reason.strip()[:_MAX_VOID_REASON],
            }
        )
        return True

    @api.model
    def _create_reserved(self, values):
        self._check_manager()
        return super().create(values)

    @api.model
    def _check_manager(self):
        if not self.env.su and not self.env.user.has_group(
            "l10n_cl_dte_base.group_dte_manager"
        ):
            raise AccessError(
                self.env._("Only a DTE manager can reserve or consume folios.")
            )


class CafAuthorization(models.Model):
    _inherit = "l10n_cl.caf.authorization"

    folio_ids = fields.One2many(
        "l10n_cl.caf.folio", "authorization_id", string="Folios", readonly=True
    )
    folio_available_count = fields.Integer(
        string="Available Folios", compute="_compute_folio_available_count"
    )

    @api.depends("folio_start", "folio_end", "folio_ids")
    def _compute_folio_available_count(self):
        for caf in self:
            if caf.state != "validated":
                caf.folio_available_count = 0
                continue
            # The SII environment is visible to DTE managers only.
            used = caf.sudo()._get_used_folios()
            caf.folio_available_count = caf.folio_end - caf.folio_start + 1 - len(used)

    def action_reserve_folio(self, document, reservation_key):
        """Reserve the next free folio of this CAF for a draft DTE.

        Calling it again with the same key and DTE returns the same folio, so a
        retried request never takes a second number. A folio number is never
        reused, even after its CAF is revoked or the folio is voided.
        """
        self.ensure_one()
        document.ensure_one()
        self._check_manager()
        reservation_key = (
            reservation_key.strip() if isinstance(reservation_key, str) else ""
        )
        if not reservation_key or len(reservation_key) > _MAX_RESERVATION_KEY:
            raise ValidationError(
                self.env._("A reservation key between 1 and %s characters is required.")
                % _MAX_RESERVATION_KEY
            )
        self._check_document_matches(document)
        try:
            with self.env.cr.savepoint():
                return self._reserve_locked(document, reservation_key)
        except IntegrityError as error:
            if (
                error.diag.constraint_name
                == "l10n_cl_caf_folio_folio_issuer_number_uniq"
            ):
                raise ConcurrentReservationError(
                    "A concurrent reservation took the next folio; retry the "
                    "transaction with the same reservation key."
                ) from error
            raise

    def _reserve_locked(self, document, reservation_key):
        # The range lock is shared by the root company and its branches, so
        # validation, revocation and reservation of this document type are
        # serialized across the company tree.
        self._lock_range()
        folio_model = self.env["l10n_cl.caf.folio"].sudo()
        existing = folio_model.search(
            [("reservation_key", "=", reservation_key)], limit=1
        )
        if existing:
            if existing.document_id != document or existing.authorization_id != self:
                raise ValidationError(
                    self.env._("The reservation key is bound to another DTE or CAF.")
                )
            return existing.sudo(False)
        if folio_model.search_count([("document_id", "=", document.id)], limit=1):
            raise ValidationError(self.env._("This DTE already has a folio."))
        if self.state != "validated":
            raise UserError(self.env._("Only a validated CAF can reserve folios."))
        if self.date_to and self.date_to < fields.Date.context_today(self):
            raise UserError(self.env._("An expired CAF cannot reserve folios."))
        if document.preparation_state != "draft":
            raise UserError(self.env._("A folio can only be reserved for a draft DTE."))
        self._check_caf_integrity()
        number = self._next_available_folio()
        evidence = self.env["l10n_cl.electronic.artifact"].create(
            {
                "document_id": document.id,
                "role": "caf_source",
                "content": self.caf_file,
                "mimetype": "application/xml",
                "producer_version": "l10n_cl_dte_caf/18.0",
            }
        )
        document.action_record_transition(
            "authorized", "caf_validated", artifact_id=evidence.id
        )
        folio = self.env["l10n_cl.caf.folio"]._create_reserved(
            {
                "authorization_id": self.id,
                "issuer_company_id": self._get_issuer_company().id,
                "number": number,
                "document_id": document.id,
                "reservation_key": reservation_key,
            }
        )
        document.action_record_transition(
            "numbered", "folio_reserved", artifact_id=evidence.id, folio_number=number
        )
        return folio

    def _check_document_matches(self, document):
        self.ensure_one()
        if document.company_id != self.company_id:
            raise ValidationError(self.env._("The CAF and DTE must share a company."))
        if document.document_code != self.document_code:
            raise ValidationError(self.env._("The CAF and DTE document types differ."))
        if document.sii_environment != self.sii_environment:
            raise ValidationError(
                self.env._("The CAF and DTE SII environments differ.")
            )

    def _get_used_folios(self):
        """Return the folio numbers of this range already taken by the issuer.

        Folios of revoked CAFs and of branches sharing the RUT count too.
        """
        self.ensure_one()
        self.env["l10n_cl.caf.folio"].flush_model()
        self.env.cr.execute(
            """SELECT number FROM l10n_cl_caf_folio
                WHERE issuer_company_id = %s
                  AND sii_environment = %s
                  AND document_code = %s
                  AND number BETWEEN %s AND %s
             ORDER BY number""",
            [
                self._get_issuer_company().id,
                self.sii_environment,
                self.document_code,
                self.folio_start,
                self.folio_end,
            ],
        )
        return [number for (number,) in self.env.cr.fetchall()]

    def _next_available_folio(self):
        self.ensure_one()
        candidate = self.folio_start
        for number in self._get_used_folios():
            if number > candidate:
                break
            candidate = number + 1
        if candidate > self.folio_end:
            raise UserError(self.env._("This CAF has no available folios."))
        return candidate
