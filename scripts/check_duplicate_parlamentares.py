"""Checagem de qualidade de dados: parlamentares cadastrados em duplicidade no SAPL.

Agrupa os parlamentares de uma câmara por `nome_completo` e reporta qualquer
grupo com mais de um `id` — indício de que a mesma pessoa foi cadastrada duas
vezes na instância SAPL de origem (ex.: "Aldonir Cabral", ids 1 e 44 em
Cascavel). Para cada duplicata, mostra os ids envolvidos e a contagem de
mandatos e de votos nominais de cada um, como insumo para decidir manualmente
qual registro é o canônico.

NÃO faz merge automático: unir os registros (repontar votos/mandatos/autorias
de um id para o outro e apagar o duplicado) é uma decisão irreversível que
depende de julgamento humano — este script apenas reporta. Somente leitura, não
altera o banco.

Uso:
    python -m scripts.check_duplicate_parlamentares --camara-id 1
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from db.models import Mandato, Parlamentar, VotoNominal
from db.session import SessionLocal


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.check_duplicate_parlamentares",
        description=(
            "Reporta parlamentares de uma câmara com o mesmo nome_completo e ids "
            "distintos (possível cadastro duplicado no SAPL). Somente leitura — "
            "não faz merge nem altera dados."
        ),
    )
    parser.add_argument(
        "--camara-id",
        type=int,
        required=True,
        help="Id interno (camaras_municipais.id) da câmara a auditar.",
    )
    return parser


def _mandatos_por_parlamentar(session: Session, camara_id: int) -> dict[int, int]:
    rows = session.execute(
        select(Mandato.parlamentar_id, func.count(Mandato.id))
        .join(Parlamentar, Mandato.parlamentar_id == Parlamentar.id)
        .where(Parlamentar.camara_id == camara_id)
        .group_by(Mandato.parlamentar_id)
    )
    return {parlamentar_id: total for parlamentar_id, total in rows}


def _votos_por_parlamentar(session: Session, camara_id: int) -> dict[int, int]:
    rows = session.execute(
        select(VotoNominal.parlamentar_id, func.count(VotoNominal.id))
        .join(Parlamentar, VotoNominal.parlamentar_id == Parlamentar.id)
        .where(Parlamentar.camara_id == camara_id)
        .group_by(VotoNominal.parlamentar_id)
    )
    return {parlamentar_id: total for parlamentar_id, total in rows}


def check(session: Session, camara_id: int) -> int:
    """Reporta grupos duplicados. Retorna a quantidade de grupos encontrados."""
    parlamentares = session.execute(
        select(Parlamentar.id, Parlamentar.nome_completo, Parlamentar.sapl_id_origem)
        .where(Parlamentar.camara_id == camara_id)
        .order_by(Parlamentar.nome_completo, Parlamentar.id)
    ).all()

    if not parlamentares:
        print(
            f"Nenhum parlamentar encontrado para câmara id={camara_id}. "
            "A câmara existe e já foi sincronizada?"
        )
        return 0

    grupos: dict[str, list[tuple[int, int | None]]] = {}
    for pid, nome, sapl_id in parlamentares:
        grupos.setdefault(nome, []).append((pid, sapl_id))

    duplicados = {nome: ids for nome, ids in grupos.items() if len(ids) > 1}

    total_parlamentares = len(parlamentares)
    if not duplicados:
        print(
            f"OK: {total_parlamentares} parlamentares na câmara id={camara_id}, "
            "nenhum nome_completo repetido."
        )
        return 0

    mandatos = _mandatos_por_parlamentar(session, camara_id)
    votos = _votos_por_parlamentar(session, camara_id)

    print(
        f"ATENÇÃO: {len(duplicados)} nome(s) com ids duplicados na câmara "
        f"id={camara_id} (de {total_parlamentares} parlamentares). "
        "Possível cadastro em duplicidade no SAPL — revisão manual necessária, "
        "sem merge automático:\n"
    )
    for nome in sorted(duplicados):
        ids = duplicados[nome]
        print(f"  {nome!r} — {len(ids)} registros:")
        for pid, sapl_id in ids:
            print(
                f"      id={pid} (sapl_id_origem={sapl_id}): "
                f"{mandatos.get(pid, 0)} mandato(s), {votos.get(pid, 0)} voto(s) nominal(is)"
            )
        print()

    return len(duplicados)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    with SessionLocal() as session:
        check(session, args.camara_id)
    # Sempre sai 0: encontrar duplicatas é o resultado esperado da auditoria,
    # não um erro de execução. O relatório vai para stdout para inspeção humana.
    return 0


if __name__ == "__main__":
    sys.exit(main())
