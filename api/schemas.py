"""Schemas Pydantic de saída da API.

Mapeiam os modelos SQLAlchemy de `db/models.py` (tabelas núcleo, Seção 8.1/8.2
do relatório técnico) para representações públicas, somente leitura.
"""

from __future__ import annotations

import datetime

from pydantic import BaseModel, ConfigDict


class MunicipioOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    codigo_ibge: str
    nome: str
    uf: str
    populacao_estimada: int | None
    ano_populacao: int | None
    sistema_legislativo: str | None
    indice_completude: float | None
    atualizado_em: datetime.datetime | None


class CamaraOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    municipio_id: int
    nome_oficial: str
    numero_cadeiras_atual: int | None
    orgao_id_sapl: int | None
    municipio: MunicipioOut


class ParlamentarOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    camara_id: int
    nome_completo: str
    nome_parlamentar: str | None
    sexo: str | None
    email: str | None
    ativo: bool | None
    url_foto: str | None


class PartidoResumoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sigla: str
    nome_completo: str | None = None


class LegislaturaResumoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    numero: int
    data_inicio: datetime.date | None
    data_fim: datetime.date | None


class MandatoOut(BaseModel):
    """Um mandato do parlamentar numa legislatura.

    `condicao` ("titular"/"suplente") é o principal sinal para a interface não
    tratar baixa presença de um suplente como se fosse falta de um titular —
    ver RF04 e a investigação de presença anômala no histórico do projeto.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    legislatura: LegislaturaResumoOut
    condicao: str | None
    situacao: str | None
    votos_recebidos: int | None
    data_inicio_mandato: datetime.date | None
    data_fim_mandato: datetime.date | None


class FiliacaoOut(BaseModel):
    """Um período de filiação partidária, para reconstruir a trajetória do
    parlamentar entre partidos (`data_desfiliacao` nulo = ainda vigente)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    partido: PartidoResumoOut | None
    data: datetime.date | None
    data_desfiliacao: datetime.date | None


class MateriaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    camara_id: int
    tipo: str | None
    numero: int | None
    ano: int | None
    ementa: str | None
    tema_classificado: str | None
    data_apresentacao: datetime.date | None
    situacao_atual: str | None
    url_texto_original: str | None


class MateriaResumoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tipo: str | None
    numero: int | None
    ano: int | None
    ementa: str | None


class VotacaoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    materia_id: int | None
    sessao_id: int | None
    data_hora: datetime.datetime | None
    tipo: str | None
    resultado: str | None
    votos_sim: int | None
    votos_nao: int | None
    abstencoes: int | None


class VotacaoResumoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    data_hora: datetime.datetime | None
    tipo: str | None
    resultado: str | None
    materia: MateriaResumoOut | None


class VotoHistoricoOut(BaseModel):
    """Um voto nominal com o contexto mínimo da votação, para o histórico
    exposto em `GET /parlamentares/{id}/votos`."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    voto: str | None
    votacao: VotacaoResumoOut


# --- Indicadores derivados (Seção 8.4) --------------------------------------


class ParlamentarResumoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    nome_parlamentar: str | None


class CompletudeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    camara_id: int
    score: float | None
    pct_materias_indexadas: float | None
    pct_votacoes_nominais: float | None
    pct_sessoes_com_presenca: float | None
    total_materias: int
    materias_indexadas: int
    total_votacoes: int
    votacoes_com_voto_nominal: int
    total_sessoes: int
    sessoes_com_presenca: int
    calculado_em: datetime.datetime | None


class ProdutividadeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    parlamentar_id: int
    legislatura_id: int
    camara_id: int
    total_materias: int
    total_materias_autor_principal: int
    total_materias_coautor: int
    # Matérias em que foi autor principal e que viraram norma jurídica; a razão
    # com `total_materias_autor_principal` é a "taxa de conversão".
    total_leis_promulgadas: int
    materias_por_tipo: dict[str, int]
    # `total_sessoes_no_periodo`/`total_presencas` são os nomes canônicos;
    # `sessoes_rastreadas`/`sessoes_presente` seguem iguais por compatibilidade.
    total_sessoes_no_periodo: int
    total_presencas: int
    total_faltas: int
    sessoes_rastreadas: int
    sessoes_presente: int
    pct_presenca: float | None
    # Presença na ordem do dia (hora de votar) — medida separada da presença
    # de sessão geral acima.
    total_ordens_dia_no_periodo: int
    total_presencas_ordem_dia: int
    pct_presenca_ordem_dia: float | None
    calculado_em: datetime.datetime | None
    parlamentar: ParlamentarResumoOut | None = None


class CoesaoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    parlamentar_id: int
    legislatura_id: int
    camara_id: int
    partido_id: int | None
    total_votos_considerados: int
    votos_alinhados: int
    pct_coesao: float | None
    observacao: str | None
    calculado_em: datetime.datetime | None
    parlamentar: ParlamentarResumoOut | None = None
    partido: PartidoResumoOut | None = None


class LegislaturaOut(BaseModel):
    """Legislatura da câmara. `is_atual` é derivado (ver a rota que a expõe)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    numero: int
    data_inicio: datetime.date | None
    data_fim: datetime.date | None
    is_atual: bool


class ParlamentarIndicadoresOut(BaseModel):
    """Parlamentar + seus indicadores numa legislatura específica.

    Uma linha por parlamentar em exercício na legislatura consultada, já com
    produtividade/presença/faltas/coesão cruzadas — a granularidade correta é
    por legislatura (ver `db/indicators.py`). Campos de indicador são
    anuláveis: um parlamentar pode ter mandato na legislatura sem ter, ainda,
    linha de indicador calculada (ex.: nunca votou nominalmente → sem coesão)."""

    model_config = ConfigDict(from_attributes=True)

    parlamentar_id: int
    nome_parlamentar: str | None
    nome_completo: str
    url_foto: str | None
    ativo: bool | None
    legislatura_id: int
    # titular/suplente NESTA legislatura — baixa presença de suplente é dado
    # real, não falta de um titular.
    condicao: str | None
    partido_sigla: str | None
    total_materias: int | None
    total_materias_autor_principal: int | None
    total_materias_coautor: int | None
    # Matérias como autor principal que viraram norma jurídica, e a taxa de
    # conversão (leis/propostas em 0–100). `taxa_conversao` é None quando não
    # houve matéria proposta como autor principal (sem denominador).
    total_leis_promulgadas: int | None
    taxa_conversao: float | None
    # {tipo_de_materia: quantidade}; {} (não None) quando não há linha de
    # produtividade calculada, para o consumidor não precisar tratar dois
    # "vazios" diferentes.
    materias_por_tipo: dict[str, int]
    total_sessoes_no_periodo: int | None
    total_presencas: int | None
    total_faltas: int | None
    pct_presenca: float | None
    # % de presença na ordem do dia (hora de votar), medida à parte da presença
    # de sessão geral acima.
    pct_presenca_ordem_dia: float | None
    pct_coesao: float | None


class MateriaPorMesOut(BaseModel):
    mes: str  # "YYYY-MM"
    total: int


class MateriasDistribuicaoOut(BaseModel):
    """Distribuição das matérias de uma legislatura, por tema e por mês de
    apresentação — agregado em SQL (não no cliente), já que uma legislatura
    pode ter milhares de matérias."""

    por_tema: dict[str, int]
    por_mes: list[MateriaPorMesOut]


class AlertaTetoOut(BaseModel):
    """Alerta de conformidade constitucional de uma câmara.

    `excedente=true` indica violação (valor observado acima do limite legal);
    `false` significa verificado e dentro do limite. Os valores brutos
    (observado, limite, ano de referência da população) acompanham o veredito
    para auditabilidade."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    camara_id: int
    tipo_alerta: str
    ano_referencia: int | None
    valor_observado: int
    valor_limite_legal: int
    excedente: bool
    calculado_em: datetime.datetime | None


class DoacaoCampanhaOut(BaseModel):
    """Doação de campanha (TSE) atribuída a um parlamentar.

    Só existe resposta para doações cujo vínculo candidato-TSE ↔ parlamentar
    foi **confirmado por revisão humana** — a rota filtra por
    `parlamentar_id IS NOT NULL`, e essa coluna só é preenchida na confirmação
    (ver `db/vinculos.py`). Sugestões pendentes/rejeitadas nunca aparecem aqui.

    `cnpj_cpf_doador` é o CNPJ em claro quando o doador é pessoa jurídica; para
    pessoa física é um hash SHA-256 (irreversível) — `tipo_documento_doador`
    diz qual dos dois é, e é NULL quando o próprio TSE não identifica o doador.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    parlamentar_id: int | None
    ano_eleicao: int
    candidato_nome: str
    cargo: str
    cnpj_cpf_doador: str | None
    tipo_documento_doador: str | None
    nome_doador: str | None
    valor: float
    data_doacao: datetime.date | None
    descricao_receita: str | None
