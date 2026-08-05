"""CLI para sincronizar doações de campanha do TSE (`doacoes_campanha_tse`).

Casca fina sobre `harvester.tse.sync.sync_doacoes_campanha`: argparse, logging
e `.env`. A lógica de download/cache/filtro/upsert vive em `harvester/tse/` e
`db/enriquecimento.py`.

Não vincula as doações a `parlamentares` — isso é uma etapa própria e
posterior (cruzamento por nome, fora do escopo deste script).

Uso:
    python -m scripts.sync_tse_doacoes
    python -m scripts.sync_tse_doacoes --ano 2024 --uf PR --cargo Vereador --municipio Cascavel

Ver `python -m scripts.sync_tse_doacoes --help` para detalhes de cada flag.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from dotenv import load_dotenv

from db.session import SessionLocal
from harvester.tse.sync import sync_doacoes_campanha

logger = logging.getLogger(__name__)

# Defaults da cidade piloto do projeto (Fase 1) — sobrescrevíveis via flag para
# reuso direto em outras câmaras/UFs na Fase 2.
DEFAULT_ANO = 2024
DEFAULT_UF = "PR"
DEFAULT_CARGO = "Vereador"
DEFAULT_MUNICIPIO = "Cascavel"
DEFAULT_CACHE_DIR = Path("data/tse")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_tse_doacoes",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Baixa (se preciso), filtra e sincroniza doações de campanha do TSE "
            "para doacoes_campanha_tse. O ZIP nacional (~1,1GB) é cacheado em "
            "--cache-dir e reusado entre execuções/UFs — não é rebaixado a cada "
            "câmara nova."
        ),
    )
    parser.add_argument("--ano", type=int, default=DEFAULT_ANO, help=f"Ano eleitoral (default: {DEFAULT_ANO}).")
    parser.add_argument("--uf", type=str, default=DEFAULT_UF, help=f"UF, sigla (default: {DEFAULT_UF}).")
    parser.add_argument(
        "--cargo", type=str, default=DEFAULT_CARGO, help=f"Cargo, grafia exata do TSE (default: {DEFAULT_CARGO})."
    )
    parser.add_argument(
        "--municipio",
        type=str,
        default=DEFAULT_MUNICIPIO,
        help=f"Nome do município/unidade eleitoral (default: {DEFAULT_MUNICIPIO}).",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help=f"Diretório base de cache do ZIP/CSVs extraídos (default: {DEFAULT_CACHE_DIR}).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    args = _build_parser().parse_args(argv)

    with SessionLocal() as session:
        n = asyncio.run(
            sync_doacoes_campanha(
                session,
                ano=args.ano,
                uf=args.uf,
                cargo=args.cargo,
                municipio=args.municipio,
                cache_dir=args.cache_dir,
            )
        )

    print(f"\n{n} doações sincronizadas em doacoes_campanha_tse (ano={args.ano}, uf={args.uf}, cargo={args.cargo!r}, município={args.municipio!r}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
