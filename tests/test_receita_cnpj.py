"""Testes do harvester de dados cadastrais de CNPJ (`harvester/receita/`).

Nunca bate na API real (minha-receita) — todo teste que faz requisição HTTP usa
`httpx.MockTransport`, com respostas modeladas no formato **confirmado ao
vivo** contra `https://minhareceita.org/08730637000145` antes de escrever o
cliente (ver docstring de `harvester/receita/client.py`).

Cobre especificamente: parsing da resposta real (incluindo o campo
`descricao_situacao_cadastral` que vira `situacao_cadastral`, e
`nome_fantasia=""` que vira `None`), 404 -> `CnpjNaoEncontrado`, 429 com
backoff/retry, e o filtro que garante que CPFs hasheados (64 caracteres hex em
`doacoes_campanha_tse.cnpj_cpf_doador`, `tipo_documento_doador='CPF'`) nunca
são tratados como CNPJ e consultados nesta fonte.
"""

from __future__ import annotations

import datetime

import httpx
import pytest
from sqlalchemy import inspect, select

from db.enriquecimento import DoacaoCampanhaTse, EmpresaCnpj
from harvester.receita.client import (
    BASE_URL_PADRAO,
    CnpjNaoEncontrado,
    EmpresaReceita,
    RateLimitExcedido,
    consultar_cnpj,
)
from harvester.receita.sync import (
    _cnpjs_pendentes,
    _empresa_para_row,
    _upsert_empresa,
    sync_empresas_cnpj,
)

CNPJ_REAL = "08730637000145"

# Corpo de resposta real (truncado aos campos que importam para este projeto),
# capturado ao vivo de `https://minhareceita.org/08730637000145` antes de
# escrever o parser — não presumido.
RESPOSTA_REAL_200 = {
    "uf": "PR",
    "cnpj": "08730637000145",
    "qsa": [],
    "razao_social": "PARTIDO LIBERAL - PARANA - PR - ESTADUAL",
    "nome_fantasia": "DIRETORIO REGIONAL DO PARANA",
    "cnae_fiscal": 9492800,
    "cnae_fiscal_descricao": "Atividades de organizações políticas",
    "descricao_situacao_cadastral": "ATIVA",
    "situacao_cadastral": 2,
    "data_inicio_atividade": "2007-03-06",
    "capital_social": 0,
}

RESPOSTA_404 = {"message": "CNPJ 00.000.000/0000-00 não encontrado."}


def _mock_transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


async def _sleep_instantaneo(_segundos: float) -> None:
    """Substitui `asyncio.sleep` nos testes de retry — não interessa esperar
    o backoff de verdade, só exercitar a lógica de tentativas."""
    return


class TestEmpresaReceitaParsing:
    def test_parseia_resposta_real(self):
        empresa = EmpresaReceita.model_validate(RESPOSTA_REAL_200)
        assert empresa.cnpj == "08730637000145"
        assert empresa.razao_social == "PARTIDO LIBERAL - PARANA - PR - ESTADUAL"
        assert empresa.nome_fantasia == "DIRETORIO REGIONAL DO PARANA"
        assert empresa.cnae_fiscal == 9492800
        # descricao_situacao_cadastral (texto) -> situacao_cadastral, não o
        # código numérico situacao_cadastral=2 da resposta.
        assert empresa.situacao_cadastral == "ATIVA"
        assert empresa.data_abertura == datetime.date(2007, 3, 6)

    def test_nome_fantasia_vazio_vira_none(self):
        payload = {**RESPOSTA_REAL_200, "nome_fantasia": ""}
        empresa = EmpresaReceita.model_validate(payload)
        assert empresa.nome_fantasia is None

    def test_ignora_campos_desconhecidos(self):
        payload = {**RESPOSTA_REAL_200, "qsa": [{"nome_socio": "X"}], "capital_social": 12345}
        empresa = EmpresaReceita.model_validate(payload)
        assert empresa.cnpj == "08730637000145"


class TestConsultarCnpj:
    @pytest.mark.asyncio
    async def test_200_retorna_empresa(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == f"/{CNPJ_REAL}"
            return httpx.Response(200, json=RESPOSTA_REAL_200)

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            empresa = await consultar_cnpj(client, CNPJ_REAL, base_url=BASE_URL_PADRAO)
        assert empresa.razao_social == "PARTIDO LIBERAL - PARANA - PR - ESTADUAL"

    @pytest.mark.asyncio
    async def test_404_levanta_cnpj_nao_encontrado(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json=RESPOSTA_404)

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            with pytest.raises(CnpjNaoEncontrado):
                await consultar_cnpj(client, "00000000000000", base_url=BASE_URL_PADRAO)

    @pytest.mark.asyncio
    async def test_429_persistente_levanta_rate_limit_apos_retries(self, monkeypatch):
        # Sem Retry-After, o backoff exponencial real levaria alguns segundos
        # entre tentativas — não interessa ao teste, só a contagem de
        # chamadas/o resultado final, então o sleep é neutralizado.
        monkeypatch.setattr(
            "harvester.receita.client.asyncio.sleep",
            _sleep_instantaneo,
        )
        chamadas = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            chamadas["n"] += 1
            return httpx.Response(429, json={"message": "rate limited"})

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            with pytest.raises(RateLimitExcedido):
                await consultar_cnpj(client, CNPJ_REAL, base_url=BASE_URL_PADRAO)
        # Tenta MAX_TENTATIVAS_429 vezes antes de desistir.
        assert chamadas["n"] == 3

    @pytest.mark.asyncio
    async def test_429_seguido_de_200_recupera(self):
        chamadas = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            chamadas["n"] += 1
            if chamadas["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(200, json=RESPOSTA_REAL_200)

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            empresa = await consultar_cnpj(client, CNPJ_REAL, base_url=BASE_URL_PADRAO)
        assert empresa.cnpj == CNPJ_REAL
        assert chamadas["n"] == 2


def _neutralizar_cnpjs_preexistentes(session) -> None:
    """Marca como "já sincronizado agora" todo CNPJ que já existir em
    `doacoes_campanha_tse` antes deste teste rodar.

    `db_session` (ver `tests/conftest.py`) roda contra o banco de
    desenvolvimento real via savepoint — os dados reais de Cascavel/2024 (42
    CNPJs distintos) continuam visíveis dentro da transação de teste, então
    sem isso `_cnpjs_pendentes`/`sync_empresas_cnpj` veriam o dado de produção
    junto do dado do teste. Chamar isto **antes** de inserir as doações do
    próprio teste isola o teste ao que ele mesmo criou.
    """
    existentes = session.scalars(
        select(DoacaoCampanhaTse.cnpj_cpf_doador)
        .where(DoacaoCampanhaTse.tipo_documento_doador == "CNPJ")
        .where(DoacaoCampanhaTse.cnpj_cpf_doador.is_not(None))
        .distinct()
    ).all()
    for cnpj in existentes:
        session.merge(EmpresaCnpj(cnpj=cnpj, razao_social="stub-pre-existente-neutralizado-no-teste"))
    session.flush()


class TestCnpjsPendentes:
    def _doacao(self, session, *, cnpj_cpf_doador, tipo_documento_doador, sq=1):
        d = DoacaoCampanhaTse(
            ano_eleicao=2024,
            candidato_sq_candidato=sq,
            candidato_nome="FULANO",
            cargo="Vereador",
            cnpj_cpf_doador=cnpj_cpf_doador,
            tipo_documento_doador=tipo_documento_doador,
            nome_doador="DOADOR",
            valor=100.0,
            data_doacao=datetime.date(2024, 9, 1),
            sq_receita_origem=sq,
            descricao_receita="Doação financeira",
        )
        session.add(d)
        session.flush()
        return d

    def test_ignora_cpf_hasheado(self, db_session):
        session = db_session
        _neutralizar_cnpjs_preexistentes(session)
        hash_cpf_fake = "a" * 64  # formato de hash_cpf: SHA-256 hex, 64 chars
        self._doacao(session, cnpj_cpf_doador=hash_cpf_fake, tipo_documento_doador="CPF", sq=1)
        self._doacao(session, cnpj_cpf_doador="11222333000181", tipo_documento_doador="CNPJ", sq=2)

        pendentes = _cnpjs_pendentes(session)

        assert hash_cpf_fake not in pendentes
        assert "11222333000181" in pendentes

    def test_ignora_doador_nao_identificado(self, db_session):
        session = db_session
        _neutralizar_cnpjs_preexistentes(session)
        self._doacao(session, cnpj_cpf_doador=None, tipo_documento_doador=None, sq=1)
        self._doacao(session, cnpj_cpf_doador="11222333000181", tipo_documento_doador="CNPJ", sq=2)

        pendentes = _cnpjs_pendentes(session)

        assert pendentes == ["11222333000181"]

    def test_dedup_cnpj_repetido_em_varias_doacoes(self, db_session):
        session = db_session
        _neutralizar_cnpjs_preexistentes(session)
        self._doacao(session, cnpj_cpf_doador="11222333000181", tipo_documento_doador="CNPJ", sq=1)
        self._doacao(session, cnpj_cpf_doador="11222333000181", tipo_documento_doador="CNPJ", sq=2)

        pendentes = _cnpjs_pendentes(session)

        assert pendentes == ["11222333000181"]

    def test_pula_cnpj_sincronizado_recentemente(self, db_session):
        session = db_session
        _neutralizar_cnpjs_preexistentes(session)
        self._doacao(session, cnpj_cpf_doador="11222333000181", tipo_documento_doador="CNPJ", sq=1)
        session.add(EmpresaCnpj(cnpj="11222333000181", razao_social="X"))
        session.flush()

        pendentes = _cnpjs_pendentes(session)

        assert pendentes == []

    def test_forcar_ignora_data_de_atualizacao(self, db_session):
        session = db_session
        _neutralizar_cnpjs_preexistentes(session)
        self._doacao(session, cnpj_cpf_doador="11222333000181", tipo_documento_doador="CNPJ", sq=1)
        session.add(EmpresaCnpj(cnpj="11222333000181", razao_social="X"))
        session.flush()

        pendentes = _cnpjs_pendentes(session, forcar=True)

        # forcar=True ignora a recência de propósito (retorna TODOS os CNPJs
        # de doacoes_campanha_tse, não só os do teste — daí checar presença,
        # não igualdade de lista, ao contrário dos demais testes desta classe,
        # que usam _neutralizar_cnpjs_preexistentes para isolar exatamente).
        assert "11222333000181" in pendentes


class TestUpsertEmpresa:
    # CNPJ fictício (não o CNPJ_REAL usado nos testes de parsing) — evita
    # colidir com o dado real já sincronizado por uma execução de
    # `sync_empresas_cnpj` contra o mesmo banco de desenvolvimento
    # compartilhado (ver docstring de `_neutralizar_cnpjs_preexistentes`), o
    # que quebraria a suposição de "linha não existe" no primeiro upsert.
    CNPJ_FICTICIO = "00011122000133"

    def test_upsert_e_idempotente(self, db_session):
        session = db_session
        row = _empresa_para_row(EmpresaReceita.model_validate(RESPOSTA_REAL_200))
        row = {**row, "cnpj": self.CNPJ_FICTICIO}

        inseriu_1 = _upsert_empresa(session, row)
        inseriu_2 = _upsert_empresa(session, row)

        assert inseriu_1 is True
        assert inseriu_2 is False
        total = session.execute(
            select(EmpresaCnpj).where(EmpresaCnpj.cnpj == self.CNPJ_FICTICIO)
        ).scalars().all()
        assert len(total) == 1
        assert total[0].razao_social == "PARTIDO LIBERAL - PARANA - PR - ESTADUAL"

    def test_upsert_atualiza_dados_mudados(self, db_session):
        session = db_session
        row = _empresa_para_row(EmpresaReceita.model_validate(RESPOSTA_REAL_200))
        row = {**row, "cnpj": self.CNPJ_FICTICIO}
        _upsert_empresa(session, row)

        row_atualizado = {**row, "situacao_cadastral": "BAIXADA"}
        _upsert_empresa(session, row_atualizado)

        empresa = session.get(EmpresaCnpj, self.CNPJ_FICTICIO)
        assert empresa.situacao_cadastral == "BAIXADA"


class TestSyncEmpresasCnpj:
    @pytest.mark.asyncio
    async def test_sync_completo_com_falha_individual_nao_aborta_lote(self, db_session):
        session = db_session
        # sync_empresas_cnpj também upserta socios_empresas (QSA) desde a
        # Tarefa A — pula se a tabela ainda não foi migrada neste banco (ver
        # tests/test_receita_qsa.py para o porquê: não aplicamos migração no
        # banco de dev compartilhado como parte daquela tarefa).
        if not inspect(session.get_bind()).has_table("socios_empresas"):
            pytest.skip("tabela socios_empresas ainda não migrada neste banco.")
        _neutralizar_cnpjs_preexistentes(session)
        for i, cnpj in enumerate(["11222333000181", "22333444000199"]):
            session.add(
                DoacaoCampanhaTse(
                    ano_eleicao=2024,
                    candidato_sq_candidato=i + 1,
                    candidato_nome="FULANO",
                    cargo="Vereador",
                    cnpj_cpf_doador=cnpj,
                    tipo_documento_doador="CNPJ",
                    nome_doador="DOADOR",
                    valor=100.0,
                    data_doacao=datetime.date(2024, 9, 1),
                    sq_receita_origem=i + 1,
                    descricao_receita="Doação financeira",
                )
            )
        session.flush()

        def handler(request: httpx.Request) -> httpx.Response:
            cnpj = request.url.path.lstrip("/")
            if cnpj == "11222333000181":
                return httpx.Response(200, json={**RESPOSTA_REAL_200, "cnpj": cnpj})
            return httpx.Response(404, json=RESPOSTA_404)

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            resultado = await sync_empresas_cnpj(
                session, delay_segundos=0, http_client=client
            )

        assert resultado.inseridos == 1
        assert resultado.nao_encontrados == ["22333444000199"]
        assert resultado.falhados == []
        assert session.get(EmpresaCnpj, "11222333000181") is not None
        assert session.get(EmpresaCnpj, "22333444000199") is None

    @pytest.mark.asyncio
    async def test_sync_sem_cnpjs_pendentes_nao_chama_http(self, db_session):
        session = db_session
        _neutralizar_cnpjs_preexistentes(session)

        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("não deveria fazer nenhuma requisição HTTP")

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            resultado = await sync_empresas_cnpj(
                session, delay_segundos=0, http_client=client
            )

        assert resultado.total_consultado == 0
