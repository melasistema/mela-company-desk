import pytest

from mela_company_desk.agent.language import detect


@pytest.mark.parametrize(("text", "language"), [
    ("Quanto abbiamo speso con Rossi?", "it"),
    ("Quanti dipendenti abbiamo in azienda?", "it"),
    ("Ultima fattura Rossi", "it"),
    ("Latest invoice from Acme?", "en"),
    ("List all our suppliers.", "en"),
    ('Il contratto dice: "the supplier shall pay all of the costs and the fees".', "it"),
    ("Fornitori: IT, EUR, VAT e altri clienti", "it"),
    ("Acme 2026?", None), ("", None),
    ("Was war die letzte Rechnung von Beta?", None),
    ("Quel est le total de la facture de Rossi pour cette année?", None),
    ("¿Cuánto hemos gastado con Rossi en los últimos 3 meses?", None),
])
def test_detect(text, language):
    assert detect(text) == language
