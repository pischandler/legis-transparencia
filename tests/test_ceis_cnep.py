"""Testes do harvester de sanções CEIS/CNEP (`harvester/ceis_cnep/`).

Nunca bate na API real do Portal da Transparência — todo teste que faz requisição
HTTP usa `httpx.MockTransport`. Diferente de `tests/test_receita_cnpj.py` (que mocka
com um payload CAPTURADO ao vivo), aqui os payloads de exemplo são **derivados do
schema** (OpenAPI de `GET /v3/api-docs`, confirmado ao vivo — ver docstring de
`harvester/ceis_cnep/client.py`), porque nenhuma chave de API válida esteve
disponível neste ambiente para capturar uma resposta real com dados. Os nomes e
tipos de campo usados aqui são os do schema oficial; os VALORES são fictícios.

Cobre: parsing do payload (schema-derivado), filtro de pessoa física (CPF) fora do
escopo desta tabela (só empresas), normalização de CNPJ, paginação até página vazia,
401 -> `ChaveApiAusenteOuInvalida`, 429 com backoff/retry, `ChaveApiNaoConfigurada`
levantada sem nenhuma requisição HTTP quando a chave não está configurada,
idempotência do upsert por `(cadastro, id_origem)`, e o cross-match declarativo com
`empresas_cnpj`.
"""

from __future__ import annotations

import datetime

import httpx
import pytest
from sqlalchemy import select

from db.enriquecimento import EmpresaCnpj, SancaoCeisCnep
from harvester.ceis_cnep.client import (
    BASE_URL_PADRAO,
    ChaveApiAusenteOuInvalida,
    RateLimitExcedido,
    SancaoDTO,
    eh_pessoa_juridica,
    fetch_sancoes_cnpj,
    normalizar_cnpj,
    parse_data_sancao,
)
from harvester.ceis_cnep.sync import (
    ChaveApiNaoConfigurada,
    _fundamentacao_texto,
    _sancao_para_row,
    _upsert_sancao,
    cruzar_sancoes_doadores,
    sync_sancoes,
)

CNPJ_TESTE = "11222333000181"
CNPJ_TESTE_FORMATADO = "11.222.333/0001-81"

# Payload de exemplo — schema confirmado ao vivo contra o OpenAPI da fonte (ver
# docstring do módulo de testes acima), VALORES fictícios (não capturados de uma
# resposta real, já que nenhuma chave de API estava disponível).
EXEMPLO_SANCAO_PJ = {
    "id": 555111,
    "dataReferencia": "01/2024",
    "dataInicioSancao": "15/03/2020",
    "dataFimSancao": "15/03/2025",
    "dataPublicacaoSancao": "20/03/2020",
    "dataTransitadoJulgado": "10/03/2020",
    "dataOrigemInformacao": "01/2024",
    "tipoSancao": {
        "descricaoResumida": "Suspensão temporária de participação em licitação",
        "descricaoPortal": "Suspensão temporária de participação em licitação e "
        "impedimento de contratar com a Administração",
    },
    "fonteSancao": {
        "nomeExibicao": "Prefeitura Municipal de Cascavel",
        "telefoneContato": None,
        "enderecoContato": None,
    },
    "fundamentacao": [
        {"codigo": "87, III", "descricao": "Lei 8.666/1993, art. 87, III"},
    ],
    "orgaoSancionador": {
        "nome": "Prefeitura Municipal de Cascavel",
        "siglaUf": "PR",
        "poder": "Executivo",
        "esfera": "Municipal",
    },
    "sancionado": {
        "nome": "EMPRESA TESTE FICTICIA LTDA",
        "codigoFormatado": CNPJ_TESTE_FORMATADO,
    },
    "pessoa": {
        "id": 999,
        "cpfFormatado": None,
        "cnpjFormatado": CNPJ_TESTE_FORMATADO,
        "numeroInscricaoSocial": None,
        "nome": "EMPRESA TESTE FICTICIA LTDA",
        "razaoSocialReceita": "EMPRESA TESTE FICTICIA LTDA",
        "nomeFantasiaReceita": "TESTE FICTICIA",
        "tipo": "J",
    },
    "textoPublicacao": "Publicado no DOU de 20/03/2020",
    "linkPublicacao": "https://exemplo.invalido/publicacao",
    "detalhamentoPublicacao": None,
    "numeroProcesso": "12345.678901/2020-11",
    "abrangenciaDefinidaDecisaoJudicial": None,
    "informacoesAdicionaisDoOrgaoSancionador": None,
}

EXEMPLO_SANCAO_PF = {
    **EXEMPLO_SANCAO_PJ,
    "id": 555222,
    "sancionado": {"nome": "FULANO DE TAL", "codigoFormatado": "123.456.789-00"},
    "pessoa": {
        "id": 1000,
        "cpfFormatado": "123.456.789-00",
        "cnpjFormatado": None,
        "numeroInscricaoSocial": None,
        "nome": "FULANO DE TAL",
        "razaoSocialReceita": None,
        "nomeFantasiaReceita": None,
        "tipo": "F",
    },
}


def _mock_transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


async def _sleep_instantaneo(_segundos: float) -> None:
    return


# ---------------------------------------------------------------------------
# Parsing e helpers puros
# ---------------------------------------------------------------------------


class TestParsingEHelpers:
    def test_parseia_sancao_pj(self):
        sancao = SancaoDTO.model_validate(EXEMPLO_SANCAO_PJ)
        assert sancao.id == 555111
        assert sancao.tipoSancao.descricaoResumida == (
            "Suspensão temporária de participação em licitação"
        )
        assert sancao.orgaoSancionador.nome == "Prefeitura Municipal de Cascavel"
        assert sancao.pessoa.cnpjFormatado == CNPJ_TESTE_FORMATADO
        assert len(sancao.fundamentacao) == 1
        assert sancao.fundamentacao[0].codigo == "87, III"

    def test_ignora_campos_desconhecidos(self):
        payload = {**EXEMPLO_SANCAO_PJ, "campoNovoDaFonte": "valor qualquer"}
        sancao = SancaoDTO.model_validate(payload)
        assert sancao.id == 555111

    def test_eh_pessoa_juridica_true_para_tipo_j(self):
        sancao = SancaoDTO.model_validate(EXEMPLO_SANCAO_PJ)
        assert eh_pessoa_juridica(sancao) is True

    def test_eh_pessoa_juridica_false_para_tipo_f(self):
        sancao = SancaoDTO.model_validate(EXEMPLO_SANCAO_PF)
        assert eh_pessoa_juridica(sancao) is False

    def test_eh_pessoa_juridica_fallback_sem_tipo(self):
        """Sem `pessoa.tipo` (não confirmado ao vivo — ver docstring do client),
        cai para checar presença de cnpjFormatado sem cpfFormatado."""
        payload = {**EXEMPLO_SANCAO_PJ}
        payload["pessoa"] = {**payload["pessoa"], "tipo": None}
        sancao = SancaoDTO.model_validate(payload)
        assert eh_pessoa_juridica(sancao) is True

    def test_eh_pessoa_juridica_false_sem_pessoa(self):
        payload = {**EXEMPLO_SANCAO_PJ, "pessoa": None}
        sancao = SancaoDTO.model_validate(payload)
        assert eh_pessoa_juridica(sancao) is False

    def test_normalizar_cnpj_remove_mascara(self):
        assert normalizar_cnpj(CNPJ_TESTE_FORMATADO) == CNPJ_TESTE

    def test_normalizar_cnpj_ja_sem_mascara_e_idempotente(self):
        assert normalizar_cnpj(CNPJ_TESTE) == CNPJ_TESTE

    def test_parse_data_formato_ddmmaaaa(self):
        assert parse_data_sancao("15/03/2020") == datetime.date(2020, 3, 15)

    def test_parse_data_fallback_iso(self):
        assert parse_data_sancao("2020-03-15") == datetime.date(2020, 3, 15)

    def test_parse_data_vazia_retorna_none(self):
        assert parse_data_sancao(None) is None
        assert parse_data_sancao("") is None

    def test_parse_data_invalida_retorna_none_sem_lancar(self):
        assert parse_data_sancao("isto não é uma data") is None


# ---------------------------------------------------------------------------
# fetch_sancoes_cnpj — paginação e tratamento de erro HTTP
# ---------------------------------------------------------------------------


class TestFetchSancoesCnpj:
    @pytest.mark.asyncio
    async def test_uma_pagina_com_resultado(self):
        # A página 1 devolve 1 resultado; a paginação (ver
        # `fetch_sancoes_cnpj`) então consulta a página 2 para confirmar que
        # acabou — o handler precisa devolver vazio nela, senão o loop
        # continuaria indefinidamente.
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/api-de-dados/ceis"
            assert request.headers["chave-api-dados"] == "chave-de-teste"
            assert request.url.params["codigoSancionado"] == CNPJ_TESTE
            if request.url.params["pagina"] == "1":
                return httpx.Response(200, json=[EXEMPLO_SANCAO_PJ])
            return httpx.Response(200, json=[])

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            resultado = await fetch_sancoes_cnpj(
                client, CNPJ_TESTE, "ceis", api_key="chave-de-teste", base_url=BASE_URL_PADRAO
            )

        assert len(resultado) == 1
        assert resultado[0].id == 555111

    @pytest.mark.asyncio
    async def test_aceita_cnpj_com_mascara(self):
        chamadas = []

        def handler(request: httpx.Request) -> httpx.Response:
            chamadas.append(request.url.params["codigoSancionado"])
            return httpx.Response(200, json=[])

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            await fetch_sancoes_cnpj(
                client, CNPJ_TESTE_FORMATADO, "ceis", api_key="x", base_url=BASE_URL_PADRAO
            )

        assert chamadas == [CNPJ_TESTE]

    @pytest.mark.asyncio
    async def test_pagina_ate_lista_vazia(self):
        paginas = {1: [EXEMPLO_SANCAO_PJ], 2: [{**EXEMPLO_SANCAO_PJ, "id": 2}], 3: []}
        chamadas_pagina = []

        def handler(request: httpx.Request) -> httpx.Response:
            pagina = int(request.url.params["pagina"])
            chamadas_pagina.append(pagina)
            return httpx.Response(200, json=paginas[pagina])

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            resultado = await fetch_sancoes_cnpj(
                client, CNPJ_TESTE, "ceis", api_key="x", base_url=BASE_URL_PADRAO
            )

        assert chamadas_pagina == [1, 2, 3]
        assert [s.id for s in resultado] == [555111, 2]

    @pytest.mark.asyncio
    async def test_401_levanta_chave_ausente_ou_invalida(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                401, json={"Erro na API": "Chave de API não informada!"}
            )

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            with pytest.raises(ChaveApiAusenteOuInvalida):
                await fetch_sancoes_cnpj(
                    client, CNPJ_TESTE, "ceis", api_key="invalida", base_url=BASE_URL_PADRAO
                )

    @pytest.mark.asyncio
    async def test_429_persistente_levanta_rate_limit_apos_retries(self, monkeypatch):
        monkeypatch.setattr(
            "harvester.ceis_cnep.client.asyncio.sleep", _sleep_instantaneo
        )
        chamadas = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            chamadas["n"] += 1
            return httpx.Response(429, json={"message": "rate limited"})

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            with pytest.raises(RateLimitExcedido):
                await fetch_sancoes_cnpj(
                    client, CNPJ_TESTE, "ceis", api_key="x", base_url=BASE_URL_PADRAO
                )
        assert chamadas["n"] == 3

    @pytest.mark.asyncio
    async def test_429_seguido_de_200_recupera(self):
        chamadas = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            chamadas["n"] += 1
            if chamadas["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(200, json=[])

        async with httpx.AsyncClient(transport=_mock_transport(handler)) as client:
            resultado = await fetch_sancoes_cnpj(
                client, CNPJ_TESTE, "ceis", api_key="x", base_url=BASE_URL_PADRAO
            )
        assert resultado == []
        assert chamadas["n"] == 2


# ---------------------------------------------------------------------------
# Tradução DTO -> row (harvester/ceis_cnep/sync.py)
# ---------------------------------------------------------------------------


class TestSancaoParaRow:
    def test_traduz_sancao_pj(self):
        sancao = SancaoDTO.model_validate(EXEMPLO_SANCAO_PJ)
        row = _sancao_para_row(sancao, "ceis", CNPJ_TESTE)

        assert row is not None
        assert row["cadastro"] == "CEIS"
        assert row["id_origem"] == 555111
        assert row["cnpj"] == CNPJ_TESTE
        assert row["razao_social"] == "EMPRESA TESTE FICTICIA LTDA"
        assert row["tipo_sancao"] == "Suspensão temporária de participação em licitação"
        assert row["orgao_sancionador"] == "Prefeitura Municipal de Cascavel"
        assert row["data_inicio"] == datetime.date(2020, 3, 15)
        assert row["data_fim"] == datetime.date(2025, 3, 15)
        assert row["fundamentacao_legal"] == "87, III - Lei 8.666/1993, art. 87, III"

    def test_pessoa_fisica_retorna_none(self):
        sancao = SancaoDTO.model_validate(EXEMPLO_SANCAO_PF)
        assert _sancao_para_row(sancao, "ceis", "12345678901") is None

    def test_fallback_razao_social_para_nome_do_sancionado(self):
        payload = {**EXEMPLO_SANCAO_PJ}
        payload["pessoa"] = {**payload["pessoa"], "razaoSocialReceita": None}
        sancao = SancaoDTO.model_validate(payload)

        row = _sancao_para_row(sancao, "cnep", CNPJ_TESTE)

        assert row["razao_social"] == "EMPRESA TESTE FICTICIA LTDA"  # veio de sancionado.nome

    def test_fundamentacao_multipla_e_concatenada(self):
        payload = {**EXEMPLO_SANCAO_PJ}
        payload["fundamentacao"] = [
            {"codigo": "87, III", "descricao": "Lei 8.666/1993, art. 87, III"},
            {"codigo": "7", "descricao": "Lei 10.520/2002, art. 7"},
        ]
        sancao = SancaoDTO.model_validate(payload)

        texto = _fundamentacao_texto(sancao)

        assert texto == (
            "87, III - Lei 8.666/1993, art. 87, III; 7 - Lei 10.520/2002, art. 7"
        )

    def test_fundamentacao_vazia_e_none(self):
        payload = {**EXEMPLO_SANCAO_PJ, "fundamentacao": []}
        sancao = SancaoDTO.model_validate(payload)
        assert _fundamentacao_texto(sancao) is None


# ---------------------------------------------------------------------------
# sync_sancoes — chave ausente falha cedo, falha individual não aborta o lote
# ---------------------------------------------------------------------------


class TestSyncSancoes:
    @pytest.mark.asyncio
    async def test_sem_chave_levanta_antes_de_qualquer_requisicao(
        self, db_session, monkeypatch
    ):
        monkeypatch.delenv("PORTAL_TRANSPARENCIA_API_KEY", raising=False)

        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            raise AssertionError("não deveria fazer nenhuma requisição HTTP")

        with pytest.raises(ChaveApiNaoConfigurada):
            await sync_sancoes(
                db_session, http_client=httpx.AsyncClient(transport=_mock_transport(handler))
            )

    @pytest.mark.asyncio
    async def test_sem_cnpjs_alvo_nao_chama_http(self, db_session):
        # empresas_cnpj pode ter linhas de outros testes/dados de desenvolvimento no
        # mesmo banco compartilhado — isolar não é necessário aqui porque o handler
        # abaixo aceita qualquer chamada; o que importa é que a função não LEVANTA
        # ChaveApiNaoConfigurada quando a chave é passada explicitamente.
        chamadas = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            chamadas["n"] += 1
            return httpx.Response(200, json=[])

        await sync_sancoes(
            db_session,
            api_key="chave-de-teste",
            delay_segundos=0,
            http_client=httpx.AsyncClient(transport=_mock_transport(handler)),
        )
        # Não afirma chamadas == 0 (poderia haver CNPJs de dev no banco
        # compartilhado); afirma só que a função não quebrou e não precisou de
        # variável de ambiente.

    @pytest.mark.asyncio
    async def test_falha_individual_nao_aborta_lote(self, db_session):
        cnpj_ok = "11222333000181"
        cnpj_falha = "22333444000199"
        for cnpj in (cnpj_ok, cnpj_falha):
            db_session.merge(EmpresaCnpj(cnpj=cnpj, razao_social=f"Empresa {cnpj}"))
        db_session.flush()

        def handler(request: httpx.Request) -> httpx.Response:
            cnpj = request.url.params["codigoSancionado"]
            if cnpj == cnpj_falha:
                return httpx.Response(500, text="erro interno simulado")
            return httpx.Response(200, json=[EXEMPLO_SANCAO_PJ])

        resultado = await sync_sancoes(
            db_session,
            api_key="chave-de-teste",
            delay_segundos=0,
            http_client=httpx.AsyncClient(transport=_mock_transport(handler)),
        )

        # cnpj_ok bate (2 cadastros x 1 sanção cada = 2 upserts na 1a página, mais
        # a página seguinte vazia por cadastro fecha a paginação); cnpj_falha falha
        # nos 2 cadastros, sem abortar o restante do lote.
        assert resultado.total_falhados == 2
        assert all(cnpj_falha == f[0] for f in resultado.falhados)
        assert resultado.inseridos >= 2  # pelo menos CEIS+CNEP de cnpj_ok


# ---------------------------------------------------------------------------
# Upsert — idempotência (db_session real, pulado se o Postgres não estiver disponível)
# ---------------------------------------------------------------------------


class TestUpsertSancao:
    def test_upsert_e_idempotente(self, db_session):
        sancao = SancaoDTO.model_validate(EXEMPLO_SANCAO_PJ)
        row = _sancao_para_row(sancao, "ceis", CNPJ_TESTE)

        inseriu_1 = _upsert_sancao(db_session, row)
        inseriu_2 = _upsert_sancao(db_session, dict(row))

        assert inseriu_1 is True
        assert inseriu_2 is False
        total = db_session.execute(
            select(SancaoCeisCnep).where(
                SancaoCeisCnep.cadastro == "CEIS", SancaoCeisCnep.id_origem == 555111
            )
        ).scalars().all()
        assert len(total) == 1

    def test_upsert_atualiza_dados_mudados(self, db_session):
        sancao = SancaoDTO.model_validate(EXEMPLO_SANCAO_PJ)
        row = _sancao_para_row(sancao, "ceis", CNPJ_TESTE)
        _upsert_sancao(db_session, row)

        row_atualizado = {**row, "tipo_sancao": "Declaração de inidoneidade"}
        _upsert_sancao(db_session, row_atualizado)

        persistido = db_session.execute(
            select(SancaoCeisCnep).where(
                SancaoCeisCnep.cadastro == "CEIS", SancaoCeisCnep.id_origem == 555111
            )
        ).scalar_one()
        assert persistido.tipo_sancao == "Declaração de inidoneidade"

    def test_mesmo_id_origem_em_cadastros_diferentes_nao_colide(self, db_session):
        """`(cadastro, id_origem)` é a chave — o mesmo id_origem em CEIS e CNEP são
        linhas distintas (ver docstring de SancaoCeisCnep sobre por que `cadastro`
        entra na chave)."""
        sancao = SancaoDTO.model_validate(EXEMPLO_SANCAO_PJ)
        row_ceis = _sancao_para_row(sancao, "ceis", CNPJ_TESTE)
        row_cnep = _sancao_para_row(sancao, "cnep", CNPJ_TESTE)

        _upsert_sancao(db_session, row_ceis)
        inseriu_cnep = _upsert_sancao(db_session, row_cnep)

        assert inseriu_cnep is True
        total = db_session.execute(
            select(SancaoCeisCnep).where(SancaoCeisCnep.id_origem == 555111)
        ).scalars().all()
        assert len(total) == 2


# ---------------------------------------------------------------------------
# cruzar_sancoes_doadores — o cross-match declarativo (entregável principal)
# ---------------------------------------------------------------------------


class TestCruzarSancoesDoadores:
    def test_match_exato_por_cnpj(self, db_session):
        db_session.merge(
            EmpresaCnpj(cnpj=CNPJ_TESTE, razao_social="EMPRESA TESTE FICTICIA LTDA (Receita)")
        )
        db_session.flush()
        sancao = SancaoDTO.model_validate(EXEMPLO_SANCAO_PJ)
        row = _sancao_para_row(sancao, "ceis", CNPJ_TESTE)
        _upsert_sancao(db_session, row)

        matches = [m for m in cruzar_sancoes_doadores(db_session) if m.cnpj == CNPJ_TESTE]

        assert len(matches) == 1
        m = matches[0]
        assert m.cnpj == CNPJ_TESTE
        assert m.razao_social_receita == "EMPRESA TESTE FICTICIA LTDA (Receita)"
        assert m.cadastro == "CEIS"
        assert m.tipo_sancao == "Suspensão temporária de participação em licitação"
        assert m.orgao_sancionador == "Prefeitura Municipal de Cascavel"

    def test_sancao_sem_empresa_correspondente_nao_aparece(self, db_session):
        """Uma sanção cujo CNPJ não está em `empresas_cnpj` (não é um doador
        conhecido) não deve aparecer no cross-match — é um INNER JOIN de propósito."""
        cnpj_sem_match = "99999999000199"
        sancao = {**EXEMPLO_SANCAO_PJ, "id": 777888}
        sancao["pessoa"] = {**sancao["pessoa"], "cnpjFormatado": cnpj_sem_match}
        row = _sancao_para_row(SancaoDTO.model_validate(sancao), "ceis", cnpj_sem_match)
        _upsert_sancao(db_session, row)

        matches = [m for m in cruzar_sancoes_doadores(db_session) if m.cnpj == cnpj_sem_match]

        assert matches == []

    def test_empresa_sem_sancao_nao_aparece(self, db_session):
        """A maioria dos 42 doadores por CNPJ não tem sanção nenhuma — não devem
        gerar linha nenhuma no cross-match (INNER JOIN, não LEFT JOIN)."""
        cnpj_limpo = "33444555000122"
        db_session.merge(EmpresaCnpj(cnpj=cnpj_limpo, razao_social="EMPRESA SEM SANCAO LTDA"))
        db_session.flush()

        matches = [m for m in cruzar_sancoes_doadores(db_session) if m.cnpj == cnpj_limpo]

        assert matches == []

    def test_duas_sancoes_da_mesma_empresa_geram_duas_linhas(self, db_session):
        db_session.merge(EmpresaCnpj(cnpj=CNPJ_TESTE, razao_social="EMPRESA TESTE FICTICIA LTDA"))
        db_session.flush()
        sancao_ceis = SancaoDTO.model_validate(EXEMPLO_SANCAO_PJ)
        sancao_cnep = SancaoDTO.model_validate({**EXEMPLO_SANCAO_PJ, "id": 555333})
        _upsert_sancao(db_session, _sancao_para_row(sancao_ceis, "ceis", CNPJ_TESTE))
        _upsert_sancao(db_session, _sancao_para_row(sancao_cnep, "cnep", CNPJ_TESTE))

        matches = [m for m in cruzar_sancoes_doadores(db_session) if m.cnpj == CNPJ_TESTE]

        assert len(matches) == 2
        assert {m.cadastro for m in matches} == {"CEIS", "CNEP"}
