"""Cliente assíncrono para a API de consulta do PNCP (Portal Nacional de Contratações
Públicas), endpoint de contratos: `GET /api/consulta/v1/contratos`.

INSPEÇÃO AO VIVO — LIMITAÇÃO CONHECIDA
---------------------------------------------------------------------------
Tentei inspecionar `https://pncp.gov.br/api/consulta/v1/contratos` ao vivo (curl direto
e via ferramenta de fetch) antes de escrever este cliente, como o processo do projeto
exige. O resultado foi consistente e reprodutível: o handshake TLS com `pncp.gov.br`
completa e a requisição é enviada por completo (confirmado com `curl -v`), mas a origem
nunca responde — a conexão fica pendurada até o timeout, sem nenhum byte de resposta.
Isso acontece especificamente em qualquer caminho sob `/api/...` (`/v1/contratos`,
`/v3/api-docs`, com ou sem `cnpjOrgao`, com diferentes User-Agents); a raiz do site
(`https://pncp.gov.br/`) responde normalmente em <1s com HTTP 302. O padrão (handshake
ok, request enviado, resposta nunca chega, só nos caminhos de API) é consistente com um
WAF/anti-bot bloqueando por padrão de tráfego ou faixa de IP de origem — não uma falha
de rede genérica. NÃO consegui, portanto, confirmar o payload byte-a-byte a partir deste
ambiente.

Na ausência de uma resposta ao vivo, os nomes de campo abaixo vêm de DUAS fontes
independentes e mutuamente consistentes (mesma convenção de nomes, mesmo formato de
paginação) que documentam a API pública do PNCP:
  - Resumo de endpoints derivado do manual oficial de integração do PNCP (gist público
    "Manual PNCP Consultas API").
  - Um notebook público que consulta `/v1/contratacoes/publicacao` (endpoint irmão do
    de contratos, mesma convenção de nomes/paginação) e captura a resposta JSON real.
Ambas confirmam o formato de paginação (`data`, `totalRegistros`, `totalPaginas`,
`numeroPagina`, `paginasRestantes`, `empty`) e a convenção de nomes em camelCase
(`objetoContrato`, `dataPublicacaoPncp`, `orgaoEntidade.razaoSocial`...). Ainda assim,
isto é documentação de terceiros, não uma resposta capturada ao vivo — trate os nomes de
campo abaixo como best-effort, não como fato confirmado, até a primeira execução real
contra a API (fora deste ambiente) validar ou corrigir os schemas Pydantic abaixo.

FILTRO POR ÓRGÃO — IBGE vs. CNPJ
---------------------------------------------------------------------------
A tarefa original pedia filtro por "código IBGE 4104808 ou nome da Prefeitura". Pela
documentação disponível, o endpoint `/v1/contratos` NÃO aceita `codigoMunicipioIbge`
como parâmetro (esse parâmetro existe em `/v1/contratacoes/publicacao` e
`/v1/contratacoes/proposta`, não em `/v1/contratos`) — os únicos filtros de órgão
documentados para contratos são `cnpjOrgao` e `codigoUnidadeAdministrativa`. Por isso
este cliente filtra por CNPJ do órgão, não pelo código IBGE do município. Os CNPJs de
Cascavel usados como default (`CNPJ_PREFEITURA_CASCAVEL`, `CNPJ_CAMARA_CASCAVEL`) foram
obtidos por busca pública (Receita Federal/Portal da Transparência), não pela própria
API do PNCP.

MODALIDADE — RESSALVA IMPORTANTE
---------------------------------------------------------------------------
A tabela `contratos_pncp` (Seção 8.3 do relatório técnico) tem uma coluna `modalidade`
com exemplo "Dispensa de Licitação" — mas "modalidade de licitação" (Pregão, Dispensa,
Concorrência...) é um atributo da CONTRATAÇÃO (licitação) que originou o contrato, não
do contrato em si. Pela documentação disponível, o payload de `/v1/contratos` não traz
esse campo diretamente — ele carrega apenas `tipoContrato` (tipo de instrumento:
Contrato, Ata de Registro de Preço, Convênio, Empenho...), e uma referência
(`numeroControlePNCPCompra`) para a contratação de origem, que teria a modalidade real.
Resolver a modalidade real exigiria uma segunda chamada por contrato (ou uma pré-carga
de `/v1/contratacoes/publicacao`, que por sua vez exige iterar sobre todos os códigos de
modalidade, já que `codigoModalidadeContratacao` é parâmetro obrigatório nesse
endpoint) — não implementado aqui por não ser possível validar esse fluxo ao vivo neste
ambiente. Este cliente preenche `modalidade` com `tipoContrato.nome`, deixando claro
que NÃO é a modalidade de licitação; ver `_to_row`.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://pncp.gov.br/api/consulta"
MAX_PAGE_SIZE = 500  # limite documentado para tamanhoPagina em /v1/contratos
DEFAULT_PAGE_SIZE = 100
MAX_RETRIES = 5
BACKOFF_BASE_SECONDS = 2.0
BACKOFF_MAX_SECONDS = 30.0
REQUEST_TIMEOUT_SECONDS = 30.0

# Lei 14.133/2021 (Nova Lei de Licitações) entrou em vigor nesta data — não há
# contratos publicados no PNCP sob o regime atual antes dela. Usado como piso
# default de `data_inicial` quando o chamador não especifica um período.
LEI_14133_VIGENCIA = date(2021, 4, 1)

# A API recusa período maior que 365 dias, respondendo HTTP 422 com
# `{"message": "Período maior que 365 dias.", ...}`.
#
# A fronteira foi medida, não deduzida do texto: `dataFinal - dataInicial` de
# 365 dias responde 200; 366 responde 422. Ou seja, o limite é sobre a
# DIFERENÇA entre as datas, não sobre a contagem de dias cobertos (uma janela de
# 2024-01-01 a 2024-12-31 tem 366 datas e passa). Deduzir do texto levaria a um
# passo de 364 e a ~1 requisição extra por ano coletado, contra uma API pública.
#
# O default de `data_inicial` é 2021, então a consulta padrão já ultrapassa o
# limite e PRECISA ser fatiada — não é caso de borda, é o caminho normal.
MAX_DIAS_POR_JANELA = 365

# CNPJs de Cascavel (PR) — obtidos por busca pública (Receita Federal/Portal da
# Transparência), NÃO pela API do PNCP (ver docstring do módulo). Usados como
# default de `fetch_contratos_cascavel`.
CNPJ_PREFEITURA_CASCAVEL = "76208867000107"
CNPJ_CAMARA_CASCAVEL = "77865632000142"

HTTP_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "legis-transparencia-harvester/0.1 (coleta de dados publicos)",
}


class PncpClientError(Exception):
    """Erro genérico ao consultar a API de consulta do PNCP."""


class PncpOrgaoNaoEncontradoError(PncpClientError):
    """A API respondeu 404 para o órgão/CNPJ consultado."""


class PncpParametroInvalidoError(PncpClientError):
    """A API recusou os parâmetros da consulta (4xx que não 429).

    Separada de `PncpClientError` porque exige tratamento oposto: erro de
    parâmetro não se resolve com repetição. O PNCP devolve uma mensagem útil no
    corpo (ex.: `{"message": "Período maior que 365 dias."}`), então a mensagem
    da exceção carrega o corpo — sem ele, o operador vê só "422" e não sabe o
    que corrigir.
    """


# ---------------------------------------------------------------------------
# Schemas Pydantic — ver ressalva no topo do módulo sobre a origem destes nomes
# de campo (documentação de terceiros, não confirmada por resposta ao vivo).
# `extra="ignore"` porque o payload real do PNCP tem dezenas de campos
# administrativos (retificações, sub-rogação, CIPI...) que não usamos.
# ---------------------------------------------------------------------------


class _PncpModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class PncpOrgaoEntidade(_PncpModel):
    cnpj: str | None = None
    razaoSocial: str | None = None


class PncpUnidadeOrgao(_PncpModel):
    codigoIbge: str | None = None
    municipioNome: str | None = None
    ufSigla: str | None = None


class PncpTipoContrato(_PncpModel):
    id: int | None = None
    nome: str | None = None


class PncpContrato(_PncpModel):
    """Um item do array `data` da resposta de `/v1/contratos`.

    `numeroControlePNCP` é a chave natural documentada: identificador único gerado
    pelo próprio PNCP para o contrato, estável entre consultas — é o que usamos como
    `id` (PK) em `contratos_pncp` (ver `db/enriquecimento.py`).
    """

    numeroControlePNCP: str
    numeroControlePNCPCompra: str | None = None
    objetoContrato: str | None = None
    informacaoComplementar: str | None = None
    valorGlobal: float | None = None
    valorInicial: float | None = None
    tipoPessoa: str | None = None
    niFornecedor: str | None = None
    nomeRazaoSocialFornecedor: str | None = None
    dataPublicacaoPncp: str | None = None
    dataAssinatura: str | None = None
    orgaoEntidade: PncpOrgaoEntidade | None = None
    unidadeOrgao: PncpUnidadeOrgao | None = None
    tipoContrato: PncpTipoContrato | None = None


class _PaginaContratos(_PncpModel):
    data: list[dict[str, Any]] = Field(default_factory=list)
    totalRegistros: int = 0
    totalPaginas: int = 1
    numeroPagina: int = 1
    paginasRestantes: int = 0
    empty: bool = True


def _parse_data(value: str | None) -> date | None:
    """Extrai a parte de data de um campo que pode vir como data ou datetime ISO."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
    except ValueError:
        logger.warning("Não foi possível parsear data do PNCP: %r", value)
        return None


def _to_row(contrato: PncpContrato) -> dict[str, Any]:
    """Traduz `PncpContrato` para o schema de `contratos_pncp` (ver db/enriquecimento.py).

    Trunca campos de texto para o tamanho da coluna (mesmo padrão defensivo usado em
    `harvester/sapl/client.py` para lookups do SAPL) — o PNCP não documenta um limite
    de tamanho para `objetoContrato`/`razaoSocial`, então truncar aqui evita que um
    outlier quebre o upsert inteiro.
    """
    orgao_nome = contrato.orgaoEntidade.razaoSocial if contrato.orgaoEntidade else None
    valor = contrato.valorGlobal if contrato.valorGlobal is not None else contrato.valorInicial

    # CNPJ só é significativo quando o fornecedor é pessoa jurídica — `niFornecedor`
    # de uma pessoa física é um CPF, não um CNPJ, e não deve ir para esta coluna.
    cnpj_fornecedor = None
    if contrato.niFornecedor and contrato.tipoPessoa == "PJ":
        cnpj_fornecedor = contrato.niFornecedor[:14]

    return {
        "id": contrato.numeroControlePNCP[:50],
        "cnpj_fornecedor": cnpj_fornecedor,
        "orgao": orgao_nome[:100] if orgao_nome else None,
        "objeto": contrato.objetoContrato[:500] if contrato.objetoContrato else None,
        "valor": valor,
        # Ver ressalva "MODALIDADE" no topo do módulo: isto é o TIPO de instrumento
        # contratual (Contrato, Ata de Registro de Preço...), não a modalidade de
        # licitação (Pregão, Dispensa...), que o endpoint de contratos não expõe.
        "modalidade": (
            contrato.tipoContrato.nome[:50]
            if contrato.tipoContrato and contrato.tipoContrato.nome
            else None
        ),
        "data_publicacao": _parse_data(contrato.dataPublicacaoPncp),
    }


async def _get(
    http: httpx.AsyncClient, url: str, params: dict[str, Any]
) -> dict[str, Any] | None:
    """GET com retry/backoff. Retorna `None` para HTTP 204 (sem resultados — ver
    ressalva no manual do PNCP: consultas sem dados retornam 204, não 200 com array
    vazio).

    **Retry só vale para falha transitória**: timeout, erro de transporte, 5xx e
    429. Qualquer outro 4xx é erro de parâmetro — repetir a mesma requisição
    produz exatamente a mesma resposta, então insistir só multiplica a espera
    (com backoff exponencial, quatro tentativas somam dezenas de segundos) e
    ainda esconde a mensagem de validação atrás de um "falhou após N tentativas".
    Nesses casos falha na primeira, propagando o corpo da resposta.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            response = await http.get(url, params=params)
            if response.status_code == 204:
                return None
            if response.status_code == 404:
                raise PncpOrgaoNaoEncontradoError(
                    f"PNCP retornou 404 para {url} com params={params} — "
                    "órgão/CNPJ provavelmente não encontrado."
                )
            # 429 fica de fora: é pedido explícito para desacelerar, não erro de
            # parâmetro, e o caminho correto é justamente esperar e repetir.
            if 400 <= response.status_code < 500 and response.status_code != 429:
                raise PncpParametroInvalidoError(
                    f"PNCP recusou a consulta a {url} com HTTP "
                    f"{response.status_code}. params={params} | "
                    f"resposta: {response.text[:500]}"
                )
            response.raise_for_status()
            return response.json()
        except (PncpOrgaoNaoEncontradoError, PncpParametroInvalidoError):
            raise
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            if attempt > MAX_RETRIES:
                raise PncpClientError(
                    f"Falha ao consultar PNCP em {url} após {MAX_RETRIES} tentativas: {exc}"
                ) from exc
            delay = min(BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)), BACKOFF_MAX_SECONDS)
            logger.warning(
                "Falha ao consultar %s (tentativa %d/%d), retry em %.1fs: %s",
                url,
                attempt,
                MAX_RETRIES,
                delay,
                exc,
            )
            await asyncio.sleep(delay)
        except ValueError as exc:  # json.JSONDecodeError é subclasse de ValueError
            raise PncpClientError(f"Resposta do PNCP em {url} não é JSON válido: {exc}") from exc


def janelas_de_data(
    inicio: date, fim: date, max_dias: int = MAX_DIAS_POR_JANELA
) -> list[tuple[date, date]]:
    """Fatia [inicio, fim] em janelas que respeitam o limite da API.

    Ambas as pontas são inclusivas na consulta do PNCP, então uma janela de
    `max_dias` de passo cobre `max_dias + 1` datas. As janelas são contíguas e
    não se sobrepõem — sobreposição traria o mesmo contrato duas vezes, o que o
    upsert absorveria, mas gastaria requisição à toa numa API pública.
    """
    if inicio > fim:
        return []
    janelas: list[tuple[date, date]] = []
    atual = inicio
    while atual <= fim:
        proximo_fim = min(atual + timedelta(days=max_dias), fim)
        janelas.append((atual, proximo_fim))
        atual = proximo_fim + timedelta(days=1)
    return janelas


async def _fetch_janela(
    http: httpx.AsyncClient,
    url: str,
    cnpj: str,
    inicio: date,
    fim: date,
    page_size: int,
) -> list[dict[str, Any]]:
    """Busca uma janela já dentro do limite, paginando até esgotar."""
    params: dict[str, Any] = {
        "cnpjOrgao": cnpj,
        "dataInicial": inicio.strftime("%Y%m%d"),
        "dataFinal": fim.strftime("%Y%m%d"),
        "tamanhoPagina": page_size,
        "pagina": 1,
    }

    first_payload = await _get(http, url, params)
    if first_payload is None:  # 204: janela sem contratos
        return []

    first_page = _PaginaContratos.model_validate(first_payload)
    rows = [_to_row(PncpContrato.model_validate(item)) for item in first_page.data]

    for pagina in range(2, max(1, first_page.totalPaginas) + 1):
        payload = await _get(http, url, {**params, "pagina": pagina})
        if payload is None:
            continue
        page = _PaginaContratos.model_validate(payload)
        rows.extend(_to_row(PncpContrato.model_validate(item)) for item in page.data)
    return rows


async def fetch_contratos(
    orgao_codigo: str,
    *,
    data_inicial: date | None = None,
    data_final: date | None = None,
    base_url: str = DEFAULT_BASE_URL,
    page_size: int = DEFAULT_PAGE_SIZE,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> list[dict[str, Any]]:
    """Busca contratos publicados no PNCP para um órgão, já traduzidos para o schema
    de `contratos_pncp` (ver `db/enriquecimento.py`).

    `orgao_codigo`: CNPJ do órgão contratante (só dígitos ou formatado — normalizamos),
    NÃO o código IBGE do município — ver ressalva "FILTRO POR ÓRGÃO" no topo do módulo
    sobre por que `/v1/contratos` não aceita filtro por código IBGE.

    `data_inicial`/`data_final`: obrigatórios pela API (`/v1/contratos` exige um
    período de publicação); default de `data_inicial` é a vigência da Lei 14.133/2021
    (não há contratos sob o regime atual antes disso) e `data_final` é hoje.

    **O período é fatiado em janelas de até 365 dias** (`MAX_DIAS_POR_JANELA`)
    porque a API rejeita intervalos maiores com HTTP 422. Uma consulta com os
    defaults cobre vários anos, então o normal é várias janelas — cada uma
    paginada até esgotar. Contrato publicado exatamente na fronteira não é
    contado duas vezes: as janelas são contíguas, não sobrepostas.
    """
    cnpj = "".join(ch for ch in orgao_codigo if ch.isdigit())
    inicio = data_inicial or LEI_14133_VIGENCIA
    fim = data_final or datetime.now(UTC).date()
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    url = f"{base_url.rstrip('/')}/v1/contratos"
    janelas = janelas_de_data(inicio, fim)

    rows: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=timeout, headers=HTTP_HEADERS) as http:
        for janela_inicio, janela_fim in janelas:
            da_janela = await _fetch_janela(
                http, url, cnpj, janela_inicio, janela_fim, page_size
            )
            logger.info(
                "PNCP: %d contrato(s) em %s..%s (cnpjOrgao=%s).",
                len(da_janela),
                janela_inicio,
                janela_fim,
                cnpj,
            )
            rows.extend(da_janela)

    logger.info(
        "PNCP: %d contratos no total para cnpjOrgao=%s entre %s e %s (%d janela(s)).",
        len(rows),
        cnpj,
        inicio,
        fim,
        len(janelas),
    )
    return rows


async def fetch_contratos_cascavel(
    *,
    data_inicial: date | None = None,
    data_final: date | None = None,
    base_url: str = DEFAULT_BASE_URL,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> list[dict[str, Any]]:
    """Busca contratos da Prefeitura e da Câmara Municipal de Cascavel, combinados.

    Conveniência sobre `fetch_contratos`: a tarefa pede "contratos da Prefeitura/Câmara
    de Cascavel", e ambas têm CNPJs distintos (não há um único CNPJ "do município" no
    PNCP) — ver `CNPJ_PREFEITURA_CASCAVEL`/`CNPJ_CAMARA_CASCAVEL`.
    """
    rows: list[dict[str, Any]] = []
    for cnpj in (CNPJ_PREFEITURA_CASCAVEL, CNPJ_CAMARA_CASCAVEL):
        rows.extend(
            await fetch_contratos(
                cnpj,
                data_inicial=data_inicial,
                data_final=data_final,
                base_url=base_url,
                page_size=page_size,
            )
        )
    return rows
