"""CLI para sincronizar uma câmara municipal já cadastrada com uma instância SAPL real.

Este script é uma casca fina sobre `harvester.sapl.sync.sync_camara`: cuida de
argparse, logging, tratamento de erros e (opcionalmente) de garantir que a
câmara-alvo exista antes de sincronizar. A lógica de coleta/upsert em si vive
em `harvester/sapl/` e `db/`.

ATENÇÃO — desempenho: o cliente do SAPL (`harvester/sapl/client.py`) usa
concorrência 1 de propósito, porque a instância real de Cascavel bloqueia com
um WAF (503 por vários segundos) ao receber 3+ conexões simultâneas. Para uma
câmara do porte de Cascavel — 84 parlamentares, ~1.316 sessões, ~41.924
matérias legislativas, ~26.314 presenças, ~9.591 votações, ~43.868 votos
nominais — uma carga inicial completa leva DEZENAS DE MINUTOS (não segundos,
não horas). Isso é esperado; acompanhe pelos logs (nível INFO) que este
script habilita por padrão. Evite rodar repetidamente sem necessidade: cada
execução bate no servidor real de terceiros.

Uso:
    python -m scripts.sync_camara --camara-id 1
    python -m scripts.sync_camara --camara-id 1 --base-url https://sapl.cascavel.pr.leg.br
    python -m scripts.sync_camara --camara-id 1 --bootstrap

Ver `python -m scripts.sync_camara --help` para detalhes de cada flag.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys

import httpx
from dotenv import load_dotenv
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import CamaraMunicipal, Municipio
from db.session import SessionLocal
from harvester.sapl.sync import SyncStats, sync_camara

logger = logging.getLogger(__name__)

# Valores reais de Cascavel (PR), cidade piloto do projeto — usados apenas
# quando o usuário pede explicitamente --bootstrap. Confirmados contra a API
# de produção do usuário (ver CLAUDE.md).
CASCAVEL_CODIGO_IBGE = "4104808"
CASCAVEL_NOME = "Cascavel"
CASCAVEL_UF = "PR"
CASCAVEL_CAMARA_NOME_OFICIAL = "Câmara Municipal de Cascavel"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_camara",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Sincroniza parlamentares, legislaturas, partidos, filiações, "
            "mandatos, matérias, autorias, sessões, presenças, votações e "
            "votos nominais de uma câmara municipal já cadastrada em "
            "camaras_municipais, a partir de uma instância SAPL real. Ao final, "
            "recalcula automaticamente os indicadores derivados da câmara "
            "(completude, produtividade, coesão partidária) — nenhum passo "
            "manual adicional é necessário."
        ),
        epilog=(
            "ATENÇÃO — desempenho: o cliente do SAPL usa concorrência 1 de propósito "
            "(a instância real de Cascavel bloqueia com WAF/503 acima disso). Para uma "
            "câmara do porte de Cascavel (84 parlamentares, ~1.316 sessões, ~41.9 mil "
            "matérias, ~26.3 mil presenças, ~9.6 mil votações, ~43.9 mil votos "
            "nominais), uma carga inicial completa leva DEZENAS DE MINUTOS. Não é um "
            "bug — acompanhe pelos logs (nível INFO) e evite rodar repetidamente sem "
            "necessidade, já que cada execução bate num servidor real de terceiros."
        ),
    )
    parser.add_argument(
        "--camara-id",
        type=int,
        required=True,
        help=(
            "Id interno (camaras_municipais.id) da câmara a sincronizar. A câmara "
            "precisa já existir (este script não cria dados institucionais, a menos "
            "que --bootstrap seja passado)."
        ),
    )
    parser.add_argument(
        "--base-url",
        type=str,
        default=os.getenv("SAPL_BASE_URL"),
        help=(
            "URL base da instância SAPL (ex.: https://sapl.cascavel.pr.leg.br). "
            "Default: variável de ambiente SAPL_BASE_URL (lida de .env)."
        ),
    )
    parser.add_argument(
        "--bootstrap",
        action="store_true",
        help=(
            "Se a câmara indicada por --camara-id não existir, cria automaticamente "
            "o município e a câmara de Cascavel (codigo_ibge=4104808, nome=Cascavel, "
            "uf=PR, nome_oficial='Câmara Municipal de Cascavel') antes de "
            "sincronizar. Idempotente: reaproveita o município/câmara de Cascavel se "
            "já existirem. Só tem efeito quando passado explicitamente nesta "
            "execução — nunca cria dados institucionais por padrão."
        ),
    )
    return parser


def _find_or_create_camara_cascavel(session: Session) -> CamaraMunicipal:
    """Garante município + câmara de Cascavel e retorna a câmara.

    Idempotente por `codigo_ibge`: se o município de Cascavel já existir (com
    ou sem câmara cadastrada), reaproveita em vez de duplicar.
    """
    municipio = session.scalar(
        select(Municipio).where(Municipio.codigo_ibge == CASCAVEL_CODIGO_IBGE)
    )
    if municipio is None:
        municipio = Municipio(
            codigo_ibge=CASCAVEL_CODIGO_IBGE,
            nome=CASCAVEL_NOME,
            uf=CASCAVEL_UF,
            sistema_legislativo="SAPL",
        )
        session.add(municipio)
        session.flush()

    camara = session.scalar(
        select(CamaraMunicipal).where(CamaraMunicipal.municipio_id == municipio.id)
    )
    if camara is None:
        camara = CamaraMunicipal(
            municipio_id=municipio.id,
            nome_oficial=CASCAVEL_CAMARA_NOME_OFICIAL,
        )
        session.add(camara)
        session.flush()

    session.commit()
    return camara


def _print_stats(camara_id: int, stats: SyncStats) -> None:
    print(f"\nSincronização concluída para câmara id={camara_id}:")
    print(f"  parlamentares:       {stats.parlamentares}")
    print(f"  legislaturas:        {stats.legislaturas}")
    print(f"  partidos:            {stats.partidos}")
    print(f"  filiações:           {stats.filiacoes}")
    print(f"  mandatos:            {stats.mandatos}")
    print(f"  matérias:            {stats.materias}")
    print(f"  autorias:            {stats.autorias}")
    print(f"  sessões:             {stats.sessoes}")
    print(f"  sessões c/ legisl.:  {stats.sessoes_legislatura_backfill} (backfill)")
    print(f"  presenças:           {stats.presencas}")
    print(f"  votações:            {stats.votacoes}")
    print(f"  votos nominais:      {stats.votos_nominais}")


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    args = _build_parser().parse_args(argv)

    if not args.base_url:
        print(
            "Erro: nenhuma URL do SAPL informada. Passe --base-url ou defina "
            "SAPL_BASE_URL em .env (ver .env.example).",
            file=sys.stderr,
        )
        return 2

    with SessionLocal() as session:
        camara_id = args.camara_id
        camara = session.get(CamaraMunicipal, camara_id)

        if camara is None:
            if not args.bootstrap:
                print(
                    f"Erro: câmara id={camara_id} não encontrada em "
                    "camaras_municipais. Este script sincroniza dados legislativos "
                    "de uma câmara que já precisa existir — ele não cria "
                    "municípios/câmaras por padrão.\n"
                    "Cadastre a câmara antes (ex.: scripts/seed_dev.py para dados "
                    "sintéticos) ou rode de novo com --bootstrap para criar "
                    "automaticamente o município e a câmara de Cascavel (cidade "
                    "piloto do projeto) antes de sincronizar.",
                    file=sys.stderr,
                )
                return 1

            camara = _find_or_create_camara_cascavel(session)
            camara_id = camara.id
            print(
                f"--bootstrap: câmara de Cascavel garantida "
                f"(camara_id={camara_id}, municipio_id={camara.municipio_id})."
            )
            if camara_id != args.camara_id:
                print(
                    f"Aviso: --camara-id {args.camara_id} não existia; a "
                    f"sincronização usará a câmara de Cascavel recém-garantida "
                    f"(id={camara_id})."
                )

        print(
            f"Sincronizando câmara id={camara_id} a partir de {args.base_url} — "
            "isso pode levar de minutos a dezenas de minutos para câmaras grandes "
            "(concorrência 1 contra o servidor de origem, de propósito; ver "
            "--help). Acompanhe o progresso pelos logs abaixo."
        )
        try:
            stats = asyncio.run(sync_camara(session, args.base_url, camara_id))
        except httpx.HTTPError as exc:
            print(
                f"Erro de rede/HTTP ao sincronizar com {args.base_url}: {exc}\n"
                "Nenhum dado parcial é perdido — upserts já commitados permanecem; "
                "rodar o comando de novo retoma de forma idempotente.",
                file=sys.stderr,
            )
            return 1
        except KeyboardInterrupt:
            print("\nSincronização interrompida pelo usuário.", file=sys.stderr)
            return 130

    _print_stats(camara_id, stats)
    print(
        "\nIndicadores recalculados (completude, produtividade, coesão "
        "partidária) — ver logs acima para os detalhes."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
