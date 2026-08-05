"""Testes do fluxo de vínculo sócio-QSA ↔ parlamentar (`db/vinculos_socio.py`).

O foco é nas invariantes de segurança, não no cálculo do score: afirmar que um
parlamentar é sócio de uma empresa que o financiou é uma acusação, e fazê-lo
para a pessoa errada (homônimo) é o erro grave que este desenho existe para
evitar. Os testes cobrem principalmente **o que não pode acontecer**.

## Escopo obrigatório das asserções

A fixture `db_session` roda numa transação revertida, o que isola apenas o que
a suíte **escreve** — leituras continuam enxergando os dados reais já
commitados no banco de desenvolvimento (os sócios reais do QSA de Cascavel e os
~84 parlamentares). Um `select(VinculoParlamentarSocio)` sem filtro misturaria
fixture com produção e a suíte passaria ou falharia conforme o estado da
revisão manual do usuário — a mesma armadilha já documentada em
`tests/test_vinculos_tse.py`.

Por isso, aqui:

- toda chamada de geração/diagnóstico passa `empresa_cnpj=CNPJ_FIXTURE` (limita
  o lado sócio) e a câmara sintética da fixture (limita o lado parlamentar);
- toda listagem passa `camara_id` da câmara sintética;
- nenhuma consulta usa `.first()` sobre a tabela — seria pegar uma linha
  qualquer, possivelmente uma revisão real do usuário.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from db.enriquecimento import (
    STATUS_CONFIRMADO,
    STATUS_PENDENTE,
    STATUS_REJEITADO,
    EmpresaCnpj,
    SocioEmpresa,
    VinculoParlamentarSocio,
)
from db.duplicados import aplicar_merge
from db.models import CamaraMunicipal, Municipio, Parlamentar
from db.vinculos_socio import (
    calcular_sugestoes_socio,
    confirmar_vinculo_socio,
    gerar_vinculos_socios,
    listar_socios_confirmados,
    listar_vinculos_socio,
    melhores_scores_por_socio,
    rejeitar_vinculo_socio,
)

# CNPJs sintéticos desta suíte (não existem na Receita; não colidem com os
# doadores reais já em `empresas_cnpj`). São o escopo do lado "sócio" de toda
# asserção — ver docstring do módulo.
CNPJ_FIXTURE = "99000000000191"
CNPJ_FIXTURE_2 = "99000000000272"


@pytest.fixture
def cenario(db_session):
    """Câmara sintética + duas empresas sintéticas com sócios.

    Monta de propósito os três casos que importam:

    - `Ana Maria de Souza` é sócia das DUAS empresas (uma pessoa, dois vínculos
      legítimos possíveis);
    - o cadastro de Ana está **duplicado** no SAPL, e a duplicata já foi
      mesclada (`mesclado_em_parlamentar_id`) — não pode virar sugestão;
    - `Zoraide Kowalczuk Marchetti` não se parece com nenhum parlamentar — é o
      caso "nenhum match", que precisa continuar dando zero.
    """
    municipio = Municipio(codigo_ibge="9999998", nome="Sociolândia", uf="PR")
    db_session.add(municipio)
    db_session.flush()
    camara = CamaraMunicipal(municipio_id=municipio.id, nome_oficial="Câmara de Teste QSA")
    db_session.add(camara)
    db_session.flush()

    p_ana = Parlamentar(
        camara_id=camara.id, sapl_id_origem=8901,
        nome_completo="Ana Maria de Souza", nome_parlamentar="Ana Souza",
    )
    p_bruno = Parlamentar(
        camara_id=camara.id, sapl_id_origem=8902,
        nome_completo="Bruno Carvalho Lima", nome_parlamentar="Bruno Lima",
    )
    db_session.add_all([p_ana, p_bruno])
    db_session.flush()
    # Duplicata da Ana, já absorvida por mescla — mesmo nome, id diferente.
    p_ana_mesclada = Parlamentar(
        camara_id=camara.id, sapl_id_origem=8903,
        nome_completo="Ana Maria de Souza", nome_parlamentar="Ana M. de Souza",
        ativo=False, mesclado_em_parlamentar_id=p_ana.id,
    )
    db_session.add(p_ana_mesclada)
    db_session.flush()

    db_session.add_all(
        [
            EmpresaCnpj(cnpj=CNPJ_FIXTURE, razao_social="EMPRESA DE TESTE UM LTDA"),
            EmpresaCnpj(cnpj=CNPJ_FIXTURE_2, razao_social="EMPRESA DE TESTE DOIS LTDA"),
        ]
    )
    db_session.flush()

    s_ana = SocioEmpresa(
        empresa_cnpj=CNPJ_FIXTURE, nome_socio="ANA MARIA DE SOUZA",
        cpf_cnpj_socio_mascarado="***111111**", qualificacao="Sócio-Administrador",
    )
    s_sem_par = SocioEmpresa(
        empresa_cnpj=CNPJ_FIXTURE, nome_socio="ZORAIDE KOWALCZUK MARCHETTI",
        cpf_cnpj_socio_mascarado="***222222**", qualificacao="Sócio",
    )
    s_ana_outra_empresa = SocioEmpresa(
        empresa_cnpj=CNPJ_FIXTURE_2, nome_socio="ANA MARIA DE SOUZA",
        cpf_cnpj_socio_mascarado="***111111**", qualificacao="Sócio",
    )
    db_session.add_all([s_ana, s_sem_par, s_ana_outra_empresa])
    db_session.commit()

    return {
        "session": db_session,
        "camara": camara,
        "ana": p_ana,
        "ana_mesclada": p_ana_mesclada,
        "bruno": p_bruno,
        "socio_ana": s_ana,
        "socio_sem_par": s_sem_par,
        "socio_ana_outra_empresa": s_ana_outra_empresa,
    }


def _gerar(cenario, **kwargs) -> int:
    """Geração sempre escopada à empresa e à câmara sintéticas."""
    kwargs.setdefault("empresa_cnpj", CNPJ_FIXTURE)
    return gerar_vinculos_socios(cenario["session"], cenario["camara"].id, **kwargs)


def _vinculos_fixture(cenario) -> list[VinculoParlamentarSocio]:
    """Vínculos apenas dos sócios sintéticos desta suíte."""
    ids = [
        cenario["socio_ana"].id,
        cenario["socio_sem_par"].id,
        cenario["socio_ana_outra_empresa"].id,
    ]
    return list(
        cenario["session"].scalars(
            select(VinculoParlamentarSocio).where(
                VinculoParlamentarSocio.socio_id.in_(ids)
            )
        )
    )


def _vinculo_de(cenario, socio_id: int, parlamentar_id: int) -> VinculoParlamentarSocio:
    """Vínculo exato (sócio, parlamentar) — nunca `.first()` sobre a tabela.

    `select(...).first()` pegaria qualquer linha do banco, inclusive um vínculo
    real já revisado pelo usuário, tornando o teste dependente da ordem física
    das linhas.
    """
    return cenario["session"].scalars(
        select(VinculoParlamentarSocio).where(
            VinculoParlamentarSocio.socio_id == socio_id,
            VinculoParlamentarSocio.parlamentar_id == parlamentar_id,
        )
    ).one()


class TestGeracaoDeSugestoes:
    def test_gera_sugestao_para_socio_homonimo_de_parlamentar(self, cenario):
        _gerar(cenario)

        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        assert float(vinculo.score_similaridade) == 100.0
        assert vinculo.status == STATUS_PENDENTE

    def test_nada_e_confirmado_na_geracao(self, cenario):
        """A invariante central: gerar sugestões nunca produz vínculo público."""
        _gerar(cenario)

        vinculos = _vinculos_fixture(cenario)
        assert vinculos, "deveria ter gerado sugestões"
        assert all(v.status == STATUS_PENDENTE for v in vinculos)
        assert listar_socios_confirmados(
            cenario["session"], camara_id=cenario["camara"].id
        ) == []

    def test_parlamentar_mesclado_nao_vira_sugestao(self, cenario):
        """Cadastro absorvido por mescla é a MESMA pessoa de um id canônico.

        Sugerí-lo produziria duas linhas visualmente idênticas para o mesmo
        sócio, e confirmar a errada penduraria o vínculo num registro que o
        resto do sistema já trata como morto.
        """
        _gerar(cenario)

        ids_sugeridos = {v.parlamentar_id for v in _vinculos_fixture(cenario)}
        assert cenario["ana"].id in ids_sugeridos
        assert cenario["ana_mesclada"].id not in ids_sugeridos

    def test_socio_sem_parlamentar_parecido_nao_gera_sugestao(self, cenario):
        """Zero sugestões é resultado legítimo — não se fabrica match."""
        _gerar(cenario)

        do_socio = [
            v
            for v in _vinculos_fixture(cenario)
            if v.socio_id == cenario["socio_sem_par"].id
        ]
        assert do_socio == []

    def test_limiar_nao_e_burlado_por_nome_qualquer(self, cenario):
        """Score abaixo do limiar não entra na fila, por mais que se regere."""
        _gerar(cenario)
        _gerar(cenario)

        assert all(
            float(v.score_similaridade) >= 70.0 for v in _vinculos_fixture(cenario)
        )

    def test_compara_tambem_contra_nome_parlamentar(self, cenario):
        """O QSA traz nome civil, mas o SAPL às vezes só tem o nome de urna."""
        s = cenario["session"]
        socio_apelido = SocioEmpresa(
            empresa_cnpj=CNPJ_FIXTURE, nome_socio="BRUNO LIMA",
            cpf_cnpj_socio_mascarado="***333333**",
        )
        s.add(socio_apelido)
        s.commit()

        _gerar(cenario)

        vinculo = s.scalars(
            select(VinculoParlamentarSocio).where(
                VinculoParlamentarSocio.socio_id == socio_apelido.id,
                VinculoParlamentarSocio.parlamentar_id == cenario["bruno"].id,
            )
        ).one()
        assert vinculo.campo_comparado == "nome_parlamentar"
        assert float(vinculo.score_similaridade) == 100.0

    def test_reexecucao_nao_duplica(self, cenario):
        _gerar(cenario)
        n_antes = len(_vinculos_fixture(cenario))

        novos = _gerar(cenario)

        assert novos == 0
        assert len(_vinculos_fixture(cenario)) == n_antes

    def test_reexecucao_preserva_decisao_humana(self, cenario):
        """Regeração rotineira não pode reverter uma confirmação já feita."""
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        confirmar_vinculo_socio(cenario["session"], vinculo.id, revisado_por="teste")

        _gerar(cenario)

        cenario["session"].refresh(vinculo)
        assert vinculo.status == STATUS_CONFIRMADO
        assert vinculo.revisado_por == "teste"

    def test_reexecucao_preserva_rejeicao(self, cenario):
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        rejeitar_vinculo_socio(
            cenario["session"], vinculo.id, revisado_por="teste", observacao="homônimo"
        )

        _gerar(cenario)

        cenario["session"].refresh(vinculo)
        assert vinculo.status == STATUS_REJEITADO

    def test_calcular_nao_grava_nada(self, cenario):
        """`calcular_sugestoes_socio` é puro — a materialização é outro passo."""
        sugestoes = calcular_sugestoes_socio(
            cenario["session"], cenario["camara"].id, empresa_cnpj=CNPJ_FIXTURE
        )

        assert sugestoes, "deveria ter calculado ao menos uma sugestão"
        assert _vinculos_fixture(cenario) == []


class TestConfirmacao:
    def test_confirmar_registra_auditoria(self, cenario):
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)

        confirmar_vinculo_socio(
            cenario["session"], vinculo.id, revisado_por="felipe", observacao="conferido"
        )

        cenario["session"].refresh(vinculo)
        assert vinculo.status == STATUS_CONFIRMADO
        assert vinculo.revisado_por == "felipe"
        assert vinculo.revisado_em is not None
        assert vinculo.observacao == "conferido"

    def test_confirmar_torna_o_vinculo_visivel_no_acessor_publico(self, cenario):
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)

        confirmar_vinculo_socio(cenario["session"], vinculo.id, revisado_por="felipe")

        confirmados = listar_socios_confirmados(
            cenario["session"], camara_id=cenario["camara"].id
        )
        assert [v.id for v in confirmados] == [vinculo.id]

    def test_confirmar_rejeita_sugestoes_concorrentes(self, cenario):
        """Uma linha de `socios_empresas` é uma pessoa só."""
        s = cenario["session"]
        s.add(
            VinculoParlamentarSocio(
                socio_id=cenario["socio_ana"].id, socio_nome="ANA MARIA DE SOUZA",
                socio_empresa_cnpj=CNPJ_FIXTURE, parlamentar_id=cenario["bruno"].id,
                parlamentar_nome_comparado="Bruno Carvalho Lima",
                campo_comparado="nome_completo", score_similaridade=71,
            )
        )
        s.commit()
        _gerar(cenario)

        escolhido = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        concorrente = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["bruno"].id)
        n = confirmar_vinculo_socio(s, escolhido.id, revisado_por="felipe")

        s.refresh(concorrente)
        assert n == 1
        assert concorrente.status == STATUS_REJEITADO
        assert concorrente.revisado_por == "felipe"

    def test_banco_recusa_dois_confirmados_para_o_mesmo_socio(self, cenario):
        """Trava de último recurso: índice UNIQUE parcial no banco.

        Mesmo que alguém contorne `confirmar_vinculo_socio` e escreva direto na
        tabela, dois vínculos confirmados para o mesmo sócio devem ser
        impossíveis — seria a mesma participação societária atribuída a duas
        pessoas.
        """
        s = cenario["session"]
        s.add_all(
            [
                VinculoParlamentarSocio(
                    socio_id=cenario["socio_ana"].id, socio_nome="ANA MARIA DE SOUZA",
                    socio_empresa_cnpj=CNPJ_FIXTURE, parlamentar_id=cenario["ana"].id,
                    parlamentar_nome_comparado="Ana Maria de Souza",
                    campo_comparado="nome_completo", score_similaridade=100,
                    status=STATUS_CONFIRMADO,
                ),
                VinculoParlamentarSocio(
                    socio_id=cenario["socio_ana"].id, socio_nome="ANA MARIA DE SOUZA",
                    socio_empresa_cnpj=CNPJ_FIXTURE, parlamentar_id=cenario["bruno"].id,
                    parlamentar_nome_comparado="Bruno Carvalho Lima",
                    campo_comparado="nome_completo", score_similaridade=71,
                    status=STATUS_CONFIRMADO,
                ),
            ]
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

    def test_banco_recusa_sugestao_duplicada(self, cenario):
        """Idempotência garantida no banco, não só no código de geração."""
        s = cenario["session"]
        for _ in range(2):
            s.add(
                VinculoParlamentarSocio(
                    socio_id=cenario["socio_ana"].id, socio_nome="ANA MARIA DE SOUZA",
                    socio_empresa_cnpj=CNPJ_FIXTURE, parlamentar_id=cenario["ana"].id,
                    parlamentar_nome_comparado="Ana Maria de Souza",
                    campo_comparado="nome_completo", score_similaridade=100,
                )
            )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

    def test_mesmo_parlamentar_pode_ser_socio_de_duas_empresas(self, cenario):
        """O UNIQUE parcial é por sócio, não por parlamentar — de propósito.

        Cada linha de `socios_empresas` é um par (pessoa, empresa); uma pessoa
        é sócia de quantas empresas quiser, e essas participações são
        justamente o dado de interesse. Restringir por parlamentar apagaria
        participações legítimas.
        """
        s = cenario["session"]
        _gerar(cenario)
        _gerar(cenario, empresa_cnpj=CNPJ_FIXTURE_2)

        v1 = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        v2 = _vinculo_de(
            cenario, cenario["socio_ana_outra_empresa"].id, cenario["ana"].id
        )
        confirmar_vinculo_socio(s, v1.id, revisado_por="felipe")
        confirmar_vinculo_socio(s, v2.id, revisado_por="felipe")

        confirmados = listar_socios_confirmados(s, camara_id=cenario["camara"].id)
        assert {v.socio_empresa_cnpj for v in confirmados} == {
            CNPJ_FIXTURE,
            CNPJ_FIXTURE_2,
        }

    def test_confirmar_duas_vezes_e_inofensivo(self, cenario):
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        confirmar_vinculo_socio(cenario["session"], vinculo.id, revisado_por="felipe")

        assert confirmar_vinculo_socio(
            cenario["session"], vinculo.id, revisado_por="outro"
        ) == 0
        cenario["session"].refresh(vinculo)
        assert vinculo.revisado_por == "felipe"

    def test_vinculo_inexistente_da_erro_claro(self, cenario):
        with pytest.raises(ValueError, match="não encontrado"):
            confirmar_vinculo_socio(cenario["session"], 999999, revisado_por="felipe")


class TestRejeicaoEReversao:
    def test_rejeitar_pendente_nao_desfaz_nada(self, cenario):
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)

        desfez = rejeitar_vinculo_socio(
            cenario["session"], vinculo.id, revisado_por="felipe"
        )

        assert desfez is False
        cenario["session"].refresh(vinculo)
        assert vinculo.status == STATUS_REJEITADO

    def test_rejeitar_confirmado_retira_o_vinculo_do_acessor_publico(self, cenario):
        """Reverter um engano precisa tirar a acusação do ar imediatamente."""
        s = cenario["session"]
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        confirmar_vinculo_socio(s, vinculo.id, revisado_por="felipe")

        desfez = rejeitar_vinculo_socio(
            s, vinculo.id, revisado_por="felipe", observacao="era homônimo"
        )

        assert desfez is True
        assert listar_socios_confirmados(s, camara_id=cenario["camara"].id) == []

    def test_rejeicao_preserva_a_trilha_de_auditoria(self, cenario):
        """A linha não some: o registro de que a acusação foi revista importa."""
        s = cenario["session"]
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        rejeitar_vinculo_socio(
            s, vinculo.id, revisado_por="felipe", observacao="pai e filho, não é ele"
        )

        s.refresh(vinculo)
        assert vinculo.observacao == "pai e filho, não é ele"
        assert vinculo.revisado_em is not None
        assert vinculo.socio_nome == "ANA MARIA DE SOUZA"

    def test_rejeitar_inexistente_da_erro_claro(self, cenario):
        with pytest.raises(ValueError, match="não encontrado"):
            rejeitar_vinculo_socio(cenario["session"], 999999, revisado_por="felipe")


class TestListagem:
    def test_lista_apenas_pendentes_por_padrao(self, cenario):
        s = cenario["session"]
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        confirmar_vinculo_socio(s, vinculo.id, revisado_por="felipe")

        pendentes = listar_vinculos_socio(
            s, status=STATUS_PENDENTE, camara_id=cenario["camara"].id
        )

        assert all(v.status == STATUS_PENDENTE for v in pendentes)
        assert vinculo.id not in [v.id for v in pendentes]


class TestMescladeParlamentares:
    def test_vinculo_confirmado_segue_o_id_canonico_apos_mescla(self, cenario):
        """Mesclar cadastros não pode deixar o vínculo pendurado no absorvido.

        `vinculos_parlamentar_socio` está declarada em
        `db.duplicados.TABELAS_COM_PARLAMENTAR` justamente por isto: sem a
        declaração, a mescla marcaria o cadastro como duplicata e o vínculo
        revisado apontaria para um registro morto — dado vivo no banco,
        invisível para quem consulta o canônico.
        """
        s = cenario["session"]
        # Bruno vira duplicata da Ana só para exercitar o repontamento com um
        # vínculo já confirmado no cadastro que será absorvido.
        _gerar(cenario)
        vinculo = _vinculo_de(cenario, cenario["socio_ana"].id, cenario["ana"].id)
        confirmar_vinculo_socio(s, vinculo.id, revisado_por="felipe")

        aplicar_merge(s, cenario["bruno"].id, [cenario["ana"].id])

        s.refresh(vinculo)
        assert vinculo.parlamentar_id == cenario["bruno"].id
        assert vinculo.status == STATUS_CONFIRMADO


class TestDiagnosticoDeScores:
    def test_mostra_o_melhor_score_mesmo_abaixo_do_limiar(self, cenario):
        """Responde "faltou pouco?" sem que ninguém precise baixar o limiar."""
        linhas = melhores_scores_por_socio(
            cenario["session"], cenario["camara"].id, empresa_cnpj=CNPJ_FIXTURE
        )

        por_socio = {nome: score for nome, _cnpj, _parl, score in linhas}
        assert por_socio["ANA MARIA DE SOUZA"] == 100.0
        assert por_socio["ZORAIDE KOWALCZUK MARCHETTI"] < 70.0

    def test_diagnostico_nao_grava_nada(self, cenario):
        melhores_scores_por_socio(
            cenario["session"], cenario["camara"].id, empresa_cnpj=CNPJ_FIXTURE
        )

        assert _vinculos_fixture(cenario) == []
