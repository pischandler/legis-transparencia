"""Regra: identidade só é atribuída a uma pessoa por confirmação humana.

Esta é a invariante central do projeto. TSE, Receita e SAPL não compartilham
identificador, e o schema não guarda CPF de parlamentar (decisão de
privacidade), então toda ligação com uma pessoa é feita por **nome** — evidência
probabilística, não chave. Homônimos existem.

O que quebra se ela falhar: o sistema publica que um parlamentar recebeu uma
doação, ou é sócio de uma empresa, sem que ninguém tenha verificado. Num produto
de transparência isso é uma acusação falsa sobre uma pessoa real, servida por
uma API pública — o pior modo de falha que este código tem.

Os testes abaixo verificam o **estado real do banco**, não uma fixture. É de
propósito: `db/vinculos.py` já tem teste de unidade provando que
`confirmar_vinculo` funciona. O que falta cobrir é o caminho contrário — um
`UPDATE` manual, um script avulso ou um harvester futuro gravando
`parlamentar_id` sem passar pela revisão. Nenhum teste de unidade pega isso.
"""

from __future__ import annotations

from sqlalchemy import text


def test_doacao_vinculada_tem_vinculo_tse_confirmado(db_session):
    """Toda doação com `parlamentar_id` preenchido tem um vínculo confirmado.

    `doacoes_campanha_tse.parlamentar_id IS NOT NULL` é, por construção, o filtro
    de "confirmado por humano" — é o que `GET /parlamentares/{id}/doacoes` usa.
    Se existir doação vinculada sem confirmação por trás, esse endpoint está
    publicando atribuição não revisada, e o filtro vira mentira.
    """
    orfas = db_session.execute(
        text(
            "SELECT d.id, d.candidato_nome, d.parlamentar_id "
            "FROM doacoes_campanha_tse d "
            "WHERE d.parlamentar_id IS NOT NULL AND NOT EXISTS ("
            "  SELECT 1 FROM vinculos_parlamentar_tse_pendentes v "
            "  WHERE v.candidato_sq_candidato = d.candidato_sq_candidato "
            "    AND v.parlamentar_id = d.parlamentar_id "
            "    AND v.status = 'confirmado')"
            " LIMIT 20"
        )
    ).fetchall()

    assert not orfas, (
        f"{len(orfas)} doação(ões) com parlamentar_id sem vínculo confirmado "
        f"correspondente (amostra: {orfas}). Alguém gravou parlamentar_id sem "
        f"passar por db.vinculos.confirmar_vinculo."
    )


def test_vinculo_confirmado_propagou_para_as_doacoes(db_session):
    """O inverso: confirmar sem propagar deixa a curadoria sem efeito.

    Não é falso positivo público (o endpoint não mostraria nada), mas é trabalho
    humano perdido silenciosamente — o revisor confirmou e a doação continua
    invisível. Detecta `confirmar_vinculo` interrompido no meio.
    """
    nao_propagados = db_session.execute(
        text(
            "SELECT v.id, v.candidato_nome, v.parlamentar_id "
            "FROM vinculos_parlamentar_tse_pendentes v "
            "WHERE v.status = 'confirmado' AND EXISTS ("
            "  SELECT 1 FROM doacoes_campanha_tse d "
            "  WHERE d.candidato_sq_candidato = v.candidato_sq_candidato "
            "    AND d.parlamentar_id IS DISTINCT FROM v.parlamentar_id)"
            " LIMIT 20"
        )
    ).fetchall()

    assert not nao_propagados, (
        f"{len(nao_propagados)} vínculo(s) confirmado(s) cujas doações não "
        f"apontam para o parlamentar confirmado (amostra: {nao_propagados})."
    )


def test_no_maximo_um_confirmado_por_candidato_tse(db_session):
    """Um candidato do TSE é uma pessoa só.

    O banco já impede isso com índice UNIQUE parcial, mas a regra é verificada
    aqui também porque o índice pode ser derrubado por uma migração futura sem
    que ninguém perceba — e a consequência (as mesmas doações atribuídas a duas
    pessoas diferentes) é grave demais para depender de uma trava só.
    """
    duplicados = db_session.execute(
        text(
            "SELECT candidato_sq_candidato, count(*) FROM "
            "vinculos_parlamentar_tse_pendentes WHERE status = 'confirmado' "
            "GROUP BY 1 HAVING count(*) > 1"
        )
    ).fetchall()

    assert not duplicados, (
        f"candidato(s) TSE com mais de um vínculo confirmado: {duplicados}"
    )


def test_no_maximo_um_confirmado_por_socio(db_session):
    """Mesma regra para o cruzamento sócio ↔ parlamentar.

    Aqui a chave é `socio_id` e não `parlamentar_id` de propósito: o mesmo
    parlamentar pode legitimamente ser sócio de várias empresas — participação
    múltipla é justamente o dado de interesse. O que não pode é um sócio ser
    confirmado como duas pessoas diferentes.
    """
    duplicados = db_session.execute(
        text(
            "SELECT socio_id, count(*) FROM vinculos_parlamentar_socio "
            "WHERE status = 'confirmado' GROUP BY 1 HAVING count(*) > 1"
        )
    ).fetchall()

    assert not duplicados, f"sócio(s) com mais de um vínculo confirmado: {duplicados}"


def test_status_de_vinculo_sempre_no_dominio(db_session):
    """Status fora do domínio faz o filtro de publicação falhar em aberto.

    Um `status='confirmed'` (inglês, digitado à mão) não casaria com o filtro
    `status='confirmado'` — a linha ficaria invisível na revisão, mas também não
    seria confirmada. Pior: um filtro escrito como `status != 'pendente'` em
    algum consumidor futuro passaria a tratá-la como aprovada.
    """
    for tabela in ("vinculos_parlamentar_tse_pendentes", "vinculos_parlamentar_socio"):
        invalidos = db_session.execute(
            text(
                f"SELECT DISTINCT status FROM {tabela} "
                "WHERE status NOT IN ('pendente', 'confirmado', 'rejeitado')"
            )
        ).fetchall()
        assert not invalidos, f"{tabela} tem status fora do domínio: {invalidos}"
