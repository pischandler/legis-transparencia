"""Resolução (sugestão + revisão humana) de vínculos sócio-QSA ↔ parlamentar.

Pergunta que este módulo existe para responder: *algum parlamentar é sócio de
uma empresa que doou para campanha?* Os sócios vêm do QSA da Receita Federal
(`socios_empresas`, populada a partir das empresas doadoras em `empresas_cnpj`)
e os parlamentares do SAPL.

Não há identificador comum entre as duas fontes. O QSA traz o CPF já mascarado
pela própria Receita (`***106879**`) e este projeto deliberadamente não guarda
CPF de parlamentar (CLAUDE.md / Seção 11 do relatório técnico), então nem
mesmo um hash comum é possível. Sobra o nome — evidência probabilística, não
chave: homônimos existem e são comuns.

Por isso, exatamente como em `db/vinculos.py`, **nada é vinculado
automaticamente**:

1. `gerar_vinculos_socios` — calcula similaridade (rapidfuzz) e grava sugestões
   em `vinculos_parlamentar_socio` com `status='pendente'`.
2. `listar_vinculos_socio` — fila de revisão, ordenada por score.
3. `confirmar_vinculo_socio` / `rejeitar_vinculo_socio` — decisão **humana**.

O risco aqui é maior que no fluxo TSE, não menor: uma doação atribuída ao
parlamentar errado é um erro grave, mas "parlamentar X é sócio da empresa que
o financiou" é uma acusação, e um homônimo mal confirmado a dirige a alguém
inocente. Nenhum score, por mais alto, dispensa a conferência humana.

**Por que módulo próprio e não uma extensão de `db/vinculos.py`:** as
primitivas de comparação de nome são genuinamente compartilhadas — mesmo
problema, mesma normalização — e por isso são *importadas* de lá
(`normalizar_nome`, `score_nomes`, `melhor_par_nome_parlamentar`), com uma
implementação só. O que é diferente é tudo o mais: a entidade da esquerda, a
tabela, a semântica de confirmação e a fonte de verdade do resultado. Juntar as
duas máquinas de estado no mesmo namespace produziria pares
`confirmar_vinculo`/`confirmar_vinculo_socio` a uma letra de distância, num
módulo onde escolher o errado no import grava na tabela errada silenciosamente.

**Onde fica o resultado confirmado.** Diferente do fluxo TSE — que copia o
`parlamentar_id` para `doacoes_campanha_tse` porque milhares de linhas de
doação compartilham um mesmo candidato e precisam do atalho —, aqui a relação é
1:1: cada linha de `socios_empresas` é um par (pessoa, empresa) e o índice
UNIQUE parcial já garante no banco que ela tem no máximo um parlamentar
confirmado. Não há nada para fanout, então denormalizar um `parlamentar_id`
para dentro de `socios_empresas` só criaria um segundo lugar onde o mesmo fato
mora — que precisaria ser desfeito junto a cada reversão de revisão, e que o
harvester da Receita (dono daquela tabela) teria de aprender a preservar.

A consequência é que `vinculos_parlamentar_socio` **é** a fonte de verdade, e
quem consome precisa filtrar `status = 'confirmado'` — um join descuidado sem
esse filtro publicaria sugestões pendentes como fato. Para que ninguém precise
lembrar disso, use `listar_socios_confirmados`, que já aplica o filtro.
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.enriquecimento import (
    STATUS_CONFIRMADO,
    STATUS_PENDENTE,
    STATUS_REJEITADO,
    SocioEmpresa,
    VinculoParlamentarSocio,
)
from db.models import Parlamentar
from db.vinculos import (
    MAX_SUGESTOES_PADRAO,
    SCORE_MINIMO_PADRAO,
    melhor_par_nome_parlamentar,
)

logger = logging.getLogger(__name__)

# Reexportados de `db/vinculos.py` de propósito: o limiar de triagem e o teto de
# sugestões respondem ao mesmo problema (quão divergente uma grafia pode ser e
# ainda valer revisão), então calibrá-los separadamente por fonte só criaria
# duas constantes para manter em sincronia. Continuam sendo triagem — nenhum
# valor de score confirma coisa alguma.
__all__ = [
    "MAX_SUGESTOES_PADRAO",
    "SCORE_MINIMO_PADRAO",
    "SugestaoVinculoSocio",
    "calcular_sugestoes_socio",
    "confirmar_vinculo_socio",
    "gerar_vinculos_socios",
    "listar_socios_confirmados",
    "listar_vinculos_socio",
    "melhores_scores_por_socio",
    "rejeitar_vinculo_socio",
]


@dataclass(frozen=True)
class SugestaoVinculoSocio:
    socio_id: int
    socio_nome: str
    socio_empresa_cnpj: str
    parlamentar_id: int
    parlamentar_nome_comparado: str
    campo_comparado: str
    score: float


def _parlamentares_elegiveis(session: Session, camara_id: int) -> list[Parlamentar]:
    """Parlamentares da câmara que podem receber uma sugestão.

    Exclui os cadastros absorvidos por mescla (`mesclado_em_parlamentar_id IS
    NOT NULL`, ver `db/duplicados.py`): eles são a *mesma pessoa* de um id
    canônico que também está na lista, então mantê-los produziria duas
    sugestões visualmente idênticas para o mesmo sócio, e confirmar a errada
    penduraria o vínculo num registro que o resto do sistema já trata como
    morto. É ruído garantido, não um caso ambíguo de verdade.
    """
    return list(
        session.scalars(
            select(Parlamentar).where(
                Parlamentar.camara_id == camara_id,
                Parlamentar.mesclado_em_parlamentar_id.is_(None),
            )
        )
    )


def calcular_sugestoes_socio(
    session: Session,
    camara_id: int,
    *,
    empresa_cnpj: str | None = None,
    score_minimo: float = SCORE_MINIMO_PADRAO,
    max_sugestoes: int = MAX_SUGESTOES_PADRAO,
) -> list[SugestaoVinculoSocio]:
    """Calcula (sem gravar) as sugestões de vínculo para os sócios do QSA.

    O espaço de busca é minúsculo por construção (sócios das empresas doadoras
    × parlamentares de uma câmara — hoje, na ordem de dezenas × dezenas), então
    a comparação em memória é adequada; `splink` só se justificaria em bases
    grandes.

    Guarda até `max_sugestoes` por sócio, não só a melhor: quando há nomes
    parecidos na mesma câmara, esconder os concorrentes esconderia justamente o
    caso ambíguo, que é o perigoso.
    """
    stmt_socios = select(SocioEmpresa)
    if empresa_cnpj is not None:
        stmt_socios = stmt_socios.where(SocioEmpresa.empresa_cnpj == empresa_cnpj)
    socios = list(session.scalars(stmt_socios))
    if not socios:
        logger.warning(
            "Nenhum sócio em `socios_empresas` para o filtro informado — rode "
            "`python -m scripts.sync_receita_cnpj` antes."
        )
        return []

    parlamentares = _parlamentares_elegiveis(session, camara_id)
    if not parlamentares:
        logger.warning("Câmara %s não tem parlamentares sincronizados.", camara_id)
        return []

    sugestoes: list[SugestaoVinculoSocio] = []
    for socio in socios:
        pares = []
        for parlamentar in parlamentares:
            campo, texto, score = melhor_par_nome_parlamentar(
                socio.nome_socio, parlamentar
            )
            if score >= score_minimo:
                pares.append(
                    SugestaoVinculoSocio(
                        socio_id=socio.id,
                        socio_nome=socio.nome_socio,
                        socio_empresa_cnpj=socio.empresa_cnpj,
                        parlamentar_id=parlamentar.id,
                        parlamentar_nome_comparado=texto,
                        campo_comparado=campo,
                        score=round(score, 2),
                    )
                )
        pares.sort(key=lambda s: s.score, reverse=True)
        sugestoes.extend(pares[:max_sugestoes])
    return sugestoes


def melhores_scores_por_socio(
    session: Session,
    camara_id: int,
    *,
    empresa_cnpj: str | None = None,
) -> list[tuple[str, str, str, float]]:
    """Melhor score de cada sócio **ignorando o limiar** — diagnóstico, não fluxo.

    Existe para responder "não deu nenhuma sugestão: foi por pouco ou por
    muito?" sem que ninguém precise baixar `score_minimo` para descobrir.
    Baixar o limiar para fabricar resultado é o antipadrão que esta função
    evita: ela mostra o quanto faltou sem gravar nada.

    Retorna `(nome_socio, empresa_cnpj, parlamentar_nome_comparado, score)`,
    ordenado do maior score para o menor.
    """
    stmt_socios = select(SocioEmpresa)
    if empresa_cnpj is not None:
        stmt_socios = stmt_socios.where(SocioEmpresa.empresa_cnpj == empresa_cnpj)
    socios = list(session.scalars(stmt_socios))
    parlamentares = _parlamentares_elegiveis(session, camara_id)
    if not socios or not parlamentares:
        return []

    linhas = []
    for socio in socios:
        melhor_texto, melhor_score = "", -1.0
        for parlamentar in parlamentares:
            _campo, texto, score = melhor_par_nome_parlamentar(
                socio.nome_socio, parlamentar
            )
            if score > melhor_score:
                melhor_texto, melhor_score = texto, score
        linhas.append(
            (socio.nome_socio, socio.empresa_cnpj, melhor_texto, round(melhor_score, 2))
        )
    linhas.sort(key=lambda linha: linha[3], reverse=True)
    return linhas


def gerar_vinculos_socios(
    session: Session,
    camara_id: int,
    *,
    empresa_cnpj: str | None = None,
    score_minimo: float = SCORE_MINIMO_PADRAO,
    max_sugestoes: int = MAX_SUGESTOES_PADRAO,
) -> int:
    """Materializa as sugestões em `vinculos_parlamentar_socio`.

    Idempotente e **não destrutivo para decisões humanas**: reexecutar atualiza
    o score de sugestões ainda `pendente`, mas nunca sobrescreve o status de
    uma linha já `confirmado`/`rejeitado` — senão uma reexecução rotineira do
    pipeline apagaria a revisão manual, que é o dado mais caro deste fluxo.

    Retorna quantas sugestões novas foram inseridas.
    """
    sugestoes = calcular_sugestoes_socio(
        session,
        camara_id,
        empresa_cnpj=empresa_cnpj,
        score_minimo=score_minimo,
        max_sugestoes=max_sugestoes,
    )
    if not sugestoes:
        logger.info(
            "Nenhum par sócio × parlamentar atingiu o score mínimo (%.1f). Zero "
            "sugestões é um resultado legítimo: parlamentar sócio de empresa "
            "doadora é raro. NÃO baixe o limiar para fabricar match.",
            score_minimo,
        )
        return 0

    ids_sugeridos = {s.socio_id for s in sugestoes}
    existentes = {
        (v.socio_id, v.parlamentar_id): v
        for v in session.scalars(
            select(VinculoParlamentarSocio).where(
                VinculoParlamentarSocio.socio_id.in_(ids_sugeridos)
            )
        )
    }

    novos = 0
    for sugestao in sugestoes:
        chave = (sugestao.socio_id, sugestao.parlamentar_id)
        existente = existentes.get(chave)
        if existente is None:
            session.add(
                VinculoParlamentarSocio(
                    socio_id=sugestao.socio_id,
                    socio_nome=sugestao.socio_nome,
                    socio_empresa_cnpj=sugestao.socio_empresa_cnpj,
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
            existente.socio_nome = sugestao.socio_nome
            existente.socio_empresa_cnpj = sugestao.socio_empresa_cnpj

    session.commit()
    logger.info(
        "%d sugestões novas gravadas (%d avaliadas); nenhuma foi confirmada "
        "automaticamente — revise com `python -m scripts.vinculos_socio listar`.",
        novos,
        len(sugestoes),
    )
    return novos


def listar_vinculos_socio(
    session: Session,
    *,
    status: str | None = STATUS_PENDENTE,
    camara_id: int | None = None,
) -> list[VinculoParlamentarSocio]:
    """Fila de revisão, agrupada por sócio e ordenada por score decrescente."""
    stmt = select(VinculoParlamentarSocio).order_by(
        VinculoParlamentarSocio.socio_id,
        VinculoParlamentarSocio.score_similaridade.desc(),
    )
    if status is not None:
        stmt = stmt.where(VinculoParlamentarSocio.status == status)
    if camara_id is not None:
        stmt = stmt.join(Parlamentar).where(Parlamentar.camara_id == camara_id)
    return list(session.scalars(stmt))


def listar_socios_confirmados(
    session: Session, *, camara_id: int | None = None
) -> list[VinculoParlamentarSocio]:
    """Vínculos sócio ↔ parlamentar **confirmados por revisão humana**.

    É o acessor que consumidores públicos (API, indicadores, frontend) devem
    usar. Existe para que o filtro `status = 'confirmado'` não fique a cargo de
    quem escreve o join: esquecê-lo publicaria sugestões pendentes — hipóteses
    geradas por similaridade de nome — como se fossem fato apurado.
    """
    return listar_vinculos_socio(
        session, status=STATUS_CONFIRMADO, camara_id=camara_id
    )


def confirmar_vinculo_socio(
    session: Session,
    vinculo_id: int,
    *,
    revisado_por: str,
    observacao: str | None = None,
) -> int:
    """Confirma um vínculo revisado. Só isto torna o vínculo público.

    As demais sugestões do mesmo sócio são marcadas `rejeitado` na mesma
    transação — uma linha de `socios_empresas` é uma pessoa só, então confirmar
    uma sugestão logicamente descarta as concorrentes (e o índice UNIQUE
    parcial do banco recusaria uma segunda confirmação de qualquer forma).

    Retorna quantas sugestões concorrentes foram rejeitadas junto — número
    diferente de zero é sinal de que havia ambiguidade real neste sócio e vale
    conferir a observação registrada.
    """
    vinculo = session.get(VinculoParlamentarSocio, vinculo_id)
    if vinculo is None:
        raise ValueError(f"Vínculo id={vinculo_id} não encontrado.")
    if vinculo.status == STATUS_CONFIRMADO:
        logger.info("Vínculo id=%d já estava confirmado; nada a fazer.", vinculo_id)
        return 0

    agora = datetime.datetime.now(tz=datetime.UTC).replace(tzinfo=None)

    concorrentes = list(
        session.scalars(
            select(VinculoParlamentarSocio).where(
                VinculoParlamentarSocio.socio_id == vinculo.socio_id,
                VinculoParlamentarSocio.id != vinculo.id,
                VinculoParlamentarSocio.status != STATUS_REJEITADO,
            )
        )
    )
    for concorrente in concorrentes:
        concorrente.status = STATUS_REJEITADO
        concorrente.revisado_por = revisado_por
        concorrente.revisado_em = agora
        concorrente.observacao = (
            f"Rejeitado automaticamente: vínculo id={vinculo.id} foi confirmado "
            "para este mesmo sócio."
        )

    vinculo.status = STATUS_CONFIRMADO
    vinculo.revisado_por = revisado_por
    vinculo.revisado_em = agora
    vinculo.observacao = observacao

    session.commit()
    logger.info(
        "Vínculo id=%d confirmado por %r: sócio %r (empresa %s) ↔ parlamentar "
        "id=%d; %d sugestão(ões) concorrente(s) rejeitada(s).",
        vinculo_id,
        revisado_por,
        vinculo.socio_nome,
        vinculo.socio_empresa_cnpj,
        vinculo.parlamentar_id,
        len(concorrentes),
    )
    return len(concorrentes)


def rejeitar_vinculo_socio(
    session: Session,
    vinculo_id: int,
    *,
    revisado_por: str,
    observacao: str | None = None,
) -> bool:
    """Rejeita uma sugestão. Se ela estava confirmada, desfaz o vínculo público.

    Reverter é parte do fluxo: um vínculo confirmado por engano precisa poder
    ser desfeito, e aqui desfazer é imediato — como a fonte de verdade é o
    próprio `status`, mudá-lo para `rejeitado` já retira o vínculo de
    `listar_socios_confirmados` e de qualquer consumidor que use aquele
    acessor. A linha não é apagada: a trilha de auditoria (quem rejeitou,
    quando, por quê) é o registro de que a acusação foi revista.

    Retorna `True` quando o vínculo estava confirmado e portanto deixou de ser
    público; `False` quando só estava pendente.
    """
    vinculo = session.get(VinculoParlamentarSocio, vinculo_id)
    if vinculo is None:
        raise ValueError(f"Vínculo id={vinculo_id} não encontrado.")

    estava_confirmado = vinculo.status == STATUS_CONFIRMADO
    vinculo.status = STATUS_REJEITADO
    vinculo.revisado_por = revisado_por
    vinculo.revisado_em = datetime.datetime.now(tz=datetime.UTC).replace(tzinfo=None)
    vinculo.observacao = observacao

    if estava_confirmado:
        logger.warning(
            "Vínculo id=%d estava CONFIRMADO e foi rejeitado por %r: sócio %r "
            "deixa de ser exibido como vinculado ao parlamentar id=%d.",
            vinculo_id,
            revisado_por,
            vinculo.socio_nome,
            vinculo.parlamentar_id,
        )
    session.commit()
    return estava_confirmado
