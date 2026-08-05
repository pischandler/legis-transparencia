"""Testes do fluxo de vínculo candidato-TSE ↔ parlamentar (`db/vinculos.py`).

O foco é nas invariantes de segurança do fluxo, não só no cálculo do score:
atribuir doações à pessoa errada é o erro grave que este desenho existe para
evitar, então os testes cobrem principalmente **o que não pode acontecer**.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from db.enriquecimento import (
    STATUS_CONFIRMADO,
    STATUS_PENDENTE,
    STATUS_REJEITADO,
    DoacaoCampanhaTse,
    VinculoParlamentarTsePendente,
)
from db.models import CamaraMunicipal, Municipio, Parlamentar
from db.vinculos import (
    confirmar_vinculo,
    gerar_vinculos_candidatos,
    listar_vinculos,
    normalizar_nome,
    rejeitar_vinculo,
    score_nomes,
)


class TestNormalizacaoEScore:
    def test_normaliza_acento_caixa_e_pontuacao(self):
        assert normalizar_nome("Antônio Sérgio Campanha-Ribeiro") == "ANTONIO SERGIO CAMPANHA RIBEIRO"

    def test_nome_identico_apos_normalizacao_da_100(self):
        assert score_nomes("BEATRIZ DE ALCANTARA SILVA", "Beatriz de Alcântara Silva") == 100.0

    def test_ordem_dos_tokens_nao_derruba_score(self):
        assert score_nomes("SILVA JOAO", "JOAO SILVA") == 100.0

    def test_nome_subconjunto_nao_da_100(self):
        """Regressão: `token_set_ratio` daria 100 aqui (subconjunto perfeito),
        criando um falso positivo confiante. `token_sort_ratio` não dá."""
        assert score_nomes("JOAO SILVA", "JOAO SILVA SANTOS OLIVEIRA") < 100.0

    def test_pessoas_diferentes_tem_score_baixo(self):
        assert score_nomes("MARIA APARECIDA SOUZA", "CARLOS EDUARDO PEREIRA") < 60.0


# Candidatos TSE sintéticos desta suíte. Toda asserção é escopada a eles.
#
# O `db_session` roda numa transação revertida, mas isso isola apenas o que a
# suíte ESCREVE — leituras continuam enxergando os dados reais já commitados no
# banco de desenvolvimento (as ~3.4 mil doações de Cascavel e os vínculos que o
# usuário confirmou na revisão manual). Um `select(DoacaoCampanhaTse)` sem
# filtro, portanto, mistura fixture com produção: a suíte passava só enquanto
# nenhum vínculo real estivesse confirmado, e passou a falhar assim que a
# revisão humana aconteceu de verdade. Escopar é o conserto correto — afrouxar
# a asserção esconderia justamente a invariante que estes testes protegem.
SQ_ANA = 111
SQ_BRUNO = 222
SQ_FIXTURE = (SQ_ANA, SQ_BRUNO)


@pytest.fixture
def cenario(db_session):
    """Câmara com 2 parlamentares e doações de 2 candidatos TSE."""
    municipio = Municipio(codigo_ibge="9999999", nome="Testelândia", uf="PR")
    db_session.add(municipio)
    db_session.flush()
    camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara de Teste")
    db_session.add(camara)
    db_session.flush()

    p_ana = Parlamentar(
        camara_id=camara.id, sapl_id_origem=901,
        nome_completo="Ana Maria de Souza", nome_parlamentar="Ana Souza",
    )
    p_bruno = Parlamentar(
        camara_id=camara.id, sapl_id_origem=902,
        nome_completo="Bruno Carvalho Lima", nome_parlamentar="Bruno Lima",
    )
    db_session.add_all([p_ana, p_bruno])
    db_session.flush()

    doacoes = [
        DoacaoCampanhaTse(
            ano_eleicao=2024, candidato_sq_candidato=111, candidato_nome="ANA MARIA DE SOUZA",
            cargo="Vereador", cnpj_cpf_doador="11222333000181", tipo_documento_doador="CNPJ",
            nome_doador="EMPRESA X", valor=1000, data_doacao=None, sq_receita_origem=1,
            descricao_receita=f"doacao-{i}",
        )
        for i in range(3)
    ]
    doacoes.append(
        DoacaoCampanhaTse(
            ano_eleicao=2024, candidato_sq_candidato=222, candidato_nome="BRUNO CARVALHO LIMA",
            cargo="Vereador", cnpj_cpf_doador=None, tipo_documento_doador=None,
            nome_doador=None, valor=500, data_doacao=None, sq_receita_origem=2,
            descricao_receita="doacao-b",
        )
    )
    db_session.add_all(doacoes)
    db_session.commit()
    return {"session": db_session, "camara": camara, "ana": p_ana, "bruno": p_bruno}


def _vinculos_fixture(s) -> list[VinculoParlamentarTsePendente]:
    """Vínculos apenas dos candidatos sintéticos desta suíte."""
    return list(
        s.scalars(
            select(VinculoParlamentarTsePendente).where(
                VinculoParlamentarTsePendente.candidato_sq_candidato.in_(SQ_FIXTURE)
            )
        )
    )


def _doacoes_fixture(s, sq: int | None = None) -> list[DoacaoCampanhaTse]:
    """Doações apenas dos candidatos sintéticos desta suíte."""
    alvo = (sq,) if sq is not None else SQ_FIXTURE
    return list(
        s.scalars(
            select(DoacaoCampanhaTse).where(
                DoacaoCampanhaTse.candidato_sq_candidato.in_(alvo)
            )
        )
    )


def _vinculo_de(s, sq: int, parlamentar_id: int) -> VinculoParlamentarTsePendente:
    """Vínculo exato (candidato, parlamentar) — nunca `.first()` sobre a tabela.

    `select(...).first()` pegaria qualquer linha do banco, inclusive um vínculo
    real já revisado, tornando o teste dependente da ordem física das linhas.
    """
    return s.scalars(
        select(VinculoParlamentarTsePendente).where(
            VinculoParlamentarTsePendente.candidato_sq_candidato == sq,
            VinculoParlamentarTsePendente.parlamentar_id == parlamentar_id,
        )
    ).one()


class TestGeracaoDeSugestoes:
    def test_gera_sugestoes_sem_confirmar_nada(self, cenario):
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)

        vinculos = _vinculos_fixture(s)
        assert vinculos, "deveria ter gerado sugestões"
        assert all(v.status == STATUS_PENDENTE for v in vinculos)

    def test_nenhuma_doacao_e_vinculada_na_geracao(self, cenario):
        """A invariante central: gerar sugestões nunca toca em parlamentar_id."""
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)

        doacoes = _doacoes_fixture(s)
        assert doacoes, "fixture deveria ter doações"
        assert all(d.parlamentar_id is None for d in doacoes)

    def test_reexecucao_nao_duplica(self, cenario):
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)
        n_antes = len(_vinculos_fixture(s))

        novos = gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)
        n_depois = len(_vinculos_fixture(s))

        assert novos == 0
        assert n_depois == n_antes

    def test_reexecucao_preserva_decisao_humana(self, cenario):
        """Regeração rotineira não pode reverter uma confirmação já feita."""
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)
        vinculo = _vinculo_de(s, SQ_ANA, cenario["ana"].id)
        confirmar_vinculo(s, vinculo.id, revisado_por="teste")

        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)

        s.refresh(vinculo)
        assert vinculo.status == STATUS_CONFIRMADO


class TestConfirmacao:
    def test_confirmar_preenche_parlamentar_id_das_doacoes(self, cenario):
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)
        vinculo = _vinculo_de(s, SQ_ANA, cenario["ana"].id)

        n = confirmar_vinculo(s, vinculo.id, revisado_por="felipe")

        assert n == 3
        doacoes_ana = _doacoes_fixture(s, SQ_ANA)
        assert all(d.parlamentar_id == cenario["ana"].id for d in doacoes_ana)

    def test_confirmar_nao_afeta_doacoes_de_outro_candidato(self, cenario):
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)
        vinculo = _vinculo_de(s, SQ_ANA, cenario["ana"].id)
        confirmar_vinculo(s, vinculo.id, revisado_por="felipe")

        outra = _doacoes_fixture(s, SQ_BRUNO)[0]
        assert outra.parlamentar_id is None

    def test_confirmar_registra_auditoria(self, cenario):
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)
        vinculo = _vinculo_de(s, SQ_ANA, cenario["ana"].id)

        confirmar_vinculo(s, vinculo.id, revisado_por="felipe", observacao="conferido na foto")

        s.refresh(vinculo)
        assert vinculo.revisado_por == "felipe"
        assert vinculo.revisado_em is not None
        assert vinculo.observacao == "conferido na foto"

    def test_banco_recusa_dois_confirmados_para_o_mesmo_candidato(self, cenario):
        """Trava de último recurso: índice UNIQUE parcial no banco.

        Mesmo que alguém contorne `confirmar_vinculo` e escreva direto na
        tabela, dois vínculos confirmados para o mesmo candidato TSE devem ser
        impossíveis — é o erro que atribuiria as mesmas doações a duas pessoas.
        """
        s = cenario["session"]
        s.add_all(
            [
                VinculoParlamentarTsePendente(
                    candidato_sq_candidato=333, candidato_nome="X",
                    parlamentar_id=cenario["ana"].id, parlamentar_nome_comparado="Ana",
                    campo_comparado="nome_completo", score_similaridade=90,
                    status=STATUS_CONFIRMADO,
                ),
                VinculoParlamentarTsePendente(
                    candidato_sq_candidato=333, candidato_nome="X",
                    parlamentar_id=cenario["bruno"].id, parlamentar_nome_comparado="Bruno",
                    campo_comparado="nome_completo", score_similaridade=88,
                    status=STATUS_CONFIRMADO,
                ),
            ]
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

    def test_confirmar_rejeita_sugestoes_concorrentes(self, cenario):
        s = cenario["session"]
        # duas sugestões para o mesmo candidato
        s.add_all(
            [
                VinculoParlamentarTsePendente(
                    candidato_sq_candidato=111, candidato_nome="ANA MARIA DE SOUZA",
                    parlamentar_id=cenario["ana"].id, parlamentar_nome_comparado="Ana Maria de Souza",
                    campo_comparado="nome_completo", score_similaridade=100,
                ),
                VinculoParlamentarTsePendente(
                    candidato_sq_candidato=111, candidato_nome="ANA MARIA DE SOUZA",
                    parlamentar_id=cenario["bruno"].id, parlamentar_nome_comparado="Bruno Carvalho Lima",
                    campo_comparado="nome_completo", score_similaridade=71,
                ),
            ]
        )
        s.commit()
        escolhido, concorrente = list(
            s.scalars(
                select(VinculoParlamentarTsePendente)
                .where(VinculoParlamentarTsePendente.candidato_sq_candidato == SQ_ANA)
                .order_by(VinculoParlamentarTsePendente.score_similaridade.desc())
            )
        )

        confirmar_vinculo(s, escolhido.id, revisado_por="felipe")

        s.refresh(concorrente)
        assert concorrente.status == STATUS_REJEITADO


class TestRejeicaoEReversao:
    def test_rejeitar_pendente_nao_toca_doacoes(self, cenario):
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)
        vinculo = _vinculo_de(s, SQ_ANA, cenario["ana"].id)

        n = rejeitar_vinculo(s, vinculo.id, revisado_por="felipe")

        assert n == 0
        s.refresh(vinculo)
        assert vinculo.status == STATUS_REJEITADO

    def test_rejeitar_confirmado_desfaz_o_vinculo(self, cenario):
        """Reverter um engano precisa devolver parlamentar_id para NULL —
        senão as doações seguiriam publicamente atribuídas a quem foi
        desassociado."""
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)
        vinculo = _vinculo_de(s, SQ_ANA, cenario["ana"].id)
        confirmar_vinculo(s, vinculo.id, revisado_por="felipe")

        n = rejeitar_vinculo(s, vinculo.id, revisado_por="felipe", observacao="era homônimo")

        assert n == 3
        doacoes = _doacoes_fixture(s, SQ_ANA)
        assert all(d.parlamentar_id is None for d in doacoes)

    def test_vinculo_inexistente_da_erro_claro(self, cenario):
        with pytest.raises(ValueError, match="não encontrado"):
            confirmar_vinculo(cenario["session"], 999999, revisado_por="felipe")


class TestListagem:
    def test_lista_apenas_pendentes_por_padrao(self, cenario):
        s = cenario["session"]
        gerar_vinculos_candidatos(s, cenario["camara"].id, ano_eleicao=2024)
        vinculo = _vinculo_de(s, SQ_ANA, cenario["ana"].id)
        confirmar_vinculo(s, vinculo.id, revisado_por="felipe")

        pendentes = listar_vinculos(s, status=STATUS_PENDENTE)

        assert all(v.status == STATUS_PENDENTE for v in pendentes)
        assert vinculo.id not in [v.id for v in pendentes]
