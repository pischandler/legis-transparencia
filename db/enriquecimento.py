"""Tabelas de enriquecimento por fontes externas (Seção 8.3 do relatório técnico).

Diferente das tabelas núcleo (`db/models.py`, dados do SAPL), estas tabelas vêm
de fontes nacionais (TSE, Receita Federal, PNCP...). O cruzamento com
`parlamentares` é uma etapa própria, deliberadamente separada — TSE e SAPL não
compartilham identificador comum, e o schema não guarda CPF de parlamentar
(decisão de privacidade do projeto), então a ligação só pode ser por nome, que
é probabilística por natureza.

**Nenhum vínculo por nome é aplicado automaticamente.** Atribuir uma doação à
pessoa errada é um erro grave num produto de transparência, então a
similaridade (`db/vinculos.py`, via `rapidfuzz`) só *sugere*: grava candidatos
em `vinculos_parlamentar_tse_pendentes` com `status='pendente'`, e apenas a
confirmação humana preenche `doacoes_campanha_tse.parlamentar_id`.

- `doacoes_campanha_tse` — RF07/RF08, base do indicador `vinculo_doador_contratado`.
- `vinculos_parlamentar_tse_pendentes` — fila de revisão humana dos vínculos.
- `empresas_cnpj` — dados cadastrais de CNPJ (Receita Federal), hoje só dos
  doadores de campanha identificados por CNPJ em `doacoes_campanha_tse`; base
  futura do cruzamento com fornecedores do PNCP (`vinculo_doador_contratado`).
- `sancoes_ceis_cnep` — sanções (CEIS/CNEP, Portal da Transparência) das
  mesmas empresas de `empresas_cnpj`; cross-match por CNPJ em claro contra os
  doadores de campanha (ver `harvester/ceis_cnep/`).
- `socios_empresas` — quadro de sócios (QSA) dessas empresas.
- `vinculos_parlamentar_socio` — fila de revisão humana do cruzamento
  sócio ↔ parlamentar (`db/vinculos_socio.py`), mesmo desenho do fluxo TSE.
"""

from __future__ import annotations

import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.models import Base, Parlamentar

# Status possíveis de um vínculo candidato (ver VinculoParlamentarTsePendente).
STATUS_PENDENTE = "pendente"
STATUS_CONFIRMADO = "confirmado"
STATUS_REJEITADO = "rejeitado"
STATUS_VINCULO = (STATUS_PENDENTE, STATUS_CONFIRMADO, STATUS_REJEITADO)


class DoacaoCampanhaTse(Base):
    """Doação (receita) de campanha declarada ao TSE — recorte por UF/cargo/município.

    Fonte: `receitas_candidatos_<ano>_<UF>.csv` (TSE, prestação de contas
    eleitorais — ver `harvester/tse/client.py`). Não inclui doações cujo doador
    imediato é um repasse de partido/comitê (arquivo
    `receitas_candidatos_doador_originario_...`, que existe na fonte mas não é
    consumido aqui — ligar via `SQ_RECEITA` fica para quando o indicador
    `vinculo_doador_contratado` precisar do doador original, não do repassador).

    Não referencia `parlamentares` — o cruzamento (por nome, já que TSE e SAPL
    não compartilham um id comum) é uma etapa própria e posterior.

    Chave natural de idempotência: `(candidato_sq_candidato, sq_receita_origem,
    valor, data_doacao, descricao_receita)`. `SQ_RECEITA` sozinho **não** é
    único — o TSE reaproveita o mesmo `SQ_RECEITA` para itens de um mesmo
    recibo (ex.: doação em bens/serviços detalhada por item) e também como
    valor-sentinela `-1` em doações de "origem não identificada" (repetido
    entre candidatos distintos) — confirmado empiricamente no recorte de
    Cascavel/Vereador/2024 (176 de 3.461 linhas colidiam só em `SQ_RECEITA`).
    """

    __tablename__ = "doacoes_campanha_tse"
    __table_args__ = (
        UniqueConstraint(
            "candidato_sq_candidato",
            "sq_receita_origem",
            "valor",
            "data_doacao",
            "descricao_receita",
            name="uq_doacoes_campanha_tse_origem",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ano_eleicao: Mapped[int] = mapped_column(SmallInteger)
    candidato_sq_candidato: Mapped[int] = mapped_column(BigInteger, index=True)
    candidato_nome: Mapped[str] = mapped_column(String(200))
    cargo: Mapped[str] = mapped_column(String(40))

    # Preenchido **apenas** por confirmação humana de um vínculo (ver
    # `VinculoParlamentarTsePendente` e `db/vinculos.py::confirmar_vinculo`) —
    # nunca pelo harvester nem pelo cálculo de similaridade. Por isso
    # `parlamentar_id IS NOT NULL` é, por construção, o filtro de "vínculo
    # confirmado": qualquer consumidor público que faça join por esta coluna
    # já exclui automaticamente sugestões pendentes/rejeitadas.
    parlamentar_id: Mapped[int | None] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )

    # NULL quando o TSE não identifica o doador (sentinela "-1" na fonte —
    # "recursos de origem não identificada"), não uma falha de parsing.
    cnpj_cpf_doador: Mapped[str | None] = mapped_column(String(64), index=True)
    # Distingue o que está em `cnpj_cpf_doador`: 'CPF' = hash SHA-256 (64 hex,
    # ver db/privacy.py:hash_cpf); 'CNPJ' = 14 dígitos em claro; NULL = doador
    # não identificado. Sem isso, quem consome a coluna não tem como saber se
    # pode comparar em claro (CNPJ, para cruzar com PNCP/Receita) ou só via
    # hash (CPF) — ambiguidade perigosa pro cruzamento futuro.
    tipo_documento_doador: Mapped[str | None] = mapped_column(String(4))
    nome_doador: Mapped[str | None] = mapped_column(String(200))

    valor: Mapped[float] = mapped_column(Numeric(14, 2))
    data_doacao: Mapped[datetime.date | None] = mapped_column(Date)

    # Rastreabilidade até a origem (equivalente ao `sapl_id_origem` das tabelas
    # núcleo) — id do recibo/receita no TSE. Pode repetir entre linhas (ver
    # docstring da classe), por isso não é UNIQUE sozinho.
    sq_receita_origem: Mapped[int] = mapped_column(BigInteger, index=True)
    # Necessário para a chave de idempotência (recibos com múltiplos itens têm
    # o mesmo sq_receita_origem/valor/data mas descrições distintas).
    descricao_receita: Mapped[str | None] = mapped_column(Text)

    parlamentar: Mapped[Parlamentar | None] = relationship()


class VinculoParlamentarTsePendente(Base):
    """Sugestão de vínculo candidato-TSE ↔ parlamentar-SAPL, para revisão humana.

    Uma linha por par (candidato TSE, parlamentar sugerido) — o mesmo candidato
    pode ter várias sugestões concorrentes, justamente para que o revisor
    compare e escolha (ou rejeite todas). `score_similaridade` (0–100) vem do
    `rapidfuzz` sobre os nomes normalizados; é ordenação/triagem, **não**
    veredito: `db/vinculos.py` nunca confirma sozinho, independente do score.

    Duas travas de integridade no banco, porque o erro que elas evitam
    (atribuir doações à pessoa errada) é grave e silencioso:

    - `uq_vinculos_tse_candidato_parlamentar` — impede duplicar a mesma
      sugestão, tornando a geração idempotente.
    - `uq_vinculos_tse_um_confirmado_por_candidato` (índice UNIQUE **parcial**,
      só sobre `status='confirmado'`) — garante no nível do banco que um
      candidato TSE só pode estar confirmado para UM parlamentar. Sugestões
      pendentes/rejeitadas continuam podendo coexistir livremente.
    """

    __tablename__ = "vinculos_parlamentar_tse_pendentes"
    __table_args__ = (
        UniqueConstraint(
            "candidato_sq_candidato",
            "parlamentar_id",
            name="uq_vinculos_tse_candidato_parlamentar",
        ),
        CheckConstraint(
            "status IN ('pendente', 'confirmado', 'rejeitado')",
            name="status_valido",
        ),
        Index(
            "uq_vinculos_tse_um_confirmado_por_candidato",
            "candidato_sq_candidato",
            unique=True,
            postgresql_where=text("status = 'confirmado'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    candidato_sq_candidato: Mapped[int] = mapped_column(BigInteger, index=True)
    # Snapshot do nome como veio do TSE — o revisor precisa ver exatamente o
    # texto que gerou a sugestão, mesmo que as doações sejam reimportadas depois.
    candidato_nome: Mapped[str] = mapped_column(String(200))
    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    # Qual campo do parlamentar deu o melhor score ('nome_completo' ou
    # 'nome_parlamentar') e o texto correspondente — sem isso o revisor não tem
    # como saber o que o algoritmo comparou de fato.
    parlamentar_nome_comparado: Mapped[str] = mapped_column(String(200))
    campo_comparado: Mapped[str] = mapped_column(String(20))
    score_similaridade: Mapped[float] = mapped_column(Numeric(5, 2))

    status: Mapped[str] = mapped_column(
        String(12), default=STATUS_PENDENTE, server_default=STATUS_PENDENTE, index=True
    )
    # Quem revisou e quando — auditabilidade da decisão humana (CLAUDE.md: todo
    # dado derivado referencia sua origem). NULL enquanto pendente.
    revisado_por: Mapped[str | None] = mapped_column(String(120))
    revisado_em: Mapped[datetime.datetime | None] = mapped_column(DateTime)
    observacao: Mapped[str | None] = mapped_column(Text)

    criado_em: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, server_default=func.now()
    )

    parlamentar: Mapped[Parlamentar] = relationship()


class EmpresaCnpj(Base):
    """Dados cadastrais de CNPJ, da Receita Federal — ver `harvester/receita/`.

    Hoje populada só para os CNPJs que aparecem como doador em
    `doacoes_campanha_tse.cnpj_cpf_doador` (RF07/RF08 — o mesmo dado que embasa
    `vinculo_doador_contratado`); a Fase 2 pode ampliar para fornecedores do
    PNCP sem mudar este schema, só o volume de linhas.

    Deliberadamente **não** tem FK para `doacoes_campanha_tse`: o vínculo é
    lógico, por `cnpj` em claro (CNPJ não é dado pessoal — `db/privacy.py` —
    então não há razão para hash/indireção), e permite reusar a mesma linha
    para qualquer outra tabela que também guarde CNPJ em claro (ex.:
    `contratos_pncp`, Fase futura), sem acoplar o schema a uma fonte específica
    de onde o CNPJ apareceu primeiro.

    `cnpj` (14 dígitos, sem máscara) é a chave natural e primária — um único
    cadastro por empresa, upsert idempotente por essa coluna
    (`harvester/receita/sync.py`). Os demais campos refletem o retorno já
    tipado da fonte (ver `harvester/receita/client.py::EmpresaReceita` para os
    nomes de campo exatos observados ao vivo na API); nenhum deles é
    obrigatório porque a fonte pode mudar/estar incompleta para uma empresa
    específica sem impedir o upsert do que se sabe.
    """

    __tablename__ = "empresas_cnpj"

    cnpj: Mapped[str] = mapped_column(String(14), primary_key=True)
    razao_social: Mapped[str | None] = mapped_column(String(200))
    nome_fantasia: Mapped[str | None] = mapped_column(String(200))
    # Código CNAE fiscal principal (`cnae_fiscal` na fonte) — número, não
    # descrição textual, para permitir agregação/comparação; a descrição some
    # do range de campos que a fonte devolve e não é armazenada aqui (deriva do
    # código, tabela do IBGE, se algum dia for preciso exibi-la).
    cnae_principal: Mapped[int | None] = mapped_column(Integer)
    # Texto (`descricao_situacao_cadastral` na fonte: "ATIVA", "BAIXADA",
    # "SUSPENSA"...), não o código numérico (`situacao_cadastral` na fonte é um
    # inteiro sem tabela de-para embutida na resposta) — texto é o que um
    # consumidor de transparência quer exibir sem tabela auxiliar.
    situacao_cadastral: Mapped[str | None] = mapped_column(String(40))
    data_abertura: Mapped[datetime.date | None] = mapped_column(Date)
    # Última vez que este cadastro foi consultado/atualizado na fonte — usado
    # por `harvester/receita/sync.py` para pular CNPJs sincronizados há menos
    # de 30 dias e não sobrecarregar uma API pública gratuita.
    atualizado_em: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), index=True
    )


class SocioEmpresa(Base):
    """Sócio ou administrador de uma empresa — quadro de sócios e administradores (QSA).

    Fonte: o **mesmo** payload de `GET /<cnpj>` do minha-receita já consultado
    por `harvester/receita/sync.py` para popular `empresas_cnpj` — o campo
    `qsa` (lista) já vinha na resposta e, até aqui, era descartado (
    `harvester/receita/client.py::EmpresaReceita` usa `extra="ignore"`). Não é
    uma chamada nova à fonte, só passa a aproveitar um campo que já chegava.

    Estrutura **confirmada ao vivo** (não presumida) contra CNPJs reais de
    Cascavel já presentes em `empresas_cnpj` (ex.: `04008938000109`, GRAFICA
    POSITIVA LTDA; `28067410000179`, ELEGIS GESTAO ESTRATEGICA) em 2026-08-05.
    Cada item de `qsa` trouxe consistentemente estes 14 campos: `pais`,
    `nome_socio`, `codigo_pais`, `faixa_etaria`, `cnpj_cpf_do_socio`,
    `qualificacao_socio`, `codigo_faixa_etaria`, `data_entrada_sociedade`,
    `identificador_de_socio`, `cpf_representante_legal`,
    `nome_representante_legal`, `codigo_qualificacao_socio`,
    `qualificacao_representante_legal`,
    `codigo_qualificacao_representante_legal`. Só 4 são armazenados aqui
    (`nome_socio`, `cnpj_cpf_do_socio` -> `cpf_cnpj_socio_mascarado`,
    `qualificacao_socio` -> `qualificacao`, `data_entrada_sociedade` ->
    `data_entrada`) — faixa etária, dados de representante legal,
    identificador PF/PJ/estrangeiro e país ficam fora do escopo atual, mesmo
    critério de `EmpresaReceita` para o resto da resposta. Quando a empresa
    não tem sócio cadastrado (comum em comitês financeiros de campanha, ex.:
    `56380452000109`) ou quando é o caso de um partido político nacional
    (estrutura jurídica sem QSA tradicional, ex.: `08730637000145`), `qsa`
    vem como lista vazia `[]` — não `null` nem chave ausente — e nenhuma linha
    é gravada para o `cnpj`.

    `cnpj_cpf_do_socio` já vem **mascarado pela própria fonte** quando é CPF
    de pessoa física — ex. `***106879**` (3 asteriscos, 6 dígitos centrais, 2
    asteriscos, em todos os sócios pessoa física observados). Este projeto
    nunca tenta desmascarar (CLAUDE.md: CPF sempre com hash/truncamento,
    mesmo quando a fonte original já é pública) — a coluna grava exatamente a
    string que vier da fonte, mascarada ou não (sócio pessoa jurídica traria
    CNPJ em claro, que não é dado pessoal — `db/privacy.py` —, mas esse caso
    não apareceu em nenhum dos CNPJs reais inspecionados).

    Sem id próprio de sócio na fonte (diferente do `sq_receita_origem` do
    TSE), então a chave natural de upsert idempotente é `(empresa_cnpj,
    cpf_cnpj_socio_mascarado, nome_socio)`: `qsa` reflete o quadro *atual* da
    empresa (só sócios ativos, não histórico), então dentro de uma mesma
    empresa o par (documento mascarado, nome completo) identifica um sócio na
    prática — uma colisão exigiria dois sócios distintos com os mesmos 6
    dígitos centrais do CPF *e* o mesmo nome completo, o que não ocorreu em
    nenhum dos CNPJs reais inspecionados. `data_entrada` fica de fora da
    chave de propósito: é o dado mais provável de a fonte corrigir/atualizar
    entre execuções para o mesmo sócio, e colocá-lo na chave faria uma simples
    correção de data virar uma linha duplicada em vez de um update.
    """

    __tablename__ = "socios_empresas"
    __table_args__ = (
        UniqueConstraint(
            "empresa_cnpj",
            "cpf_cnpj_socio_mascarado",
            "nome_socio",
            name="uq_socios_empresas_socio",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Sem ON DELETE CASCADE deliberado: uma empresa nunca é removida de
    # `empresas_cnpj` pelo harvester (só upsert), então não há necessidade de
    # propagar remoção — e um DELETE manual acidental em `empresas_cnpj` deve
    # falhar ruidosamente (FK), não apagar sócios em silêncio.
    empresa_cnpj: Mapped[str] = mapped_column(
        ForeignKey("empresas_cnpj.cnpj"), index=True
    )
    nome_socio: Mapped[str] = mapped_column(String(200))
    # Mascarado pela própria fonte quando é CPF (ver docstring da classe) —
    # nunca gravar aqui um documento desmascarado.
    cpf_cnpj_socio_mascarado: Mapped[str | None] = mapped_column(String(20))
    qualificacao: Mapped[str | None] = mapped_column(String(80))
    data_entrada: Mapped[datetime.date | None] = mapped_column(Date)
    # Última vez que este sócio foi visto/atualizado na fonte — mesmo padrão
    # de `EmpresaCnpj.atualizado_em`.
    atualizado_em: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )

    empresa: Mapped[EmpresaCnpj] = relationship()


class VinculoParlamentarSocio(Base):
    """Sugestão de vínculo sócio (QSA/Receita) ↔ parlamentar-SAPL, para revisão humana.

    Mesmo desenho de `VinculoParlamentarTsePendente` e pelo mesmo motivo: não
    existe identificador comum entre o QSA da Receita e o cadastro do SAPL. O
    QSA traz o CPF já mascarado pela fonte (`***106879**`) e este projeto não
    guarda CPF de parlamentar (CLAUDE.md / Seção 11 do relatório), então mesmo
    havendo documento dos dois lados a comparação não seria possível. Sobra o
    nome, que é evidência probabilística — daí a fila de revisão.

    O achado que este cruzamento procura ("parlamentar é sócio de empresa que
    doou para campanha") é, por natureza, raro e de alto impacto reputacional.
    Isso corta os dois lados: um falso negativo esconde algo relevante, mas um
    falso positivo acusa publicamente uma pessoa inocente de homonímia. Por
    isso `score_similaridade` é triagem e ordenação, nunca veredito:
    `db/vinculos_socio.py` não confirma nada sozinho, independente do score.

    **Chave do sócio: `socio_id` (FK para `socios_empresas.id`), não o par
    `(empresa_cnpj, nome_socio)`.** Duas razões:

    1. O par `(empresa_cnpj, nome_socio)` **não é único** no banco — a chave
       natural de `socios_empresas` é `(empresa_cnpj, cpf_cnpj_socio_mascarado,
       nome_socio)`. Homônimos dentro da mesma empresa (pai e filho com o mesmo
       nome, caso comum em empresa familiar) são linhas distintas e legítimas;
       chaveando pelo par, as sugestões das duas colidiriam no UNIQUE e uma
       revisão apagaria a outra — exatamente o caso ambíguo que este fluxo
       existe para expor.
    2. A FK dá integridade referencial de graça: é impossível gravar sugestão
       para um sócio que não existe, e um DELETE acidental em `socios_empresas`
       falha alto em vez de deixar vínculo órfão apontando para o nada.

    Contrapartida assumida: `socios_empresas.id` é surrogate interno, não id de
    origem (o QSA da Receita não traz identificador de sócio). Se a tabela
    fosse truncada e recarregada, os ids mudariam e as revisões passariam a
    apontar para o sócio errado. Mitigação: `harvester/receita/sync.py` só faz
    upsert pela chave natural (nunca truncate, então o id sobrevive à
    re-sincronização), e `socio_nome`/`socio_empresa_cnpj` guardam o snapshot
    do que foi revisado — se um dia os ids escorregarem, a divergência entre o
    snapshot e o join fica visível em vez de silenciosa.

    Duas travas de integridade no banco, iguais às do fluxo TSE:

    - `uq_vinculos_socio_socio_parlamentar` — impede duplicar a mesma
      sugestão, tornando a geração idempotente.
    - `uq_vinculos_socio_um_confirmado_por_socio` (índice UNIQUE **parcial**,
      só sobre `status='confirmado'`) — um sócio só pode estar confirmado para
      UM parlamentar. Note o que isto deliberadamente **não** proíbe: o mesmo
      `parlamentar_id` confirmado em vários `socio_id`. Uma pessoa é sócia de
      quantas empresas quiser, e cada linha de `socios_empresas` é um par
      (pessoa, empresa) — restringir por parlamentar apagaria participações
      societárias legítimas, que são justamente o dado de interesse.
    """

    __tablename__ = "vinculos_parlamentar_socio"
    __table_args__ = (
        UniqueConstraint(
            "socio_id",
            "parlamentar_id",
            name="uq_vinculos_socio_socio_parlamentar",
        ),
        CheckConstraint(
            "status IN ('pendente', 'confirmado', 'rejeitado')",
            name="status_valido",
        ),
        Index(
            "uq_vinculos_socio_um_confirmado_por_socio",
            "socio_id",
            unique=True,
            postgresql_where=text("status = 'confirmado'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    socio_id: Mapped[int] = mapped_column(
        ForeignKey("socios_empresas.id"), index=True
    )
    # Snapshot do que foi comparado, como estava na geração da sugestão — o
    # revisor precisa ver exatamente o texto que produziu o score, e a decisão
    # dele precisa continuar auditável mesmo que o QSA seja re-sincronizado
    # depois (mesmo papel de `candidato_nome` no fluxo TSE).
    socio_nome: Mapped[str] = mapped_column(String(200))
    # Redundante com o join para `socios_empresas`, e de propósito: sem a
    # empresa à vista, "FULANO DE TAL, sócio" não é revisável — é o CNPJ que
    # diz de qual doadora se trata, que é o ponto do cruzamento.
    socio_empresa_cnpj: Mapped[str] = mapped_column(String(14), index=True)

    parlamentar_id: Mapped[int] = mapped_column(
        ForeignKey("parlamentares.id"), index=True
    )
    # Qual campo do parlamentar deu o melhor score ('nome_completo' ou
    # 'nome_parlamentar') e o texto correspondente — sem isso o revisor não tem
    # como saber o que o algoritmo comparou de fato.
    parlamentar_nome_comparado: Mapped[str] = mapped_column(String(200))
    campo_comparado: Mapped[str] = mapped_column(String(20))
    score_similaridade: Mapped[float] = mapped_column(Numeric(5, 2))

    status: Mapped[str] = mapped_column(
        String(12), default=STATUS_PENDENTE, server_default=STATUS_PENDENTE, index=True
    )
    # Quem revisou e quando — auditabilidade da decisão humana. NULL enquanto
    # pendente.
    revisado_por: Mapped[str | None] = mapped_column(String(120))
    revisado_em: Mapped[datetime.datetime | None] = mapped_column(DateTime)
    observacao: Mapped[str | None] = mapped_column(Text)

    criado_em: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, server_default=func.now()
    )

    socio: Mapped[SocioEmpresa] = relationship()
    parlamentar: Mapped[Parlamentar] = relationship()


class ContratoPNCP(Base):
    """Contrato/empenho publicado no PNCP (Portal Nacional de Contratações Públicas).

    Fonte: `GET /api/consulta/v1/contratos` (base `https://pncp.gov.br/api/consulta`,
    ver `harvester/pncp/client.py` para o payload real observado). Escopo do MVP:
    contratos cujo órgão contratante é a Prefeitura ou a Câmara Municipal de Cascavel
    (filtro por `cnpjOrgao`, já que o endpoint de contratos não aceita o código IBGE do
    município diretamente — ver docstring do client).

    Chave natural de upsert: `id` = `numeroControlePNCP`, o identificador único do PNCP
    para o contrato (gerado pelo próprio portal, estável entre execuções).

    Cruza com `doacoes_campanha_tse.cnpj_doador` (via `cnpj_fornecedor`) para o
    indicador `vinculo_doador_contratado` (Seção 8.4).
    """

    __tablename__ = "contratos_pncp"

    # Chave natural do PNCP (numeroControlePNCP), não um id sequencial interno —
    # é isto que torna o upsert idempotente entre execuções do harvester.
    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    # Indexado: é a coluna usada nos cruzamentos por chave exata com
    # `doacoes_campanha_tse.cnpj_doador` (indicador `vinculo_doador_contratado`).
    cnpj_fornecedor: Mapped[str | None] = mapped_column(String(14), index=True)
    orgao: Mapped[str | None] = mapped_column(String(100))
    objeto: Mapped[str | None] = mapped_column(String(500))
    valor: Mapped[float | None] = mapped_column(Numeric(14, 2))
    # "Tipo de instrumento contratual" (Contrato, Ata de Registro de Preço, Convênio...),
    # NÃO a modalidade de licitação (Pregão, Dispensa...) — ver ressalva detalhada em
    # `harvester/pncp/client.py::_to_row`. Nome da coluna mantido conforme especificação
    # (Seção 8.3) para não exigir migração adicional se/quando a modalidade real da
    # licitação for enriquecida via join com `/v1/contratacoes` numa iteração futura.
    modalidade: Mapped[str | None] = mapped_column(String(50))
    data_publicacao: Mapped[datetime.date | None] = mapped_column(Date)
    atualizado_em: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class SancaoCeisCnep(Base):
    """Sanção de empresa no CEIS ou no CNEP — Portal da Transparência (CGU).

    CEIS = Cadastro de Empresas Inidôneas e Suspensas (sanções administrativas de
    licitação, Lei 8.666/2021 e sucessoras). CNEP = Cadastro Nacional de Empresas
    Punidas (sanções por atos de corrupção/lavagem contra a administração pública,
    Lei 12.846/2013 — Lei Anticorrupção). São dois cadastros distintos que a mesma
    API expõe com o mesmo formato de resposta; `cadastro` guarda de qual dos dois
    a linha veio.

    Fonte: `GET /api-de-dados/ceis` e `GET /api-de-dados/cnep`
    (`https://api.portaldatransparencia.gov.br`), filtrando por `codigoSancionado`
    (ver `harvester/ceis_cnep/client.py`). **Exige** o header `chave-api-dados`
    (chave obtida por cadastro manual em
    `https://api.portaldatransparencia.gov.br/`) — confirmado ao vivo batendo sem
    chave (`HTTP 401 {"Erro na API":"Chave de API não informada!..."}`) antes de
    escrever este módulo. Os nomes de campo abaixo vêm do OpenAPI publicado ao vivo
    em `GET /v3/api-docs` do mesmo domínio (esse endpoint não exige chave, só os
    de consulta exigem) — `CeisDTO`/`CnepDTO` e os DTOs aninhados
    (`TipoSancaoDTO`, `OrgaoSancionadorDTO`, `PessoaDTO`, `CodigoDescricaoDTO`).
    **Não foi possível**, porém, capturar uma resposta real com dados (só o
    schema) neste ambiente — nenhuma chave de API válida estava disponível para
    testar (ver docstring de `harvester/ceis_cnep/client.py` para o detalhe
    completo e a ressalva sobre o formato de data, inferido dos parâmetros de
    filtro documentados, não confirmado numa resposta real).

    Chave natural de upsert: `(cadastro, id_origem)`. `id_origem` é o campo `id`
    que a própria API atribui a CADA SANÇÃO — não ao CNPJ nem à empresa: a mesma
    empresa pode ter várias sanções distintas (ex.: uma CEIS e duas CNEP), cada
    uma com seu próprio `id`. `cadastro` entra na chave porque o espaço de `id`
    de `/ceis` e `/cnep` são endpoints/bases distintos, sem garantia documentada
    de serem disjuntos.

    `cnpj` (14 dígitos, sem máscara — igual a `empresas_cnpj.cnpj`, CLAUDE.md:
    "CNPJ normalizado... o cross-match depende disso bater") é indexado, não
    único: uma empresa pode acumular várias sanções ao longo do tempo. O CEIS e o
    CNEP também sancionam pessoas físicas (CPF) — essas linhas são filtradas fora
    no harvester (`harvester/ceis_cnep/sync.py::_sancao_para_row`), porque esta
    tabela é escopada a empresas (a tarefa é "empresas sancionadas"); um `cnpj`
    NULL não deveria nunca chegar aqui.
    """

    __tablename__ = "sancoes_ceis_cnep"
    __table_args__ = (
        UniqueConstraint("cadastro", "id_origem", name="uq_sancoes_ceis_cnep_origem"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # 'CEIS' ou 'CNEP' — ver docstring da classe. Parte da chave natural.
    cadastro: Mapped[str] = mapped_column(String(4))
    # Campo `id` da API para ESTA sanção — parte da chave natural junto com
    # `cadastro` (ver docstring da classe).
    id_origem: Mapped[int] = mapped_column(BigInteger)

    cnpj: Mapped[str] = mapped_column(String(14), index=True)
    # `pessoa.razaoSocialReceita` na fonte (cadastro atual da Receita), com
    # fallback para `sancionado.nome` (nome como registrado no próprio processo
    # sancionador) quando o primeiro vier vazio — ver `_sancao_para_row`.
    razao_social: Mapped[str | None] = mapped_column(String(200))
    # `tipoSancao.descricaoResumida` na fonte — categórica e curta (ex.
    # "Suspensão temporária de participação em licitação"); a fonte também tem
    # `descricaoPortal` (texto mais longo/redundante), não guardado aqui.
    tipo_sancao: Mapped[str | None] = mapped_column(String(200))
    # `orgaoSancionador.nome` na fonte.
    orgao_sancionador: Mapped[str | None] = mapped_column(String(200))
    data_inicio: Mapped[datetime.date | None] = mapped_column(Date)
    data_fim: Mapped[datetime.date | None] = mapped_column(Date)
    # `fundamentacao` na fonte é uma LISTA de {codigo, descricao} — uma sanção
    # pode ter mais de um dispositivo legal como base. Concatenados aqui em texto
    # único ("codigo - descricao; codigo - descricao"); granularidade por código
    # individual não é necessária para o cross-match/indicador desta tabela.
    fundamentacao_legal: Mapped[str | None] = mapped_column(Text)

    atualizado_em: Mapped[datetime.datetime | None] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), index=True
    )
