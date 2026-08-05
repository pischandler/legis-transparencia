"""CLI de revisão manual dos vínculos sócio-QSA ↔ parlamentar-SAPL.

Ferramenta de curadoria do cruzamento "algum parlamentar é sócio de empresa que
doou para campanha?". Gera sugestões por similaridade de nome e permite
confirmá-las/rejeitá-las uma a uma. **Nada é vinculado sem confirmação
explícita aqui** — ver `db/vinculos_socio.py` para o porquê.

Subcomandos:
    gerar       Calcula sugestões e grava como 'pendente' (não confirma nada).
    listar      Mostra a fila de revisão, lado a lado, ordenada por score.
    confirmar   Confirma um vínculo por id (torna-o público).
    rejeitar    Rejeita um vínculo (desfaz o vínculo se já estava confirmado).
    scores      Diagnóstico: melhor score de cada sócio, ignorando o limiar.

Uso:
    python -m scripts.vinculos_socio gerar --camara-id 1
    python -m scripts.vinculos_socio listar
    python -m scripts.vinculos_socio listar --status confirmado
    python -m scripts.vinculos_socio confirmar 12 --revisor "felipe"
    python -m scripts.vinculos_socio rejeitar 13 --revisor "felipe" --obs "homônimo"
    python -m scripts.vinculos_socio scores --camara-id 1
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
    VinculoParlamentarSocio,
)
from db.session import SessionLocal
from db.vinculos_socio import (
    MAX_SUGESTOES_PADRAO,
    SCORE_MINIMO_PADRAO,
    confirmar_vinculo_socio,
    gerar_vinculos_socios,
    listar_vinculos_socio,
    melhores_scores_por_socio,
    rejeitar_vinculo_socio,
)

logger = logging.getLogger(__name__)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.vinculos_socio",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Revisão manual dos vínculos entre sócios de empresas doadoras "
            "(QSA/Receita Federal) e parlamentares do SAPL. A ligação só pode "
            "ser feita por nome (o QSA traz o CPF já mascarado pela fonte e o "
            "schema não guarda CPF de parlamentar), o que é probabilístico — "
            "por isso nenhuma sugestão vira vínculo sem confirmação humana."
        ),
    )
    sub = parser.add_subparsers(dest="comando", required=True)

    p_gerar = sub.add_parser("gerar", help="Calcula sugestões e grava como 'pendente'.")
    p_gerar.add_argument("--camara-id", type=int, required=True)
    p_gerar.add_argument(
        "--empresa-cnpj", default=None, help="Restringe a uma empresa (14 dígitos)."
    )
    p_gerar.add_argument("--score-minimo", type=float, default=SCORE_MINIMO_PADRAO)
    p_gerar.add_argument("--max-sugestoes", type=int, default=MAX_SUGESTOES_PADRAO)

    p_listar = sub.add_parser("listar", help="Fila de revisão, ordenada por score.")
    p_listar.add_argument(
        "--status",
        choices=[STATUS_PENDENTE, STATUS_CONFIRMADO, STATUS_REJEITADO, "todos"],
        default=STATUS_PENDENTE,
    )
    p_listar.add_argument("--camara-id", type=int, default=None)

    p_conf = sub.add_parser("confirmar", help="Confirma um vínculo (torna-o público).")
    p_conf.add_argument("vinculo_id", type=int)
    p_conf.add_argument("--revisor", required=True, help="Quem está revisando (auditoria).")
    p_conf.add_argument("--obs", default=None)

    p_rej = sub.add_parser("rejeitar", help="Rejeita um vínculo (desfaz se confirmado).")
    p_rej.add_argument("vinculo_id", type=int)
    p_rej.add_argument("--revisor", required=True, help="Quem está revisando (auditoria).")
    p_rej.add_argument("--obs", default=None)

    p_scores = sub.add_parser(
        "scores",
        help="Diagnóstico: melhor score de cada sócio, mesmo abaixo do limiar.",
    )
    p_scores.add_argument("--camara-id", type=int, required=True)
    p_scores.add_argument("--empresa-cnpj", default=None)

    return parser


def _imprimir_fila(vinculos: list[VinculoParlamentarSocio]) -> None:
    if not vinculos:
        print("Nenhum vínculo encontrado com esse filtro.")
        return

    print()
    print(
        f"{'id':>5}  {'score':>6}  {'sócio (QSA/Receita)':<34}  "
        f"{'parlamentar (SAPL)':<34}  {'parl_id':>7}  empresa / campo / status"
    )
    print("-" * 140)

    # Agrupa por sócio para que as sugestões concorrentes de uma mesma pessoa
    # apareçam juntas — confirmar uma delas rejeita as outras, então o revisor
    # precisa vê-las lado a lado antes de escolher.
    por_socio: dict[int, list[VinculoParlamentarSocio]] = {}
    for v in vinculos:
        por_socio.setdefault(v.socio_id, []).append(v)

    for i, (_socio_id, grupo) in enumerate(por_socio.items()):
        if i:
            print()
        nomes = [v.parlamentar_nome_comparado.casefold() for v in grupo]
        homonimos = len(grupo) > 1 and len(set(nomes)) < len(nomes)

        for v in grupo:
            extra = f"{v.socio_empresa_cnpj} / {v.campo_comparado}"
            if v.status != STATUS_PENDENTE:
                extra = f"{extra} / {v.status.upper()}"
            print(
                f"{v.id:>5}  {float(v.score_similaridade):>6.2f}  "
                f"{v.socio_nome[:34]:<34}  {v.parlamentar_nome_comparado[:34]:<34}  "
                f"{v.parlamentar_id:>7}  {extra}"
            )
        if homonimos:
            print(
                "        ^ ATENÇÃO: mesmo nome em parlamentar_id diferentes — "
                "provável cadastro duplicado no SAPL (mesma pessoa)."
            )
            print(
                "          Resolva a duplicidade antes "
                "(python -m scripts.duplicados_parlamentares)."
            )

    print()
    print(
        f"{len(vinculos)} vínculo(s). Score é triagem, não veredito — "
        "confirmar aqui afirma publicamente que o parlamentar é sócio da empresa."
    )
    print('Confirmar:  python -m scripts.vinculos_socio confirmar <id> --revisor "seu-nome"')
    print('Rejeitar:   python -m scripts.vinculos_socio rejeitar  <id> --revisor "seu-nome"')


def _imprimir_scores(linhas: list[tuple[str, str, str, float]]) -> None:
    if not linhas:
        print("Nenhum sócio ou nenhum parlamentar elegível para comparar.")
        return

    print()
    print(f"{'score':>6}  {'sócio (QSA)':<36}  {'empresa':<16}  parlamentar mais próximo")
    print("-" * 120)
    for nome_socio, cnpj, parlamentar_nome, score in linhas:
        print(f"{score:>6.2f}  {nome_socio[:36]:<36}  {cnpj:<16}  {parlamentar_nome}")
    print()
    print(
        f"Limiar de triagem: {SCORE_MINIMO_PADRAO:.1f}. Esta listagem é "
        "diagnóstico — nada foi gravado."
    )
    print(
        "Se o melhor score ficou abaixo do limiar, a resposta correta é ZERO "
        "sugestões, não um limiar menor."
    )


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    args = _build_parser().parse_args(argv)

    with SessionLocal() as session:
        if args.comando == "gerar":
            novos = gerar_vinculos_socios(
                session,
                args.camara_id,
                empresa_cnpj=args.empresa_cnpj,
                score_minimo=args.score_minimo,
                max_sugestoes=args.max_sugestoes,
            )
            pendentes = listar_vinculos_socio(session, status=STATUS_PENDENTE)
            print(f"\n{novos} sugestão(ões) nova(s). {len(pendentes)} pendente(s) no total.")
            print("NENHUM vínculo foi confirmado automaticamente.")
            if not novos and not pendentes:
                print(
                    "Zero sugestões é um resultado legítimo: parlamentar sócio de "
                    "empresa doadora é raro. Para saber se faltou pouco, rode "
                    f"`python -m scripts.vinculos_socio scores --camara-id {args.camara_id}`."
                )
            else:
                print("Revise com: python -m scripts.vinculos_socio listar")
            return 0

        if args.comando == "listar":
            status = None if args.status == "todos" else args.status
            _imprimir_fila(
                listar_vinculos_socio(session, status=status, camara_id=args.camara_id)
            )
            return 0

        if args.comando == "scores":
            _imprimir_scores(
                melhores_scores_por_socio(
                    session, args.camara_id, empresa_cnpj=args.empresa_cnpj
                )
            )
            return 0

        try:
            if args.comando == "confirmar":
                n = confirmar_vinculo_socio(
                    session, args.vinculo_id, revisado_por=args.revisor, observacao=args.obs
                )
                print(f"\nVínculo {args.vinculo_id} confirmado.")
                print(
                    "Este sócio passa a ser exibido publicamente como o parlamentar "
                    "vinculado."
                )
                if n:
                    print(f"{n} sugestão(ões) concorrente(s) rejeitada(s) automaticamente.")
            else:
                desfez = rejeitar_vinculo_socio(
                    session, args.vinculo_id, revisado_por=args.revisor, observacao=args.obs
                )
                print(f"\nVínculo {args.vinculo_id} rejeitado.")
                if desfez:
                    print("O vínculo estava CONFIRMADO e deixou de ser público.")
        except ValueError as exc:
            print(f"Erro: {exc}", file=sys.stderr)
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
