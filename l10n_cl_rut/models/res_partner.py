from odoo import api, models
from odoo.exceptions import ValidationError


def _clean_rut(rut):
    """Return (number_str, dv_str) from a RUT string, or (None, None)."""
    if not rut:
        return None, None
    rut = str(rut).strip().upper().replace(".", "").replace(" ", "")
    if "-" in rut:
        number, dv = rut.rsplit("-", 1)
    else:
        if len(rut) < 2:
            return None, None
        number, dv = rut[:-1], rut[-1]
    if not number or not number.isdigit() or len(dv) != 1:
        return None, None
    return number, dv


def validate_rut(rut):
    """Return True if the given RUT is valid."""
    number, dv = _clean_rut(rut)
    if number is None:
        return False
    total = 0
    multiplier = 2
    for digit in reversed(number):
        total += int(digit) * multiplier
        multiplier = 2 if multiplier == 7 else multiplier + 1
    remainder = 11 - (total % 11)
    if remainder == 11:
        expected = "0"
    elif remainder == 10:
        expected = "K"
    else:
        expected = str(remainder)
    return expected == dv


def format_rut(rut):
    """Format a RUT as XX.XXX.XXX-X. Returns original if invalid."""
    number, dv = _clean_rut(rut)
    if number is None:
        return rut
    parts = []
    n = number
    while n:
        parts.insert(0, n[-3:])
        n = n[:-3]
    return ".".join(parts) + "-" + dv


def _is_chile(partner):
    country = partner.country_id
    return not country or country.code == "CL"


class ResPartner(models.Model):
    _inherit = "res.partner"

    @api.constrains("vat", "country_id")
    def _check_rut(self):
        for partner in self:
            if not partner.vat or not _is_chile(partner):
                continue
            if not validate_rut(partner.vat):
                raise ValidationError(
                    self.env._("The RUT '%s' is not valid.", partner.vat)
                )

    def _auto_format_enabled(self):
        return (
            self.env["ir.config_parameter"]
            .sudo()
            .get_param("l10n_cl_rut.auto_format", "True")
            == "True"
        )

    @api.model_create_multi
    def create(self, vals_list):
        if self._auto_format_enabled():
            for vals in vals_list:
                if vals.get("vat"):
                    vals["vat"] = format_rut(vals["vat"])
        return super().create(vals_list)

    def write(self, vals):
        if "vat" in vals and vals.get("vat") and self._auto_format_enabled():
            vals = dict(vals, vat=format_rut(vals["vat"]))
        return super().write(vals)
