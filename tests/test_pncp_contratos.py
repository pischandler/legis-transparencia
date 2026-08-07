"""Testes do harvester do PNCP (`harvester/pncp/`) e do upsert em `contratos_pncp`.

A API real do PNCP não respondeu a partir deste ambiente de desenvolvimento (ver
docstring de `harvester/pncp/client.py`) — todos os testes de coleta mockam
`httpx.AsyncClient` com um fake client local (`_FakeAsyncClient`), sem depender de rede.

Os testes de upsert (`test_upsert_*`) usam a fixture `db_session` (Postgres real, ver
`tests/conftest.py`) e são pulados automaticamente se o banco não estiver disponível.
"""

from __future__ import annotations

import datetime
import itertools
from typing import Any, Self

import httpx
import pytest

from db.enriquecimento import ContratoPNCP
from harvester.pncp import client as pncp_client
from harvester.pncp.client import (
    CNPJ_CAMARA_CASCAVEL,
    CNPJ_PREFEITURA_CASCAVEL,
    PncpOrgaoNaoEncontradoError,
    fetch_contratos,
    fetch_contratos_cascavel,
)
from harvester.pncp.sync import _dedupe_by_id, _upsert_contratos

# ---------------------------------------------------------------------------
# Infra de mock da API PNCP — sem tocar a rede.
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(
        self, status_code: int, json_data: Any = None, text: str = ""
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        # O cliente propaga o corpo em erro 4xx — é lá que o PNCP explica o que
        # está errado (ex.: "Período maior que 365 dias.").
        self.text = text

    def json(self) -> Any:
        return self._json_data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=None, response=self
            )


class _FakeAsyncClient:
    """Substitui `httpx.AsyncClient`: serve respostas pré-programadas por `pagina`."""

    def __init__(self, responses_by_page: dict[int, _FakeResponse], **_kwargs: Any) -> None:
        self._responses = responses_by_page
        self.calls: list[dict[str, Any]] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def get(self, url: str, params: dict[str, Any] | None = None) -> _FakeResponse:
        self.calls.append(dict(params or {}))
        pagina = (params or {}).get("pagina", 1)
        return self._responses[pagina]


def _patch_client(monkeypatch: pytest.MonkeyPatch, responses_by_page: dict[int, _FakeResponse]):
    fake = _FakeAsyncClient(responses_by_page)

    def _factory(*_args: Any, **_kwargs: Any) -> _FakeAsyncClient:
        return fake

    monkeypatch.setattr(pncp_client.httpx, "AsyncClient", _factory)
    return fake


def _contrato_raw(**overrides: Any) -> dict[str, Any]:
    base = {
        "numeroControlePNCP": "76208867000107-1-000001/2024",
        "numeroControlePNCPCompra": "76208867000107-1-000010/2024",
        "objetoContrato": "Aquisição de material de escritório",
        "valorGlobal": 12345.67,
        "valorInicial": 12000.00,
        "tipoPessoa": "PJ",
        "niFornecedor": "11222333000181",
        "nomeRazaoSocialFornecedor": "Fornecedor Teste LTDA",
        "dataPublicacaoPncp": "2024-03-15T00:00:00",
        "dataAssinatura": "2024-03-10",
        "orgaoEntidade": {"cnpj": "76208867000107", "razaoSocial": "Municipio de Cascavel"},
        "unidadeOrgao": {"codigoIbge": "4104808", "municipioNome": "Cascavel", "ufSigla": "PR"},
        "tipoContrato": {"id": 1, "nome": "Contrato"},
    }
    base.update(overrides)
    return base


def _pagina(itens: list[dict[str, Any]], *, total_paginas: int = 1, numero_pagina: int = 1):
    return _FakeResponse(
        200,
        {
            "data": itens,
            "totalRegistros": len(itens),
            "totalPaginas": total_paginas,
            "numeroPagina": numero_pagina,
            "paginasRestantes": max(0, total_paginas - numero_pagina),
            "empty": len(itens) == 0,
        },
    )


# ---------------------------------------------------------------------------
# fetch_contratos — parsing e paginação
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fetch_contratos_traduz_payload_para_schema_da_tabela(monkeypatch):
    itens = [_contrato_raw()]
    _patch_client(monkeypatch, {1: _pagina(itens)})

    # Período curto de propósito: este teste é sobre a TRADUÇÃO do payload. Um
    # período longo seria fatiado em várias janelas e o fake devolveria a mesma
    # página em cada uma, inflando a contagem por artefato do mock.
    rows = await fetch_contratos(
        CNPJ_PREFEITURA_CASCAVEL,
        data_inicial=datetime.date(2024, 1, 1),
        data_final=datetime.date(2024, 3, 31),
    )

    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == "76208867000107-1-000001/2024"
    assert row["cnpj_fornecedor"] == "11222333000181"
    assert row["orgao"] == "Municipio de Cascavel"
    assert row["objeto"] == "Aquisição de material de escritório"
    assert row["valor"] == 12345.67  # valorGlobal tem prioridade sobre valorInicial
    assert row["modalidade"] == "Contrato"  # tipoContrato.nome — ver ressalva no client
    assert row["data_publicacao"] == datetime.date(2024, 3, 15)


@pytest.mark.asyncio
async def test_fetch_contratos_fornecedor_pessoa_fisica_nao_vai_para_cnpj(monkeypatch):
    """`niFornecedor` de PF é um CPF — não deve ser gravado na coluna cnpj_fornecedor."""
    itens = [_contrato_raw(tipoPessoa="PF", niFornecedor="12345678901")]
    _patch_client(monkeypatch, {1: _pagina(itens)})

    rows = await fetch_contratos(CNPJ_PREFEITURA_CASCAVEL)

    assert rows[0]["cnpj_fornecedor"] is None


@pytest.mark.asyncio
async def test_fetch_contratos_fallback_para_valor_inicial(monkeypatch):
    itens = [_contrato_raw(valorGlobal=None, valorInicial=999.99)]
    _patch_client(monkeypatch, {1: _pagina(itens)})

    rows = await fetch_contratos(CNPJ_PREFEITURA_CASCAVEL)

    assert rows[0]["valor"] == 999.99


@pytest.mark.asyncio
async def test_fetch_contratos_percorre_todas_as_paginas(monkeypatch):
    pagina1 = _pagina([_contrato_raw(numeroControlePNCP="id-1")], total_paginas=3, numero_pagina=1)
    pagina2 = _pagina([_contrato_raw(numeroControlePNCP="id-2")], total_paginas=3, numero_pagina=2)
    pagina3 = _pagina([_contrato_raw(numeroControlePNCP="id-3")], total_paginas=3, numero_pagina=3)
    fake = _patch_client(monkeypatch, {1: pagina1, 2: pagina2, 3: pagina3})

    # Uma janela só: aqui o alvo é a paginação DENTRO da janela. Sem restringir o
    # período, o default (2021→hoje) viraria várias janelas × 3 páginas.
    rows = await fetch_contratos(
        CNPJ_PREFEITURA_CASCAVEL,
        data_inicial=datetime.date(2024, 1, 1),
        data_final=datetime.date(2024, 3, 31),
    )

    assert [r["id"] for r in rows] == ["id-1", "id-2", "id-3"]
    assert [c["pagina"] for c in fake.calls] == [1, 2, 3]


@pytest.mark.asyncio
async def test_fetch_contratos_204_sem_conteudo_retorna_lista_vazia(monkeypatch):
    _patch_client(monkeypatch, {1: _FakeResponse(204)})

    rows = await fetch_contratos(CNPJ_PREFEITURA_CASCAVEL)

    assert rows == []


@pytest.mark.asyncio
async def test_fetch_contratos_404_levanta_erro_orgao_nao_encontrado(monkeypatch):
    _patch_client(monkeypatch, {1: _FakeResponse(404)})

    with pytest.raises(PncpOrgaoNaoEncontradoError):
        await fetch_contratos("00000000000000")


@pytest.mark.asyncio
async def test_fetch_contratos_filtra_por_cnpj_do_orgao(monkeypatch):
    fake = _patch_client(monkeypatch, {1: _pagina([])})

    await fetch_contratos(CNPJ_PREFEITURA_CASCAVEL)

    assert fake.calls[0]["cnpjOrgao"] == CNPJ_PREFEITURA_CASCAVEL


@pytest.mark.asyncio
async def test_fetch_contratos_cascavel_consulta_prefeitura_e_camara(monkeypatch):
    """`fetch_contratos_cascavel` deve consultar exatamente os dois CNPJs de Cascavel
    (Prefeitura + Câmara) — nenhum outro órgão."""
    chamadas: list[str] = []

    async def _fake_fetch_contratos(orgao_codigo: str, **_kwargs: Any) -> list[dict[str, Any]]:
        chamadas.append(orgao_codigo)
        return [_contrato_row_stub(orgao_codigo)]

    monkeypatch.setattr(pncp_client, "fetch_contratos", _fake_fetch_contratos)

    rows = await fetch_contratos_cascavel()

    assert sorted(chamadas) == sorted([CNPJ_PREFEITURA_CASCAVEL, CNPJ_CAMARA_CASCAVEL])
    assert len(rows) == 2


def _contrato_row_stub(cnpj: str) -> dict[str, Any]:
    return {
        "id": f"contrato-{cnpj}",
        "cnpj_fornecedor": "11222333000181",
        "orgao": cnpj,
        "objeto": "objeto teste",
        "valor": 1.0,
        "modalidade": "Contrato",
        "data_publicacao": datetime.date(2024, 1, 1),
    }


# ---------------------------------------------------------------------------
# Upsert — idempotência (db_session real, pulado se o Postgres não estiver disponível)
# ---------------------------------------------------------------------------


def _row(id_: str, valor: float, **overrides: Any) -> dict[str, Any]:
    row = {
        "id": id_,
        "cnpj_fornecedor": "11222333000181",
        "orgao": "Municipio de Cascavel",
        "objeto": "Objeto de teste",
        "valor": valor,
        "modalidade": "Contrato",
        "data_publicacao": datetime.date(2024, 1, 1),
    }
    row.update(overrides)
    return row


def test_dedupe_by_id_mantem_ultima_ocorrencia():
    rows = [_row("x", 1.0), _row("x", 2.0), _row("y", 3.0)]

    deduped = _dedupe_by_id(rows)

    by_id = {r["id"]: r for r in deduped}
    assert len(deduped) == 2
    assert by_id["x"]["valor"] == 2.0  # última ocorrência vence


def test_upsert_insere_na_primeira_execucao(db_session):
    inseridos, atualizados = _upsert_contratos(db_session, [_row("contrato-1", 100.0)])

    assert (inseridos, atualizados) == (1, 0)
    persisted = db_session.get(ContratoPNCP, "contrato-1")
    assert persisted is not None
    assert float(persisted.valor) == 100.0


def test_upsert_e_idempotente_reexecucao_nao_duplica(db_session):
    _upsert_contratos(db_session, [_row("contrato-2", 100.0)])

    # Reexecução com o mesmo id, valor mudou (ex.: retificação do contrato no PNCP).
    inseridos, atualizados = _upsert_contratos(db_session, [_row("contrato-2", 250.0)])

    assert (inseridos, atualizados) == (0, 1)
    todos = db_session.query(ContratoPNCP).filter(ContratoPNCP.id == "contrato-2").all()
    assert len(todos) == 1  # nenhuma duplicata
    assert float(todos[0].valor) == 250.0  # valor atualizado


def test_upsert_lote_misto_insercao_e_atualizacao(db_session):
    _upsert_contratos(db_session, [_row("contrato-3", 10.0)])

    inseridos, atualizados = _upsert_contratos(
        db_session, [_row("contrato-3", 20.0), _row("contrato-4", 30.0)]
    )

    assert (inseridos, atualizados) == (1, 1)


def test_upsert_lista_vazia_nao_falha(db_session):
    assert _upsert_contratos(db_session, []) == (0, 0)


# ---------------------------------------------------------------------------
# Janelas de data — a API recusa período > 365 dias (HTTP 422,
# "Período maior que 365 dias."), e o default do cliente cobre vários anos.
# ---------------------------------------------------------------------------


def _data_de_yyyymmdd(valor: str) -> datetime.date:
    """Converte o formato que o cliente manda ao PNCP de volta para `date`.

    Data pura, sem hora — `strptime` seria um datetime ingênuo à toa.
    """
    return datetime.date(int(valor[:4]), int(valor[4:6]), int(valor[6:8]))


class _FakeClientPorJanela:
    """Fake que registra o par (dataInicial, dataFinal) de cada chamada.

    O fake principal indexa respostas por `pagina`; aqui o que importa é o
    período pedido, então este guarda as janelas na ordem em que foram
    consultadas.
    """

    def __init__(self, **_kwargs: Any) -> None:
        self.janelas: list[tuple[str, str]] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def get(self, url: str, params: dict[str, Any] | None = None) -> _FakeResponse:
        p = params or {}
        self.janelas.append((p.get("dataInicial", ""), p.get("dataFinal", "")))
        return _FakeResponse(204)  # sem conteúdo: isola o teste da paginação


def _patch_por_janela(monkeypatch: pytest.MonkeyPatch) -> _FakeClientPorJanela:
    fake = _FakeClientPorJanela()
    monkeypatch.setattr(pncp_client.httpx, "AsyncClient", lambda *a, **k: fake)
    return fake


class TestJanelasDeData:
    def test_periodo_curto_vira_uma_janela_so(self):
        janelas = pncp_client.janelas_de_data(
            datetime.date(2024, 1, 1), datetime.date(2024, 3, 1)
        )
        assert janelas == [(datetime.date(2024, 1, 1), datetime.date(2024, 3, 1))]

    def test_nenhuma_janela_excede_o_limite_da_api(self):
        """A fronteira é `dataFinal - dataInicial <= 365`, medida contra a API
        real (365 → 200, 366 → 422). É sobre a diferença entre as datas, não
        sobre quantas datas a janela cobre."""
        janelas = pncp_client.janelas_de_data(
            datetime.date(2021, 4, 1), datetime.date(2026, 8, 7)
        )
        assert janelas, "período de 5 anos deveria gerar janelas"
        for inicio, fim in janelas:
            assert (fim - inicio).days <= 365

    def test_janelas_sao_contiguas_e_sem_sobreposicao(self):
        """Sobreposição traria o mesmo contrato duas vezes (o upsert absorveria,
        mas gastaria requisição numa API pública); lacuna perderia contrato
        publicado exatamente na fronteira."""
        janelas = pncp_client.janelas_de_data(
            datetime.date(2021, 4, 1), datetime.date(2026, 8, 7)
        )
        for (_, fim_anterior), (inicio_seguinte, _) in itertools.pairwise(janelas):
            assert inicio_seguinte == fim_anterior + datetime.timedelta(days=1)

    def test_cobre_o_periodo_inteiro_nas_pontas(self):
        inicio, fim = datetime.date(2021, 4, 1), datetime.date(2026, 8, 7)
        janelas = pncp_client.janelas_de_data(inicio, fim)
        assert janelas[0][0] == inicio
        assert janelas[-1][1] == fim

    def test_intervalo_invertido_nao_gera_janela(self):
        assert pncp_client.janelas_de_data(
            datetime.date(2024, 5, 1), datetime.date(2024, 1, 1)
        ) == []

    @pytest.mark.asyncio
    async def test_fetch_fatia_o_periodo_em_varias_chamadas(self, monkeypatch):
        """Regressão do 422: o cliente mandava o período inteiro numa requisição."""
        fake = _patch_por_janela(monkeypatch)

        await pncp_client.fetch_contratos(
            CNPJ_PREFEITURA_CASCAVEL,
            data_inicial=datetime.date(2021, 4, 1),
            data_final=datetime.date(2026, 8, 7),
        )

        assert len(fake.janelas) > 1, "período de 5 anos tem de virar várias chamadas"
        for inicio_str, fim_str in fake.janelas:
            inicio = _data_de_yyyymmdd(inicio_str)
            fim = _data_de_yyyymmdd(fim_str)
            assert (fim - inicio).days <= 365


# ---------------------------------------------------------------------------
# Retry: só para falha transitória.
# ---------------------------------------------------------------------------


class _FakeClientContando:
    """Conta requisições e devolve sempre o mesmo status."""

    def __init__(self, status: int, corpo: str = "", **_kwargs: Any) -> None:
        self._status = status
        self._corpo = corpo
        self.chamadas = 0

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def get(self, url: str, params: dict[str, Any] | None = None) -> _FakeResponse:
        self.chamadas += 1
        return _FakeResponse(self._status, text=self._corpo)


class TestRetrySoParaFalhaTransitoria:
    @pytest.mark.asyncio
    async def test_422_falha_na_primeira_sem_repetir(self, monkeypatch):
        """Erro de parâmetro não se resolve repetindo: a resposta é idêntica.

        Insistir com backoff exponencial só soma dezenas de segundos de espera e
        ainda esconde a mensagem de validação atrás de "falhou após N tentativas".
        """
        fake = _FakeClientContando(422, '{"message": "Período maior que 365 dias."}')
        monkeypatch.setattr(pncp_client.httpx, "AsyncClient", lambda *a, **k: fake)

        with pytest.raises(pncp_client.PncpParametroInvalidoError) as exc:
            await pncp_client.fetch_contratos(
                CNPJ_PREFEITURA_CASCAVEL,
                data_inicial=datetime.date(2024, 1, 1),
                data_final=datetime.date(2024, 6, 1),
            )

        assert fake.chamadas == 1, "422 não pode ser re-tentado"
        # O corpo tem de chegar ao operador — sem ele, vê-se só "422".
        assert "Período maior que 365 dias." in str(exc.value)

    @pytest.mark.asyncio
    async def test_429_continua_sendo_re_tentado(self, monkeypatch):
        """429 é pedido explícito para desacelerar, não erro de parâmetro."""
        fake = _FakeClientContando(429)
        monkeypatch.setattr(pncp_client.httpx, "AsyncClient", lambda *a, **k: fake)
        monkeypatch.setattr(pncp_client.asyncio, "sleep", _sleep_instantaneo)

        with pytest.raises(pncp_client.PncpClientError):
            await pncp_client.fetch_contratos(
                CNPJ_PREFEITURA_CASCAVEL,
                data_inicial=datetime.date(2024, 1, 1),
                data_final=datetime.date(2024, 6, 1),
            )

        assert fake.chamadas > 1, "429 deve ser re-tentado"

    @pytest.mark.asyncio
    async def test_500_continua_sendo_re_tentado(self, monkeypatch):
        fake = _FakeClientContando(500)
        monkeypatch.setattr(pncp_client.httpx, "AsyncClient", lambda *a, **k: fake)
        monkeypatch.setattr(pncp_client.asyncio, "sleep", _sleep_instantaneo)

        with pytest.raises(pncp_client.PncpClientError):
            await pncp_client.fetch_contratos(
                CNPJ_PREFEITURA_CASCAVEL,
                data_inicial=datetime.date(2024, 1, 1),
                data_final=datetime.date(2024, 6, 1),
            )

        assert fake.chamadas > 1, "5xx deve ser re-tentado"


async def _sleep_instantaneo(_segundos: float) -> None:
    """Evita que o backoff real (segundos) faça o teste demorar."""
    return
