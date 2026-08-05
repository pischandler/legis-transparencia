"""Alerta de teto constitucional de vereadores (art. 29, IV, CF / EC 58/2009).

Cobre a tabela de faixas (`teto_vereadores`) e o cálculo/materialização do
alerta (`calcular_alerta_teto`): conta titulares em exercício na legislatura e
compara com o máximo legal para a população do município.
"""

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import select

from db.indicators import (
    ALERTA_TETO_VEREADORES,
    AlertaTetoConstitucional,
    calcular_alerta_teto,
)
from db.models import (
    CamaraMunicipal,
    Legislatura,
    Mandato,
    Municipio,
    Parlamentar,
)
from db.regras_constitucionais import teto_vereadores


@pytest.mark.parametrize(
    ("populacao", "esperado"),
    [
        (0, 9),
        (15_000, 9),  # limite superior da 1ª faixa é inclusivo
        (15_001, 11),  # logo acima → próxima faixa
        (368_195, 23),  # Cascavel (faixa > 300k e <= 450k)
        (450_000, 23),
        (450_001, 25),
        (12_000_000, 55),  # acima de 8mi → última faixa
    ],
)
def test_teto_vereadores_faixas(populacao, esperado):
    assert teto_vereadores(populacao) == esperado


def _cenario(session, populacao, n_titulares, n_suplentes):
    """Cria município + câmara + legislatura atual e mandatos, retorna a câmara
    e a legislatura."""
    municipio = Municipio(
        codigo_ibge="9990001", nome="Tetópolis", uf="PR",
        populacao_estimada=populacao, ano_populacao=2025,
    )
    session.add(municipio)
    session.flush()
    camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara Teto")
    session.add(camara)
    session.flush()
    legislatura = Legislatura(
        camara_id=camara.id, sapl_id_origem=1, numero=1,
        data_inicio=datetime.date(2025, 1, 1), data_fim=datetime.date(2028, 12, 31),
    )
    session.add(legislatura)
    session.flush()

    for i in range(n_titulares + n_suplentes):
        p = Parlamentar(
            camara_id=camara.id, sapl_id_origem=i + 1, nome_completo=f"Vereador {i}"
        )
        session.add(p)
        session.flush()
        session.add(
            Mandato(
                parlamentar_id=p.id,
                legislatura_id=legislatura.id,
                condicao="titular" if i < n_titulares else "suplente",
            )
        )
    session.flush()
    return camara, legislatura


def _alerta(session, camara_id):
    return session.scalar(
        select(AlertaTetoConstitucional).where(
            AlertaTetoConstitucional.camara_id == camara_id
        )
    )


def test_alerta_conforme_nao_excede(db_session):
    session = db_session
    # população 100.000 → faixa <=120.000 → teto 17. Exatamente 17 titulares
    # está no limite (não excede). Suplentes não contam.
    camara, legislatura = _cenario(session, populacao=100_000, n_titulares=17, n_suplentes=5)

    n = calcular_alerta_teto(session, camara.id, legislatura)
    assert n == 1

    alerta = _alerta(session, camara.id)
    assert alerta.tipo_alerta == ALERTA_TETO_VEREADORES
    assert alerta.valor_observado == 17  # os 5 suplentes ficam de fora
    assert alerta.valor_limite_legal == 17
    assert alerta.excedente is False
    assert alerta.ano_referencia == 2025


def test_alerta_excede_teto(db_session):
    session = db_session
    # 18 titulares numa faixa de teto 17 → excede.
    camara, legislatura = _cenario(session, populacao=100_000, n_titulares=18, n_suplentes=0)

    calcular_alerta_teto(session, camara.id, legislatura)

    alerta = _alerta(session, camara.id)
    assert alerta.valor_observado == 18
    assert alerta.valor_limite_legal == 17
    assert alerta.excedente is True


def test_alerta_sem_populacao_nao_avalia(db_session):
    session = db_session
    # Sem população conhecida (harvester do IBGE não rodou) → nenhuma linha,
    # dado ausente, não uma câmara "conforme".
    camara, legislatura = _cenario(session, populacao=None, n_titulares=20, n_suplentes=0)

    n = calcular_alerta_teto(session, camara.id, legislatura)
    assert n == 0
    assert _alerta(session, camara.id) is None


def test_alerta_idempotente(db_session):
    session = db_session
    camara, legislatura = _cenario(session, populacao=100_000, n_titulares=18, n_suplentes=0)

    calcular_alerta_teto(session, camara.id, legislatura)
    calcular_alerta_teto(session, camara.id, legislatura)  # re-run

    alertas = session.scalars(
        select(AlertaTetoConstitucional).where(
            AlertaTetoConstitucional.camara_id == camara.id
        )
    ).all()
    assert len(alertas) == 1  # upsert por (camara_id, tipo_alerta), não duplica
