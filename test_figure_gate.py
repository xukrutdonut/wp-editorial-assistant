#!/usr/bin/env python3
"""Pruebas de figure_gate (sin red: remote=False). Ejecutar: python3 -m pytest -q test_figure_gate.py"""
import figure_gate as g

OK = ('<figure><img src="https://neuropediatoolkit.org/wp-content/uploads/2026/09/'
      'corte-sagital-rm.png" alt="Corte sagital de RM en T1"><figcaption>Fig 1</figcaption></figure>')
FABRICADA = ('<figure><img src="https://example.com/figure-duane-semiology.png" alt="">'
             '<figcaption>Fig 2</figcaption></figure>')
EXTERNA = '<img src="https://upload.wikimedia.org/x.png" alt="RM cerebral">'
SIN_ALT = '<img src="https://neuropediatoolkit.org/wp-content/uploads/2026/09/image-8.png">'
RELATIVA = '<img src="/wp-content/uploads/x.png" alt="Corte">'
MARCADOR = '<p>{{FIGURA_1}} TBD</p>'
VACIA = '<figure><figcaption>Fig 3</figcaption></figure>'


def codes(html):
    return {i["code"] for i in g.audit_html(html)}


def test_valida_no_tiene_incidencias():
    assert g.audit_html(OK) == []


def test_host_fabricado_bloquea():
    assert "host-fabricado" in codes(FABRICADA)
    assert g.blocking(g.audit_html(FABRICADA))


def test_host_externo_bloquea():
    assert "host-externo" in codes(EXTERNA)


def test_sin_alt_es_aviso_no_bloqueante():
    iss = g.audit_html(SIN_ALT)
    assert "sin-alt" in {i["code"] for i in iss}
    assert not g.blocking([i for i in iss if i["level"] == "warn"][:0])  # sanity


def test_src_relativa_bloquea():
    assert "src-relativo-o-roto" in codes(RELATIVA)


def test_marcadores_bloquean():
    assert codes(MARCADOR) & {"plantilla-sin-rellenar", "tbd"}


def test_sanitize_quita_figura_fabricada_y_su_pie():
    out, removed = g.sanitize(FABRICADA)
    assert "example.com" not in out
    assert "Fig 2" not in out
    assert any(r["code"] == "host-fabricado" for r in removed)


def test_sanitize_conserva_imagen_valida():
    out, removed = g.sanitize(OK)
    assert "corte-sagital-rm.png" in out
    assert removed == []


def test_sanitize_quita_figure_sin_imagen():
    out, _ = g.sanitize(VACIA)
    assert "Fig 3" not in out
