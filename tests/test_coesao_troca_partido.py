"""Coesão partidária deve resolver o partido do parlamentar POR DATA da votação.

Cenário baseado num caso real de Cascavel: um vereador filiado ao PDT até
2020-04-09 e ao PL a partir de 2020-04-13. Votos anteriores à troca têm de ser
avaliados contra a maioria do PDT; posteriores, contra a do PL. Votos numa data
sem filiação vigente (a janela 2020-04-10..2020-04-12) são dado ausente e não
entram no cálculo.
"""

from __future__ import annotations

import datetime
from decimal import Decimal

from sqlalchemy import select

from db.indicators import IdxCoesaoPartidaria, calcular_coesao
from db.models import (
    CamaraMunicipal,
    FiliacaoPartidaria,
    Legislatura,
    Municipio,
    Parlamentar,
    Partido,
    SessaoPlenaria,
    Votacao,
    VotoNominal,
)


def _votacao(session, camara, legislatura, sapl_id, quando: datetime.datetime) -> Votacao:
    # A coesão agora é por legislatura, resolvida pela legislatura da sessão.
    sessao = SessaoPlenaria(
        camara_id=camara.id,
        legislatura_id=legislatura.id,
        sapl_id_origem=sapl_id,
        data=quando.date(),
    )
    session.add(sessao)
    session.flush()
    votacao = Votacao(sessao_id=sessao.id, sapl_id_origem=sapl_id, data_hora=quando)
    session.add(votacao)
    session.flush()
    return votacao


def test_coesao_resolve_partido_por_data_da_votacao(db_session):
    session = db_session

    municipio = Municipio(codigo_ibge="9999991", nome="Testópolis", uf="PR")
    session.add(municipio)
    session.flush()
    camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara Teste")
    session.add(camara)
    session.flush()

    legislatura = Legislatura(
        camara_id=camara.id, sapl_id_origem=1, numero=1,
        data_inicio=datetime.date(2017, 1, 1), data_fim=datetime.date(2020, 12, 31),
    )
    session.add(legislatura)
    session.flush()

    pdt = Partido(sigla="PDT-TEST", nome_completo="Trabalhista Teste")
    pl = Partido(sigla="PL-TEST", nome_completo="Liberal Teste")
    session.add_all([pdt, pl])
    session.flush()

    # A = o vereador que troca de partido (PDT -> PL em abril/2020).
    # B, E = PDT fiéis; C, D = PL — presentes só para formar maioria (>= 2 votos)
    # em cada partido, já que MIN_MEMBROS_PARTIDO = 2.
    a = Parlamentar(camara_id=camara.id, sapl_id_origem=1, nome_completo="Vereador Trocador")
    b = Parlamentar(camara_id=camara.id, sapl_id_origem=2, nome_completo="Vereador PDT Fiel")
    c = Parlamentar(camara_id=camara.id, sapl_id_origem=3, nome_completo="Vereador PL Um")
    d = Parlamentar(camara_id=camara.id, sapl_id_origem=4, nome_completo="Vereador PL Dois")
    e = Parlamentar(camara_id=camara.id, sapl_id_origem=5, nome_completo="Vereador PDT Dois")
    session.add_all([a, b, c, d, e])
    session.flush()

    session.add_all(
        [
            # A: PDT até 2020-04-09, depois PL a partir de 2020-04-13 (janela vazia
            # entre as duas — 10 a 12 de abril — de propósito).
            FiliacaoPartidaria(
                parlamentar_id=a.id, partido_id=pdt.id, sapl_id_origem=101,
                data=datetime.date(2012, 1, 1), data_desfiliacao=datetime.date(2020, 4, 9),
            ),
            FiliacaoPartidaria(
                parlamentar_id=a.id, partido_id=pl.id, sapl_id_origem=102,
                data=datetime.date(2020, 4, 13), data_desfiliacao=None,
            ),
            FiliacaoPartidaria(
                parlamentar_id=b.id, partido_id=pdt.id, sapl_id_origem=103,
                data=datetime.date(2012, 1, 1), data_desfiliacao=None,
            ),
            FiliacaoPartidaria(
                parlamentar_id=c.id, partido_id=pl.id, sapl_id_origem=104,
                data=datetime.date(2012, 1, 1), data_desfiliacao=None,
            ),
            FiliacaoPartidaria(
                parlamentar_id=d.id, partido_id=pl.id, sapl_id_origem=105,
                data=datetime.date(2012, 1, 1), data_desfiliacao=None,
            ),
            FiliacaoPartidaria(
                parlamentar_id=e.id, partido_id=pdt.id, sapl_id_origem=106,
                data=datetime.date(2012, 1, 1), data_desfiliacao=None,
            ),
        ]
    )
    session.flush()

    # data_hora é coluna naive por design (espelha o timestamp do SAPL).
    # V1 (2020-03-01): A ainda é PDT. PDT vota "Sim" (A, B). A alinhado.
    v1 = _votacao(session, camara, legislatura, 1, datetime.datetime(2020, 3, 1, 10))  # noqa: DTZ001
    # V2 (2020-05-01): A já é PL. Maioria PL é "Sim" (C, D); A vota "Não" -> desalinhado.
    v2 = _votacao(session, camara, legislatura, 2, datetime.datetime(2020, 5, 1, 10))  # noqa: DTZ001
    # V3 (2020-04-11): A está na JANELA sem filiação -> voto ausente do cálculo.
    # Há maioria PDT (B, E = "Sim"); se o código atribuísse a A o "último partido",
    # A entraria como PDT e o voto contaria — o que NÃO deve acontecer.
    v3 = _votacao(session, camara, legislatura, 3, datetime.datetime(2020, 4, 11, 10))  # noqa: DTZ001

    session.add_all(
        [
            VotoNominal(votacao_id=v1.id, parlamentar_id=a.id, voto="Sim"),
            VotoNominal(votacao_id=v1.id, parlamentar_id=b.id, voto="Sim"),
            VotoNominal(votacao_id=v2.id, parlamentar_id=a.id, voto="Não"),
            VotoNominal(votacao_id=v2.id, parlamentar_id=c.id, voto="Sim"),
            VotoNominal(votacao_id=v2.id, parlamentar_id=d.id, voto="Sim"),
            VotoNominal(votacao_id=v3.id, parlamentar_id=a.id, voto="Sim"),
            VotoNominal(votacao_id=v3.id, parlamentar_id=b.id, voto="Sim"),
            VotoNominal(votacao_id=v3.id, parlamentar_id=e.id, voto="Sim"),
        ]
    )
    session.flush()

    calcular_coesao(session, camara.id, legislatura.id)

    linha_a = session.scalar(
        select(IdxCoesaoPartidaria).where(
            IdxCoesaoPartidaria.parlamentar_id == a.id,
            IdxCoesaoPartidaria.legislatura_id == legislatura.id,
        )
    )
    assert linha_a is not None
    # A: considerado em V1 (PDT, alinhado) e V2 (PL, desalinhado). V3 é ausente.
    assert linha_a.total_votos_considerados == 2
    assert linha_a.votos_alinhados == 1
    assert linha_a.pct_coesao == Decimal("50.00")
    # Votou por dois partidos no período -> partido de referência ambíguo (NULL).
    assert linha_a.partido_id is None
    assert linha_a.observacao is not None

    # Sanidade: B (sempre PDT) alinhado com a maioria PDT em V1 e V3 -> 100%.
    linha_b = session.scalar(
        select(IdxCoesaoPartidaria).where(
            IdxCoesaoPartidaria.parlamentar_id == b.id,
            IdxCoesaoPartidaria.legislatura_id == legislatura.id,
        )
    )
    assert linha_b is not None
    assert linha_b.total_votos_considerados == 2
    assert linha_b.votos_alinhados == 2
    assert linha_b.pct_coesao == Decimal("100.00")
    assert linha_b.partido_id == pdt.id


def test_coesao_ignora_voto_sem_filiacao_vigente(db_session):
    """Sem NENHUMA filiação cobrindo a data do voto, o parlamentar não é avaliado."""
    session = db_session

    municipio = Municipio(codigo_ibge="9999992", nome="Testburgo", uf="PR")
    session.add(municipio)
    session.flush()
    camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara Teste 2")
    session.add(camara)
    session.flush()

    legislatura = Legislatura(
        camara_id=camara.id, sapl_id_origem=1, numero=1,
        data_inicio=datetime.date(2017, 1, 1), data_fim=datetime.date(2020, 12, 31),
    )
    session.add(legislatura)
    session.flush()

    partido = Partido(sigla="XPTO-TEST", nome_completo="Partido Teste")
    session.add(partido)
    session.flush()

    p1 = Parlamentar(camara_id=camara.id, sapl_id_origem=1, nome_completo="Sem Filiacao")
    p2 = Parlamentar(camara_id=camara.id, sapl_id_origem=2, nome_completo="Com Filiacao")
    session.add_all([p1, p2])
    session.flush()

    # Só p2 tem filiação; p1 votará numa data que nenhuma filiação cobre.
    session.add(
        FiliacaoPartidaria(
            parlamentar_id=p2.id, partido_id=partido.id, sapl_id_origem=201,
            data=datetime.date(2020, 1, 1), data_desfiliacao=None,
        )
    )
    session.flush()

    # antes da filiação; data_hora naive por design (espelha o SAPL).
    v1 = _votacao(session, camara, legislatura, 1, datetime.datetime(2019, 1, 1, 10))  # noqa: DTZ001
    session.add_all(
        [
            VotoNominal(votacao_id=v1.id, parlamentar_id=p1.id, voto="Sim"),
            VotoNominal(votacao_id=v1.id, parlamentar_id=p2.id, voto="Sim"),
        ]
    )
    session.flush()

    calcular_coesao(session, camara.id, legislatura.id)

    # p1 nunca teve filiação -> nenhuma linha. p2 votou antes de se filiar (2019 <
    # 2020) -> também sem partido resolvido -> nenhuma linha. Indicador vazio.
    linhas = session.scalars(
        select(IdxCoesaoPartidaria).where(IdxCoesaoPartidaria.camara_id == camara.id)
    ).all()
    assert linhas == []
