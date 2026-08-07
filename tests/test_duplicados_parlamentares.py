"""Testes da deduplicação de parlamentares (`db/duplicados.py` + CLI).

O foco é o que a mescla **não** pode fazer: alterar o banco sem `--aplicar`,
deixar alguma FK apontando para o cadastro absorvido, ou perder o rastro de
para onde os registros foram. São erros silenciosos — o banco continua íntegro,
os indicadores é que passam a mentir — então cada um tem teste próprio.
"""

from __future__ import annotations

import datetime

import pytest
from sqlalchemy import func, select, update

from db.duplicados import (
    TABELAS_COM_PARLAMENTAR,
    aplicar_merge,
    detectar_duplicados,
    listar_mesclados,
    planejar_merge,
)
from db.indicators import IdxProdutividadeParlamentar
from db.models import (
    Autoria,
    Base,
    CamaraMunicipal,
    FiliacaoPartidaria,
    Legislatura,
    Mandato,
    MateriaLegislativa,
    Municipio,
    Parlamentar,
    Partido,
    Presenca,
    SessaoPlenaria,
    Votacao,
    VotoNominal,
)
from harvester.sapl.sync import _redirecionar_mesclados, _upsert_with_ids

# As 7 tabelas que a tarefa exige que acompanhem a mescla. Algumas só existem
# depois que a fonte correspondente é integrada (TSE), por isso os testes de
# comportamento rodam sobre "as que existem neste schema" e a cobertura da
# lista é garantida estruturalmente (ver TestCoberturaDeTabelas).
TABELAS_OBRIGATORIAS = {
    "votos_nominais",
    "presencas",
    "autorias",
    "mandatos",
    "filiacoes_partidarias",
    "vinculos_parlamentar_tse_pendentes",
    "doacoes_campanha_tse",
}


@pytest.fixture
def cenario(db_session):
    """Uma câmara com um cadastro duplicado ("Nara Vieira", ids A e B).

    O cadastro A concentra o histórico; o B é o cadastro pobre típico de
    duplicata no SAPL. Há também uma presença de B na MESMA sessão de A, para
    exercitar a colisão de chave natural (a linha de B tem de ser descartada,
    não repontada), e um terceiro parlamentar sem homônimo, que a mescla não
    pode tocar.
    """
    s = db_session
    municipio = Municipio(codigo_ibge="9999998", nome="Duplilândia", uf="PR")
    s.add(municipio)
    s.flush()
    camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara Dupla")
    s.add(camara)
    s.flush()

    leg1 = Legislatura(camara_id=camara.id, sapl_id_origem=1, numero=17)
    leg2 = Legislatura(camara_id=camara.id, sapl_id_origem=2, numero=18)
    partido = Partido(sigla="TESTE-DUP")
    s.add_all([leg1, leg2, partido])
    s.flush()

    canonico = Parlamentar(
        camara_id=camara.id, sapl_id_origem=1, nome_completo="Nara Vieira", ativo=True
    )
    duplicado = Parlamentar(
        camara_id=camara.id, sapl_id_origem=44, nome_completo="Nara Vieira", ativo=True
    )
    outro = Parlamentar(
        camara_id=camara.id, sapl_id_origem=7, nome_completo="Otavio Prado", ativo=True
    )
    s.add_all([canonico, duplicado, outro])
    s.flush()

    # mandatos: só o do canônico tem votação apurada
    s.add_all(
        [
            Mandato(
                parlamentar_id=canonico.id,
                legislatura_id=leg1.id,
                partido_id=partido.id,
                votos_recebidos=5000,
            ),
            Mandato(parlamentar_id=duplicado.id, legislatura_id=leg2.id, votos_recebidos=None),
        ]
    )

    s.add_all(
        [
            FiliacaoPartidaria(
                parlamentar_id=canonico.id, partido_id=partido.id, sapl_id_origem=100
            ),
            FiliacaoPartidaria(
                parlamentar_id=duplicado.id, partido_id=partido.id, sapl_id_origem=200
            ),
        ]
    )

    materia = MateriaLegislativa(camara_id=camara.id, sapl_id_origem=10, tipo="PL")
    s.add(materia)
    s.flush()
    s.add_all(
        [
            Autoria(materia_id=materia.id, parlamentar_id=canonico.id, sapl_id_origem=1),
            Autoria(materia_id=materia.id, parlamentar_id=duplicado.id, sapl_id_origem=2),
            Autoria(materia_id=materia.id, parlamentar_id=outro.id, sapl_id_origem=3),
        ]
    )

    sessoes = [
        SessaoPlenaria(
            camara_id=camara.id, sapl_id_origem=i, data=datetime.date(2023, 3, i)
        )
        for i in range(1, 5)
    ]
    s.add_all(sessoes)
    s.flush()
    sessao_a, sessao_b, sessao_c, sessao_d = sessoes
    s.add_all(
        [
            Presenca(sessao_id=sessao_a.id, parlamentar_id=canonico.id, presente=True),
            Presenca(sessao_id=sessao_b.id, parlamentar_id=canonico.id, presente=True),
            Presenca(sessao_id=sessao_c.id, parlamentar_id=canonico.id, presente=True),
            # colide com a presença do canônico na sessão A -> será descartada
            Presenca(sessao_id=sessao_a.id, parlamentar_id=duplicado.id, presente=True),
            # só o duplicado tem esta -> será redirecionada
            Presenca(sessao_id=sessao_d.id, parlamentar_id=duplicado.id, presente=True),
        ]
    )

    votacao_a = Votacao(sessao_id=sessao_a.id, sapl_id_origem=1, materia_id=materia.id)
    votacao_d = Votacao(sessao_id=sessao_d.id, sapl_id_origem=2, materia_id=materia.id)
    s.add_all([votacao_a, votacao_d])
    s.flush()
    s.add_all(
        [
            VotoNominal(votacao_id=votacao_a.id, parlamentar_id=canonico.id, voto="Sim"),
            VotoNominal(votacao_id=votacao_a.id, parlamentar_id=outro.id, voto="Não"),
            VotoNominal(votacao_id=votacao_d.id, parlamentar_id=duplicado.id, voto="Sim"),
        ]
    )

    # Indicadores derivados: existem para os dois cadastros, cada um calculado
    # sobre a sua metade do histórico — exatamente o que a mescla invalida.
    s.add_all(
        [
            IdxProdutividadeParlamentar(
                parlamentar_id=canonico.id, legislatura_id=leg1.id, camara_id=camara.id
            ),
            IdxProdutividadeParlamentar(
                parlamentar_id=duplicado.id, legislatura_id=leg2.id, camara_id=camara.id
            ),
        ]
    )
    s.commit()

    return {
        "session": s,
        "camara": camara,
        "canonico": canonico,
        "duplicado": duplicado,
        "outro": outro,
        "sessao_a": sessao_a,
        "sessao_d": sessao_d,
        "votacao_a": votacao_a,
        "materia": materia,
    }


def _snapshot(session, ids: list[int]) -> dict[str, dict[int, int]]:
    """Contagem de linhas por parlamentar_id, em toda tabela do merge presente."""
    estado: dict[str, dict[int, int]] = {}
    for spec in TABELAS_COM_PARLAMENTAR:
        tabela = Base.metadata.tables.get(spec.tabela)
        if tabela is None:
            continue
        linhas = session.execute(
            select(tabela.c.parlamentar_id, func.count())
            .where(tabela.c.parlamentar_id.in_(ids))
            .group_by(tabela.c.parlamentar_id)
        ).all()
        estado[spec.tabela] = {pid: n for pid, n in linhas}
    return estado


# A cobertura estrutural de FKs (`test_toda_fk_para_parlamentares_esta_na_lista`
# e companhia) vive agora em `tests/regras_negocio/test_cobertura_fk.py`: é
# invariante do schema inteiro, não comportamento deste módulo — precisa falhar
# quando alguém cria uma tabela em QUALQUER lugar do projeto, mesmo sem tocar na
# mesclagem.


class TestDeteccao:
    def test_agrupa_por_nome_e_ignora_nao_duplicados(self, cenario):
        grupos = detectar_duplicados(cenario["session"], cenario["camara"].id)

        assert len(grupos) == 1
        assert grupos[0].nome_completo == "Nara Vieira"
        ids = {m.parlamentar_id for m in grupos[0].membros}
        assert ids == {cenario["canonico"].id, cenario["duplicado"].id}

    def test_sugere_o_cadastro_mais_ativo(self, cenario):
        grupos = detectar_duplicados(cenario["session"], cenario["camara"].id)
        assert grupos[0].sugestao_canonico.parlamentar_id == cenario["canonico"].id

    def test_mandatos_contam_so_os_com_votacao_apurada(self, cenario):
        grupos = detectar_duplicados(cenario["session"], cenario["camara"].id)
        por_id = {m.parlamentar_id: m for m in grupos[0].membros}

        assert por_id[cenario["canonico"].id].mandatos_com_votos == 1
        # o duplicado tem mandato, mas com votos_recebidos NULL
        assert por_id[cenario["duplicado"].id].mandatos_com_votos == 0

    def test_conta_votos_e_presencas_por_id(self, cenario):
        grupos = detectar_duplicados(cenario["session"], cenario["camara"].id)
        por_id = {m.parlamentar_id: m for m in grupos[0].membros}

        assert por_id[cenario["duplicado"].id].votos_nominais == 1
        assert por_id[cenario["duplicado"].id].presencas == 2
        assert por_id[cenario["canonico"].id].presencas == 3
        # 1 mandato apurado + 1 voto + 3 presenças
        assert por_id[cenario["canonico"].id].atividade_total == 5
        assert por_id[cenario["duplicado"].id].atividade_total == 3

    def test_autorias_sao_contadas_mas_ficam_fora_da_atividade(self, cenario):
        """Nos dados reais de Cascavel as autorias costumam apontar para o
        outro id do par; entram no relatório, não na heurística."""
        grupos = detectar_duplicados(cenario["session"], cenario["camara"].id)
        por_id = {m.parlamentar_id: m for m in grupos[0].membros}
        canonico = por_id[cenario["canonico"].id]

        assert canonico.autorias == 1
        assert canonico.atividade_total == 5  # inalterado pela autoria

    def test_deteccao_nao_altera_nada(self, cenario):
        s = cenario["session"]
        ids = [cenario["canonico"].id, cenario["duplicado"].id]
        antes = _snapshot(s, ids)

        detectar_duplicados(s, cenario["camara"].id)

        assert _snapshot(s, ids) == antes


class TestDryRun:
    def test_planejar_nao_altera_o_banco(self, cenario):
        """A invariante central do CLI: sem --aplicar, nada muda."""
        s = cenario["session"]
        ids = [cenario["canonico"].id, cenario["duplicado"].id]
        antes = _snapshot(s, ids)

        planejar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        assert _snapshot(s, ids) == antes
        s.refresh(cenario["duplicado"])
        assert cenario["duplicado"].mesclado_em_parlamentar_id is None
        assert cenario["duplicado"].ativo is True

    def test_plano_preve_redirecionamentos_e_descartes(self, cenario):
        plano = planejar_merge(
            cenario["session"], cenario["canonico"].id, [cenario["duplicado"].id]
        )
        por_tabela = {m.tabela: m for m in plano.mudancas}

        # 2 presenças no duplicado, 1 delas colide com a do canônico
        assert por_tabela["presencas"].redirecionados == 1
        assert por_tabela["presencas"].descartados == 1
        assert por_tabela["presencas"].antes_canonico == 3
        assert por_tabela["presencas"].depois_canonico == 4
        # autorias não têm parlamentar_id na chave natural: nada se perde
        assert por_tabela["autorias"].redirecionados == 1
        assert por_tabela["autorias"].descartados == 0

    def test_plano_separa_indicadores_de_perda_real(self, cenario):
        """Linha de indicador removida é recalculável — não conta como descarte."""
        plano = planejar_merge(
            cenario["session"], cenario["canonico"].id, [cenario["duplicado"].id]
        )
        produtividade = next(
            m for m in plano.mudancas if m.tabela == "idx_produtividade_parlamentar"
        )

        assert produtividade.derivada
        assert produtividade.removidos_recalculaveis == 1
        assert produtividade.descartados == 0
        assert produtividade.redirecionados == 0

    def test_plano_marca_tabelas_ausentes_em_vez_de_quebrar(self, cenario):
        """Fontes ainda não integradas (TSE) não podem impedir a mescla."""
        plano = planejar_merge(
            cenario["session"], cenario["canonico"].id, [cenario["duplicado"].id]
        )
        assert len(plano.mudancas) == len(TABELAS_COM_PARLAMENTAR)
        for mudanca in plano.mudancas:
            if mudanca.ausente:
                assert mudanca.redirecionados == 0


class TestAplicacao:
    def test_redireciona_todas_as_tabelas_presentes(self, cenario):
        s = cenario["session"]
        canonico_id, dup_id = cenario["canonico"].id, cenario["duplicado"].id
        antes = _snapshot(s, [canonico_id, dup_id])

        aplicar_merge(s, canonico_id, [dup_id])

        depois = _snapshot(s, [canonico_id, dup_id])
        for tabela, estado in depois.items():
            assert estado.get(dup_id, 0) == 0, f"{tabela} ainda aponta para o duplicado"

        # e o que sobrou chegou no canônico
        assert depois["autorias"][canonico_id] == antes["autorias"].get(canonico_id, 0) + 1
        assert depois["mandatos"][canonico_id] == 2
        assert depois["filiacoes_partidarias"][canonico_id] == 2
        assert depois["votos_nominais"][canonico_id] == 2
        assert depois["presencas"][canonico_id] == 4  # 3 + 2 - 1 descartada

    def test_indicador_do_duplicado_e_removido_para_recalculo(self, cenario):
        """A linha derivada não pode sobreviver apontando para o absorvido:
        a API continuaria servindo produtividade de um cadastro sem registros."""
        s = cenario["session"]
        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        restantes = list(
            s.scalars(
                select(IdxProdutividadeParlamentar).where(
                    IdxProdutividadeParlamentar.parlamentar_id == cenario["duplicado"].id
                )
            )
        )
        assert restantes == []
        # a do canônico permanece (será atualizada no próximo recálculo)
        assert s.scalar(
            select(func.count())
            .select_from(IdxProdutividadeParlamentar)
            .where(IdxProdutividadeParlamentar.parlamentar_id == cenario["canonico"].id)
        ) == 1

    def test_linha_conflitante_e_descartada_preservando_a_do_canonico(self, cenario):
        """Na colisão, quem sobrevive é o registro do canônico."""
        s = cenario["session"]
        presenca_canonico = s.scalars(
            select(Presenca).where(
                Presenca.sessao_id == cenario["sessao_a"].id,
                Presenca.parlamentar_id == cenario["canonico"].id,
            )
        ).one()
        id_preservado = presenca_canonico.id

        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        restantes = list(
            s.scalars(
                select(Presenca).where(Presenca.sessao_id == cenario["sessao_a"].id)
            )
        )
        assert [p.id for p in restantes] == [id_preservado]

    def test_nao_toca_em_parlamentar_de_fora_do_grupo(self, cenario):
        s = cenario["session"]
        outro_id = cenario["outro"].id
        antes = _snapshot(s, [outro_id])

        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        assert _snapshot(s, [outro_id]) == antes
        s.refresh(cenario["outro"])
        assert cenario["outro"].mesclado_em_parlamentar_id is None

    def test_duplicado_fica_inativo_e_nao_e_apagado(self, cenario):
        s = cenario["session"]
        dup_id = cenario["duplicado"].id

        aplicar_merge(s, cenario["canonico"].id, [dup_id])

        duplicado = s.get(Parlamentar, dup_id)
        assert duplicado is not None, "o cadastro duplicado não pode ser deletado"
        assert duplicado.ativo is False
        assert duplicado.mesclado_em_parlamentar_id == cenario["canonico"].id

    def test_canonico_herda_ativo_do_grupo(self, cenario):
        """Regressão: o canônico não pode sair da mescla inativo se a pessoa está ativa.

        O canônico é escolhido por volume de atuação em plenário, o que favorece
        o cadastro ANTIGO (é nele que estão os votos apurados). O cadastro
        recente — que carrega `ativo=True` e o mandato em curso — costuma ser o
        absorvido. Sem herdar o `ativo`, a mescla apaga um fato verdadeiro e o
        parlamentar some de `GET /parlamentares?ativo=true`. Aconteceu de fato
        em Cascavel com Aldonir Cabral e Alécio Espínola (mandato até 2028).
        """
        s = cenario["session"]
        canonico_id = cenario["canonico"].id
        dup_id = cenario["duplicado"].id
        s.execute(
            update(Parlamentar).where(Parlamentar.id == canonico_id).values(ativo=False)
        )
        s.execute(
            update(Parlamentar).where(Parlamentar.id == dup_id).values(ativo=True)
        )
        s.commit()

        aplicar_merge(s, canonico_id, [dup_id])

        s.expire_all()
        assert s.get(Parlamentar, canonico_id).ativo is True
        assert s.get(Parlamentar, dup_id).ativo is False

    def test_canonico_inativo_continua_inativo_sem_membro_ativo(self, cenario):
        """A herança só promove: nenhum membro ativo → o canônico segue inativo.

        Um cadastro obsoleto inativo não é evidência de que a pessoa deixou o
        cargo, mas o contrário também não vale — sem ninguém ativo no grupo, não
        há o que herdar.
        """
        s = cenario["session"]
        canonico_id = cenario["canonico"].id
        dup_id = cenario["duplicado"].id
        s.execute(
            update(Parlamentar)
            .where(Parlamentar.id.in_([canonico_id, dup_id]))
            .values(ativo=False)
        )
        s.commit()

        aplicar_merge(s, canonico_id, [dup_id])

        s.expire_all()
        assert s.get(Parlamentar, canonico_id).ativo is False

    def test_mescla_e_rastreavel(self, cenario):
        """Sem a trilha não há como responder 'para onde foram os votos do id 44?'."""
        s = cenario["session"]
        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        mesclas = listar_mesclados(s, cenario["camara"].id)

        assert len(mesclas) == 1
        dup_id, _dup_nome, dup_sapl, can_id, _can_nome = mesclas[0]
        assert (dup_id, can_id) == (cenario["duplicado"].id, cenario["canonico"].id)
        assert dup_sapl == 44, "o sapl_id_origem do absorvido continua rastreável"

    def test_relacionamento_orm_expoe_a_duplicata(self, cenario):
        s = cenario["session"]
        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        canonico = s.get(Parlamentar, cenario["canonico"].id)
        s.refresh(canonico)
        assert [d.id for d in canonico.duplicatas] == [cenario["duplicado"].id]

    def test_grupo_fica_resolvido_apos_a_mescla(self, cenario):
        s = cenario["session"]
        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        grupos = detectar_duplicados(s, cenario["camara"].id)
        assert len(grupos) == 1, "o grupo continua visível para auditoria"
        assert grupos[0].resolvido

    def test_reaplicar_e_idempotente(self, cenario):
        s = cenario["session"]
        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])
        estado = _snapshot(s, [cenario["canonico"].id, cenario["duplicado"].id])

        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        assert _snapshot(s, [cenario["canonico"].id, cenario["duplicado"].id]) == estado


class TestValidacoes:
    def test_canonico_inexistente(self, cenario):
        with pytest.raises(ValueError, match="canônico id=999999 não encontrado"):
            planejar_merge(cenario["session"], 999999, [cenario["duplicado"].id])

    def test_duplicado_inexistente(self, cenario):
        with pytest.raises(ValueError, match="duplicado id=999999 não encontrado"):
            planejar_merge(cenario["session"], cenario["canonico"].id, [999999])

    def test_mesmo_id_dos_dois_lados(self, cenario):
        with pytest.raises(ValueError, match="canônico e como duplicado"):
            planejar_merge(
                cenario["session"], cenario["canonico"].id, [cenario["canonico"].id]
            )

    def test_lista_vazia(self, cenario):
        with pytest.raises(ValueError, match="ao menos um id duplicado"):
            planejar_merge(cenario["session"], cenario["canonico"].id, [])

    def test_recusa_mesclar_entre_camaras(self, cenario, db_session):
        s = cenario["session"]
        outro_mun = Municipio(codigo_ibge="9999997", nome="Outrolândia", uf="PR")
        s.add(outro_mun)
        s.flush()
        outra_camara = CamaraMunicipal(
            municipio_id=outro_mun.id, nome_oficial="Câmara Alheia"
        )
        s.add(outra_camara)
        s.flush()
        forasteiro = Parlamentar(
            camara_id=outra_camara.id, sapl_id_origem=1, nome_completo="Nara Vieira"
        )
        s.add(forasteiro)
        s.flush()

        with pytest.raises(ValueError, match="mesclar entre câmaras"):
            planejar_merge(s, cenario["canonico"].id, [forasteiro.id])

    def test_recusa_canonico_ja_mesclado(self, cenario):
        """Evita cadeia A->B->C, que apagaria o rastro da primeira decisão."""
        s = cenario["session"]
        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        with pytest.raises(ValueError, match="já foi mesclado"):
            planejar_merge(s, cenario["duplicado"].id, [cenario["outro"].id])

    def test_recusa_duplicado_ja_mesclado_em_outro(self, cenario):
        s = cenario["session"]
        aplicar_merge(s, cenario["canonico"].id, [cenario["duplicado"].id])

        with pytest.raises(ValueError, match="já foi mesclado"):
            planejar_merge(s, cenario["outro"].id, [cenario["duplicado"].id])


class TestMesclaSobreviveAoHarvester:
    """A mescla é local; o SAPL segue devolvendo os dois cadastros para sempre.

    Se a sincronização seguinte apagasse a marca ou reapontasse os dados novos
    para o cadastro absorvido, a curadoria manual duraria até a próxima coleta —
    e voltaria a dividir o histórico sem avisar ninguém.
    """

    def test_upsert_nao_apaga_a_marca_de_mescla(self, cenario):
        s = cenario["session"]
        canonico_id, dup_id = cenario["canonico"].id, cenario["duplicado"].id
        aplicar_merge(s, canonico_id, [dup_id])

        # Simula a re-coleta: o mesmo (camara_id, sapl_id_origem) volta da fonte,
        # sem nenhuma noção de mescla.
        _upsert_with_ids(
            s,
            Parlamentar.__table__,
            [
                {
                    "camara_id": cenario["camara"].id,
                    "sapl_id_origem": 44,
                    "nome_completo": "Nara Vieira",
                    "nome_parlamentar": None,
                    "sexo": None,
                    "email": None,
                    "ativo": True,
                    "url_foto": None,
                }
            ],
            ["camara_id", "sapl_id_origem"],
            preserve_cols=("mesclado_em_parlamentar_id",),
        )

        duplicado = s.get(Parlamentar, dup_id)
        s.refresh(duplicado)
        assert duplicado.mesclado_em_parlamentar_id == canonico_id

    def test_dados_novos_vao_para_o_canonico(self, cenario):
        s = cenario["session"]
        canonico_id, dup_id = cenario["canonico"].id, cenario["duplicado"].id
        aplicar_merge(s, canonico_id, [dup_id])

        # o mapa {sapl_id: parlamentar_id} que o harvester usa para gravar
        # mandatos/votos/presenças na sequência
        mapa = _redirecionar_mesclados(s, {1: canonico_id, 44: dup_id})

        assert mapa[44] == canonico_id, "dado novo cairia no cadastro absorvido"
        assert mapa[1] == canonico_id

    def test_reafirma_inativo_apos_a_fonte_dizer_o_contrario(self, cenario):
        s = cenario["session"]
        canonico_id, dup_id = cenario["canonico"].id, cenario["duplicado"].id
        aplicar_merge(s, canonico_id, [dup_id])
        s.execute(
            update(Parlamentar.__table__)
            .where(Parlamentar.__table__.c.id == dup_id)
            .values(ativo=True)  # como se a coleta tivesse acabado de reescrever
        )

        _redirecionar_mesclados(s, {44: dup_id})

        duplicado = s.get(Parlamentar, dup_id)
        s.refresh(duplicado)
        assert duplicado.ativo is False

    def test_coleta_nao_reverte_a_promocao_de_ativo_do_canonico(self, cenario):
        """Regressão real: `make sync-sapl` desfazia a promoção da mescla.

        `ativo` vem da fonte e é sobrescrito a cada coleta (não está em
        `preserve_cols`, e não deve estar — é dado legítimo do SAPL). O problema
        é que a mescla e a fonte discordam por construção: o canônico é escolhido
        por volume de atuação em plenário, o que favorece o cadastro ANTIGO, que
        o SAPL reporta como inativo; o mandato em curso está no cadastro recente,
        que foi absorvido e cujo `ativo` é forçado para false.

        Sem repor a promoção, cada coleta devolvia o canônico para `ativo=false`
        e o parlamentar em exercício sumia de `GET /parlamentares?ativo=true`.
        Aconteceu em Cascavel com Alécio Espínola e Aldonir Cabral, que têm
        mandato até 2028.
        """
        s = cenario["session"]
        canonico_id, dup_id = cenario["canonico"].id, cenario["duplicado"].id
        aplicar_merge(s, canonico_id, [dup_id])

        # Estado após uma coleta real: a fonte diz que o canônico (cadastro
        # antigo) está inativo e que o absorvido (cadastro atual) está ativo.
        s.execute(
            update(Parlamentar.__table__)
            .where(Parlamentar.__table__.c.id == canonico_id)
            .values(ativo=False)
        )
        s.commit()

        _redirecionar_mesclados(
            s,
            {1: canonico_id, 44: dup_id},
            {canonico_id: False, dup_id: True},
        )

        s.expire_all()
        assert s.get(Parlamentar, canonico_id).ativo is True, (
            "a coleta reverteu a promoção da mescla — o parlamentar em exercício "
            "sumiria da listagem pública de ativos"
        )
        assert s.get(Parlamentar, dup_id).ativo is False, (
            "o cadastro absorvido tem de continuar inativo"
        )

    def test_coleta_nao_promove_canonico_de_grupo_todo_inativo(self, cenario):
        """A reposição só promove; não inventa atividade.

        Se a fonte reporta o grupo inteiro como inativo, o canônico continua
        inativo — é o caso legítimo de quem encerrou o mandato (em Cascavel,
        Dorival Lino). Promover aqui marcaria como em exercício quem não está.
        """
        s = cenario["session"]
        canonico_id, dup_id = cenario["canonico"].id, cenario["duplicado"].id
        aplicar_merge(s, canonico_id, [dup_id])
        s.execute(
            update(Parlamentar.__table__)
            .where(Parlamentar.__table__.c.id == canonico_id)
            .values(ativo=False)
        )
        s.commit()

        _redirecionar_mesclados(
            s,
            {1: canonico_id, 44: dup_id},
            {canonico_id: False, dup_id: False},
        )

        s.expire_all()
        assert s.get(Parlamentar, canonico_id).ativo is False


class _SessionLocalFalso:
    """Faz o CLI usar a sessão do teste (transação revertida no teardown)."""

    def __init__(self, session):
        self._session = session

    def __call__(self):
        return self

    def __enter__(self):
        return self._session

    def __exit__(self, *_exc):
        return False


@pytest.fixture
def cli(cenario, monkeypatch):
    import scripts.duplicados_parlamentares as modulo

    monkeypatch.setattr(modulo, "SessionLocal", _SessionLocalFalso(cenario["session"]))
    return modulo


class TestCli:
    def test_listar_mostra_o_grupo_e_a_sugestao(self, cli, cenario, capsys):
        assert cli.main(["listar", "--camara-id", str(cenario["camara"].id)]) == 0

        saida = capsys.readouterr().out
        assert "Nara Vieira" in saida
        assert "sugestão de canônico" in saida
        assert "Otavio Prado" not in saida, "quem não tem homônimo não entra na fila"

    def test_confirmar_sem_flag_e_dry_run(self, cli, cenario, capsys):
        s = cenario["session"]
        ids = [cenario["canonico"].id, cenario["duplicado"].id]
        antes = _snapshot(s, ids)

        codigo = cli.main(["confirmar", str(ids[0]), str(ids[1])])

        saida = capsys.readouterr().out
        assert codigo == 0
        assert "SIMULAÇÃO (nada foi alterado)" in saida
        assert "--aplicar" in saida
        assert _snapshot(s, ids) == antes
        s.refresh(cenario["duplicado"])
        assert cenario["duplicado"].mesclado_em_parlamentar_id is None

    def test_confirmar_com_aplicar_executa(self, cli, cenario, capsys):
        s = cenario["session"]
        canonico_id, dup_id = cenario["canonico"].id, cenario["duplicado"].id

        codigo = cli.main(["confirmar", str(canonico_id), str(dup_id), "--aplicar"])

        saida = capsys.readouterr().out
        assert codigo == 0
        assert "APLICADO" in saida
        depois = _snapshot(s, [canonico_id, dup_id])
        assert all(estado.get(dup_id, 0) == 0 for estado in depois.values())

    def test_confirmar_avisa_sobre_descarte_irreversivel(self, cli, cenario, capsys):
        cli.main(
            ["confirmar", str(cenario["canonico"].id), str(cenario["duplicado"].id)]
        )
        saida = capsys.readouterr().out
        assert "APAGADAS" in saida

    def test_erro_de_validacao_sai_com_codigo_1(self, cli, cenario, capsys):
        codigo = cli.main(["confirmar", "999999", str(cenario["duplicado"].id)])

        assert codigo == 1
        assert "não encontrado" in capsys.readouterr().err

    def test_listar_mostra_historico_de_mesclas(self, cli, cenario, capsys):
        aplicar_merge(
            cenario["session"], cenario["canonico"].id, [cenario["duplicado"].id]
        )

        cli.main(["listar", "--camara-id", str(cenario["camara"].id)])

        saida = capsys.readouterr().out
        assert "Histórico de mesclas" in saida
        assert f"id={cenario['duplicado'].id}" in saida


class TestMesclaPorIdsExplicitos:
    """`confirmar` não depende de o par ter sido agrupado por `nome_completo`.

    Caso real de Cascavel (câmara 1, ids 6 e 7): a mesma pessoa está cadastrada
    como `nome_completo='Carlinhos Oliveira'` (id 6, inativo) e
    `nome_completo='Carlos Luiz de Oliveira'` (id 7, ativo) — só o
    `nome_parlamentar` bate. `detectar_duplicados` agrupa por `nome_completo` de
    propósito (ampliar para `nome_parlamentar` arriscaria mesclar homônimos), e
    essa decisão não muda aqui. O que este teste prova é que isso não impede a
    curadoria manual: um humano que já identificou o par por fora ainda
    consegue mesclá-lo passando os dois ids direto para `confirmar`/
    `planejar_merge`/`aplicar_merge`, sem passar pelo agrupamento automático.
    """

    @pytest.fixture
    def par_nomes_diferentes(self, db_session):
        s = db_session
        municipio = Municipio(codigo_ibge="9999995", nome="Nomesdiversolândia", uf="PR")
        s.add(municipio)
        s.flush()
        camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara Nomes")
        s.add(camara)
        s.flush()

        inativo = Parlamentar(
            camara_id=camara.id,
            sapl_id_origem=6,
            nome_completo="Carlinhos Oliveira",
            nome_parlamentar="Carlinhos Oliveira",
            ativo=False,
        )
        ativo = Parlamentar(
            camara_id=camara.id,
            sapl_id_origem=7,
            nome_completo="Carlos Luiz de Oliveira",
            nome_parlamentar="Carlinhos Oliveira",
            ativo=True,
        )
        s.add_all([inativo, ativo])
        s.commit()

        return {"session": s, "camara": camara, "inativo": inativo, "ativo": ativo}

    def test_deteccao_nao_agrupa_por_nome_parlamentar_igual(self, par_nomes_diferentes):
        """Prova a premissa do caso: o par NÃO aparece em `detectar_duplicados`
        porque `nome_completo` diverge, mesmo com `nome_parlamentar` idêntico."""
        p = par_nomes_diferentes
        grupos = detectar_duplicados(p["session"], p["camara"].id)
        assert grupos == []

    def test_planejar_aceita_ids_explicitos_com_nome_completo_diferente(
        self, par_nomes_diferentes
    ):
        p = par_nomes_diferentes
        plano = planejar_merge(p["session"], p["ativo"].id, [p["inativo"].id])

        assert plano.canonico_id == p["ativo"].id
        assert plano.duplicado_ids == [p["inativo"].id]
        assert plano.aplicado is False

    def test_aplicar_funciona_com_ids_explicitos_fora_da_deteccao(
        self, par_nomes_diferentes
    ):
        p = par_nomes_diferentes
        s = p["session"]
        canonico_id, dup_id = p["ativo"].id, p["inativo"].id

        plano = aplicar_merge(s, canonico_id, [dup_id])

        assert plano.aplicado is True
        s.expire_all()
        canonico = s.get(Parlamentar, canonico_id)
        duplicado = s.get(Parlamentar, dup_id)
        assert canonico.ativo is True
        assert duplicado.ativo is False
        assert duplicado.mesclado_em_parlamentar_id == canonico_id

    def test_cli_confirmar_mescla_par_com_nome_completo_diferente(
        self, par_nomes_diferentes, monkeypatch, capsys
    ):
        """Ponta a ponta pelo CLI: exatamente o comando que um humano digitaria
        depois de identificar o par 6/7 por fora do detector automático."""
        import scripts.duplicados_parlamentares as modulo

        monkeypatch.setattr(
            modulo, "SessionLocal", _SessionLocalFalso(par_nomes_diferentes["session"])
        )
        p = par_nomes_diferentes

        codigo_dry_run = modulo.main(["confirmar", str(p["ativo"].id), str(p["inativo"].id)])
        saida_dry_run = capsys.readouterr().out
        assert codigo_dry_run == 0
        assert "SIMULAÇÃO (nada foi alterado)" in saida_dry_run
        s = p["session"]
        s.refresh(p["inativo"])
        assert p["inativo"].mesclado_em_parlamentar_id is None, "dry-run não pode alterar nada"

        codigo_aplicar = modulo.main(
            ["confirmar", str(p["ativo"].id), str(p["inativo"].id), "--aplicar"]
        )
        saida_aplicar = capsys.readouterr().out
        assert codigo_aplicar == 0
        assert "APLICADO" in saida_aplicar
        s.expire_all()
        assert s.get(Parlamentar, p["inativo"].id).mesclado_em_parlamentar_id == p["ativo"].id
