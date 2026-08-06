"""Regras sobre cadastros de parlamentar mesclados por deduplicação.

Quando duas linhas de `parlamentares` são a mesma pessoa, uma vira canônica e a
outra é marcada com `ativo=false` + `mesclado_em_parlamentar_id`. O registro
absorvido não é deletado — some da vida útil mas continua rastreável.

## Sobre a forma da regra do `ativo`

A formulação intuitiva seria "todo registro com `mesclado_em_parlamentar_id`
aponta para um parlamentar com `ativo=true`". **Ela é falsa**, e foi rejeitada
com contraexemplo real: em Cascavel, "Dorival Lino" tem os cadastros 15 e 16
mesclados (15 → 16), e o canônico 16 está legitimamente `ativo=false` — o
mandato dele terminou em 2025-12-08. Os dois cadastros já eram inativos antes da
mescla; não há nada errado aí.

Escrever a regra na forma ingênua criaria um teste que falha por dado correto,
que é o pior tipo de teste: ou some do radar por ser sempre vermelho, ou empurra
alguém a "consertar" o dado até o teste passar — corrompendo o banco para
satisfazer uma asserção equivocada.

O que a intuição queria capturar de fato é "a mescla não pode esconder um
parlamentar que está em exercício", e isso é `test_canonico_em_exercicio_esta_ativo`
abaixo — verificável e verdadeiro.
"""

from __future__ import annotations

import datetime

from sqlalchemy import text


def test_absorvido_nunca_aponta_para_outro_absorvido(db_session):
    """Sem cadeias: `mesclado_em_parlamentar_id` aponta sempre para um canônico.

    O que quebra: uma cadeia A→B→C faz todo consumidor que resolve o ponteiro
    UMA vez (o normal) parar em B, um cadastro morto e sem registros — os dados
    de A ficam invisíveis mesmo com a mescla tendo "funcionado". Como o
    redirecionamento de FKs move tudo para o alvo imediato, uma cadeia também
    espalha os registros da pessoa por dois cadastros diferentes.
    """
    cadeias = db_session.execute(
        text(
            "SELECT p.id AS absorvido, c.id AS alvo, c.mesclado_em_parlamentar_id AS alvo_do_alvo "
            "FROM parlamentares p JOIN parlamentares c ON c.id = p.mesclado_em_parlamentar_id "
            "WHERE p.mesclado_em_parlamentar_id IS NOT NULL "
            "  AND c.mesclado_em_parlamentar_id IS NOT NULL"
        )
    ).fetchall()

    assert not cadeias, (
        f"cadeia(s) de mescla encontradas: {cadeias}. Reaponte o absorvido "
        f"direto para o canônico final."
    )


def test_absorvido_esta_sempre_inativo(db_session):
    """Um cadastro absorvido não pode continuar ativo.

    O que quebra: ele volta a aparecer em `GET /parlamentares?ativo=true`, ou
    seja, a mesma pessoa listada duas vezes — exatamente o sintoma que a
    deduplicação existe para eliminar. Também engana o revisor na fila de
    vínculos, que veria um cadastro morto como candidato legítimo.
    """
    ativos = db_session.execute(
        text(
            "SELECT id, nome_completo, mesclado_em_parlamentar_id FROM parlamentares "
            "WHERE mesclado_em_parlamentar_id IS NOT NULL AND ativo IS NOT false"
        )
    ).fetchall()

    assert not ativos, f"cadastro(s) absorvido(s) ainda ativo(s): {ativos}"


def test_absorvido_nao_aponta_para_si_mesmo(db_session):
    """Autorreferência tornaria o cadastro invisível sem alvo para onde ir."""
    autos = db_session.execute(
        text(
            "SELECT id FROM parlamentares WHERE mesclado_em_parlamentar_id = id"
        )
    ).fetchall()

    assert not autos, f"cadastro(s) apontando para si mesmos: {autos}"


def test_canonico_em_exercicio_esta_ativo(db_session):
    """A mescla não pode esconder um parlamentar que está em exercício hoje.

    Esta é a forma correta da regra do `ativo` (ver o docstring do módulo sobre
    por que a forma literal foi rejeitada). O risco é concreto: o canônico é
    escolhido por volume de atuação em plenário, o que favorece o cadastro
    ANTIGO — é nele que estão os votos apurados de legislaturas passadas —
    enquanto o cadastro recente, que carrega `ativo=true` e o mandato em curso,
    costuma ser o absorvido.

    Já aconteceu de fato: Aldonir Cabral e Alécio Espínola saíram da mescla com
    `ativo=false` apesar de terem mandato até 2028, o que os removeria da
    listagem pública de parlamentares ativos. `db/duplicados.py` passou a fazer
    o canônico herdar `ativo=true` de qualquer membro do grupo; esta regra é a
    trava que impede a regressão voltar por outro caminho.
    """
    hoje = datetime.datetime.now(tz=datetime.UTC).date()
    escondidos = db_session.execute(
        text(
            "SELECT DISTINCT p.id, p.nome_completo, m.data_fim_mandato "
            "FROM parlamentares p JOIN mandatos m ON m.parlamentar_id = p.id "
            "WHERE p.ativo IS NOT true "
            "  AND p.mesclado_em_parlamentar_id IS NULL "
            "  AND EXISTS (SELECT 1 FROM parlamentares a "
            "              WHERE a.mesclado_em_parlamentar_id = p.id) "
            "  AND m.data_inicio_mandato <= :hoje AND m.data_fim_mandato >= :hoje"
        ),
        {"hoje": hoje},
    ).fetchall()

    assert not escondidos, (
        f"canônico(s) com mandato vigente marcados como inativos: {escondidos}. "
        f"A mescla escondeu parlamentar em exercício."
    )


def test_ponteiro_de_mescla_aponta_para_cadastro_existente(db_session):
    """FK garante isso no banco; a regra existe para o caso de ela ser derrubada
    numa migração futura, já que o efeito (rastro de auditoria apontando para o
    nada) é silencioso."""
    quebrados = db_session.execute(
        text(
            "SELECT p.id, p.mesclado_em_parlamentar_id FROM parlamentares p "
            "WHERE p.mesclado_em_parlamentar_id IS NOT NULL AND NOT EXISTS "
            "(SELECT 1 FROM parlamentares c WHERE c.id = p.mesclado_em_parlamentar_id)"
        )
    ).fetchall()

    assert not quebrados, f"ponteiro(s) de mescla órfãos: {quebrados}"
