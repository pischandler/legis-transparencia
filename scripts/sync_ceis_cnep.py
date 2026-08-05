"""CLI para sincronizar sanções CEIS/CNEP (`sancoes_ceis_cnep`) e rodar o cross-match
por CNPJ contra os doadores de campanha (`empresas_cnpj`).

Casca fina sobre `harvester.ceis_cnep.sync`: argparse, logging, `.env` e formatação de
saída. A lógica de consulta/tradução/upsert/cross-match vive em `harvester/ceis_cnep/`
e `db/enriquecimento.py`.

ATENÇÃO — chave de API: os endpoints de CEIS/CNEP do Portal da Transparência exigem o
header `chave-api-dados` (ver docstring de `harvester/ceis_cnep/client.py`). Sem
`PORTAL_TRANSPARENCIA_API_KEY` configurada no `.env`, `sync` falha imediatamente com
uma mensagem clara, antes de qualquer requisição — não é um bug, é o comportamento
esperado até haver uma chave cadastrada em
https://api.portaldatransparencia.gov.br/.

Uso:
    python -m scripts.sync_ceis_cnep sync
    python -m scripts.sync_ceis_cnep cruzamento

Ver `python -m scripts.sync_ceis_cnep --help` para detalhes de cada flag.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from dotenv import load_dotenv

from db.session import SessionLocal
from harvester.ceis_cnep.client import BASE_URL_PADRAO
from harvester.ceis_cnep.sync import (
    ChaveApiNaoConfigurada,
    cruzar_sancoes_doadores,
    sync_sancoes,
)

logger = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_ceis_cnep",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Sincroniza sanções CEIS/CNEP (Portal da Transparência) para os CNPJs já "
            "presentes em empresas_cnpj e cruza por CNPJ exato contra esses mesmos "
            "doadores de campanha."
        ),
    )
    sub = parser.add_subparsers(dest="comando", required=True)

    p_sync = sub.add_parser(
        "sync", help="Consulta CEIS e CNEP para cada CNPJ de empresas_cnpj e faz upsert."
    )
    p_sync.add_argument(
        "--base-url",
        default=BASE_URL_PADRAO,
        help=f"URL base da API de consulta. Default: {BASE_URL_PADRAO}",
    )

    sub.add_parser(
        "cruzamento",
        help="Lista o cross-match atual entre sancoes_ceis_cnep e empresas_cnpj.",
    )

    return parser


def _cmd_sync(args: argparse.Namespace) -> int:
    with SessionLocal() as session:
        try:
            resultado = asyncio.run(sync_sancoes(session, base_url=args.base_url))
        except ChaveApiNaoConfigurada as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 1

    print(
        f"\n{resultado.inseridos} inserido(s), {resultado.atualizados} atualizado(s), "
        f"{resultado.total_falhados} falhado(s)."
    )
    if resultado.falhados:
        print("\nFalhados:")
        for cnpj, cadastro, motivo in resultado.falhados:
            print(f"  {cadastro}/{cnpj}: {motivo}")
    return 0


def _cmd_cruzamento(_args: argparse.Namespace) -> int:
    with SessionLocal() as session:
        matches = cruzar_sancoes_doadores(session)

    if not matches:
        print(
            "Nenhum match: nenhum CNPJ de empresas_cnpj aparece em sancoes_ceis_cnep "
            "(ou a tabela ainda não foi sincronizada — rode 'sync' primeiro)."
        )
        return 0

    print(f"{len(matches)} sanção(ões) batendo com doadores de campanha por CNPJ:\n")
    for m in matches:
        print(f"- cnpj:               {m.cnpj}")
        print(f"  razão social (Receita): {m.razao_social_receita}")
        print(f"  razão social (sanção):  {m.razao_social_sancao}")
        print(f"  cadastro:             {m.cadastro}")
        print(f"  tipo de sanção:       {m.tipo_sancao}")
        print(f"  órgão sancionador:    {m.orgao_sancionador}")
        print(f"  início/fim:           {m.data_inicio} / {m.data_fim}")
        print(f"  fundamentação legal:  {m.fundamentacao_legal}")
        print()
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    args = _build_parser().parse_args(argv)

    if args.comando == "sync":
        return _cmd_sync(args)
    return _cmd_cruzamento(args)


if __name__ == "__main__":
    raise SystemExit(main())
