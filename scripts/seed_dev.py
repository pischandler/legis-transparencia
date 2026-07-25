"""Seed de dados sintéticos para desenvolvimento local.

Cria um município, câmara, legislatura, partidos, parlamentares (com
mandatos), matérias legislativas (com autorias), sessões plenárias (com
presenças) e votações nominais — o suficiente para exercitar a API e o
frontend sem depender do harvester real do SAPL, que é deliberadamente lento
(concorrência 1 contra a origem, ver harvester/sapl/client.py) e não serve
para iteração rápida no dia a dia.

Idempotente: se o município de desenvolvimento já existir, não faz nada — não
duplica dados a cada `make seed`. Para recomeçar do zero, resete o schema
primeiro (`make db-reset`) e rode de novo.

Uso: python -m scripts.seed_dev  (ou `make seed`)
"""

from __future__ import annotations

import datetime

from sqlalchemy import select

from db.indicators import recalcular_indicadores
from db.models import (
    Autoria,
    CamaraMunicipal,
    Legislatura,
    Mandato,
    MateriaLegislativa,
    Municipio,
    Parlamentar,
    Partido,
    Presenca,
    SessaoPlenaria,
    Votacao,
    VotoNominal,
)
from db.session import SessionLocal

CODIGO_IBGE_DEV = "0000000"

PARLAMENTARES = [
    ("Alécio Natalino Espínola", "Alécio Espínola", "M", "PP"),
    ("Antonio Marcos Gomes Nogueira", "Antonio Marcos", "M", "PP"),
    ("Bruna Silva Santos", "Bruna Santos", "F", "PT"),
    ("Carlos Eduardo Lima", "Carlos Lima", "M", "PT"),
    ("Denise Aparecida Rocha", "Denise Rocha", "F", "PSD"),
    ("Eduardo Ferreira Costa", "Eduardo Costa", "M", "PSD"),
]

TIPOS_MATERIA = ["Projeto de Lei", "Requerimento", "Moção", "Indicação"]

# índice do parlamentar (em PARLAMENTARES) -> quais das 12 matérias ele propôs
AUTORIAS = {0: range(4), 1: range(4, 6), 2: range(6, 9), 3: range(9, 11), 4: range(11, 12), 5: range(0)}

# uma votação nominal por sessão, cobrindo as 4 primeiras matérias
VOTOS_POR_VOTACAO = [
    {0: "Sim", 1: "Sim", 2: "Não", 3: "Não", 4: "Sim", 5: "Sim"},
    {0: "Sim", 1: "Não", 2: "Sim", 3: "Sim", 4: "Sim", 5: "Abstenção"},
    {0: "Não", 1: "Não", 2: "Sim", 3: "Sim", 4: "Não", 5: "Não"},
    {0: "Sim", 1: "Sim", 2: "Sim", 3: "Não", 4: "Sim", 5: "Sim"},
]


def seed() -> None:
    with SessionLocal() as session:
        existing = session.execute(
            select(Municipio).where(Municipio.codigo_ibge == CODIGO_IBGE_DEV)
        ).scalar_one_or_none()
        if existing is not None:
            print(f"Município de desenvolvimento já existe (id={existing.id}); nada a fazer.")
            print("Para recomeçar do zero: make db-reset && make seed")
            return

        municipio = Municipio(
            codigo_ibge=CODIGO_IBGE_DEV, nome="Cidade Exemplo", uf="PR", populacao_estimada=100_000
        )
        session.add(municipio)
        session.flush()

        camara = CamaraMunicipal(
            municipio_id=municipio.id,
            nome_oficial="Câmara Municipal de Cidade Exemplo",
            numero_cadeiras_atual=len(PARLAMENTARES),
        )
        session.add(camara)
        session.flush()

        legislatura = Legislatura(
            camara_id=camara.id,
            numero=1,
            data_inicio=datetime.date(2025, 1, 1),
            data_fim=datetime.date(2028, 12, 31),
        )
        session.add(legislatura)
        session.flush()

        partidos = {
            sigla: Partido(sigla=sigla, nome_completo=nome)
            for sigla, nome in [
                ("PP", "Progressistas"),
                ("PT", "Partido dos Trabalhadores"),
                ("PSD", "Partido Social Democrático"),
            ]
        }
        session.add_all(partidos.values())
        session.flush()

        parlamentares = []
        for nome_completo, nome_parlamentar, sexo, sigla in PARLAMENTARES:
            p = Parlamentar(
                camara_id=camara.id,
                nome_completo=nome_completo,
                nome_parlamentar=nome_parlamentar,
                sexo=sexo,
                ativo=True,
            )
            session.add(p)
            parlamentares.append(p)
        session.flush()

        for p, (_, _, _, sigla) in zip(parlamentares, PARLAMENTARES, strict=True):
            session.add(
                Mandato(
                    parlamentar_id=p.id,
                    legislatura_id=legislatura.id,
                    partido_id=partidos[sigla].id,
                    condicao="Titular",
                )
            )

        materias = []
        for i in range(12):
            m = MateriaLegislativa(
                camara_id=camara.id,
                tipo=TIPOS_MATERIA[i % len(TIPOS_MATERIA)],
                numero=i + 1,
                ano=2025,
                ementa=f"Ementa da matéria {i + 1}",
                indexacao="saude educacao",
                data_apresentacao=datetime.date(2025, (i % 12) + 1, 10),
            )
            session.add(m)
            materias.append(m)
        session.flush()

        for parl_idx, materia_indices in AUTORIAS.items():
            for mat_idx in materia_indices:
                session.add(
                    Autoria(
                        materia_id=materias[mat_idx].id,
                        parlamentar_id=parlamentares[parl_idx].id,
                        tipo_participacao="Autor",
                    )
                )

        sessoes = []
        for i in range(5):
            s = SessaoPlenaria(
                camara_id=camara.id,
                legislatura_id=legislatura.id,
                data=datetime.date(2025, i + 1, 5),
                tipo_sessao="Ordinária",
            )
            session.add(s)
            sessoes.append(s)
        session.flush()

        for i, s in enumerate(sessoes):
            for j, p in enumerate(parlamentares):
                if not (i == 2 and j in (4, 5)):  # dois parlamentares faltam na 3ª sessão
                    session.add(Presenca(sessao_id=s.id, parlamentar_id=p.id, presente=True))

        for idx, votos in enumerate(VOTOS_POR_VOTACAO):
            v = Votacao(
                materia_id=materias[idx].id,
                sessao_id=sessoes[idx].id,
                data_hora=datetime.datetime(2025, idx + 1, 5, 10, 0),  # noqa: DTZ001 — coluna naive por design
                tipo="nominal",
                resultado="Aprovada",
                votos_sim=sum(1 for voto in votos.values() if voto == "Sim"),
                votos_nao=sum(1 for voto in votos.values() if voto == "Não"),
                abstencoes=sum(1 for voto in votos.values() if voto == "Abstenção"),
            )
            session.add(v)
            session.flush()
            for parl_idx, voto in votos.items():
                session.add(VotoNominal(votacao_id=v.id, parlamentar_id=parlamentares[parl_idx].id, voto=voto))

        session.commit()
        print(f"Seed criado: município id={municipio.id}, câmara id={camara.id}.")

        stats = recalcular_indicadores(session, camara.id)
        print(f"Indicadores recalculados: {stats}")


if __name__ == "__main__":
    seed()
