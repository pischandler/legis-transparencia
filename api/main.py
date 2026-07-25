"""Aplicação FastAPI do núcleo aberto do legis-transparencia.

Expõe os dados legislativos normalizados (Seção 8 do relatório técnico) em
formato aberto — RF12/RF13 de `docs/relatorio-tecnico.md`. A camada de
inteligência (alertas, score de risco, SLA) é proprietária e fica fora deste
núcleo (ver Seção 2.2 do relatório).
"""

from __future__ import annotations

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from api.deps import SessionDep
from api.routers import (
    camaras,
    indicadores,
    materias,
    municipios,
    parlamentares,
    votacoes,
)

app = FastAPI(
    title="legis-transparencia API",
    description="""Dados legislativos municipais normalizados — núcleo aberto.

## Paginação

Todos os endpoints de listagem usam **paginação por cursor** (keyset/seek
pagination), não `page`/`offset`:

- Requisição: `?cursor=<opaco>&limit=<N>` — omitir `cursor` pede a primeira página.
- Resposta: `{"items": [...], "next_cursor": "<opaco>" | null, "has_more": bool}`.
  Repasse `next_cursor` como `cursor` na chamada seguinte; `null` significa que
  não há mais itens.
- **Só pagina para frente**: não há "página anterior", número de página nem
  contagem total de itens — trade-off deliberado para evitar o custo de
  `OFFSET` em tabelas grandes (`materias_legislativas`, `votos_nominais`) e
  manter o mesmo contrato em toda a API, inclusive nos endpoints menores.
- O cursor é opaco: não construa nem interprete seu conteúdo manualmente — o
  formato interno pode mudar entre versões.
""",
    version="0.1.0",
)

# CORS liberado para desenvolvimento. Restringir `allow_origins` antes de
# expor a API publicamente em produção.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(municipios.router)
app.include_router(camaras.router)
app.include_router(parlamentares.router)
app.include_router(materias.router)
app.include_router(votacoes.router)
app.include_router(indicadores.router)


@app.get("/health", tags=["health"])
def health(session: SessionDep) -> dict[str, str]:
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="banco de dados indisponível") from exc
    return {"status": "ok"}
