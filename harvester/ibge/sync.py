"""Enriquecimento de `municipios` com dados do IBGE (código e população).

Preenche `municipios.codigo_ibge` (resolvido por nome + UF já cadastrados, sem
hardcode por município — reutilizável na Fase 2) e `municipios.populacao_estimada`
/ `ano_populacao` (estimativa mais recente). A população alimenta o alerta de
teto de vereadores (ver `db/regras_constitucionais.py`).

Uso:
    from db.session import SessionLocal
    from harvester.ibge.sync import sync_municipio_ibge

    with SessionLocal() as session:
        resultado = await sync_municipio_ibge(session, municipio_id=1)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session

from db.models import Municipio
from harvester.ibge.client import IbgeClient

logger = logging.getLogger(__name__)


@dataclass
class IbgeSyncResult:
    municipio_id: int
    codigo_ibge: str | None
    populacao_estimada: int | None
    ano_populacao: int | None


async def sync_municipio_ibge(
    session: Session, municipio_id: int, *, client: IbgeClient | None = None
) -> IbgeSyncResult:
    """Enriquece um município com código IBGE e população estimada.

    Passos:
    1. Resolve o código IBGE por nome + UF cadastrados. Se a resolução der um
       código diferente do armazenado, o do IBGE prevalece (é a fonte de
       verdade dos códigos) e a mudança é logada. Se a resolução falhar
       (município não encontrado ou rede), mantém o código já existente — não
       apaga um campo obrigatório por causa de uma consulta que não bateu.
    2. Busca a população estimada mais recente pelo código e grava
       `populacao_estimada` + `ano_populacao`.

    `client` pode ser reaproveitado entre municípios (Fase 2); se omitido, um
    cliente próprio é aberto e fechado aqui. Retorna o que foi resolvido.
    """
    municipio = session.get(Municipio, municipio_id)
    if municipio is None:
        raise ValueError(f"Município id={municipio_id} não encontrado")

    owns_client = client is None
    client = client or IbgeClient()
    try:
        resolvido = await client.resolver_codigo_ibge(municipio.nome, municipio.uf)
        if resolvido is not None and resolvido != municipio.codigo_ibge:
            logger.info(
                "Código IBGE de %s/%s: %s -> %s (fonte IBGE prevalece)",
                municipio.nome,
                municipio.uf,
                municipio.codigo_ibge,
                resolvido,
            )
            municipio.codigo_ibge = resolvido

        populacao = await client.get_populacao(municipio.codigo_ibge)
        if populacao is not None:
            municipio.populacao_estimada, municipio.ano_populacao = populacao
            logger.info(
                "População de %s/%s: %d habitantes (%d)",
                municipio.nome,
                municipio.uf,
                municipio.populacao_estimada,
                municipio.ano_populacao,
            )
        else:
            logger.warning(
                "População não obtida para %s/%s (código %s)",
                municipio.nome,
                municipio.uf,
                municipio.codigo_ibge,
            )

        session.commit()
    finally:
        if owns_client:
            await client.aclose()

    return IbgeSyncResult(
        municipio_id=municipio.id,
        codigo_ibge=municipio.codigo_ibge,
        populacao_estimada=municipio.populacao_estimada,
        ano_populacao=municipio.ano_populacao,
    )
