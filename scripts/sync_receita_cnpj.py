"""CLI para sincronizar dados cadastrais de CNPJ (`empresas_cnpj`).

Casca fina sobre `harvester.receita.sync`: argparse, logging e `.env`. A
lógica de consulta/upsert vive em `harvester/receita/` e
`db/enriquecimento.py`.

Subcomandos:
    sincronizar   Sincroniza todos os CNPJs pendentes de `doacoes_campanha_tse`
                  (pula os já atualizados há menos de 30 dias, salvo --forcar).
    consultar     Consulta e sincroniza um único CNPJ isolado — útil para
                  depuração de um caso específico sem esperar o lote inteiro.

Uso:
    python -m scripts.sync_receita_cnpj sincronizar
    python -m scripts.sync_receita_cnpj sincronizar --forcar
    python -m scripts.sync_receita_cnpj consultar 08730637000145

Ver `python -m scripts.sync_receita_cnpj --help` para detalhes de cada flag.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys

from dotenv import load_dotenv
from sqlalchemy import select

from db.enriquecimento import SocioEmpresa
from db.session import SessionLocal
from harvester.receita.client import (
    BASE_URL_PADRAO,
    CnpjNaoEncontrado,
    ErroConsultaCnpj,
    RateLimitExcedido,
)
from harvester.receita.sync import (
    DELAY_ENTRE_REQUISICOES_SEGUNDOS,
    sync_cnpj_avulso,
    sync_empresas_cnpj,
)

logger = logging.getLogger(__name__)

_NAO_DIGITOS = re.compile(r"\D")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_receita_cnpj",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Sincroniza dados cadastrais de CNPJ (empresas_cnpj) a partir dos "
            "doadores de campanha identificados por CNPJ em doacoes_campanha_tse. "
            "Consulta sequencial, com delay entre requisições — é uma API "
            "pública gratuita (minha-receita), não um serviço próprio."
        ),
    )
    sub = parser.add_subparsers(dest="comando", required=True)

    p_sync = sub.add_parser(
        "sincronizar", help="Sincroniza todos os CNPJs pendentes em lote."
    )
    p_sync.add_argument(
        "--forcar",
        action="store_true",
        help="Resincroniza mesmo os CNPJs já atualizados há menos de 30 dias.",
    )
    p_sync.add_argument(
        "--base-url",
        default=BASE_URL_PADRAO,
        help=f"URL base da fonte (default: {BASE_URL_PADRAO}).",
    )
    p_sync.add_argument(
        "--delay",
        type=float,
        default=DELAY_ENTRE_REQUISICOES_SEGUNDOS,
        help=(
            "Segundos de espera entre requisições consecutivas "
            f"(default: {DELAY_ENTRE_REQUISICOES_SEGUNDOS})."
        ),
    )

    p_consulta = sub.add_parser(
        "consultar", help="Consulta e sincroniza um único CNPJ isolado."
    )
    p_consulta.add_argument("cnpj", help="CNPJ, com ou sem máscara (14 dígitos).")
    p_consulta.add_argument(
        "--base-url",
        default=BASE_URL_PADRAO,
        help=f"URL base da fonte (default: {BASE_URL_PADRAO}).",
    )

    return parser


def _sincronizar(args: argparse.Namespace) -> int:
    with SessionLocal() as session:
        resultado = asyncio.run(
            sync_empresas_cnpj(
                session,
                base_url=args.base_url,
                forcar=args.forcar,
                delay_segundos=args.delay,
            )
        )

    print(
        f"\n{resultado.inseridos} inserido(s), {resultado.atualizados} atualizado(s), "
        f"{resultado.pulados_recentes} pulado(s) (já recentes), "
        f"{len(resultado.nao_encontrados)} não encontrado(s), "
        f"{len(resultado.falhados)} falhado(s). "
        f"({resultado.total_consultado} consultado(s) no total.)\n"
        f"Sócios (QSA): {resultado.socios_upsertados} upsertado(s), "
        f"{resultado.socios_removidos} removido(s) (saíram da sociedade)."
    )
    if resultado.nao_encontrados:
        print("\nNão encontrados:")
        for cnpj in resultado.nao_encontrados:
            print(f"  {cnpj}")
    if resultado.falhados:
        print("\nFalhados:")
        for cnpj, motivo in resultado.falhados:
            print(f"  {cnpj}: {motivo}")
    return 0


def _consultar(args: argparse.Namespace) -> int:
    cnpj = _NAO_DIGITOS.sub("", args.cnpj)
    with SessionLocal() as session:
        try:
            empresa = asyncio.run(
                sync_cnpj_avulso(session, cnpj, base_url=args.base_url)
            )
        except CnpjNaoEncontrado:
            print(f"CNPJ {cnpj} não encontrado na fonte.", file=sys.stderr)
            return 1
        except (RateLimitExcedido, ErroConsultaCnpj) as exc:
            print(f"Erro ao consultar {cnpj}: {exc}", file=sys.stderr)
            return 1

        # Consultado dentro do `with` (sessão ainda aberta) — `empresa`
        # sobrevive ao fechamento (expire_on_commit=False, ver db/session.py),
        # mas uma nova query como esta não.
        socios = session.scalars(
            select(SocioEmpresa).where(SocioEmpresa.empresa_cnpj == empresa.cnpj)
        ).all()

    print(f"\ncnpj:                {empresa.cnpj}")
    print(f"razao_social:        {empresa.razao_social}")
    print(f"nome_fantasia:       {empresa.nome_fantasia}")
    print(f"cnae_principal:      {empresa.cnae_principal}")
    print(f"situacao_cadastral:  {empresa.situacao_cadastral}")
    print(f"data_abertura:       {empresa.data_abertura}")

    if socios:
        print("socios (QSA):")
        for socio in socios:
            print(
                f"  {socio.nome_socio} — {socio.qualificacao} "
                f"(doc. {socio.cpf_cnpj_socio_mascarado}, "
                f"entrada {socio.data_entrada})"
            )
    else:
        print("socios (QSA):      nenhum sócio cadastrado na fonte.")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    args = _build_parser().parse_args(argv)

    if args.comando == "sincronizar":
        return _sincronizar(args)
    return _consultar(args)


if __name__ == "__main__":
    raise SystemExit(main())
