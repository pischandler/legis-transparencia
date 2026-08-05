"""CLI para sincronizar contratos do PNCP (Prefeitura + Câmara de Cascavel) e para
inspecionar rapidamente contratos já carregados por padrão de texto no objeto.

Este script é uma casca fina sobre `harvester.pncp.sync.sync_contratos_cascavel` e
`harvester.pncp.client`: cuida de argparse, logging e formatação de saída. A lógica de
coleta/upsert em si vive em `harvester/pncp/` e `db/enriquecimento.py`.

ATENÇÃO — inspeção ao vivo: este cliente foi escrito contra documentação de terceiros
do payload do PNCP, não uma resposta capturada ao vivo (a API não respondeu a partir
deste ambiente de desenvolvimento — ver docstring de `harvester/pncp/client.py` para os
detalhes). A primeira execução real fora deste ambiente deve ser tratada como a
validação de fato dos schemas Pydantic do cliente.

Uso:
    python -m scripts.sync_pncp_contratos sync
    python -m scripts.sync_pncp_contratos sync --data-inicial 2024-01-01 --data-final 2024-12-31
    python -m scripts.sync_pncp_contratos inspect "pavimentação"

Ver `python -m scripts.sync_pncp_contratos --help` para detalhes de cada flag.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import logging
import sys

from dotenv import load_dotenv
from sqlalchemy import select

from db.enriquecimento import ContratoPNCP
from db.session import SessionLocal
from harvester.pncp.client import DEFAULT_BASE_URL, PncpClientError
from harvester.pncp.sync import sync_contratos_cascavel

logger = logging.getLogger(__name__)


def _parse_date(value: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Data inválida {value!r} — use o formato AAAA-MM-DD."
        ) from exc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_pncp_contratos",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Sincroniza e inspeciona contratos do PNCP (Portal Nacional de "
            "Contratações Públicas) para a Prefeitura e a Câmara Municipal de "
            "Cascavel, gravando em contratos_pncp (ver db/enriquecimento.py)."
        ),
    )
    sub = parser.add_subparsers(dest="comando", required=True)

    sync_parser = sub.add_parser(
        "sync", help="Sincroniza contratos de Cascavel (Prefeitura + Câmara)."
    )
    sync_parser.add_argument(
        "--data-inicial",
        type=_parse_date,
        default=None,
        help=(
            "Data inicial (AAAA-MM-DD) de publicação a buscar. Default: vigência da "
            "Lei 14.133/2021 (2021-04-01)."
        ),
    )
    sync_parser.add_argument(
        "--data-final",
        type=_parse_date,
        default=None,
        help="Data final (AAAA-MM-DD) de publicação a buscar. Default: hoje.",
    )
    sync_parser.add_argument(
        "--base-url",
        type=str,
        default=DEFAULT_BASE_URL,
        help=f"URL base da API de consulta do PNCP. Default: {DEFAULT_BASE_URL}",
    )

    inspect_parser = sub.add_parser(
        "inspect",
        help="Busca texto no objeto dos contratos já sincronizados e lista CNPJs fornecedores.",
    )
    inspect_parser.add_argument(
        "padrao",
        type=str,
        help="Texto a buscar (case-insensitive) no campo 'objeto' dos contratos já carregados.",
    )
    inspect_parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Número máximo de contratos a exibir (default: 20).",
    )

    return parser


def _cmd_sync(args: argparse.Namespace) -> int:
    print(
        "Sincronizando contratos do PNCP para Prefeitura + Câmara de Cascavel "
        f"(CNPJs 76.208.867/0001-07 e 77.865.632/0001-42) via {args.base_url}. "
        "Isso pode levar alguns minutos dependendo do volume/backoff da origem."
    )
    with SessionLocal() as session:
        try:
            inseridos, atualizados = asyncio.run(
                sync_contratos_cascavel(
                    session,
                    data_inicial=args.data_inicial,
                    data_final=args.data_final,
                    base_url=args.base_url,
                )
            )
        except PncpClientError as exc:
            print(f"Erro ao consultar a API do PNCP: {exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\nSincronização interrompida pelo usuário.", file=sys.stderr)
            return 130

    print(f"\nSincronização concluída: {inseridos} inseridos, {atualizados} atualizados.")
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    with SessionLocal() as session:
        stmt = (
            select(ContratoPNCP)
            .where(ContratoPNCP.objeto.ilike(f"%{args.padrao}%"))
            .order_by(ContratoPNCP.data_publicacao.desc().nulls_last())
            .limit(args.limit)
        )
        contratos = session.scalars(stmt).all()

    if not contratos:
        print(f"Nenhum contrato encontrado com '{args.padrao}' no objeto.")
        return 0

    print(f"{len(contratos)} contrato(s) encontrado(s) com '{args.padrao}' no objeto:\n")
    for c in contratos:
        print(f"- id={c.id}")
        print(f"  órgão:        {c.orgao}")
        print(f"  objeto:       {c.objeto}")
        print(f"  valor:        {c.valor}")
        print(f"  modalidade:   {c.modalidade}")
        print(f"  cnpj forn.:   {c.cnpj_fornecedor}")
        print(f"  publicado em: {c.data_publicacao}")
        print()

    cnpjs = sorted({c.cnpj_fornecedor for c in contratos if c.cnpj_fornecedor})
    print(f"CNPJs fornecedores únicos ({len(cnpjs)}): {', '.join(cnpjs) if cnpjs else '(nenhum)'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    args = _build_parser().parse_args(argv)
    if args.comando == "sync":
        return _cmd_sync(args)
    if args.comando == "inspect":
        return _cmd_inspect(args)
    return 2  # pragma: no cover - argparse já garante um dos dois acima


if __name__ == "__main__":
    sys.exit(main())
