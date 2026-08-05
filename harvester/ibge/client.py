"""Cliente assíncrono para a API de Serviços de Dados do IBGE.

Duas capacidades usadas pelo pipeline:

- **Localidades** (`/api/v1/localidades/...`): resolve o código IBGE de 7
  dígitos de um município a partir de nome + UF. Usado para popular
  `municipios.codigo_ibge` de forma genérica — reutilizável nas próximas
  câmaras da Fase 2, sem hardcode por município.
- **Agregados / SIDRA** (`/api/v3/agregados/...`): série de estimativa
  populacional (agregado 6579, variável 9324 = "População residente
  estimada"), usada para popular `municipios.populacao_estimada` e
  `ano_populacao` — insumo do alerta de teto constitucional de vereadores
  (EC 58/2009, art. 29, IV da Constituição Federal).

Endpoints confirmados ao vivo (2026-07): metadados do agregado 6579 indicam
níveis territoriais N1/N2/N3/N6 e séries anuais de 2001 a 2025; N6 (município)
retorna, por exemplo, Cascavel/PR (4104808) = 368.195 hab. em 2025. O período
`-1` na URL devolve o ano mais recente disponível.

Diferente do harvester do SAPL (instâncias municipais frágeis, concorrência 1
por WAF), a API do IBGE é nacional e robusta; ainda assim mantemos retry com
backoff para resiliência de rede.
"""

from __future__ import annotations

import asyncio
import logging
import unicodedata
from typing import Any, Self

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://servicodados.ibge.gov.br"
MAX_RETRIES = 5
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_MAX_SECONDS = 15.0

# Agregado/variável da estimativa populacional municipal na API de agregados
# do IBGE (SIDRA). Fonte: catálogo servicodados.ibge.gov.br/api/v3/agregados —
# agregado 6579 "População residente estimada", variável 9324, níveis N1/N2/
# N3/N6, série anual. Escolhido por cobrir o nível município (N6), necessário
# para o cálculo do teto de vereadores.
POPULACAO_AGREGADO = 6579
POPULACAO_VARIAVEL = 9324
# Valores que o IBGE usa para "sem informação" numa série — tratados como
# ausência, nunca como zero.
_VALORES_AUSENTES = {None, "", "-", "..", "...", "X"}

HTTP_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "legis-transparencia-harvester/0.1 (coleta de dados publicos)",
}


def _normalizar_nome(nome: str) -> str:
    """Normaliza para comparação tolerante: sem acento, minúsculo, sem espaços
    nas bordas. Evita falhar por 'Sant'Ana' vs 'Santana' de acento/caixa."""
    nfkd = unicodedata.normalize("NFKD", nome)
    sem_acento = "".join(c for c in nfkd if not unicodedata.combining(c))
    return sem_acento.casefold().strip()


class IbgeClient:
    """Cliente HTTP assíncrono para a API do IBGE.

    Uso:
        async with IbgeClient() as client:
            codigo = await client.resolver_codigo_ibge("Cascavel", "PR")
            populacao, ano = await client.get_populacao(codigo)
    """

    def __init__(self, base_url: str = DEFAULT_BASE_URL, *, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers=HTTP_HEADERS,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        attempt = 0
        while True:
            attempt += 1
            try:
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

    async def resolver_codigo_ibge(self, nome_municipio: str, uf: str) -> str | None:
        """Código IBGE (7 dígitos, como string) do município `nome` na `uf`.

        Lista os municípios da UF e casa por nome normalizado (sem acento/caixa).
        Retorna `None` se nenhum município da UF bate — dado ausente, para o
        chamador decidir, em vez de adivinhar um código errado.
        """
        raw = await self._get_json(f"/api/v1/localidades/estados/{uf.upper()}/municipios")
        alvo = _normalizar_nome(nome_municipio)
        for municipio in raw:
            if _normalizar_nome(municipio.get("nome", "")) == alvo:
                return str(municipio["id"])
        logger.warning(
            "Município %r não encontrado na UF %s (%d municípios consultados)",
            nome_municipio,
            uf.upper(),
            len(raw),
        )
        return None

    async def get_populacao(self, codigo_ibge: str) -> tuple[int, int] | None:
        """`(populacao_estimada, ano_referencia)` mais recente do município.

        Consulta a estimativa populacional (agregado 6579, var. 9324) no nível
        município (N6). O período `-1` devolve o ano mais recente; ainda assim
        escolhemos explicitamente o maior ano com valor válido na série, por
        robustez. Retorna `None` se não houver série ou valor válido.
        """
        path = (
            f"/api/v3/agregados/{POPULACAO_AGREGADO}"
            f"/periodos/-1/variaveis/{POPULACAO_VARIAVEL}"
        )
        # httpx faz o percent-encoding de `N6[...]` (os colchetes viram %5B/%5D),
        # que é exatamente o que a API espera.
        raw = await self._get_json(path, params={"localidades": f"N6[{codigo_ibge}]"})

        try:
            serie = raw[0]["resultados"][0]["series"][0]["serie"]
        except (IndexError, KeyError, TypeError):
            logger.warning("Série populacional ausente/inesperada para %s", codigo_ibge)
            return None

        anos_validos = {
            int(ano): int(valor)
            for ano, valor in serie.items()
            if valor not in _VALORES_AUSENTES
        }
        if not anos_validos:
            logger.warning("Sem valor populacional válido na série de %s", codigo_ibge)
            return None

        ano = max(anos_validos)
        return anos_validos[ano], ano
