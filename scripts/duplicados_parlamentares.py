"""CLI de curadoria dos parlamentares duplicados do SAPL.

A mesma pessoa aparece com mais de um `parlamentar_id` na instância de origem, e
cada id fica com um pedaço do histórico. Unificar é decisão humana — nome igual
também pode ser homônimo real — e **destrutiva** nas colisões de chave natural,
então nada aqui altera o banco sem `--aplicar`.

Subcomandos:
    listar      Grupos de mesmo nome_completo, com atividade por id e sugestão.
    confirmar   Reponta as FKs dos duplicados para o canônico. Dry-run por padrão.

Uso:
    python -m scripts.duplicados_parlamentares listar --camara-id 1
    python -m scripts.duplicados_parlamentares confirmar 1 44             # simula
    python -m scripts.duplicados_parlamentares confirmar 1 44 --aplicar   # executa
"""

from __future__ import annotations

import argparse
import logging
import sys

from dotenv import load_dotenv

from db.duplicados import (
    GrupoDuplicado,
    PlanoMerge,
    aplicar_merge,
    detectar_duplicados,
    listar_mesclados,
    planejar_merge,
)
from db.session import SessionLocal

logger = logging.getLogger(__name__)

PROG = "python -m scripts.duplicados_parlamentares"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Revisão manual de parlamentares cadastrados em duplicidade no SAPL "
            "(mesma pessoa, ids distintos). A sugestão de id canônico é uma "
            "heurística de volume de registros, não uma identificação de pessoa "
            "— por isso a mescla exige ids explícitos e a flag --aplicar."
        ),
    )
    sub = parser.add_subparsers(dest="comando", required=True)

    p_listar = sub.add_parser(
        "listar", help="Grupos de mesmo nome, com atividade por id e sugestão."
    )
    p_listar.add_argument("--camara-id", type=int, required=True)
    p_listar.add_argument(
        "--incluir-resolvidos",
        action="store_true",
        help="Mostra também os grupos já mesclados (por padrão só os pendentes).",
    )

    p_conf = sub.add_parser(
        "confirmar",
        help="Reponta as FKs dos duplicados para o canônico (dry-run por padrão).",
    )
    p_conf.add_argument("canonico_id", type=int, help="Id que permanece.")
    p_conf.add_argument(
        "duplicado_ids", type=int, nargs="+", help="Ids absorvidos pelo canônico."
    )
    p_conf.add_argument(
        "--aplicar",
        action="store_true",
        help="Executa de fato. Sem esta flag, nada é alterado.",
    )

    return parser


# ---------------------------------------------------------------------------
# listar
# ---------------------------------------------------------------------------


def _autorias_contradizem(grupo: GrupoDuplicado) -> bool:
    """True quando o id com mais autorias não é o sugerido como canônico.

    Acontece de verdade em Cascavel (um cadastro guarda votos e presenças, o
    outro as matérias) e é o caso em que a sugestão automática merece menos
    confiança — vale avisar em vez de deixar o revisor somar colunas na mão.
    """
    ativos = [m for m in grupo.membros if not m.mesclado]
    if len(ativos) < 2:
        return False
    campeao_autorias = max(ativos, key=lambda m: m.autorias)
    return (
        campeao_autorias.autorias > 0
        and campeao_autorias.parlamentar_id != grupo.sugestao_canonico.parlamentar_id
    )


def _imprimir_grupos(grupos: list[GrupoDuplicado], camara_id: int) -> None:
    if not grupos:
        print(
            f"OK: nenhum nome_completo repetido na câmara id={camara_id} "
            "(ou os grupos existentes já foram mesclados — veja --incluir-resolvidos)."
        )
        return

    print(
        f"\n{len(grupos)} grupo(s) de possível duplicidade na câmara id={camara_id}.\n"
        "Atividade = mandatos com votação apurada + votos nominais + presenças. "
        "Serve para ver qual id concentra o histórico; não identifica a pessoa."
    )

    for grupo in grupos:
        sugestao = grupo.sugestao_canonico
        print()
        print(f"  {grupo.nome_completo!r} — {len(grupo.membros)} cadastros:")
        print(
            f"    {'id':>6}  {'sapl_id':>7}  {'mand.*':>6}  {'votos':>6}  "
            f"{'presenças':>9}  {'atividade':>9}  {'autorias':>8}  situação"
        )
        for m in sorted(grupo.membros, key=lambda x: -x.atividade_total):
            if m.mesclado:
                situacao = f"MESCLADO em id={m.mesclado_em_parlamentar_id}"
            elif m.parlamentar_id == sugestao.parlamentar_id:
                situacao = "<- sugestão de canônico (mais ativo)"
            else:
                situacao = ""
            sapl = m.sapl_id_origem if m.sapl_id_origem is not None else "-"
            print(
                f"    {m.parlamentar_id:>6}  {sapl:>7}  "
                f"{m.mandatos_com_votos:>6}  {m.votos_nominais:>6}  "
                f"{m.presencas:>9}  {m.atividade_total:>9}  {m.autorias:>8}  {situacao}"
            )
        if _autorias_contradizem(grupo):
            print(
                "    ^ as autorias apontam para OUTRO id do grupo. A sugestão pesa só "
                "atuação\n      em plenário; confira antes de aceitá-la."
            )
        if not grupo.resolvido:
            outros = " ".join(
                str(m.parlamentar_id)
                for m in grupo.membros
                if m.parlamentar_id != sugestao.parlamentar_id and not m.mesclado
            )
            print(f"    Simular: {PROG} confirmar {sugestao.parlamentar_id} {outros}")

    print(
        "\n* mandatos com `votos_recebidos` preenchido — o SAPL só apura votação "
        "para quem disputou e assumiu, então é o indício mais forte de cadastro real."
    )
    print("Nomes iguais podem ser homônimos: confira mandatos e partido antes de mesclar.")


def _imprimir_historico(session, camara_id: int) -> None:
    mesclas = listar_mesclados(session, camara_id)
    if not mesclas:
        return
    print(f"\nHistórico de mesclas já aplicadas nesta câmara ({len(mesclas)}):")
    for dup_id, dup_nome, dup_sapl, can_id, _can_nome in mesclas:
        print(f"    id={dup_id} (sapl_id={dup_sapl}, {dup_nome!r}) -> id={can_id}")


# ---------------------------------------------------------------------------
# confirmar
# ---------------------------------------------------------------------------


def _imprimir_plano(plano: PlanoMerge, *, aplicado: bool) -> None:
    cabecalho = "APLICADO" if aplicado else "SIMULAÇÃO (nada foi alterado)"
    print(f"\n=== {cabecalho} ===")
    print(
        f"Canônico: id={plano.canonico_id} ({plano.canonico_nome!r})\n"
        f"Absorve:  {', '.join(f'id={i}' for i in plano.duplicado_ids)}\n"
    )
    print(
        f"    {'tabela':<38}  {'redirec.':>8}  {'descart.':>8}  "
        f"{'antes':>7}  {'depois':>7}"
    )
    for m in plano.mudancas:
        if m.ausente:
            print(f"    {m.tabela:<38}  (tabela ausente neste schema)")
            continue
        if m.derivada:
            print(
                f"    {m.tabela:<38}  {'-':>8}  {'-':>8}  {m.antes_canonico:>7}  "
                f"{'?':>7}  {m.removidos_recalculaveis} linha(s) a recalcular"
            )
            continue
        print(
            f"    {m.tabela:<38}  {m.redirecionados:>8}  {m.descartados:>8}  "
            f"{m.antes_canonico:>7}  {m.depois_canonico:>7}"
        )
    print(
        f"\n    Total: {plano.total_redirecionados} registro(s) redirecionado(s), "
        f"{plano.total_descartados} descartado(s)."
    )

    if plano.total_descartados:
        print(
            "\n    ATENÇÃO: 'descartados' são linhas do duplicado que colidem com uma\n"
            "    linha do canônico na mesma chave natural (mesma legislatura, mesma\n"
            "    sessão, mesma votação). Elas são APAGADAS, não repontadas — o\n"
            "    registro do canônico prevalece. Essa parte não é reversível."
        )

    if plano.total_recalculaveis:
        print(
            f"\n    {plano.total_recalculaveis} linha(s) de indicador do(s) duplicado(s) "
            "são removidas\n    (valores derivados, calculados sobre registros que mudam "
            "de dono aqui).\n    Rode o recálculo de indicadores da câmara depois da mescla."
        )

    if not aplicado:
        ids = " ".join(str(i) for i in plano.duplicado_ids)
        print(f"\n    Para executar: {PROG} confirmar {plano.canonico_id} {ids} --aplicar")
    else:
        print(
            f"\n    Os ids {plano.duplicado_ids} ficaram com ativo=false e "
            f"mesclado_em_parlamentar_id={plano.canonico_id} (trilha de auditoria)."
        )


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    args = _build_parser().parse_args(argv)

    with SessionLocal() as session:
        if args.comando == "listar":
            grupos = detectar_duplicados(session, args.camara_id)
            if not args.incluir_resolvidos:
                grupos = [g for g in grupos if not g.resolvido]
            _imprimir_grupos(grupos, args.camara_id)
            _imprimir_historico(session, args.camara_id)
            return 0

        try:
            if args.aplicar:
                plano = aplicar_merge(session, args.canonico_id, args.duplicado_ids)
            else:
                plano = planejar_merge(session, args.canonico_id, args.duplicado_ids)
        except ValueError as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 1

        _imprimir_plano(plano, aplicado=plano.aplicado)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
