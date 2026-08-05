"""Testes do quadro de sócios e administradores (QSA) do harvester da Receita.

Nunca bate na API real (minha-receita) — todo teste que envolve HTTP usa
`httpx.MockTransport`, com o payload de `qsa` modelado no formato
**confirmado ao vivo** contra CNPJs reais de Cascavel já em `empresas_cnpj`
(`04008938000109`, GRAFICA POSITIVA LTDA; `28067410000179`, ELEGIS GESTAO
ESTRATEGICA; `56380452000109`, comitê financeiro de campanha sem sócio),
consultados em 2026-08-05 antes de escrever o parser (ver docstring de
`db.enriquecimento.SocioEmpresa` e `harvester.receita.client`).

Os testes que exercitam `socios_empresas` de verdade (upsert via
`sqlalchemy.dialects.postgresql.insert(...).on_conflict_do_update`, remoção
de sócio que saiu da sociedade) precisam da tabela existir no banco de dados
usado pelos testes. Este projeto **não aplica migração no banco de dev
compartilhado** como parte desta tarefa (ver instruções da Tarefa A — outros
agentes rodam em paralelo contra o mesmo Postgres); `_pular_se_tabela_ausente`
detecta isso e pula (`pytest.skip`), não falha, quando `socios_empresas` ainda
não existe no banco apontado por `DATABASE_URL`. Validado de verdade contra
um banco descartável (`legis_qsa_test`, migrado com `alembic upgrade head` e
depois destruído) antes de escrever este comentário — ver relato da tarefa.
"""

from __future__ import annotations

import datetime

import httpx
import pytest
from sqlalchemy import inspect, select

from db.enriquecimento import DoacaoCampanhaTse, EmpresaCnpj, SocioEmpresa
from harvester.receita.client import (
    BASE_URL_PADRAO,
    EmpresaReceita,
    SocioReceita,
    consultar_cnpj,
)
from harvester.receita.sync import (
    _socios_para_rows,
    _upsert_socios,
    sync_cnpj_avulso,
    sync_empresas_cnpj,
)

CNPJ_COM_SOCIOS = "04008938000109"  # GRAFICA POSITIVA LTDA
CNPJ_SEM_SOCIOS = "56380452000109"  # comitê financeiro de campanha

# Payload real (truncado aos campos que importam) de
# https://minhareceita.org/04008938000109, capturado ao vivo em 2026-08-05.
# Cada item de `qsa` trouxe 14 campos na fonte; só 4 interessam a este
# projeto (ver docstring de db.enriquecimento.SocioEmpresa) — os demais estão
# aqui só para provar que o parser realmente ignora o resto (extra="ignore"),
# não porque o teste dependa deles.
QSA_REAL_GRAFICA_POSITIVA = [
    {
        "pais": None,
        "nome_socio": "ALCIONI POPENGA",
        "codigo_pais": None,
        "faixa_etaria": "Entre 51 a 60 anos",
        "cnpj_cpf_do_socio": "***106879**",
        "qualificacao_socio": "Sócio-Administrador",
        "codigo_faixa_etaria": 6,
        "data_entrada_sociedade": "2000-08-16",
        "identificador_de_socio": 2,
        "cpf_representante_legal": "***000000**",
        "nome_representante_legal": "",
        "codigo_qualificacao_socio": 49,
        "qualificacao_representante_legal": "Não informada",
        "codigo_qualificacao_representante_legal": 0,
    },
    {
        "pais": None,
        "nome_socio": "ANDRE BISINELLA",
        "codigo_pais": None,
        "faixa_etaria": "Entre 41 a 50 anos",
        "cnpj_cpf_do_socio": "***117359**",
        "qualificacao_socio": "Sócio",
        "codigo_faixa_etaria": 5,
        "data_entrada_sociedade": "2021-04-01",
        "identificador_de_socio": 2,
        "cpf_representante_legal": "***000000**",
        "nome_representante_legal": "",
        "codigo_qualificacao_socio": 22,
        "qualificacao_representante_legal": "Não informada",
        "codigo_qualificacao_representante_legal": 0,
    },
]

RESPOSTA_REAL_COM_SOCIOS = {
    "cnpj": CNPJ_COM_SOCIOS,
    "qsa": QSA_REAL_GRAFICA_POSITIVA,
    "razao_social": "GRAFICA POSITIVA LTDA",
    "nome_fantasia": "",
    "cnae_fiscal": 1811302,
    "descricao_situacao_cadastral": "ATIVA",
    "situacao_cadastral": 2,
    "data_inicio_atividade": "2000-08-16",
}

# Comitê financeiro de campanha real (56380452000109) — qsa vem como lista
# vazia, não null nem chave ausente, confirmado ao vivo.
RESPOSTA_REAL_SEM_SOCIOS = {
    "cnpj": CNPJ_SEM_SOCIOS,
    "qsa": [],
    "razao_social": "ELEICAO 2024 EVILLINA PAULA MACHADO DE LIMA VEREADOR",
    "nome_fantasia": "",
    "cnae_fiscal": 9492800,
    "descricao_situacao_cadastral": "ATIVA",
    "situacao_cadastral": 2,
    "data_inicio_atividade": "2024-07-01",
}


def _mock_transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _tabela_socios_existe(session) -> bool:
    return inspect(session.get_bind()).has_table(SocioEmpresa.__tablename__)


@pytest.fixture
def qsa_session(db_session):
    """`db_session` (ver tests/conftest.py), mas pula o teste se
    `socios_empresas` ainda não existir no banco apontado por `DATABASE_URL`
    — ver docstring do módulo para o porquê (não aplicamos a migração no
    banco de dev compartilhado como parte desta tarefa)."""
    if not _tabela_socios_existe(db_session):
        pytest.skip(
            "tabela socios_empresas ainda não migrada neste banco "
            "(rode `alembic upgrade head` para exercitar de verdade; "
            "ver docstring de tests/test_receita_qsa.py)."
        )
    return db_session


class TestSocioReceitaParsing:
    """Parsing do item de `qsa` — puro Python, sem rede nem banco."""

    def test_parseia_socio_real(self):
        socio = SocioReceita.model_validate(QSA_REAL_GRAFICA_POSITIVA[0])
        assert socio.nome_socio == "ALCIONI POPENGA"
        assert socio.documento_mascarado == "***106879**"
        assert socio.qualificacao == "Sócio-Administrador"
        assert socio.data_entrada == datetime.date(2000, 8, 16)

    def test_ignora_campos_desconhecidos_do_socio(self):
        # faixa_etaria, identificador_de_socio, representante legal etc. —
        # confirmados na fonte mas fora do escopo (ver docstring de
        # db.enriquecimento.SocioEmpresa) — não devem quebrar o parsing.
        socio = SocioReceita.model_validate(QSA_REAL_GRAFICA_POSITIVA[1])
        assert socio.nome_socio == "ANDRE BISINELLA"

    def test_nunca_desmascara_documento(self):
        # O parser não tenta "limpar"/normalizar o formato mascarado — grava
        # exatamente a string que a fonte devolveu.
        socio = SocioReceita.model_validate(QSA_REAL_GRAFICA_POSITIVA[0])
        assert socio.documento_mascarado.startswith("***")
        assert socio.documento_mascarado.endswith("**")

    def test_empresa_com_qsa_vazio_nao_gera_socios(self):
        empresa = EmpresaReceita.model_validate(RESPOSTA_REAL_SEM_SOCIOS)
        assert empresa.qsa == []

    def test_empresa_com_qsa_populado(self):
        empresa = EmpresaReceita.model_validate(RESPOSTA_REAL_COM_SOCIOS)
        assert len(empresa.qsa) == 2
        assert {s.nome_socio for s in empresa.qsa} == {
            "ALCIONI POPENGA",
            "ANDRE BISINELLA",
        }

    def test_qsa_ausente_da_resposta_nao_quebra(self):
        # Rede de segurança (ver comentário em EmpresaReceita.qsa) — não
        # esperado na prática (qsa sempre veio presente, mesmo vazio, em
        # todos os CNPJs reais inspecionados), mas o parser não deve estourar
        # se a fonte um dia omitir a chave.
        payload = {k: v for k, v in RESPOSTA_REAL_SEM_SOCIOS.items() if k != "qsa"}
        empresa = EmpresaReceita.model_validate(payload)
        assert empresa.qsa == []


class TestConsultarCnpjComQsa:
    @pytest.mark.asyncio
    async def test_200_com_socios_retorna_qsa_parseado(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=RESPOSTA_REAL_COM_SOCIOS)

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            empresa = await consultar_cnpj(
                client, CNPJ_COM_SOCIOS, base_url=BASE_URL_PADRAO
            )
        assert len(empresa.qsa) == 2
        assert empresa.qsa[0].nome_socio == "ALCIONI POPENGA"


class TestSociosParaRows:
    """`_socios_para_rows` — conversão pura Python, sem banco."""

    def test_converte_socios_da_empresa(self):
        empresa = EmpresaReceita.model_validate(RESPOSTA_REAL_COM_SOCIOS)
        rows = _socios_para_rows(empresa)
        assert len(rows) == 2
        assert rows[0] == {
            "empresa_cnpj": CNPJ_COM_SOCIOS,
            "nome_socio": "ALCIONI POPENGA",
            "cpf_cnpj_socio_mascarado": "***106879**",
            "qualificacao": "Sócio-Administrador",
            "data_entrada": datetime.date(2000, 8, 16),
        }

    def test_empresa_sem_socios_gera_lista_vazia(self):
        empresa = EmpresaReceita.model_validate(RESPOSTA_REAL_SEM_SOCIOS)
        assert _socios_para_rows(empresa) == []


class TestUpsertSocios:
    # CNPJ fictício — evita colidir com dado real já sincronizado por uma
    # execução anterior de sync_empresas_cnpj contra o mesmo banco (mesmo
    # motivo de TestUpsertEmpresa.CNPJ_FICTICIO em test_receita_cnpj.py).
    CNPJ_FICTICIO = "00011122000133"

    def _garantir_empresa_ficticia(self, session) -> None:
        # socios_empresas.empresa_cnpj é FK para empresas_cnpj.cnpj — precisa
        # existir antes de inserir um sócio.
        if session.get(EmpresaCnpj, self.CNPJ_FICTICIO) is None:
            session.add(EmpresaCnpj(cnpj=self.CNPJ_FICTICIO, razao_social="EMPRESA FICTICIA LTDA"))
            session.flush()

    def _rows(self, *, cnpj: str | None = None) -> list[dict[str, object]]:
        cnpj = cnpj or self.CNPJ_FICTICIO
        return [{**row, "empresa_cnpj": cnpj} for row in _socios_para_rows(
            EmpresaReceita.model_validate(RESPOSTA_REAL_COM_SOCIOS)
        )]

    def test_upsert_e_idempotente(self, qsa_session):
        session = qsa_session
        self._garantir_empresa_ficticia(session)
        rows = self._rows()

        upserts_1, removidos_1 = _upsert_socios(session, self.CNPJ_FICTICIO, rows)
        upserts_2, removidos_2 = _upsert_socios(session, self.CNPJ_FICTICIO, rows)

        assert upserts_1 == 2
        assert removidos_1 == 0
        assert upserts_2 == 2  # upsert conta linhas processadas, não só inserts novos
        assert removidos_2 == 0

        socios = session.scalars(
            select(SocioEmpresa).where(SocioEmpresa.empresa_cnpj == self.CNPJ_FICTICIO)
        ).all()
        assert len(socios) == 2  # nao duplicou

    def test_upsert_atualiza_qualificacao_mudada(self, qsa_session):
        session = qsa_session
        self._garantir_empresa_ficticia(session)
        rows = self._rows()
        _upsert_socios(session, self.CNPJ_FICTICIO, rows)

        rows_atualizados = [
            {**row, "qualificacao": "Sócio"} if row["nome_socio"] == "ALCIONI POPENGA" else row
            for row in rows
        ]
        _upsert_socios(session, self.CNPJ_FICTICIO, rows_atualizados)

        socio = session.scalars(
            select(SocioEmpresa).where(
                SocioEmpresa.empresa_cnpj == self.CNPJ_FICTICIO,
                SocioEmpresa.nome_socio == "ALCIONI POPENGA",
            )
        ).one()
        assert socio.qualificacao == "Sócio"

    def test_socio_que_saiu_e_removido(self, qsa_session):
        session = qsa_session
        self._garantir_empresa_ficticia(session)
        rows = self._rows()
        _upsert_socios(session, self.CNPJ_FICTICIO, rows)

        # Segunda consulta: só um dos dois sócios continua no qsa (o outro
        # saiu da sociedade).
        rows_reduzidas = [r for r in rows if r["nome_socio"] == "ALCIONI POPENGA"]
        upserts, removidos = _upsert_socios(session, self.CNPJ_FICTICIO, rows_reduzidas)

        assert upserts == 1
        assert removidos == 1
        socios = session.scalars(
            select(SocioEmpresa).where(SocioEmpresa.empresa_cnpj == self.CNPJ_FICTICIO)
        ).all()
        assert [s.nome_socio for s in socios] == ["ALCIONI POPENGA"]

    def test_empresa_sem_socios_nao_grava_nada(self, qsa_session):
        session = qsa_session
        self._garantir_empresa_ficticia(session)

        upserts, removidos = _upsert_socios(session, self.CNPJ_FICTICIO, [])

        assert upserts == 0
        assert removidos == 0
        socios = session.scalars(
            select(SocioEmpresa).where(SocioEmpresa.empresa_cnpj == self.CNPJ_FICTICIO)
        ).all()
        assert socios == []

    def test_todos_os_socios_saem_remove_todos(self, qsa_session):
        session = qsa_session
        self._garantir_empresa_ficticia(session)
        rows = self._rows()
        _upsert_socios(session, self.CNPJ_FICTICIO, rows)

        upserts, removidos = _upsert_socios(session, self.CNPJ_FICTICIO, [])

        assert upserts == 0
        assert removidos == 2
        socios = session.scalars(
            select(SocioEmpresa).where(SocioEmpresa.empresa_cnpj == self.CNPJ_FICTICIO)
        ).all()
        assert socios == []

    def test_mantem_documento_mascarado_no_banco(self, qsa_session):
        # Confirma que o valor gravado é exatamente o que veio mascarado da
        # fonte — nunca um CPF desmascarado (privacidade, ver docstring de
        # db.enriquecimento.SocioEmpresa e db/privacy.py).
        session = qsa_session
        self._garantir_empresa_ficticia(session)
        _upsert_socios(session, self.CNPJ_FICTICIO, self._rows())

        socio = session.scalars(
            select(SocioEmpresa).where(
                SocioEmpresa.empresa_cnpj == self.CNPJ_FICTICIO,
                SocioEmpresa.nome_socio == "ALCIONI POPENGA",
            )
        ).one()
        assert socio.cpf_cnpj_socio_mascarado == "***106879**"


class TestSyncIntegraSocios:
    """`sync_empresas_cnpj`/`sync_cnpj_avulso` propagam socios_empresas."""

    @pytest.mark.asyncio
    async def test_sync_empresas_cnpj_grava_socios(self, qsa_session):
        session = qsa_session
        for cnpj in session.scalars(
            select(DoacaoCampanhaTse.cnpj_cpf_doador)
            .where(DoacaoCampanhaTse.tipo_documento_doador == "CNPJ")
            .where(DoacaoCampanhaTse.cnpj_cpf_doador.is_not(None))
            .distinct()
        ).all():
            session.merge(EmpresaCnpj(cnpj=cnpj, razao_social="stub-pre-existente-neutralizado"))
        session.flush()

        cnpj_teste = "11222333000181"
        session.add(
            DoacaoCampanhaTse(
                ano_eleicao=2024,
                candidato_sq_candidato=1,
                candidato_nome="FULANO",
                cargo="Vereador",
                cnpj_cpf_doador=cnpj_teste,
                tipo_documento_doador="CNPJ",
                nome_doador="DOADOR",
                valor=100.0,
                data_doacao=datetime.date(2024, 9, 1),
                sq_receita_origem=1,
                descricao_receita="Doação financeira",
            )
        )
        session.flush()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json={**RESPOSTA_REAL_COM_SOCIOS, "cnpj": cnpj_teste}
            )

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            resultado = await sync_empresas_cnpj(
                session, delay_segundos=0, http_client=client
            )

        assert resultado.socios_upsertados == 2
        socios = session.scalars(
            select(SocioEmpresa).where(SocioEmpresa.empresa_cnpj == cnpj_teste)
        ).all()
        assert len(socios) == 2

    @pytest.mark.asyncio
    async def test_sync_cnpj_avulso_empresa_sem_socios(self, qsa_session):
        session = qsa_session

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=RESPOSTA_REAL_SEM_SOCIOS)

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            await sync_cnpj_avulso(
                session, CNPJ_SEM_SOCIOS, http_client=client
            )

        socios = session.scalars(
            select(SocioEmpresa).where(SocioEmpresa.empresa_cnpj == CNPJ_SEM_SOCIOS)
        ).all()
        assert socios == []

    @pytest.mark.asyncio
    async def test_sync_cnpj_avulso_grava_socios(self, qsa_session):
        session = qsa_session

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=RESPOSTA_REAL_COM_SOCIOS)

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            await sync_cnpj_avulso(
                session, CNPJ_COM_SOCIOS, http_client=client
            )

        socios = session.scalars(
            select(SocioEmpresa).where(SocioEmpresa.empresa_cnpj == CNPJ_COM_SOCIOS)
        ).all()
        assert {s.nome_socio for s in socios} == {"ALCIONI POPENGA", "ANDRE BISINELLA"}
