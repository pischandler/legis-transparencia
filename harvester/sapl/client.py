"""Cliente assíncrono para a API REST do SAPL (Interlegis).

Testado contra https://sapl.cascavel.pr.leg.br/api/. A API pagina no formato
`{"pagination": {...}, "results": [...]}`, com `page_size` máximo de 100 aceito
pelo servidor. Este cliente resolve a paginação automaticamente — por padrão
buscando uma página por vez, já que instâncias SAPL hospedadas de forma modesta
bloqueiam rajadas de requisições concorrentes (ver `DEFAULT_MAX_CONCURRENCY`) —
e valida cada registro com um schema Pydantic, a validação de schema da camada
Staging descrita na Seção 5.1 de `docs/relatorio-tecnico.md`.

Recebe a URL base da instância como parâmetro (não hardcoded), para reuso direto
em outras câmaras SAPL nas Fases 2 e 3, conforme CLAUDE.md.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import date, datetime
from typing import Any, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field
from tqdm import tqdm

logger = logging.getLogger(__name__)

MAX_PAGE_SIZE = 100  # limite aceito pela API do SAPL
MAX_RETRIES = 8
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_MAX_SECONDS = 20.0
# Instâncias do SAPL costumam rodar em hospedagem modesta. Confirmado
# empiricamente contra Cascavel: uma única requisição sequencial nunca falha
# (testado a 0,2s de intervalo, 40 páginas seguidas, 0 erros), mas 3
# requisições simultâneas derrubam a origem em 503 por vários segundos —
# sugere um WAF/limite de conexões concorrentes por IP, não de taxa. Por isso
# a concorrência padrão é 1; aumentar é seguro apenas em instâncias já
# validadas como mais robustas (Fases 2/3).
DEFAULT_MAX_CONCURRENCY = 1
MIN_REQUEST_INTERVAL_SECONDS = 0.2
# Identifica o cliente honestamente como o que é — um harvester automatizado
# de dados públicos, não um navegador. Ver docs/relatorio-tecnico.md Seção 9
# ("respeitar limites técnicos e éticos de coleta"): mascarar User-Agent para
# se passar por um navegador é evasão de detecção, não é compatível com o
# projeto, e pode até ser contraproducente se o WAF de origem correlacionar
# User-Agent com o padrão real da requisição.
HTTP_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "legis-transparencia-harvester/0.1 (coleta de dados legislativos publicos)",
}


class _SaplModel(BaseModel):
    """Base dos schemas de resposta do SAPL.

    `extra="ignore"` porque cada endpoint retorna dezenas de campos administrativos
    (metadata, link_detail_backend, ip, user, __str__...) que não fazem parte do
    schema núcleo — só validamos e expomos os campos que o pipeline consome.
    """

    model_config = ConfigDict(extra="ignore")


class SaplParlamentar(_SaplModel):
    id: int
    nome_completo: str
    nome_parlamentar: str | None = None
    sexo: str | None = None
    email: str | None = None
    ativo: bool | None = None
    fotografia: str | None = None


class SaplMateriaLegislativa(_SaplModel):
    id: int
    tipo: int | None = None
    numero: int | None = None
    ano: int | None = None
    ementa: str | None = None
    indexacao: str | None = None
    data_apresentacao: date | None = None
    texto_original: str | None = None


class SaplSessaoPlenaria(_SaplModel):
    id: int
    data_inicio: date | None = None
    tipo: int | None = None
    legislatura: int | None = None


class SaplSessaoPlenariaPresenca(_SaplModel):
    id: int
    sessao_plenaria: int
    parlamentar: int


class SaplPresencaOrdemDia(_SaplModel):
    # Mesma forma de SaplSessaoPlenariaPresenca, mas do endpoint
    # sessao/presencaordemdia — presença durante a ordem do dia (hora de votar),
    # não a sessão inteira. Modelo próprio por serem conceitos distintos.
    id: int
    sessao_plenaria: int
    parlamentar: int


class SaplRegistroVotacao(_SaplModel):
    id: int
    numero_votos_sim: int | None = None
    numero_votos_nao: int | None = None
    numero_abstencoes: int | None = None
    data_hora: datetime | None = None
    tipo_resultado_votacao: int | None = None
    materia: int | None = None
    ordem: int | None = None
    expediente: int | None = None


class SaplVotoParlamentar(_SaplModel):
    id: int
    voto: str | None = None
    votacao: int
    parlamentar: int


class SaplAutoria(_SaplModel):
    id: int
    # `autor` NÃO é o id do parlamentar — é o id de `base/autor` (ver
    # `SaplAutor` abaixo), uma tabela de autoria polimórfica que também cobre
    # comissões, bancadas, poder executivo etc. Resolver o parlamentar real
    # exige um segundo lookup por `SaplAutor.object_id` quando `tipo` é
    # "Parlamentar". Ver `harvester/sapl/sync.py::_sync_autorias`.
    autor: int
    materia: int
    primeiro_autor: bool | None = None


# tipo=1 em `base/tipoautor` é "Parlamentar" (confirmado ao vivo contra
# https://sapl.cascavel.pr.leg.br/api/base/tipoautor/). Os demais tipos
# (Comissao=2, Poder Executivo=8, Bancada/Bloco Parlamentar=7/12 etc.) não
# correspondem a um `Parlamentar` individual e ficam fora do escopo da tabela
# `autorias` (que só modela autoria por parlamentar).
TIPO_AUTOR_PARLAMENTAR = 1


class SaplAutor(_SaplModel):
    """Registro de `base/autor` — quem pode assinar uma autoria no SAPL.

    Tabela polimórfica: `tipo` indica a natureza do autor (parlamentar,
    comissão, bancada, poder executivo...) e `object_id` é o id do registro
    correspondente NA TABELA DAQUELE TIPO — só tem o significado de "id do
    parlamentar" quando `tipo == TIPO_AUTOR_PARLAMENTAR`.
    """

    id: int
    tipo: int | None = None
    object_id: int | None = None


class SaplLegislatura(_SaplModel):
    id: int
    numero: int
    data_inicio: date | None = None
    data_fim: date | None = None


class SaplPartido(_SaplModel):
    id: int
    sigla: str
    nome: str | None = None


class SaplFiliacao(_SaplModel):
    id: int
    parlamentar: int
    partido: int
    data: date | None = None
    # data_desfiliacao nula = filiação ainda vigente (parlamentar segue no partido).
    data_desfiliacao: date | None = None


class SaplMandato(_SaplModel):
    id: int
    parlamentar: int
    legislatura: int
    coligacao: int | None = None
    titular: bool | None = None
    data_inicio_mandato: date | None = None
    data_fim_mandato: date | None = None
    votos_recebidos: int | None = None


class SaplComissao(_SaplModel):
    id: int
    nome: str
    sigla: str | None = None
    tipo: int | None = None
    ativa: bool | None = None


class SaplNormaJuridica(_SaplModel):
    id: int
    tipo: int | None = None
    # `numero` vem como string na origem ("203", "7963") — preservado como texto.
    numero: str | None = None
    ano: int | None = None
    data: date | None = None
    ementa: str | None = None
    # matéria de origem (pode ser nula p/ normas sem projeto de origem no SAPL).
    materia: int | None = None
    texto_integral: str | None = None


class SaplTramitacao(_SaplModel):
    id: int
    materia: int
    data_tramitacao: date | None = None
    status: int | None = None
    # Só a unidade ATUAL (onde a matéria está) é modelada em `tramitacoes`
    # (ver Tabela 6, docs/relatorio-tecnico.md) — `unidade_tramitacao_destino`
    # não tem coluna correspondente no schema núcleo.
    unidade_tramitacao_local: int | None = None


# ---------------------------------------------------------------------------
# Schemas auxiliares — usados internamente pelo sync.py para resolver vínculos
# que a API não expõe diretamente (ex.: RegistroVotacao não referencia a sessão
# plenária; isso só existe em OrdemDia/ExpedienteMateria) e para traduzir campos
# de lookup (tipo de matéria, tipo de sessão, resultado de votação) de ID para
# texto legível. Não correspondem a tabelas núcleo por si só.
# ---------------------------------------------------------------------------


class SaplOrdemDiaRef(_SaplModel):
    id: int
    sessao_plenaria: int | None = None


class SaplExpedienteMateriaRef(_SaplModel):
    id: int
    sessao_plenaria: int | None = None


class _TipoLookup(_SaplModel):
    id: int
    nome: str | None = None
    descricao: str | None = None


class _UnidadeTramitacaoLookup(_SaplModel):
    """`materia/unidadetramitacao` não expõe `nome`/`descricao` — é uma tabela
    polimórfica (comissão, órgão ou parlamentar) cujo único campo com o nome
    já resolvido pro humano ler é o `__str__` que a própria API calcula."""

    id: int
    resumo: str | None = Field(default=None, alias="__str__")


class SaplClient:
    """Cliente HTTP assíncrono para uma instância do SAPL.

    Uso:
        async with SaplClient("https://sapl.cascavel.pr.leg.br") as client:
            materias = await client.get_materias_legislativas()
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        page_size: int = MAX_PAGE_SIZE,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.page_size = max(1, min(page_size, MAX_PAGE_SIZE))
        self._http = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers=HTTP_HEADERS,
        )
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._pacing_lock = asyncio.Lock()
        self._next_request_at = 0.0

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _wait_for_turn(self) -> None:
        """Impõe um intervalo mínimo entre disparos de requisição.

        Independente da concorrência, evita rajadas que a instância de origem
        (hospedagem modesta, típica de câmaras municipais) não sustenta.
        """
        async with self._pacing_lock:
            now = asyncio.get_running_loop().time()
            wait = self._next_request_at - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = self._next_request_at
            self._next_request_at = now + MIN_REQUEST_INTERVAL_SECONDS

    async def _get_json(self, url: str, params: dict[str, Any] | None) -> dict[str, Any]:
        # O semáforo precisa envolver TODA a sequência de tentativas (não só a
        # chamada HTTP de uma tentativa isolada). Instâncias SAPL hospedadas de
        # forma modesta bloqueiam rajadas de conexões concorrentes (confirmado
        # empiricamente contra Cascavel: 3 requisições simultâneas já derrubam
        # a origem em 503 por vários segundos); se o semáforo fosse liberado
        # durante o backoff de uma tentativa com falha, outra página em fila
        # poderia disparar sua primeira tentativa em paralelo, recriando a
        # rajada mesmo com concorrência nominal de 1.
        async with self._semaphore:
            attempt = 0
            while True:
                attempt += 1
                try:
                    await self._wait_for_turn()
                    response = await self._http.get(url, params=params)
                    response.raise_for_status()
                    return response.json()
                except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                    if attempt > MAX_RETRIES:
                        raise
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

    async def _fetch_all_raw(
        self, path: str, params: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Busca todas as páginas de um endpoint paginado do SAPL.

        A primeira página informa `total_pages`; as demais são buscadas
        sequencialmente. Algumas instâncias SAPL respondem normalmente no
        navegador, mas retornam 503 quando recebem uma varredura automatizada
        grande; a coleta sequencial privilegia previsibilidade sobre throughput.

        Reporta progresso por página via `tqdm` (barra `<endpoint>: página X/Y`)
        — é aqui que a maior parte do tempo de uma carga completa é gasta (ex.:
        420 páginas só para matérias legislativas), então é o ponto de maior
        valor para dar visibilidade ao usuário. `tqdm` degrada graciosamente
        quando a saída não é um TTY (ex.: redirecionada para arquivo de log):
        continua escrevendo atualizações sem lançar exceção, só sem o
        redesenho dinâmico da barra no terminal.
        """
        url = f"{self.base_url}/api/{path.strip('/')}/"
        base_params = {"page_size": self.page_size, **(params or {})}
        endpoint = path.strip("/")

        first_page = await self._get_json(url, {**base_params, "page": 1})
        results: list[dict[str, Any]] = list(first_page.get("results", []))
        total_pages = first_page.get("pagination", {}).get("total_pages", 1)

        # Só vale mostrar barra de progresso quando há mais de uma página a
        # buscar — endpoints de página única (ex. parlamentares, lookups de
        # tipo) não se beneficiam e só adicionariam ruído visual.
        progress_ctx = (
            tqdm(
                total=total_pages,
                initial=1,
                desc=endpoint,
                unit="pág",
                bar_format="{desc}: página {n_fmt}/{total_fmt} |{bar}| {elapsed}<{remaining}",
            )
            if total_pages > 1
            else contextlib.nullcontext()
        )
        with progress_ctx as progress:
            for page in range(2, total_pages + 1):
                payload = await self._get_json(url, {**base_params, "page": page})
                results.extend(payload.get("results", []))
                if progress is not None:
                    progress.update(1)

        return results

    # -- Endpoints núcleo -----------------------------------------------------

    async def get_parlamentares(self, **filters: Any) -> list[SaplParlamentar]:
        raw = await self._fetch_all_raw("parlamentares/parlamentar", filters)
        return [SaplParlamentar.model_validate(r) for r in raw]

    async def get_materias_legislativas(self, **filters: Any) -> list[SaplMateriaLegislativa]:
        raw = await self._fetch_all_raw("materia/materialegislativa", filters)
        return [SaplMateriaLegislativa.model_validate(r) for r in raw]

    async def get_sessoes_plenarias(self, **filters: Any) -> list[SaplSessaoPlenaria]:
        raw = await self._fetch_all_raw("sessao/sessaoplenaria", filters)
        return [SaplSessaoPlenaria.model_validate(r) for r in raw]

    async def get_presencas(self, **filters: Any) -> list[SaplSessaoPlenariaPresenca]:
        raw = await self._fetch_all_raw("sessao/sessaoplenariapresenca", filters)
        return [SaplSessaoPlenariaPresenca.model_validate(r) for r in raw]

    async def get_presencas_ordem_dia(self, **filters: Any) -> list[SaplPresencaOrdemDia]:
        raw = await self._fetch_all_raw("sessao/presencaordemdia", filters)
        return [SaplPresencaOrdemDia.model_validate(r) for r in raw]

    async def get_registros_votacao(self, **filters: Any) -> list[SaplRegistroVotacao]:
        raw = await self._fetch_all_raw("sessao/registrovotacao", filters)
        return [SaplRegistroVotacao.model_validate(r) for r in raw]

    async def get_votos_parlamentares(self, **filters: Any) -> list[SaplVotoParlamentar]:
        raw = await self._fetch_all_raw("sessao/votoparlamentar", filters)
        return [SaplVotoParlamentar.model_validate(r) for r in raw]

    async def get_autorias(self, **filters: Any) -> list[SaplAutoria]:
        raw = await self._fetch_all_raw("materia/autoria", filters)
        return [SaplAutoria.model_validate(r) for r in raw]

    async def get_autores(self, **filters: Any) -> list[SaplAutor]:
        """Lookup polimórfico `base/autor` — ver `SaplAutor`."""
        raw = await self._fetch_all_raw("base/autor", filters)
        return [SaplAutor.model_validate(r) for r in raw]

    async def get_legislaturas(self, **filters: Any) -> list[SaplLegislatura]:
        raw = await self._fetch_all_raw("parlamentares/legislatura", filters)
        return [SaplLegislatura.model_validate(r) for r in raw]

    async def get_partidos(self, **filters: Any) -> list[SaplPartido]:
        raw = await self._fetch_all_raw("parlamentares/partido", filters)
        return [SaplPartido.model_validate(r) for r in raw]

    async def get_filiacoes(self, **filters: Any) -> list[SaplFiliacao]:
        raw = await self._fetch_all_raw("parlamentares/filiacao", filters)
        return [SaplFiliacao.model_validate(r) for r in raw]

    async def get_mandatos(self, **filters: Any) -> list[SaplMandato]:
        raw = await self._fetch_all_raw("parlamentares/mandato", filters)
        return [SaplMandato.model_validate(r) for r in raw]

    async def get_comissoes(self, **filters: Any) -> list[SaplComissao]:
        raw = await self._fetch_all_raw("comissoes/comissao", filters)
        return [SaplComissao.model_validate(r) for r in raw]

    async def get_tramitacoes(self, **filters: Any) -> list[SaplTramitacao]:
        raw = await self._fetch_all_raw("materia/tramitacao", filters)
        return [SaplTramitacao.model_validate(r) for r in raw]

    async def get_normas_juridicas(self, **filters: Any) -> list[SaplNormaJuridica]:
        raw = await self._fetch_all_raw("norma/normajuridica", filters)
        return [SaplNormaJuridica.model_validate(r) for r in raw]

    # -- Endpoints auxiliares (resolução de vínculos e lookups) ---------------

    async def get_ordens_dia(self) -> list[SaplOrdemDiaRef]:
        raw = await self._fetch_all_raw("sessao/ordemdia")
        return [SaplOrdemDiaRef.model_validate(r) for r in raw]

    async def get_expedientes_materia(self) -> list[SaplExpedienteMateriaRef]:
        raw = await self._fetch_all_raw("sessao/expedientemateria")
        return [SaplExpedienteMateriaRef.model_validate(r) for r in raw]

    async def get_tipos_materia(self) -> dict[int, str]:
        raw = await self._fetch_all_raw("materia/tipomaterialegislativa")
        items = [_TipoLookup.model_validate(r) for r in raw]
        return {i.id: (i.descricao or i.nome or "")[:40] for i in items}

    async def get_tipos_sessao(self) -> dict[int, str]:
        raw = await self._fetch_all_raw("sessao/tiposessaoplenaria")
        items = [_TipoLookup.model_validate(r) for r in raw]
        return {i.id: (i.nome or "")[:40] for i in items}

    async def get_tipos_resultado_votacao(self) -> dict[int, str]:
        raw = await self._fetch_all_raw("sessao/tiporesultadovotacao")
        items = [_TipoLookup.model_validate(r) for r in raw]
        return {i.id: (i.nome or "")[:30] for i in items}

    async def get_tipos_comissao(self) -> dict[int, str]:
        raw = await self._fetch_all_raw("comissoes/tipocomissao")
        items = [_TipoLookup.model_validate(r) for r in raw]
        return {i.id: (i.nome or "")[:40] for i in items}

    async def get_status_tramitacao(self) -> dict[int, str]:
        raw = await self._fetch_all_raw("materia/statustramitacao")
        items = [_TipoLookup.model_validate(r) for r in raw]
        return {i.id: (i.descricao or i.nome or "") for i in items}

    async def get_tipos_norma(self) -> dict[int, str]:
        raw = await self._fetch_all_raw("norma/tiponormajuridica")
        items = [_TipoLookup.model_validate(r) for r in raw]
        return {i.id: (i.descricao or i.nome or "")[:40] for i in items}

    async def get_unidades_tramitacao(self) -> dict[int, str]:
        raw = await self._fetch_all_raw("materia/unidadetramitacao")
        items = [_UnidadeTramitacaoLookup.model_validate(r) for r in raw]
        return {i.id: (i.resumo or "")[:200] for i in items}
