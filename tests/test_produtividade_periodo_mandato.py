"""Produtividade/presença por legislatura (não mais um valor vitalício).

Cenário baseado em bug real detectado em Cascavel: a câmara tem sessões desde
2013 (várias legislaturas), mas o cálculo antigo dividia as presenças de CADA
parlamentar pelo total de sessões de toda a história da câmara. Um vereador
recém-eleito, com 100% de presença nas sessões do próprio mandato, aparecia
com uma fração de 1%. Caso real: "Antonio Marcos" (legislatura 2025-2028) subiu
de ~7% para ~57%. Agora o indicador é materializado por legislatura.
"""

from __future__ import annotations

import datetime
from decimal import Decimal

from sqlalchemy import select

from db.indicators import IdxProdutividadeParlamentar, calcular_produtividade
from db.models import (
    Autoria,
    CamaraMunicipal,
    Legislatura,
    Mandato,
    MateriaLegislativa,
    Municipio,
    Parlamentar,
    Presenca,
    SessaoPlenaria,
)


def _sessao(session, camara, legislatura, sapl_id, data: datetime.date) -> SessaoPlenaria:
    s = SessaoPlenaria(
        camara_id=camara.id,
        legislatura_id=legislatura.id,
        sapl_id_origem=sapl_id,
        data=data,
    )
    session.add(s)
    session.flush()
    return s


def _linha(session, parlamentar_id, legislatura_id):
    return session.scalar(
        select(IdxProdutividadeParlamentar).where(
            IdxProdutividadeParlamentar.parlamentar_id == parlamentar_id,
            IdxProdutividadeParlamentar.legislatura_id == legislatura_id,
        )
    )


def test_produtividade_escopa_presenca_por_legislatura(db_session):
    session = db_session

    municipio = Municipio(codigo_ibge="9999993", nome="Antigópolis", uf="PR")
    session.add(municipio)
    session.flush()
    camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara Antiga")
    session.add(camara)
    session.flush()

    # Duas legislaturas: uma histórica (2013-2016) e a atual (2025-2028) — imita
    # os 13 anos de sessões pré-existentes que causavam o denominador inflado.
    leg_antiga = Legislatura(
        camara_id=camara.id, sapl_id_origem=15, numero=15,
        data_inicio=datetime.date(2013, 1, 1), data_fim=datetime.date(2016, 12, 31),
    )
    leg_atual = Legislatura(
        camara_id=camara.id, sapl_id_origem=18, numero=18,
        data_inicio=datetime.date(2025, 1, 1), data_fim=datetime.date(2028, 12, 31),
    )
    session.add_all([leg_antiga, leg_atual])
    session.flush()

    novato = Parlamentar(camara_id=camara.id, sapl_id_origem=1, nome_completo="Vereador Novato")
    veterano = Parlamentar(camara_id=camara.id, sapl_id_origem=2, nome_completo="Vereador Veterano")
    session.add_all([novato, veterano])
    session.flush()

    # Novato só tem mandato na legislatura atual; veterano só na antiga.
    session.add_all(
        [
            Mandato(parlamentar_id=novato.id, legislatura_id=leg_atual.id, condicao="titular"),
            Mandato(parlamentar_id=veterano.id, legislatura_id=leg_antiga.id, condicao="titular"),
        ]
    )
    session.flush()

    sessoes_antigas = [
        _sessao(session, camara, leg_antiga, 100 + i, datetime.date(2013, 3, i + 1))
        for i in range(3)
    ]
    sessoes_atuais = [
        _sessao(session, camara, leg_atual, 200 + i, datetime.date(2025, 3, i + 1))
        for i in range(3)
    ]

    for s in sessoes_antigas:
        session.add(Presenca(sessao_id=s.id, parlamentar_id=veterano.id, presente=True))
    # Novato presente em 2 das 3 sessões atuais (a 3ª é falta) — exercita faltas.
    for s in sessoes_atuais[:2]:
        session.add(Presenca(sessao_id=s.id, parlamentar_id=novato.id, presente=True))
    # a 3ª sessão precisa existir como "rastreável": registra presença de outro.
    session.add(Presenca(sessao_id=sessoes_atuais[2].id, parlamentar_id=veterano.id, presente=True))
    session.flush()

    calcular_produtividade(session, camara.id, leg_atual)
    calcular_produtividade(session, camara.id, leg_antiga)

    # Novato: só as 3 sessões da legislatura atual entram no denominador (não as
    # 3 antigas, de antes da posse). 2 presenças + 1 falta.
    linha_novato = _linha(session, novato.id, leg_atual.id)
    assert linha_novato is not None
    assert linha_novato.total_sessoes_no_periodo == 3
    assert linha_novato.total_presencas == 2
    assert linha_novato.total_faltas == 1
    assert linha_novato.pct_presenca == Decimal("66.67")
    # compat: nomes antigos espelham os novos.
    assert linha_novato.sessoes_rastreadas == 3
    assert linha_novato.sessoes_presente == 2
    # Novato não tem linha na legislatura antiga (não teve mandato lá).
    assert _linha(session, novato.id, leg_antiga.id) is None

    # Veterano: 3/3 na legislatura antiga (sua época).
    linha_veterano = _linha(session, veterano.id, leg_antiga.id)
    assert linha_veterano.total_sessoes_no_periodo == 3
    assert linha_veterano.total_presencas == 3
    assert linha_veterano.total_faltas == 0
    assert linha_veterano.pct_presenca == 100


def test_produtividade_usa_data_do_mandato_quando_mais_precisa_que_legislatura(db_session):
    """Suplente que só assumiu parte da legislatura não é penalizado pelo resto dela."""
    session = db_session

    municipio = Municipio(codigo_ibge="9999994", nome="Suplenteburgo", uf="PR")
    session.add(municipio)
    session.flush()
    camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara Suplente")
    session.add(camara)
    session.flush()

    legislatura = Legislatura(
        camara_id=camara.id, sapl_id_origem=1, numero=1,
        data_inicio=datetime.date(2021, 1, 1), data_fim=datetime.date(2024, 12, 31),
    )
    session.add(legislatura)
    session.flush()

    suplente = Parlamentar(camara_id=camara.id, sapl_id_origem=1, nome_completo="Vereador Suplente")
    sentinela = Parlamentar(camara_id=camara.id, sapl_id_origem=99, nome_completo="Sentinela")
    session.add_all([suplente, sentinela])
    session.flush()

    # Suplente só assumiu de jul/2023 a dez/2023 — bem mais estreito que a
    # legislatura inteira (2021-2024). data_inicio_mandato/data_fim_mandato
    # devem prevalecer sobre o período da legislatura.
    session.add(
        Mandato(
            parlamentar_id=suplente.id,
            legislatura_id=legislatura.id,
            condicao="suplente",
            data_inicio_mandato=datetime.date(2023, 7, 1),
            data_fim_mandato=datetime.date(2023, 12, 31),
        )
    )
    session.flush()

    fora = _sessao(session, camara, legislatura, 1, datetime.date(2022, 1, 10))
    dentro = _sessao(session, camara, legislatura, 2, datetime.date(2023, 8, 10))
    session.add_all(
        [
            Presenca(sessao_id=fora.id, parlamentar_id=sentinela.id, presente=True),
            Presenca(sessao_id=dentro.id, parlamentar_id=sentinela.id, presente=True),
            Presenca(sessao_id=dentro.id, parlamentar_id=suplente.id, presente=True),
        ]
    )
    session.flush()

    calcular_produtividade(session, camara.id, legislatura)

    linha = _linha(session, suplente.id, legislatura.id)
    # Só a sessão de ago/2023 (dentro do período efetivo do mandato) conta —
    # a de jan/2022 fica de fora mesmo pertencendo à mesma legislatura.
    assert linha.total_sessoes_no_periodo == 1
    assert linha.total_presencas == 1
    assert linha.total_faltas == 0
    assert linha.pct_presenca == 100


def test_produtividade_conta_autor_e_coautor_dentro_da_legislatura(db_session):
    """Autorias contadas por tipo (autor/coautor) e só de matérias da legislatura."""
    session = db_session

    municipio = Municipio(codigo_ibge="9999995", nome="Autoria City", uf="PR")
    session.add(municipio)
    session.flush()
    camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara Autoria")
    session.add(camara)
    session.flush()

    legislatura = Legislatura(
        camara_id=camara.id, sapl_id_origem=1, numero=1,
        data_inicio=datetime.date(2021, 1, 1), data_fim=datetime.date(2024, 12, 31),
    )
    session.add(legislatura)
    session.flush()

    parlamentar = Parlamentar(camara_id=camara.id, sapl_id_origem=1, nome_completo="Autor Ativo")
    session.add(parlamentar)
    session.flush()
    session.add(
        Mandato(parlamentar_id=parlamentar.id, legislatura_id=legislatura.id, condicao="titular")
    )
    session.flush()

    # 3 matérias na legislatura (2 como autor principal, 1 como coautor) e 1
    # matéria FORA do período (2019), que não deve contar.
    def materia(sapl_id, data):
        m = MateriaLegislativa(
            camara_id=camara.id, sapl_id_origem=sapl_id, tipo="Projeto de Lei",
            data_apresentacao=data,
        )
        session.add(m)
        session.flush()
        return m

    m1 = materia(1, datetime.date(2022, 3, 1))
    m2 = materia(2, datetime.date(2023, 6, 1))
    m3 = materia(3, datetime.date(2022, 9, 1))
    m_fora = materia(4, datetime.date(2019, 1, 1))
    session.add_all(
        [
            Autoria(materia_id=m1.id, parlamentar_id=parlamentar.id, sapl_id_origem=1, tipo_participacao="autor"),
            Autoria(materia_id=m2.id, parlamentar_id=parlamentar.id, sapl_id_origem=2, tipo_participacao="autor"),
            Autoria(materia_id=m3.id, parlamentar_id=parlamentar.id, sapl_id_origem=3, tipo_participacao="coautor"),
            Autoria(materia_id=m_fora.id, parlamentar_id=parlamentar.id, sapl_id_origem=4, tipo_participacao="autor"),
        ]
    )
    session.flush()

    calcular_produtividade(session, camara.id, legislatura)

    linha = _linha(session, parlamentar.id, legislatura.id)
    assert linha is not None
    assert linha.total_materias_autor_principal == 2  # m1, m2 (m_fora excluída)
    assert linha.total_materias_coautor == 1  # m3
    assert linha.total_materias == 3
    assert linha.materias_por_tipo == {"Projeto de Lei": 3}
