"""Regra: toda FK para `parlamentares` acompanha a deduplicação de cadastros.

Movido de `tests/test_duplicados_parlamentares.py` — é invariante do schema
inteiro, não comportamento de `db/duplicados.py`. A diferença importa: o teste
precisa falhar quando alguém cria uma tabela nova em QUALQUER módulo, mesmo sem
tocar no código de mesclagem. Já pegou uma regressão real (a tabela
`vinculos_parlamentar_socio`, criada em outra frente de trabalho).
"""

from __future__ import annotations

import pathlib
import subprocess
import sys

from db.duplicados import TABELAS_COM_PARLAMENTAR
from db.models import Base

# As tabelas que a mescla precisa cobrir. Algumas só existem depois que a fonte
# correspondente é integrada; a cobertura estrutural abaixo é o que garante que
# nenhuma FK nova escape, independentemente desta lista.
TABELAS_OBRIGATORIAS = {
    "votos_nominais",
    "presencas",
    "autorias",
    "mandatos",
    "filiacoes_partidarias",
    "vinculos_parlamentar_tse_pendentes",
    "doacoes_campanha_tse",
}


def test_lista_cobre_as_tabelas_exigidas():
    nomes = {spec.tabela for spec in TABELAS_COM_PARLAMENTAR}
    assert TABELAS_OBRIGATORIAS <= nomes


def test_toda_fk_para_parlamentares_esta_na_lista():
    """O que quebra: uma tabela nova com `parlamentar_id` fora da lista mantém
    seus registros apontando para um cadastro marcado como duplicata. O banco
    continua íntegro (a FK existe), mas o dado fica invisível — os indicadores
    passam a consultar o canônico, e aquele pedaço do histórico simplesmente
    some, sem erro em lugar nenhum.
    """
    declaradas = {spec.tabela for spec in TABELAS_COM_PARLAMENTAR}
    no_schema = {
        tabela.name
        for tabela in Base.metadata.tables.values()
        if tabela.name != "parlamentares"
        and any(
            fk.column.table.name == "parlamentares"
            for coluna in tabela.columns
            for fk in coluna.foreign_keys
        )
    }
    assert no_schema <= declaradas, (
        f"FKs para parlamentares fora de TABELAS_COM_PARLAMENTAR: "
        f"{sorted(no_schema - declaradas)}. Acrescente-as em db/duplicados.py, "
        f"senão a mescla deixa esses registros órfãos."
    )


def test_modulo_registra_sozinho_as_tabelas_que_declara():
    """O que quebra: `Base.metadata` só conhece tabelas de módulos importados.

    Quando o CLI importava apenas `db.models`, as tabelas de indicador apareciam
    como "ausentes do schema" e eram puladas — sem erro, só um relatório
    mentindo sobre o que fez. Nos testes o bug não aparecia (o próprio arquivo de
    teste importa os módulos), então a verificação roda num processo limpo.
    """
    raiz = pathlib.Path(__file__).resolve().parents[2]
    codigo = (
        "import db.duplicados as d;"
        "from db.models import Base;"
        "print(','.join(s.tabela for s in d.TABELAS_COM_PARLAMENTAR"
        " if s.tabela not in Base.metadata.tables))"
    )
    resultado = subprocess.run(
        [sys.executable, "-c", codigo],
        cwd=raiz,
        capture_output=True,
        text=True,
        check=True,
    )
    nao_registradas = set(filter(None, resultado.stdout.strip().split(",")))
    assert not nao_registradas, (
        f"db/duplicados.py declara tabelas que não consegue enxergar sozinho: "
        f"{sorted(nao_registradas)} — falta importar o módulo que as registra."
    )
