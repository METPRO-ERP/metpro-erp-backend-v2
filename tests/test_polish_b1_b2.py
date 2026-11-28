"""Polish programme, backend batch: B1 (conduce header client fields wrap) and B2 (dynamic-charge name and category
heading wrap) instead of being cut silently.

Rule per item: a value that fits on one line keeps the exact bytes main produced (SHORT_* hashes below were taken from
main 54def68 BEFORE the change and must equal the branch output); a longer value wraps and prints in full (LONG_* hashes
pinned after a visual read of each render). Existing goldens elsewhere stay untouched.
"""
import hashlib
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_pdf_medidas_m2 import build, normalized, text, ITEMS, NO_CHARGES  # noqa: F401,E402
from test_payment_due import ptext  # noqa: E402
from pdf import builder_conduce  # noqa: E402

PROD = ("PDF_DESC_WRAP_ENABLED", "PDF_PROJECT_DESC_ENABLED", "PORTADA_NOTE_ENABLED", "PAYMENT_DUE_ENABLED")


@pytest.fixture(autouse=True)
def _prod_flags(monkeypatch):
    for n in PROD:
        monkeypatch.setenv(n, "true")


LONG_CLIENT = {
    "company_name": "Corporacion Industrial Metalmecanica del Caribe y Servicios Generales de Construccion SRL",
    "contact_name": "Ing. Maria del Carmen Fernandez de la Rosa Santana, Gerente de Proyectos",
    "address": "Autopista Duarte Km 12 1/2, Parque Industrial Zona Franca, Nave 7, Santiago de los Caballeros, Republica Dominicana",
    "email": "", "phone": "",
}
SHORT_CLIENT = {"company_name": "Cliente SRL", "contact_name": "Juan Perez", "address": "Calle 1, Santiago", "email": "", "phone": ""}
CITEMS = [{"product_name": "Viga IPE 200 x 6 m", "quantity": 10, "category": "ESTRUCTURA"},
          {"product_name": "Pintura anticorrosiva", "quantity": 100.5, "category": "ACABADOS"}]


def conduce(client):
    out = builder_conduce.create_conduce_pdf("C-10002", "2026-11-03", dict(client), "Torre Norte", "", [dict(i) for i in CITEMS],
                                             signer_name="Fabian")
    return out.getvalue()


def dyn(name, pct=2):
    return {**NO_CHARGES, "dynamic_charges": [{"id": "x", "name": name, "enabled": True, "percentage": pct}]}


MID_CAT = "Estructura metalica principal, columnas, vigas, riostras y accesorios de fijacion para nave industrial"          # >80, fits
LONG_CAT = ("Estructura metalica principal, columnas, vigas, riostras, accesorios de fijacion, anclajes, placas base, "
            "pernos de alta resistencia y elementos de arriostramiento para nave industrial de dos niveles")             # wraps
CASES = {
    "SHORT_conduce": lambda: conduce(SHORT_CLIENT),
    "LONG_conduce": lambda: conduce(LONG_CLIENT),
    "SHORT_dyn": lambda: build(doc_type="FACTURA", doc_id="F-9999", charges=dyn("Flete"), items_after_discount=1050.0),
    "MID_dyn": lambda: build(doc_type="FACTURA", doc_id="F-9999", charges=dyn("Transporte especial de carga"), items_after_discount=1050.0),
    "LONG_dyn": lambda: build(doc_type="FACTURA", doc_id="F-9999",
                              charges=dyn("Gastos de movilizacion y desmovilizacion de equipos pesados a obra"), items_after_discount=1050.0),
    "SHORT_cat": lambda: build(doc_type="FACTURA", doc_id="F-9999"),
    "MID_cat": lambda: build(doc_type="FACTURA", doc_id="F-9999", items=[dict(ITEMS[0], category=MID_CAT), dict(ITEMS[1])]),
    "LONG_cat": lambda: build(doc_type="FACTURA", doc_id="F-9999", items=[dict(ITEMS[0], category=LONG_CAT), dict(ITEMS[1])]),
}
# sha256 of the normalized bytes. SHORT_* equal main 54def68's output; the others are pinned after a visual read.
GOLDEN = {
    # hashes taken with the four production flags on (as the autouse fixture sets them); SHORT equal main 54def68 output
    "SHORT_conduce": "3f7864445a14b01cf33152fd9e655827d373505ad483adce54bd4ad11ff16dad",
    "SHORT_dyn": "64288c7bb6c981c1d3afe5bdecdc8bc8e3ea696db0f808837463febd5203d647",
    "SHORT_cat": "7b069bfa885b4e5dd575a4178844a811cbd156fd19848132facadf5ae07ee392",
    # long/mid hashes pinned after visual read
    "LONG_conduce": "f34fc139e41e1b9d7f7afbe26c1f9621ebe29083be81c3cc29a1d5b0221551f9",
    "MID_dyn": "d123521682e68e25d82065b121a7809397c5472e2587b02ecfc24147cd83837d",
    "LONG_dyn": "075ff394273ea0f28a51775d3d86beffe5bf8e82244222a0ef3399e910621db8",
    "MID_cat": "580808c273c7d1c3979b388cc368b94e754f77967fe02ef6742880e87072980f",
    "LONG_cat": "d039abec28ddd104b1531f472b24df55f18def2a10652000acdd3545c6908c00",
}


def _h(name):
    return hashlib.sha256(normalized(CASES[name]())).hexdigest()


if __name__ == "__main__":  # print the hashes (used to read them on main and on the branch)
    for _f in PROD:
        os.environ[_f] = "true"  # same flags as the autouse fixture
    for n in CASES:
        print(n, _h(n))


@pytest.mark.parametrize("name", list(CASES))
def test_pinned(name):
    assert _h(name) == GOLDEN[name], _h(name)


def test_b1_conduce_client_values_print_in_full():
    t = ptext(conduce(LONG_CLIENT))
    for tail in ("Servicios Generales de Construccion SRL", "Gerente de Proyectos", "Republica Dominicana"):
        assert tail in t, tail


def test_b1_conduce_items_start_below_the_wrapped_header():
    t = ptext(conduce(LONG_CLIENT))
    assert t.index("Republica Dominicana") < t.index("Items Entregados")


def test_b1_short_conduce_header_unchanged_path():
    # a short client keeps the single-line cells: the whole value is on one text run
    assert "Cliente SRL" in ptext(conduce(SHORT_CLIENT))


def test_b2_long_dynamic_charge_name_prints_in_full_with_its_percentage():
    t = ptext(build(doc_type="FACTURA", doc_id="F-9999",
                    charges=dyn("Gastos de movilizacion y desmovilizacion de equipos pesados a obra"), items_after_discount=1050.0))
    assert "equipos pesados a obra" in t and "2.0%" in t


def test_b2_mid_dynamic_charge_name_no_longer_cut_at_22():
    t = ptext(build(doc_type="FACTURA", doc_id="F-9999", charges=dyn("Transporte especial de carga"), items_after_discount=1050.0))
    assert "Transporte especial de carga" in t


def test_b2_long_category_heading_prints_in_full():
    t = ptext(build(doc_type="FACTURA", doc_id="F-9999", items=[dict(ITEMS[0], category=LONG_CAT), dict(ITEMS[1])]))
    assert "dos niveles" in t and "anclajes" in t


def test_b2_mid_category_heading_no_longer_cut_at_80():
    t = ptext(build(doc_type="FACTURA", doc_id="F-9999", items=[dict(ITEMS[0], category=MID_CAT), dict(ITEMS[1])]))
    assert "nave industrial" in t


def test_b2_wrapped_charge_keeps_amount_and_following_rows():
    t = ptext(build(doc_type="FACTURA", doc_id="F-9999",
                    charges=dyn("Gastos de movilizacion y desmovilizacion de equipos pesados a obra"), items_after_discount=1050.0))
    assert "$21.00" in t  # 2% of 1,050.00, right of the first line
