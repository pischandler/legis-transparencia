"""Resolução (sugestão + revisão humana) de vínculos candidato-TSE ↔ parlamentar.

TSE e SAPL não compartilham identificador comum, e o schema não guarda CPF de
parlamentar (decisão de privacidade do projeto — ver Seção 11 do relatório
técnico), então a única ligação possível é por nome. Nome é evidência
probabilística, não chave: homônimos existem, nomes de urna divergem do nome
civil, e grafias variam entre as duas fontes.

Por isso este módulo **nunca vincula automaticamente**. O fluxo é:

1. `gerar_vinculos_candidatos` — calcula similaridade (rapidfuzz) e grava
   sugestões em `vinculos_parlamentar_tse_pendentes` com `status='pendente'`.
2. `listar_vinculos` — fila de revisão, ordenada por score, mostrando os dois
   nomes lado a lado.
3. `confirmar_vinculo` / `rejeitar_vinculo` — decisão **humana**, e só a
   confirmação preenche `doacoes_campanha_tse.parlamentar_id`.

Consequência de design: `doacoes_campanha_tse.parlamentar_id IS NOT NULL` é
equivalente a "vínculo confirmado por revisão humana". Consumidores públicos
(API, indicadores, frontend) filtram por essa coluna e ficam corretos por
construção, sem precisar conhecer a tabela de pendências.
"""

from __future__ import annotations

import datetime
import logging
import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from db.enriquecimento import (
    STATUS_CONFIRMADO,
    STATUS_PENDENTE,
    STATUS_REJEITADO,
    DoacaoCampanhaTse,
    VinculoParlamentarTsePendente,
)
from db.models import Parlamentar

logger = logging.getLogger(__name__)

# Score mínimo (0–100) para uma sugestão sequer ser gravada na fila. Não é
# limiar de confirmação — nada é confirmado automaticamente. Serve só para não
# poluir a revisão com pares obviamente não relacionados. 70 é deliberadamente
# permissivo: é melhor o revisor descartar uma sugestão ruim do que o sistema
# esconder um vínculo real por causa de uma grafia muito divergente.
SCORE_MINIMO_PADRAO = 70.0

# Quantas sugestões por candidato TSE guardar. Mais de uma é essencial: quando
# há homônimos ou nomes parecidos na mesma câmara, o revisor precisa ver os
# concorrentes lado a lado para decidir — mostrar só o "melhor" esconderia
# justamente o caso ambíguo, que é o perigoso.
MAX_SUGESTOES_PADRAO = 3

_NAO_ALFANUMERICO = re.compile(r"[^A-Z0-9\s]")
_ESPACOS = re.compile(r"\s+")


def normalizar_nome(nome: str) -> str:
    """Uppercase, sem acento e sem pontuação, com espaços colapsados.

    O TSE grava nomes em caixa alta e sem padronização de acento; o SAPL usa
    caixa mista com acentuação. Comparar sem normalizar produziria scores
    artificialmente baixos para o mesmo nome.
    """
    sem_acento = unicodedata.normalize("NFKD", nome)
    sem_acento = "".join(c for c in sem_acento if not unicodedata.combining(c))
    limpo = _NAO_ALFANUMERICO.sub(" ", sem_acento.upper())
    return _ESPACOS.sub(" ", limpo).strip()


def score_nomes(nome_a: str, nome_b: str) -> float:
    """Similaridade 0–100 entre dois nomes, já normalizados internamente.

    Usa `token_sort_ratio` (ordena os tokens antes de comparar), que absorve
    inversões comuns entre as fontes ("SILVA, JOAO" vs "JOAO SILVA") sem
    ignorar tokens ausentes.

    Deliberadamente **não** usa `token_set_ratio`: ele dá 100 quando um nome é
    subconjunto do outro, então "JOAO SILVA" casaria perfeitamente com "JOAO
    SILVA SANTOS" — exatamente o tipo de falso positivo confiante que mais
    engana numa revisão manual, porque o score alto sugere certeza onde há
    ambiguidade real.
    """
    return float(fuzz.token_sort_ratio(normalizar_nome(nome_a), normalizar_nome(nome_b)))


@dataclass(frozen=True)
class SugestaoVinculo:
    candidato_sq_candidato: int
    candidato_nome: str
    parlamentar_id: int
    parlamentar_nome_comparado: str
    campo_comparado: str
    score: float


def melhor_par_nome_parlamentar(
    nome_externo: str, parlamentar: Parlamentar
) -> tuple[str, str, float]:
    """Melhor (campo, texto, score) entre `nome_completo` e `nome_parlamentar`.

    Compara contra os dois porque a fonte externa usa ora o nome civil, ora o
    nome de urna/apelido — e no SAPL essa distinção cai em colunas diferentes.

    Público (e nomeado sem prefixo de fonte) porque não é específico do TSE: o
    cruzamento sócio ↔ parlamentar (`db/vinculos_socio.py`) tem exatamente o
    mesmo problema e reusa esta função, para que "como um nome externo é
    comparado com um parlamentar" tenha uma implementação só.
    """
    candidatos = [("nome_completo", parlamentar.nome_completo)]
    if parlamentar.nome_parlamentar:
        candidatos.append(("nome_parlamentar", parlamentar.nome_parlamentar))

    campo, texto = candidatos[0]
    melhor = score_nomes(nome_externo, texto)
    for campo_atual, texto_atual in candidatos[1:]:
        s = score_nomes(nome_externo, texto_atual)
        if s > melhor:
            campo, texto, melhor = campo_atual, texto_atual, s
    return campo, texto, melhor


def calcular_sugestoes(
    session: Session,
    camara_id: int,
    *,
    ano_eleicao: int | None = None,
    score_minimo: float = SCORE_MINIMO_PADRAO,
    max_sugestoes: int = MAX_SUGESTOES_PADRAO,
) -> list[SugestaoVinculo]:
    """Calcula (sem gravar) as sugestões de vínculo para os candidatos do TSE.

    O espaço de busca é pequeno por construção (candidatos de um município/cargo
    × parlamentares de uma câmara), então a comparação em memória é adequada —
    não é o caso de `splink`, que só se justifica em bases grandes.
    """
    stmt_candidatos = select(
        DoacaoCampanhaTse.candidato_sq_candidato,
        func.min(DoacaoCampanhaTse.candidato_nome),
    ).group_by(DoacaoCampanhaTse.candidato_sq_candidato)
    if ano_eleicao is not None:
        stmt_candidatos = stmt_candidatos.where(
            DoacaoCampanhaTse.ano_eleicao == ano_eleicao
        )
    candidatos = session.execute(stmt_candidatos).all()

    parlamentares = list(
        session.scalars(select(Parlamentar).where(Parlamentar.camara_id == camara_id))
    )
    if not parlamentares:
        logger.warning("Câmara %s não tem parlamentares sincronizados.", camara_id)
        return []

    sugestoes: list[SugestaoVinculo] = []
    for sq_candidato, candidato_nome in candidatos:
        pares = []
        for parlamentar in parlamentares:
            campo, texto, score = melhor_par_nome_parlamentar(
                candidato_nome, parlamentar
            )
            if score >= score_minimo:
                pares.append(
                    SugestaoVinculo(
                        candidato_sq_candidato=sq_candidato,
                        candidato_nome=candidato_nome,
                        parlamentar_id=parlamentar.id,
                        parlamentar_nome_comparado=texto,
                        campo_comparado=campo,
                        score=round(score, 2),
                    )
                )
        pares.sort(key=lambda s: s.score, reverse=True)
        sugestoes.extend(pares[:max_sugestoes])
    return sugestoes


def gerar_vinculos_candidatos(
    session: Session,
    camara_id: int,
    *,
    ano_eleicao: int | None = None,
    score_minimo: float = SCORE_MINIMO_PADRAO,
    max_sugestoes: int = MAX_SUGESTOES_PADRAO,
) -> int:
    """Materializa as sugestões em `vinculos_parlamentar_tse_pendentes`.

    Idempotente e **não destrutivo para decisões humanas**: reexecutar atualiza
    o score de sugestões ainda `pendente`, mas nunca sobrescreve o status de
    uma linha já `confirmado`/`rejeitado` (senão uma reexecução rotineira
    apagaria a revisão manual, que é o dado mais caro deste fluxo). Retorna
    quantas sugestões novas foram inseridas.
    """
    sugestoes = calcular_sugestoes(
        session,
        camara_id,
        ano_eleicao=ano_eleicao,
        score_minimo=score_minimo,
        max_sugestoes=max_sugestoes,
    )
    if not sugestoes:
        return 0

    existentes = {
        (v.candidato_sq_candidato, v.parlamentar_id): v
        for v in session.scalars(select(VinculoParlamentarTsePendente))
    }

    novos = 0
    for sugestao in sugestoes:
        chave = (sugestao.candidato_sq_candidato, sugestao.parlamentar_id)
        existente = existentes.get(chave)
        if existente is None:
            session.add(
                VinculoParlamentarTsePendente(
                    candidato_sq_candidato=sugestao.candidato_sq_candidato,
                    candidato_nome=sugestao.candidato_nome,
                    parlamentar_id=sugestao.parlamentar_id,
                    parlamentar_nome_comparado=sugestao.parlamentar_nome_comparado,
                    campo_comparado=sugestao.campo_comparado,
                    score_similaridade=sugestao.score,
                    status=STATUS_PENDENTE,
                )
            )
            novos += 1
        elif existente.status == STATUS_PENDENTE:
            existente.score_similaridade = sugestao.score
            existente.parlamentar_nome_comparado = sugestao.parlamentar_nome_comparado
            existente.campo_comparado = sugestao.campo_comparado
            existente.candidato_nome = sugestao.candidato_nome

    session.commit()
    logger.info(
        "%d sugestões novas gravadas (%d avaliadas); nenhuma foi confirmada "
        "automaticamente — revise com `python -m scripts.vinculos_tse listar`.",
        novos,
        len(sugestoes),
    )
    return novos


def listar_vinculos(
    session: Session,
    *,
    status: str | None = STATUS_PENDENTE,
    camara_id: int | None = None,
) -> list[VinculoParlamentarTsePendente]:
    """Fila de revisão, ordenada por score decrescente."""
    stmt = select(VinculoParlamentarTsePendente).order_by(
        VinculoParlamentarTsePendente.candidato_sq_candidato,
        VinculoParlamentarTsePendente.score_similaridade.desc(),
    )
    if status is not None:
        stmt = stmt.where(VinculoParlamentarTsePendente.status == status)
    if camara_id is not None:
        stmt = stmt.join(Parlamentar).where(Parlamentar.camara_id == camara_id)
    return list(session.scalars(stmt))


def _aplicar_parlamentar_nas_doacoes(
    session: Session, sq_candidato: int, parlamentar_id: int | None
) -> int:
    resultado = session.execute(
        update(DoacaoCampanhaTse)
        .where(DoacaoCampanhaTse.candidato_sq_candidato == sq_candidato)
        .values(parlamentar_id=parlamentar_id)
    )
    return resultado.rowcount


def confirmar_vinculo(
    session: Session,
    vinculo_id: int,
    *,
    revisado_por: str,
    observacao: str | None = None,
) -> int:
    """Confirma um vínculo revisado e propaga para as doações do candidato.

    É o **único** caminho que preenche `doacoes_campanha_tse.parlamentar_id`.
    As demais sugestões do mesmo candidato são marcadas `rejeitado` na mesma
    transação — um candidato TSE é uma pessoa só, então confirmar uma sugestão
    logicamente descarta as concorrentes (e o índice UNIQUE parcial do banco
    recusaria uma segunda confirmação de qualquer forma).

    Retorna o número de doações vinculadas.
    """
    vinculo = session.get(VinculoParlamentarTsePendente, vinculo_id)
    if vinculo is None:
        raise ValueError(f"Vínculo id={vinculo_id} não encontrado.")
    if vinculo.status == STATUS_CONFIRMADO:
        logger.info("Vínculo id=%d já estava confirmado; nada a fazer.", vinculo_id)
        return 0

    agora = datetime.datetime.now(tz=datetime.UTC).replace(tzinfo=None)

    concorrentes = session.scalars(
        select(VinculoParlamentarTsePendente).where(
            VinculoParlamentarTsePendente.candidato_sq_candidato
            == vinculo.candidato_sq_candidato,
            VinculoParlamentarTsePendente.id != vinculo.id,
            VinculoParlamentarTsePendente.status != STATUS_REJEITADO,
        )
    )
    for concorrente in concorrentes:
        concorrente.status = STATUS_REJEITADO
        concorrente.revisado_por = revisado_por
        concorrente.revisado_em = agora
        concorrente.observacao = (
            f"Rejeitado automaticamente: vínculo id={vinculo.id} foi confirmado "
            "para este mesmo candidato."
        )

    vinculo.status = STATUS_CONFIRMADO
    vinculo.revisado_por = revisado_por
    vinculo.revisado_em = agora
    vinculo.observacao = observacao

    n_doacoes = _aplicar_parlamentar_nas_doacoes(
        session, vinculo.candidato_sq_candidato, vinculo.parlamentar_id
    )
    session.commit()
    logger.info(
        "Vínculo id=%d confirmado por %r: %d doações de %r vinculadas ao "
        "parlamentar id=%d.",
        vinculo_id,
        revisado_por,
        n_doacoes,
        vinculo.candidato_nome,
        vinculo.parlamentar_id,
    )
    return n_doacoes


def rejeitar_vinculo(
    session: Session,
    vinculo_id: int,
    *,
    revisado_por: str,
    observacao: str | None = None,
) -> int:
    """Rejeita uma sugestão. Se ela estava confirmada, desfaz o vínculo.

    Reverter é parte do fluxo de revisão: um vínculo confirmado por engano
    precisa poder ser desfeito, e desfazer significa devolver
    `doacoes_campanha_tse.parlamentar_id` para NULL — caso contrário as doações
    seguiriam publicamente atribuídas a alguém já desassociado.

    Retorna o número de doações desvinculadas (0 quando a sugestão só estava
    pendente).
    """
    vinculo = session.get(VinculoParlamentarTsePendente, vinculo_id)
    if vinculo is None:
        raise ValueError(f"Vínculo id={vinculo_id} não encontrado.")

    estava_confirmado = vinculo.status == STATUS_CONFIRMADO
    vinculo.status = STATUS_REJEITADO
    vinculo.revisado_por = revisado_por
    vinculo.revisado_em = datetime.datetime.now(tz=datetime.UTC).replace(tzinfo=None)
    vinculo.observacao = observacao

    n_doacoes = 0
    if estava_confirmado:
        n_doacoes = _aplicar_parlamentar_nas_doacoes(
            session, vinculo.candidato_sq_candidato, None
        )
        logger.warning(
            "Vínculo id=%d estava CONFIRMADO e foi rejeitado por %r: %d doações "
            "desvinculadas (parlamentar_id volta a NULL).",
            vinculo_id,
            revisado_por,
            n_doacoes,
        )
    session.commit()
    return n_doacoes
