"""What two records are compared by."""

import pytest

from mela_company_desk.identity.normalize import document_number, iban, name, tax_id, vat_id


@pytest.mark.parametrize(("a", "b", "fits"), [
    ("IT00000010009", "it 000.0001.0009", True),
    ("IT00000010009", "00000010009", True),
    ("IT00000010009", "DE00000010009", False),
    ("IT00000010009", "IT00000020008", False),
    ("ATU12345678", "U12345678", True),
    ("EL123456789", "GR123456789", True),
])
def test_vat_ids(a, b, fits):
    assert vat_id(a).fits(vat_id(b)) is vat_id(b).fits(vat_id(a)) is fits


@pytest.mark.parametrize("text", [
    None, "", " ", "-", "00000000000", "IT00000000000", "99999999999", "IT99999999999", "n/a",
    "PRIVATO", "123"])
def test_placeholders_are_no_number(text):
    assert vat_id(text) is None
    assert tax_id(text) is None


def test_the_letters_of_a_personal_tax_code_are_no_country():
    a, b = tax_id("TST DMO 00A01 X000Y"), tax_id("DMO00A01X000Y")
    assert a.country == "" and not a.fits(b)
    assert tax_id("IT00000010009").fits(tax_id("00000010009"))


def test_ibans():
    assert iban("it00 x000 0000 0000 0000 0000 001") == "IT00X0000000000000000000001"
    assert iban("IT00") is iban("0" * 27) is iban(None) is None


@pytest.mark.parametrize(("written", "plain"), [
    ("Test Supply S.r.l.", "test supply"),
    ("TEST SUPPLY SRL", "test supply"),
    ("Test-Supply, S. r. l.", "test supply"),
    ("Test Supply S.p.A. unipersonale", "test supply"),
    ("Tèst & Söhne GmbH & Co. KG", "test sohne"),
    ("Test Sp. z o.o.", "test"),
    ("Spa Test S.p.A.", "spa test"),  # only at the end
    ("SPA", "spa"),                   # and never all of it
    ("Test X Y", "test x y"),
    (" . ", None), (None, None),
])
def test_names(written, plain):
    assert name(written) == plain


@pytest.mark.parametrize(("a", "b", "same"), [
    ("FV26-00012", "FV 26/12", True),
    ("0012", "12", True),
    ("12/a", "12 A", True),
    ("12/1", "121", False),
    ("1/12", "11/2", False),
    ("FT-2026-0001", "FT-2025-0001", False),
    ("000", "0", True),
])
def test_document_numbers(a, b, same):
    assert (document_number(a) == document_number(b)) is same


def test_no_number():
    assert document_number(" - ") == document_number(None) == ()
