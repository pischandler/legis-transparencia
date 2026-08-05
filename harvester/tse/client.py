"""Download, cache e filtro dos dados de prestação de contas eleitorais do TSE.

Fonte: painel de dados abertos do TSE
(`cdn.tse.jus.br/estatistica/sead/odsele/prestacao_contas/`). O ZIP é nacional
(~1,1GB) e é cacheado localmente — baixar uma vez por ano eleitoral, refiltrar
para outras câmaras/municípios na Fase 2 sem rebaixar (ver CLAUDE.md, "Ao
adicionar uma nova fonte de dados").

Formato do CSV **confirmado ao vivo** contra `receitas_candidatos_2024_PR.csv`
antes de escrever este parser (não presumido):
- Delimitador `;`, aspas duplas, quebra de linha CRLF.
- Encoding **ISO-8859-1** — decodifica errado (ou falha) se assumido UTF-8.
- Valores monetários usam vírgula decimal, sem separador de milhar
  ("2400,00", "105000,00" — nunca "1.234,56" no recorte inspecionado).
- Datas em "DD/MM/AAAA".
- O município do candidato/cargo vem em `NM_UE` — não existe coluna
  "NM_MUNICIPIO" neste arquivo. Para cargo=Vereador a unidade eleitoral (UE) é
  o próprio município.
- `NR_CPF_CNPJ_DOADOR` usa o sentinela `"-1"` para "recursos de origem não
  identificada" — não é um documento real, apesar do formato numérico.
- Existe também `receitas_candidatos_doador_originario_<ano>_<UF>.csv` (doador
  original quando o doador imediato é um repasse de partido/comitê), mas esse
  arquivo só liga de volta via `SQ_RECEITA`+`SG_UF` (sem `DS_CARGO`/`NM_UE`
  próprios) — não é consumido por este harvester ainda.

Usa **duckdb** para filtrar o CSV nacional por SQL, sem carregar o arquivo
inteiro em memória Python (o recorte final por câmara é pequeno, mas o arquivo
de origem por UF já tem dezenas/centenas de MB).
"""

from __future__ import annotations

import logging
import re
import zipfile
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

logger = logging.getLogger(__name__)

URL_TEMPLATE = (
    "https://cdn.tse.jus.br/estatistica/sead/odsele/prestacao_contas/"
    "prestacao_de_contas_eleitorais_candidatos_{ano}.zip"
)
NOME_ZIP_TEMPLATE = "prestacao_de_contas_eleitorais_candidatos_{ano}.zip"
NOME_CSV_RECEITAS_TEMPLATE = "receitas_candidatos_{ano}_{uf}.csv"

# duckdb usa nomes ICU pra encoding, não os aliases do Python — "iso-8859-1"
# (que o Python aceita) não é reconhecido; "latin-1" está na lista suportada
# (`read_csv(..., encoding=...)`, confirmado via erro ao vivo listando os
# nomes válidos) e é o mesmo encoding.
ENCODING_TSE = "latin-1"
DELIMITADOR_TSE = ";"

# Sentinela do TSE para "doador não identificado" em NR_CPF_CNPJ_DOADOR
# (recursos de origem não identificada) — formato numérico, mas não é CPF/CNPJ.
DOCUMENTO_NAO_IDENTIFICADO = "-1"

_NAO_DIGITOS = re.compile(r"\D")


async def baixar_zip_prestacao_contas(
    ano: int,
    destino_dir: Path,
    *,
    url: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> Path:
    """Baixa (ou reusa do cache) o ZIP nacional de prestação de contas do ano.

    Idempotente por presença de arquivo: se `<destino_dir>/prestacao_de_contas_
    eleitorais_candidatos_<ano>.zip` já existe, não baixa de novo — cache
    reusável entre câmaras/UFs diferentes na Fase 2 (o ZIP é nacional).
    """
    destino_dir.mkdir(parents=True, exist_ok=True)
    destino = destino_dir / NOME_ZIP_TEMPLATE.format(ano=ano)
    if destino.exists():
        logger.info("ZIP de prestação de contas %d já em cache: %s", ano, destino)
        return destino

    url = url or URL_TEMPLATE.format(ano=ano)
    logger.info("Baixando %s (arquivo nacional grande, pode levar minutos)...", url)
    close_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=None, follow_redirects=True)
    tmp = destino.with_suffix(".zip.part")
    try:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            with tmp.open("wb") as fh:
                async for chunk in response.aiter_bytes(chunk_size=1024 * 1024):
                    fh.write(chunk)
        tmp.rename(destino)
    finally:
        if close_client:
            await client.aclose()
    logger.info("ZIP salvo em %s", destino)
    return destino


def extrair_csv_receitas(
    zip_path: Path, ano: int, uf: str, *, destino_dir: Path | None = None
) -> Path:
    """Extrai (ou reusa do cache) só o CSV de receitas de uma UF do ZIP nacional.

    Evita extrair o ZIP inteiro (o conteúdo descompactado passa de 10GB) —
    puxa só o membro necessário. Resultado cacheado em `<destino_dir>/extraido/`,
    reusável entre câmaras da mesma UF (Fase 2 não precisa reextrair).
    """
    destino_dir = destino_dir or zip_path.parent
    extraido_dir = destino_dir / "extraido"
    extraido_dir.mkdir(parents=True, exist_ok=True)
    nome_membro = NOME_CSV_RECEITAS_TEMPLATE.format(ano=ano, uf=uf.upper())
    destino_csv = extraido_dir / nome_membro
    if destino_csv.exists():
        logger.info("CSV de receitas %s já extraído: %s", uf, destino_csv)
        return destino_csv

    logger.info("Extraindo %s de %s...", nome_membro, zip_path)
    with zipfile.ZipFile(zip_path) as zf, zf.open(nome_membro) as origem:
        destino_csv.write_bytes(origem.read())
    return destino_csv


class ReceitaCandidatoTse(BaseModel):
    """Uma linha (já tipada/normalizada) de `receitas_candidatos_<ano>_<UF>.csv`.

    `model_validate` recebe o dict cru — todas as colunas como string, porque a
    consulta duckdb usa `all_varchar=true` (necessário: `VR_RECEITA` usa vírgula
    decimal, que o parser nativo de tipos do duckdb não entende) — e os
    `field_validator` abaixo fazem toda a conversão de formato brasileiro.
    """

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    ano_eleicao: int = Field(alias="AA_ELEICAO")
    sq_candidato: int = Field(alias="SQ_CANDIDATO")
    nm_candidato: str = Field(alias="NM_CANDIDATO")
    ds_cargo: str = Field(alias="DS_CARGO")
    sg_uf: str = Field(alias="SG_UF")
    nm_ue: str = Field(alias="NM_UE")
    documento_doador: str | None = Field(alias="NR_CPF_CNPJ_DOADOR")
    nm_doador: str | None = Field(alias="NM_DOADOR")
    nm_doador_rfb: str | None = Field(alias="NM_DOADOR_RFB")
    data_doacao: date | None = Field(alias="DT_RECEITA")
    valor: float = Field(alias="VR_RECEITA")
    sq_receita: int = Field(alias="SQ_RECEITA")
    descricao_receita: str | None = Field(alias="DS_RECEITA")

    @field_validator("data_doacao", mode="before")
    @classmethod
    def _parse_data_br(cls, v: Any) -> date | None:
        if not v:
            return None
        dia, mes, ano = str(v).split("/")
        return date(int(ano), int(mes), int(dia))

    @field_validator("valor", mode="before")
    @classmethod
    def _parse_valor_br(cls, v: Any) -> Any:
        # Formato brasileiro sem separador de milhar no recorte confirmado
        # ("2400,00", "105000,00") — só a vírgula decimal precisa virar ponto.
        return v.replace(",", ".") if isinstance(v, str) else v

    @field_validator("documento_doador", mode="before")
    @classmethod
    def _normalizar_documento(cls, v: Any) -> str | None:
        if v is None or str(v).strip() == DOCUMENTO_NAO_IDENTIFICADO:
            return None
        digitos = _NAO_DIGITOS.sub("", str(v))
        return digitos or None

    @property
    def nome_doador_resolvido(self) -> str | None:
        """Prioriza o nome validado pela Receita Federal (`NM_DOADOR_RFB`) sobre
        o autodeclarado na doação (`NM_DOADOR`) — mais confiável para o
        cruzamento futuro com CNPJ/Receita, especialmente quando o doador é
        pessoa jurídica (partido, empresa)."""
        rfb = (self.nm_doador_rfb or "").strip()
        if rfb:
            return rfb
        return (self.nm_doador or "").strip() or None


def filtrar_doacoes(
    csv_path: Path, *, uf: str, cargo: str, municipio: str
) -> list[ReceitaCandidatoTse]:
    """Filtra o CSV de receitas por UF + cargo + município via duckdb (SQL).

    `read_csv(..., all_varchar=true)` evita que o duckdb tente (e falhe ao)
    inferir tipos numéricos/data nas colunas em formato brasileiro — a
    conversão fica a cargo de `ReceitaCandidatoTse`. O filtro roda no motor do
    duckdb sobre o arquivo em disco, não em Python — importante porque mesmo o
    CSV de uma única UF pode ter dezenas/centenas de MB.
    """
    municipio_normalizado = municipio.strip().upper()
    con = duckdb.connect()
    try:
        linhas = con.execute(
            """
            SELECT *
            FROM read_csv(
                ?, delim=?, quote='"', header=true, encoding=?, all_varchar=true
            )
            WHERE SG_UF = ?
              AND DS_CARGO = ?
              AND upper(trim(NM_UE)) = ?
            """,
            [csv_path.as_posix(), DELIMITADOR_TSE, ENCODING_TSE, uf.upper(), cargo, municipio_normalizado],
        ).fetchall()
        colunas = [d[0] for d in con.description]
    finally:
        con.close()

    resultado = []
    sem_data = 0
    for linha in linhas:
        bruto = dict(zip(colunas, linha, strict=True))
        receita = ReceitaCandidatoTse.model_validate(bruto)
        # O TSE grava uma linha sentinela ("#NULO"/-1 em quase todo campo,
        # VR_RECEITA="0,00", DT_RECEITA vazio) para candidatos que não
        # declararam NENHUMA receita — não é uma doação, é um "nada a
        # declarar" administrativo. Confirmado ao vivo: toda linha sem data em
        # Cascavel/Vereador/2024 (8 de 3.469) tem esse formato exato, e existe
        # doação real com doador não identificado mas COM data (ex.: sq_receita
        # 43747463, R$1.028,00, "Recursos de origens não identificadas") que
        # este filtro preserva corretamente. Sem essa exclusão, essas linhas
        # colidem entre si na chave de conflito porque `data_doacao IS NULL` —
        # e UNIQUE/ON CONFLICT do Postgres nunca considera NULL igual a NULL,
        # então reexecuções duplicavam essas linhas em vez de fazer upsert.
        if receita.data_doacao is None:
            sem_data += 1
            continue
        resultado.append(receita)
    if sem_data:
        logger.info(
            "%d linhas sem DT_RECEITA ignoradas (declaração de 'nenhuma "
            "receita', não são doações).",
            sem_data,
        )
    return resultado
