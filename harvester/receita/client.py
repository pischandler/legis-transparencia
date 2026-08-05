"""Cliente da API pública de CNPJ usada para enriquecer doadores de campanha.

Fonte: **minha-receita** (`https://minhareceita.org/`), um serviço público e
gratuito que espelha o cadastro de CNPJ da Receita Federal (dados abertos,
sem necessidade de dump nacional completo — ver TASK.md, TAREFA 2: "Não
baixe o dump nacional completo da Receita agora — é overkill pro volume
atual"). Reavaliar para o dump completo só se o volume da Fase 2 (Fase 2 =
mais câmaras SAPL, mais doadores) justificar.

Formato **confirmado ao vivo** (não presumido) contra
`https://minhareceita.org/08730637000145` (CNPJ real, já presente em
`doacoes_campanha_tse` de Cascavel/2024) antes de escrever este cliente:

- Path é `https://minhareceita.org/<cnpj>` — **não** `/api/cnpj/<cnpj>`
  (esse path devolve 400 "CNPJ api/cnpj/<cnpj> inválido.": o serviço trata o
  path inteiro após o domínio como o CNPJ, não interpreta `/api/cnpj/` como
  prefixo de rota).
- `<cnpj>` são os 14 dígitos **sem máscara** (sem `.`, `/`, `-`).
- 200 com JSON do cadastro completo em caso de sucesso. Campos relevantes para
  este projeto (nomes exatos observados na resposta):
  `cnpj` (str, 14 dígitos), `razao_social` (str), `nome_fantasia` (str, pode
  ser `""`), `cnae_fiscal` (int — código, não descrição),
  `descricao_situacao_cadastral` (str — "ATIVA", "BAIXADA", "SUSPENSA"...;
  existe também `situacao_cadastral`, mas esse é só o código numérico sem
  tabela de-para na própria resposta), `data_inicio_atividade`
  (str "AAAA-MM-DD", **não** "DD/MM/AAAA" como no TSE — fontes diferentes,
  formatos diferentes). A resposta completa tem dezenas de outros campos
  (endereço, regime tributário...) fora do escopo do schema atual
  (`db.enriquecimento.EmpresaCnpj`); `EmpresaReceita` abaixo usa
  `extra="ignore"` para não quebrar se a fonte adicionar campos novos.
- `qsa` (lista, pode ser `[]` — nunca `null`/chave ausente, confirmado em
  todos os CNPJs testados, inclusive comitês financeiros de campanha sem
  sócio e partidos políticos). Cada item confirmado ao vivo (CNPJs reais de
  Cascavel, 2026-08-05, ex. `04008938000109`) com 14 campos; os 4 usados por
  `db.enriquecimento.SocioEmpresa` (ver docstring lá para a lista completa e o
  porquê de só estes 4): `nome_socio` (str), `cnpj_cpf_do_socio` (str —
  **já mascarado pela fonte** quando é CPF de pessoa física, ex.
  `"***106879**"`; nunca observado como CNPJ em claro nos dados reais deste
  projeto, mas o parsing não presume o formato), `qualificacao_socio` (str,
  ex. "Sócio-Administrador", "Sócio" — texto, não o código numérico irmão
  `codigo_qualificacao_socio`), `data_entrada_sociedade` (str "AAAA-MM-DD",
  mesmo formato ISO de `data_inicio_atividade`).
- 404 com corpo `{"message": "CNPJ <cnpj formatado> não encontrado."}` para
  CNPJ inexistente (confirmado com `00000000000000`) — cadastro que não existe
  na base, não confundir com erro de formato.
- Rate limit: não observado ao vivo (o volume de teste — poucas consultas —
  não foi suficiente para provocar um 429 de propósito, e não faz sentido
  martelar uma API pública gratuita só para "achar" o limite). Implementado
  defensivamente mesmo assim: `_consultar_com_retry` trata 429 com backoff,
  honrando o header `Retry-After` quando presente.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

logger = logging.getLogger(__name__)

BASE_URL_PADRAO = "https://minhareceita.org"

# Backoff defensivo para 429 — nunca observado ao vivo (ver docstring do
# módulo), mas uma API pública gratuita pode aplicar rate limit a qualquer
# momento sem aviso prévio, e uma falha aqui não pode abortar o lote inteiro
# (TASK.md, TAREFA 2).
MAX_TENTATIVAS_429 = 3
BACKOFF_BASE_SEGUNDOS = 2.0


class CnpjNaoEncontrado(Exception):
    """CNPJ consultado não existe no cadastro da fonte (HTTP 404)."""

    def __init__(self, cnpj: str):
        self.cnpj = cnpj
        super().__init__(f"CNPJ {cnpj} não encontrado na fonte.")


class RateLimitExcedido(Exception):
    """HTTP 429 persistente após todas as tentativas de backoff."""

    def __init__(self, cnpj: str, tentativas: int):
        self.cnpj = cnpj
        self.tentativas = tentativas
        super().__init__(
            f"CNPJ {cnpj}: rate limit (429) após {tentativas} tentativa(s)."
        )


class ErroConsultaCnpj(Exception):
    """Falha de rede/timeout/HTTP inesperado numa consulta individual.

    Deliberadamente genérica (em vez de deixar `httpx.HTTPError` vazar) para
    que `harvester/receita/sync.py` só precise capturar um tipo de exceção por
    CNPJ, independente da causa concreta (timeout, DNS, 5xx da fonte...).
    """

    def __init__(self, cnpj: str, causa: Exception):
        self.cnpj = cnpj
        self.causa = causa
        super().__init__(f"CNPJ {cnpj}: falha na consulta ({causa!r}).")


class SocioReceita(BaseModel):
    """Um item da lista `qsa` (quadro de sócios e administradores).

    Só os 4 campos consumidos por `db.enriquecimento.SocioEmpresa` — ver a
    docstring daquela classe para a lista completa dos 14 campos que a fonte
    devolve por sócio e o porquê de só estes 4 serem armazenados.
    `extra="ignore"` pelo mesmo motivo de `EmpresaReceita`.
    """

    model_config = ConfigDict(extra="ignore")

    nome_socio: str
    # Já mascarado pela fonte quando é CPF de pessoa física (ver docstring do
    # módulo) — nunca reprocessado/desmascarado aqui.
    documento_mascarado: str | None = Field(default=None, alias="cnpj_cpf_do_socio")
    qualificacao: str | None = Field(default=None, alias="qualificacao_socio")
    data_entrada: date | None = Field(default=None, alias="data_entrada_sociedade")

    @field_validator("data_entrada", mode="before")
    @classmethod
    def _parse_data_iso(cls, v: Any) -> Any:
        # Mesmo formato ISO de EmpresaReceita.data_abertura — ver aquele
        # validator para o porquê de tratar string vazia como None.
        if isinstance(v, str) and not v.strip():
            return None
        return v


class EmpresaReceita(BaseModel):
    """Uma resposta (já tipada) de `GET /<cnpj>` do minha-receita.

    Só os campos consumidos por `db.enriquecimento.EmpresaCnpj` e
    `db.enriquecimento.SocioEmpresa` — a resposta real tem muitos outros
    (endereço, regime tributário...), ignorados via `extra="ignore"` (ver
    docstring do módulo).
    """

    model_config = ConfigDict(extra="ignore")

    cnpj: str
    razao_social: str | None = None
    nome_fantasia: str | None = None
    cnae_fiscal: int | None = Field(default=None, alias="cnae_fiscal")
    situacao_cadastral: str | None = Field(
        default=None, alias="descricao_situacao_cadastral"
    )
    data_abertura: date | None = Field(default=None, alias="data_inicio_atividade")
    # Lista vazia ([]) confirmada ao vivo para empresas sem sócio cadastrado
    # (comitês financeiros de campanha) e para partidos políticos — nunca
    # null/chave ausente (ver docstring do módulo), então o default `[]` aqui
    # é só uma rede de segurança, não algo esperado de acontecer na prática.
    qsa: list[SocioReceita] = Field(default_factory=list)

    @field_validator("nome_fantasia", mode="before")
    @classmethod
    def _vazio_para_none(cls, v: Any) -> Any:
        # A fonte usa string vazia ("") para "sem nome fantasia", não null —
        # normaliza para None, consistente com o resto do schema do projeto.
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("data_abertura", mode="before")
    @classmethod
    def _parse_data_iso(cls, v: Any) -> Any:
        # "AAAA-MM-DD" (ISO), diferente do "DD/MM/AAAA" do TSE — fonte
        # diferente, formato diferente (ver docstring do módulo). O
        # field_validator do pydantic já entende ISO nativamente, mas trata
        # string vazia como "sem data" em vez de erro de parsing.
        if isinstance(v, str) and not v.strip():
            return None
        return v


async def consultar_cnpj(
    http_client: httpx.AsyncClient,
    cnpj: str,
    *,
    base_url: str = BASE_URL_PADRAO,
) -> EmpresaReceita:
    """Consulta um único CNPJ (14 dígitos, sem máscara) na fonte configurada.

    `base_url` é parâmetro (não hardcoded) seguindo a convenção do projeto
    (CLAUDE.md: "Clientes de harvester recebem a URL base da instância como
    parâmetro") — trocar de fonte no futuro (ex.: dump nacional próprio na
    Fase 2) é mudar só o valor passado aqui, não a assinatura.

    Levanta `CnpjNaoEncontrado` (404), `RateLimitExcedido` (429 persistente) ou
    `ErroConsultaCnpj` (qualquer outra falha) — nunca deixa uma exceção de
    `httpx` vazar direto, para que o chamador trate um conjunto fechado de
    casos por CNPJ sem abortar o lote.
    """
    url = f"{base_url.rstrip('/')}/{cnpj}"
    ultimo_erro: Exception | None = None

    for tentativa in range(1, MAX_TENTATIVAS_429 + 1):
        try:
            response = await http_client.get(url, timeout=20.0)
        except httpx.TimeoutException as e:
            raise ErroConsultaCnpj(cnpj, e) from e
        except httpx.HTTPError as e:
            raise ErroConsultaCnpj(cnpj, e) from e

        if response.status_code == 200:
            return EmpresaReceita.model_validate(response.json())

        if response.status_code == 404:
            raise CnpjNaoEncontrado(cnpj)

        if response.status_code == 429:
            ultimo_erro = RateLimitExcedido(cnpj, tentativa)
            if tentativa < MAX_TENTATIVAS_429:
                espera = _tempo_espera_429(response, tentativa)
                logger.warning(
                    "429 para CNPJ %s (tentativa %d/%d) — aguardando %.1fs.",
                    cnpj,
                    tentativa,
                    MAX_TENTATIVAS_429,
                    espera,
                )
                await asyncio.sleep(espera)
                continue
            raise ultimo_erro

        # Qualquer outro status (5xx, etc.) — não é um caso conhecido/tratável,
        # registra e propaga como falha genérica da consulta.
        raise ErroConsultaCnpj(
            cnpj, RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
        )

    # Inalcançável (o loop sempre retorna ou levanta), mas mantém o type
    # checker satisfeito e serve de rede de segurança.
    assert ultimo_erro is not None
    raise ultimo_erro


def _tempo_espera_429(response: httpx.Response, tentativa: int) -> float:
    """Segundos a esperar antes de retentar um 429.

    Prioriza o header `Retry-After` (segundos) quando a fonte o envia — é a
    fonte dizendo explicitamente quanto esperar; sem ele, cai para backoff
    exponencial (`BACKOFF_BASE_SEGUNDOS ** tentativa`).
    """
    retry_after = response.headers.get("Retry-After")
    if retry_after is not None:
        try:
            return float(retry_after)
        except ValueError:
            pass
    return BACKOFF_BASE_SEGUNDOS**tentativa
