"""Cliente da API do Portal da Transparência (CGU) para o CEIS e o CNEP.

CEIS = Cadastro de Empresas Inidôneas e Suspensas. CNEP = Cadastro Nacional de
Empresas Punidas (Lei 12.846/2013 — Lei Anticorrupção). São dois endpoints
distintos, mesmo formato de resposta — este cliente trata ambos com o mesmo
código, parametrizado por `cadastro` ("ceis" ou "cnep").

INSPEÇÃO AO VIVO — O QUE FOI CONFIRMADO E O QUE NÃO FOI
---------------------------------------------------------------------------
1. **A API exige chave** (`chave-api-dados` no header) — confirmado ao vivo, sem
   ambiguidade: `GET https://api.portaldatransparencia.gov.br/api-de-dados/ceis`
   sem header retorna `HTTP 401` com corpo
   `{"Erro na API":"Chave de API não informada! Para obter a chave acesse
   http://www.portaldatransparencia.gov.br/api-de-dados/cadastrar-email"}`.
   Nenhuma chave estava disponível neste ambiente (cadastro é manual, por
   e-mail, fora do alcance deste agente) — **nenhuma consulta com dados reais
   foi feita**. `PORTAL_TRANSPARENCIA_API_KEY` (ver `.env.example`) fica vazia
   até o usuário cadastrar uma chave própria.

2. **A alternativa de CSV aberto (sem chave) também foi avaliada e descartada**:
   `https://portaldatransparencia.gov.br/download-de-dados/ceis` serve uma
   página, mas os assets estáticos que ela carrega (`download-planilhas.js`,
   que dispara o download real) estão atrás de um desafio AWS WAF
   (`*.token.awswaf.com/.../challenge.js` + captcha) — confirmado ao vivo: o
   `GET` do script retorna uma página HTML de "Human Verification"
   (`HTTP 405`), não o JavaScript. Sem um navegador real resolvendo o captcha,
   não há como automatizar esse caminho a partir daqui. A chave de API
   continua sendo o único caminho viável para automação.

3. **Os nomes de campo abaixo, em contrapartida, ESTÃO confirmados ao vivo** —
   não são presumidos nem vêm de documentação de terceiros (diferente do caso
   do PNCP, ver `harvester/pncp/client.py`). `GET
   https://api.portaldatransparencia.gov.br/v3/api-docs` é o OpenAPI da própria
   API e, ao contrário dos endpoints de consulta, **não exige chave** — foi
   buscado ao vivo neste ambiente e retornou HTTP 200 com o schema completo.
   Os DTOs abaixo (`SancaoDTO`, `TipoSancaoDTO`, `OrgaoSancionadorDTO`,
   `PessoaDTO`, `SancionadoDTO`, `CodigoDescricaoDTO`) refletem exatamente
   `CeisDTO`/`CnepDTO` e os schemas aninhados desse documento — os dois têm a
   mesma forma. Os parâmetros de query (`codigoSancionado`, `nomeSancionado`,
   `orgaoSancionador`, `dataInicialSancao`, `dataFinalSancao`, `pagina`) e o
   header de autenticação (`chave-api-dados`) também vêm de lá, junto com a
   descrição oficial "Data ... (DD/MM/AAAA)" dos parâmetros de filtro por data.

4. **O que NÃO está confirmado**: um payload de resposta com dados reais (só o
   schema — ver item 1). Em particular, o formato dos campos de data da
   RESPOSTA (`dataInicioSancao`, `dataFimSancao`, tipados como `string` livre no
   OpenAPI, sem formato declarado) é inferido por convenção com o formato
   confirmado dos parâmetros de FILTRO da mesma API (DD/MM/AAAA) — `parse_data_sancao`
   tenta esse formato primeiro e cai para ISO como segunda tentativa, e loga
   (sem derrubar o registro) se nenhum dos dois bater. Tratar como best-effort
   até a primeira execução real, fora deste ambiente, confirmar ou corrigir.

PAGINAÇÃO
---------------------------------------------------------------------------
A API não documenta um total de registros/páginas na resposta (diferente do
PNCP) — só o parâmetro de entrada `pagina` (obrigatório, default 1). A
convenção adotada aqui, e a única sustentável sem um número total documentado,
é paginar até a página devolver uma lista vazia (`fetch_sancoes_cnpj`).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

BASE_URL_PADRAO = "https://api.portaldatransparencia.gov.br"
HEADER_CHAVE_API = "chave-api-dados"

# Cadastros suportados — mesmo formato de resposta, paths distintos (ver
# docstring do módulo).
Cadastro = Literal["ceis", "cnep"]
CADASTROS: tuple[Cadastro, ...] = ("ceis", "cnep")

# Backoff defensivo para 429 — a API não documenta rate limit explícito, mas
# uma falha aqui não pode abortar o lote inteiro (mesmo padrão de
# `harvester/receita/client.py` e `harvester/pncp/client.py`).
MAX_TENTATIVAS_429 = 3
BACKOFF_BASE_SEGUNDOS = 2.0
REQUEST_TIMEOUT_SEGUNDOS = 30.0

# Página máxima a percorrer por consulta — trava de segurança contra loop
# infinito caso a API pare de devolver lista vazia por algum motivo inesperado
# (nunca deveria disparar para uma consulta filtrada por um único CNPJ).
MAX_PAGINAS = 50


class ChaveApiAusenteOuInvalida(Exception):
    """HTTP 401 — sem `chave-api-dados` ou chave inválida (mesmo status para os dois
    casos, a API não distingue — ver item 1 da docstring do módulo)."""

    def __init__(self, cadastro: str):
        self.cadastro = cadastro
        super().__init__(
            f"API do Portal da Transparência ({cadastro}) recusou a requisição "
            "(HTTP 401) — chave-api-dados ausente ou inválida. Cadastre uma "
            "chave em https://api.portaldatransparencia.gov.br/ e defina "
            "PORTAL_TRANSPARENCIA_API_KEY no .env."
        )


class RateLimitExcedido(Exception):
    """HTTP 429 persistente após todas as tentativas de backoff."""

    def __init__(self, cadastro: str, codigo_sancionado: str, tentativas: int):
        self.cadastro = cadastro
        self.codigo_sancionado = codigo_sancionado
        self.tentativas = tentativas
        super().__init__(
            f"{cadastro}/{codigo_sancionado}: rate limit (429) após "
            f"{tentativas} tentativa(s)."
        )


class ErroConsultaSancoes(Exception):
    """Falha de rede/timeout/HTTP inesperado numa consulta individual.

    Deliberadamente genérica (mesmo padrão de `ErroConsultaCnpj` em
    `harvester/receita/client.py`) para que o chamador (`harvester/ceis_cnep/sync.py`)
    trate um conjunto fechado de exceções por CNPJ/cadastro, independente da
    causa concreta.
    """

    def __init__(self, cadastro: str, codigo_sancionado: str, causa: Exception):
        self.cadastro = cadastro
        self.codigo_sancionado = codigo_sancionado
        self.causa = causa
        super().__init__(
            f"{cadastro}/{codigo_sancionado}: falha na consulta ({causa!r})."
        )


# ---------------------------------------------------------------------------
# Schemas Pydantic — nomes de campo confirmados ao vivo contra o OpenAPI
# publicado em GET /v3/api-docs (ver item 3 da docstring do módulo).
# `extra="ignore"`: mesmo padrão de `harvester/receita/client.py` e
# `harvester/pncp/client.py` — a resposta real pode ter campos que este
# projeto não usa hoje.
# ---------------------------------------------------------------------------


class _CeisCnepModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class TipoSancaoDTO(_CeisCnepModel):
    descricaoResumida: str | None = None
    descricaoPortal: str | None = None


class OrgaoSancionadorDTO(_CeisCnepModel):
    nome: str | None = None
    siglaUf: str | None = None
    poder: str | None = None
    esfera: str | None = None


class CodigoDescricaoDTO(_CeisCnepModel):
    codigo: str | None = None
    descricao: str | None = None


class SancionadoDTO(_CeisCnepModel):
    nome: str | None = None
    codigoFormatado: str | None = None


class PessoaDTO(_CeisCnepModel):
    id: int | None = None
    cpfFormatado: str | None = None
    cnpjFormatado: str | None = None
    numeroInscricaoSocial: str | None = None
    nome: str | None = None
    razaoSocialReceita: str | None = None
    nomeFantasiaReceita: str | None = None
    # "J" (jurídica) ou "F" (física) — não documentado como enum no OpenAPI
    # (é `string` livre), mas é o único jeito de distinguir CNPJ de CPF quando
    # os dois campos formatados vêm nulos (ver `eh_pessoa_juridica`).
    tipo: str | None = None


class SancaoDTO(_CeisCnepModel):
    """Um item do array de resposta de `/api-de-dados/ceis` ou `/api-de-dados/cnep`
    — mesmo formato nos dois (`CeisDTO`/`CnepDTO` no OpenAPI da fonte).

    `id` é o identificador da SANÇÃO em si (não do CNPJ/empresa) — ver docstring de
    `db.enriquecimento.SancaoCeisCnep` sobre por que isso é a chave natural de upsert,
    junto com o cadastro de origem.
    """

    id: int
    dataInicioSancao: str | None = None
    dataFimSancao: str | None = None
    tipoSancao: TipoSancaoDTO | None = None
    fundamentacao: list[CodigoDescricaoDTO] = Field(default_factory=list)
    orgaoSancionador: OrgaoSancionadorDTO | None = None
    sancionado: SancionadoDTO | None = None
    pessoa: PessoaDTO | None = None


def eh_pessoa_juridica(sancao: SancaoDTO) -> bool:
    """CEIS/CNEP sancionam tanto empresas (CNPJ) quanto pessoas físicas (CPF) — esta
    tabela é só de empresas (escopo da tarefa), então uma sanção de pessoa física
    precisa ser identificável e descartada antes de gravar.

    Prioriza `pessoa.tipo == "J"` (campo explícito da própria fonte) quando presente;
    cai para "tem `cnpjFormatado` não vazio e não tem `cpfFormatado`" quando `tipo`
    vier nulo — defensivo, já que nenhum dos dois foi confirmado numa resposta real
    (ver item 4 da docstring do módulo).
    """
    if sancao.pessoa is None:
        return False
    if sancao.pessoa.tipo is not None:
        return sancao.pessoa.tipo.strip().upper() == "J"
    return bool(sancao.pessoa.cnpjFormatado) and not sancao.pessoa.cpfFormatado


def normalizar_cnpj(valor: str) -> str:
    return "".join(ch for ch in valor if ch.isdigit())


def parse_data_sancao(valor: str | None) -> date | None:
    """Ver item 4 da docstring do módulo: formato de resposta não confirmado ao vivo.
    Tenta DD/MM/AAAA (formato confirmado dos parâmetros de FILTRO da mesma API,
    convenção mais provável para a resposta) e cai para ISO (AAAA-MM-DD/datetime)
    como segunda tentativa antes de desistir e logar."""
    if not valor or not valor.strip():
        return None
    texto = valor.strip()
    partes = texto.split("/")
    if len(partes) == 3:
        try:
            dia, mes, ano = (int(p) for p in partes)
            return date(ano, mes, dia)
        except ValueError:
            pass
    try:
        return datetime.fromisoformat(texto.replace("Z", "+00:00")).date()
    except ValueError:
        logger.warning("Não foi possível parsear data do CEIS/CNEP: %r", valor)
        return None


async def _get_pagina(
    http_client: httpx.AsyncClient,
    *,
    cadastro: Cadastro,
    codigo_sancionado: str,
    pagina: int,
    api_key: str,
    base_url: str,
) -> list[SancaoDTO]:
    """Uma página de `/api-de-dados/<cadastro>`, filtrada por `codigoSancionado`.

    Levanta `ChaveApiAusenteOuInvalida` (401), `RateLimitExcedido` (429 persistente)
    ou `ErroConsultaSancoes` (qualquer outra falha) — nunca deixa uma exceção de
    `httpx` vazar direto (mesmo padrão de `harvester/receita/client.py`).
    """
    url = f"{base_url.rstrip('/')}/api-de-dados/{cadastro}"
    params = {"codigoSancionado": codigo_sancionado, "pagina": pagina}
    headers = {HEADER_CHAVE_API: api_key}
    ultimo_erro: Exception | None = None

    for tentativa in range(1, MAX_TENTATIVAS_429 + 1):
        try:
            response = await http_client.get(
                url, params=params, headers=headers, timeout=REQUEST_TIMEOUT_SEGUNDOS
            )
        except httpx.HTTPError as e:
            raise ErroConsultaSancoes(cadastro, codigo_sancionado, e) from e

        if response.status_code == 200:
            payload: list[dict[str, Any]] = response.json()
            return [SancaoDTO.model_validate(item) for item in payload]

        if response.status_code == 401:
            raise ChaveApiAusenteOuInvalida(cadastro)

        if response.status_code == 429:
            ultimo_erro = RateLimitExcedido(cadastro, codigo_sancionado, tentativa)
            if tentativa < MAX_TENTATIVAS_429:
                espera = _tempo_espera_429(response, tentativa)
                logger.warning(
                    "429 para %s/%s (tentativa %d/%d) — aguardando %.1fs.",
                    cadastro,
                    codigo_sancionado,
                    tentativa,
                    MAX_TENTATIVAS_429,
                    espera,
                )
                await asyncio.sleep(espera)
                continue
            raise ultimo_erro

        raise ErroConsultaSancoes(
            cadastro,
            codigo_sancionado,
            RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}"),
        )

    assert ultimo_erro is not None  # inalcançável — rede de segurança para o type checker
    raise ultimo_erro


def _tempo_espera_429(response: httpx.Response, tentativa: int) -> float:
    retry_after = response.headers.get("Retry-After")
    if retry_after is not None:
        try:
            return float(retry_after)
        except ValueError:
            pass
    return BACKOFF_BASE_SEGUNDOS**tentativa


async def fetch_sancoes_cnpj(
    http_client: httpx.AsyncClient,
    cnpj: str,
    cadastro: Cadastro,
    *,
    api_key: str,
    base_url: str = BASE_URL_PADRAO,
) -> list[SancaoDTO]:
    """Todas as sanções de um CNPJ num cadastro (CEIS ou CNEP), paginando até a API
    devolver uma página vazia (ver "PAGINAÇÃO" na docstring do módulo — a resposta
    não documenta um total, então esse é o único critério de parada sustentável).

    `cnpj`: 14 dígitos, com ou sem máscara (normalizado aqui) — o parâmetro da API
    é `codigoSancionado`, que aceita CNPJ ou CPF; este cliente só é chamado com CNPJ
    (o filtro de pessoa física acontece depois, em `eh_pessoa_juridica`/
    `harvester/ceis_cnep/sync.py`, sobre o que a API efetivamente devolveu).
    """
    cnpj_normalizado = normalizar_cnpj(cnpj)
    resultados: list[SancaoDTO] = []
    for pagina in range(1, MAX_PAGINAS + 1):
        pagina_resultados = await _get_pagina(
            http_client,
            cadastro=cadastro,
            codigo_sancionado=cnpj_normalizado,
            pagina=pagina,
            api_key=api_key,
            base_url=base_url,
        )
        if not pagina_resultados:
            break
        resultados.extend(pagina_resultados)
    else:
        logger.warning(
            "%s/%s: atingiu MAX_PAGINAS=%d sem página vazia — resultado pode estar "
            "incompleto.",
            cadastro,
            cnpj_normalizado,
            MAX_PAGINAS,
        )
    return resultados
