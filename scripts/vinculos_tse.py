"""CLI de revisão manual dos vínculos candidato-TSE ↔ parlamentar-SAPL.

Ferramenta de curadoria: gera sugestões por similaridade de nome e permite
confirmá-las/rejeitá-las uma a uma. **Nada é vinculado sem confirmação
explícita aqui** — ver `db/vinculos.py` para o porquê.

Subcomandos:
    gerar       Calcula sugestões e grava como 'pendente' (não confirma nada).
    listar      Mostra a fila de revisão, lado a lado, ordenada por score.
    confirmar   Confirma um vínculo por id e propaga para as doações.
    rejeitar    Rejeita um vínculo (desfaz o vínculo se já estava confirmado).

Uso:
    python -m scripts.vinculos_tse gerar --camara-id 1 --ano 2024
    python -m scripts.vinculos_tse listar
    python -m scripts.vinculos_tse listar --status confirmado
    python -m scripts.vinculos_tse confirmar 12 --revisor "felipe"
    python -m scripts.vinculos_tse rejeitar 13 --revisor "felipe" --obs "homônimo"
"""

from __future__ import annotations

import argparse
import logging
import sys

from dotenv import load_dotenv

from db.enriquecimento import (
    STATUS_CONFIRMADO,
    STATUS_PENDENTE,
    STATUS_REJEITADO,
    VinculoParlamentarTsePendente,
)
from db.session import SessionLocal
from db.vinculos import (
    MAX_SUGESTOES_PADRAO,
    SCORE_MINIMO_PADRAO,
    confirmar_vinculo,
    gerar_vinculos_candidatos,
    listar_vinculos,
    rejeitar_vinculo,
)

logger = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.vinculos_tse",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Revisão manual dos vínculos entre candidatos do TSE e parlamentares "
            "do SAPL. A ligação só pode ser feita por nome (não há identificador "
            "comum, e o schema não guarda CPF de parlamentar), o que é "
            "probabilístico — por isso nenhuma sugestão vira vínculo sem "
            "confirmação humana explícita."
        ),
    )
    sub = parser.add_subparsers(dest="comando", required=True)

    p_gerar = sub.add_parser("gerar", help="Calcula sugestões e grava como 'pendente'.")
    p_gerar.add_argument("--camara-id", type=int, required=True)
    p_gerar.add_argument("--ano", type=int, default=None, help="Filtra por ano_eleicao.")
    p_gerar.add_argument("--score-minimo", type=float, default=SCORE_MINIMO_PADRAO)
    p_gerar.add_argument("--max-sugestoes", type=int, default=MAX_SUGESTOES_PADRAO)

    p_listar = sub.add_parser("listar", help="Fila de revisão, ordenada por score.")
    p_listar.add_argument(
        "--status",
        choices=[STATUS_PENDENTE, STATUS_CONFIRMADO, STATUS_REJEITADO, "todos"],
        default=STATUS_PENDENTE,
    )
    p_listar.add_argument("--camara-id", type=int, default=None)

    p_conf = sub.add_parser("confirmar", help="Confirma um vínculo e propaga às doações.")
    p_conf.add_argument("vinculo_id", type=int)
    p_conf.add_argument("--revisor", required=True, help="Quem está revisando (auditoria).")
    p_conf.add_argument("--obs", default=None)

    p_rej = sub.add_parser("rejeitar", help="Rejeita um vínculo (desfaz se confirmado).")
    p_rej.add_argument("vinculo_id", type=int)
    p_rej.add_argument("--revisor", required=True, help="Quem está revisando (auditoria).")
    p_rej.add_argument("--obs", default=None)

    return parser


def _imprimir_fila(vinculos: list[VinculoParlamentarTsePendente]) -> None:
    if not vinculos:
        print("Nenhum vínculo encontrado com esse filtro.")
        return

    print()
    print(
        f"{'id':>5}  {'score':>6}  {'candidato (TSE)':<34}  "
        f"{'parlamentar (SAPL)':<34}  {'parl_id':>7}  campo / status"
    )
    print("-" * 132)

    # Agrupa por candidato para detectar o caso ambíguo: várias sugestões com
    # o MESMO nome de parlamentar (parlamentares duplicados no SAPL — mesma
    # pessoa em ids diferentes). Sem sinalizar, o revisor veria linhas
    # visualmente idênticas e escolheria uma delas no escuro.
    por_candidato: dict[int, list[VinculoParlamentarTsePendente]] = {}
    for v in vinculos:
        por_candidato.setdefault(v.candidato_sq_candidato, []).append(v)

    for i, (_sq, grupo) in enumerate(por_candidato.items()):
        if i:
            print()
        nomes = [v.parlamentar_nome_comparado.casefold() for v in grupo]
        homonimos = len(grupo) > 1 and len(set(nomes)) < len(nomes)

        for v in grupo:
            extra = v.campo_comparado
            if v.status != STATUS_PENDENTE:
                extra = f"{v.campo_comparado} / {v.status.upper()}"
            print(
                f"{v.id:>5}  {float(v.score_similaridade):>6.2f}  "
                f"{v.candidato_nome[:34]:<34}  {v.parlamentar_nome_comparado[:34]:<34}  "
                f"{v.parlamentar_id:>7}  {extra}"
            )
        if homonimos:
            print(
                "        ^ ATENÇÃO: mesmo nome em parlamentar_id diferentes — "
                "provável cadastro duplicado no SAPL (mesma pessoa)."
            )
            print(
                "          Confirmar um id vincula as doações SÓ a ele; "
                "verifique qual id concentra os mandatos antes de escolher."
            )

    print()
    print(f"{len(vinculos)} vínculo(s). Score é triagem, não veredito — confira nome por nome.")
    print("Confirmar:  python -m scripts.vinculos_tse confirmar <id> --revisor \"seu-nome\"")
    print("Rejeitar:   python -m scripts.vinculos_tse rejeitar  <id> --revisor \"seu-nome\"")


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = _build_parser().parse_args(argv)

    with SessionLocal() as session:
        if args.comando == "gerar":
            novos = gerar_vinculos_candidatos(
                session,
                args.camara_id,
                ano_eleicao=args.ano,
                score_minimo=args.score_minimo,
                max_sugestoes=args.max_sugestoes,
            )
            pendentes = listar_vinculos(session, status=STATUS_PENDENTE)
            print(f"\n{novos} sugestão(ões) nova(s). {len(pendentes)} pendente(s) no total.")
            print("NENHUM vínculo foi confirmado automaticamente.")
            print("Revise com: python -m scripts.vinculos_tse listar")
            return 0

        if args.comando == "listar":
            status = None if args.status == "todos" else args.status
            _imprimir_fila(listar_vinculos(session, status=status, camara_id=args.camara_id))
            return 0

        try:
            if args.comando == "confirmar":
                n = confirmar_vinculo(
                    session, args.vinculo_id, revisado_por=args.revisor, observacao=args.obs
                )
                print(f"\nVínculo {args.vinculo_id} confirmado. {n} doação(ões) vinculada(s).")
                print("Essas doações passam a ser visíveis publicamente para este parlamentar.")
            else:
                n = rejeitar_vinculo(
                    session, args.vinculo_id, revisado_por=args.revisor, observacao=args.obs
                )
                print(f"\nVínculo {args.vinculo_id} rejeitado.")
                if n:
                    print(f"{n} doação(ões) DESvinculada(s) (o vínculo estava confirmado).")
        except ValueError as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
