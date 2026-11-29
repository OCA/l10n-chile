from odoo.tests.common import TransactionCase

from ..models.res_partner import format_rut, validate_rut


class TestRut(TransactionCase):
    def test_validate_valid(self):
        self.assertTrue(validate_rut("12.345.678-5"))
        self.assertTrue(validate_rut("12345678-5"))
        self.assertTrue(validate_rut("123456785"))  # sin guion
        self.assertTrue(validate_rut("1.000.005-K"))
        self.assertTrue(validate_rut("1000005-K"))

    def test_validate_invalid(self):
        self.assertFalse(validate_rut("12.345.678-0"))
        self.assertFalse(validate_rut("12345678-0"))
        self.assertFalse(validate_rut(""))
        self.assertFalse(validate_rut("abc"))
        self.assertFalse(validate_rut("123"))

    def test_format(self):
        self.assertEqual(format_rut("12345678-5"), "12.345.678-5")
        self.assertEqual(format_rut("1000005-K"), "1.000.005-K")

    def test_partner_constraint(self):
        chile = self.env.ref("base.cl")
        # valid
        p = self.env["res.partner"].create(
            {"name": "Test", "country_id": chile.id, "vat": "12345678-5"}
        )
        self.assertTrue(p.vat)
        # invalid
        from odoo.exceptions import ValidationError

        with self.assertRaises(ValidationError):
            self.env["res.partner"].create(
                {"name": "Bad", "country_id": chile.id, "vat": "12345678-0"}
            )
