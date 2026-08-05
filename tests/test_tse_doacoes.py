"""Testes do harvester de doações de campanha do TSE (`harvester/tse/`).

Cobre especificamente as regras não óbvias descobertas ao inspecionar o CSV
real do TSE antes de escrever o parser: vírgula decimal, data BR, sentinela
"-1" de doador não identificado, e a linha administrativa de "nenhuma receita"
(sem data) que — se não excluída — quebra o upsert idempotente porque o
Postgres nunca trata `NULL = NULL` como conflito de UNIQUE constraint.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest

from db.privacy import hash_cpf, normalizar_cnpj
from harvester.tse.client import ReceitaCandidatoTse, filtrar_doacoes
from harvester.tse.sync import _linha_para_row

HEADER = (
    "AA_ELEICAO;SQ_CANDIDATO;NM_CANDIDATO;DS_CARGO;SG_UF;NM_UE;"
    "NR_CPF_CNPJ_DOADOR;NM_DOADOR;NM_DOADOR_RFB;DT_RECEITA;VR_RECEITA;"
    "SQ_RECEITA;DS_RECEITA"
)


def _linha(
    *,
    ano="2024",
    sq_candidato="160002151231",
    nome="FULANO DE TAL",
    cargo="Vereador",
    uf="PR",
    ue="CASCAVEL",
    documento="12345678901",
    nm_doador="JOAO DA SILVA",
    nm_doador_rfb="",
    data="11/09/2024",
    valor="2400,00",
    sq_receita="44227765",
    descricao="Doação financeira",
) -> str:
    campos = [
        ano, sq_candidato, nome, cargo, uf, ue, documento, nm_doador,
        nm_doador_rfb, data, valor, sq_receita, descricao,
    ]
    return ";".join(f'"{c}"' for c in campos)


@pytest.fixture
def csv_tse(tmp_path: Path) -> Path:
    conteudo = "\r\n".join(
        [
            HEADER,
            _linha(),  # doação normal, doador CPF
            _linha(sq_candidato="160002999999", documento="11222333000181", nm_doador_rfb="EMPRESA LTDA"),  # CNPJ
            _linha(sq_candidato="160002888888", documento="-1", data="30/09/2024", valor="1028,00", descricao="Recursos não identificados"),  # doador anônimo, doação real
            _linha(sq_candidato="160002777777", documento="-1", nm_doador="#NULO", data="", valor="0,00", sq_receita="-1", descricao="#NULO"),  # placeholder "nada a declarar"
            _linha(cargo="Prefeito"),  # cargo errado, deve ser filtrado
            _linha(uf="SC"),  # UF errada, deve ser filtrada
            _linha(ue="TOLEDO"),  # município errado, deve ser filtrado
        ]
    )
    caminho = tmp_path / "receitas_candidatos_2024_PR.csv"
    caminho.write_bytes(conteudo.encode("latin-1"))
    return caminho


class TestReceitaCandidatoTseParsing:
    def test_valor_com_virgula_decimal(self):
        r = ReceitaCandidatoTse.model_validate(
            {
                "AA_ELEICAO": "2024", "SQ_CANDIDATO": "1", "NM_CANDIDATO": "X",
                "DS_CARGO": "Vereador", "SG_UF": "PR", "NM_UE": "CASCAVEL",
                "NR_CPF_CNPJ_DOADOR": "12345678901", "NM_DOADOR": "Y", "NM_DOADOR_RFB": None,
                "DT_RECEITA": "11/09/2024", "VR_RECEITA": "105000,00", "SQ_RECEITA": "1",
                "DS_RECEITA": None,
            }
        )
        assert r.valor == 105000.00

    def test_data_formato_br(self):
        r = ReceitaCandidatoTse.model_validate(
            {
                "AA_ELEICAO": "2024", "SQ_CANDIDATO": "1", "NM_CANDIDATO": "X",
                "DS_CARGO": "Vereador", "SG_UF": "PR", "NM_UE": "CASCAVEL",
                "NR_CPF_CNPJ_DOADOR": "12345678901", "NM_DOADOR": "Y", "NM_DOADOR_RFB": None,
                "DT_RECEITA": "05/01/2024", "VR_RECEITA": "10,00", "SQ_RECEITA": "1",
                "DS_RECEITA": None,
            }
        )
        assert r.data_doacao == date(2024, 1, 5)

    def test_documento_sentinela_vira_none(self):
        r = ReceitaCandidatoTse.model_validate(
            {
                "AA_ELEICAO": "2024", "SQ_CANDIDATO": "1", "NM_CANDIDATO": "X",
                "DS_CARGO": "Vereador", "SG_UF": "PR", "NM_UE": "CASCAVEL",
                "NR_CPF_CNPJ_DOADOR": "-1", "NM_DOADOR": "#NULO", "NM_DOADOR_RFB": None,
                "DT_RECEITA": "05/01/2024", "VR_RECEITA": "10,00", "SQ_RECEITA": "1",
                "DS_RECEITA": None,
            }
        )
        assert r.documento_doador is None

    def test_nome_doador_prioriza_rfb(self):
        r = ReceitaCandidatoTse.model_validate(
            {
                "AA_ELEICAO": "2024", "SQ_CANDIDATO": "1", "NM_CANDIDATO": "X",
                "DS_CARGO": "Vereador", "SG_UF": "PR", "NM_UE": "CASCAVEL",
                "NR_CPF_CNPJ_DOADOR": "11222333000181", "NM_DOADOR": "Direção Nacional",
                "NM_DOADOR_RFB": "PARTIDO NOVO",
                "DT_RECEITA": "05/01/2024", "VR_RECEITA": "10,00", "SQ_RECEITA": "1",
                "DS_RECEITA": None,
            }
        )
        assert r.nome_doador_resolvido == "PARTIDO NOVO"

    def test_nome_doador_cai_para_autodeclarado_sem_rfb(self):
        r = ReceitaCandidatoTse.model_validate(
            {
                "AA_ELEICAO": "2024", "SQ_CANDIDATO": "1", "NM_CANDIDATO": "X",
                "DS_CARGO": "Vereador", "SG_UF": "PR", "NM_UE": "CASCAVEL",
                "NR_CPF_CNPJ_DOADOR": "12345678901", "NM_DOADOR": "JOAO DA SILVA",
                "NM_DOADOR_RFB": None,
                "DT_RECEITA": "05/01/2024", "VR_RECEITA": "10,00", "SQ_RECEITA": "1",
                "DS_RECEITA": None,
            }
        )
        assert r.nome_doador_resolvido == "JOAO DA SILVA"


class TestFiltrarDoacoes:
    def test_filtra_por_uf_cargo_municipio(self, csv_tse: Path):
        receitas = filtrar_doacoes(csv_tse, uf="PR", cargo="Vereador", municipio="Cascavel")
        # 4 linhas batem PR/Vereador/Cascavel na fixture; a de "nada a
        # declarar" (sem data) é excluída por filtrar_doacoes -> restam 3.
        assert len(receitas) == 3
        assert all(r.sg_uf == "PR" and r.ds_cargo == "Vereador" for r in receitas)

    def test_exclui_linha_administrativa_sem_data(self, csv_tse: Path):
        receitas = filtrar_doacoes(csv_tse, uf="PR", cargo="Vereador", municipio="Cascavel")
        assert all(r.data_doacao is not None for r in receitas)
        assert not any(r.sq_candidato == 160002777777 for r in receitas)

    def test_preserva_doacao_real_com_doador_anonimo(self, csv_tse: Path):
        receitas = filtrar_doacoes(csv_tse, uf="PR", cargo="Vereador", municipio="Cascavel")
        anonima = next(r for r in receitas if r.sq_candidato == 160002888888)
        assert anonima.documento_doador is None
        assert anonima.valor == 1028.00
        assert anonima.data_doacao == date(2024, 9, 30)

    def test_municipio_case_insensitive_e_com_espacos(self, tmp_path: Path):
        conteudo = "\r\n".join([HEADER, _linha(ue="  cascavel  ")])
        caminho = tmp_path / "x.csv"
        caminho.write_bytes(conteudo.encode("latin-1"))
        receitas = filtrar_doacoes(caminho, uf="PR", cargo="Vereador", municipio="Cascavel")
        assert len(receitas) == 1


class TestLinhaParaRow:
    def setup_method(self):
        os.environ.setdefault("CPF_HASH_SALT", "salt-de-teste-nao-use-em-producao")

    def test_cpf_vira_hash(self):
        r = ReceitaCandidatoTse.model_validate(
            {
                "AA_ELEICAO": "2024", "SQ_CANDIDATO": "1", "NM_CANDIDATO": "X",
                "DS_CARGO": "Vereador", "SG_UF": "PR", "NM_UE": "CASCAVEL",
                "NR_CPF_CNPJ_DOADOR": "111.444.777-35", "NM_DOADOR": "Y", "NM_DOADOR_RFB": None,
                "DT_RECEITA": "05/01/2024", "VR_RECEITA": "10,00", "SQ_RECEITA": "1",
                "DS_RECEITA": None,
            }
        )
        row = _linha_para_row(r)
        assert row["tipo_documento_doador"] == "CPF"
        assert row["cnpj_cpf_doador"] == hash_cpf("11144477735")
        assert len(row["cnpj_cpf_doador"]) == 64

    def test_cnpj_fica_em_claro(self):
        r = ReceitaCandidatoTse.model_validate(
            {
                "AA_ELEICAO": "2024", "SQ_CANDIDATO": "1", "NM_CANDIDATO": "X",
                "DS_CARGO": "Vereador", "SG_UF": "PR", "NM_UE": "CASCAVEL",
                "NR_CPF_CNPJ_DOADOR": "11.222.333/0001-81", "NM_DOADOR": "Y", "NM_DOADOR_RFB": None,
                "DT_RECEITA": "05/01/2024", "VR_RECEITA": "10,00", "SQ_RECEITA": "1",
                "DS_RECEITA": None,
            }
        )
        row = _linha_para_row(r)
        assert row["tipo_documento_doador"] == "CNPJ"
        assert row["cnpj_cpf_doador"] == normalizar_cnpj("11222333000181")

    def test_doador_nao_identificado_fica_nulo(self):
        r = ReceitaCandidatoTse.model_validate(
            {
                "AA_ELEICAO": "2024", "SQ_CANDIDATO": "1", "NM_CANDIDATO": "X",
                "DS_CARGO": "Vereador", "SG_UF": "PR", "NM_UE": "CASCAVEL",
                "NR_CPF_CNPJ_DOADOR": "-1", "NM_DOADOR": "#NULO", "NM_DOADOR_RFB": None,
                "DT_RECEITA": "05/01/2024", "VR_RECEITA": "10,00", "SQ_RECEITA": "1",
                "DS_RECEITA": None,
            }
        )
        row = _linha_para_row(r)
        assert row["cnpj_cpf_doador"] is None
        assert row["tipo_documento_doador"] is None


class TestHashCpf:
    def test_deterministico(self):
        assert hash_cpf("12345678901", salt="s1") == hash_cpf("12345678901", salt="s1")

    def test_salts_diferentes_geram_hashes_diferentes(self):
        assert hash_cpf("12345678901", salt="s1") != hash_cpf("12345678901", salt="s2")

    def test_formatacao_nao_afeta_hash(self):
        assert hash_cpf("111.444.777-35", salt="s1") == hash_cpf("11144477735", salt="s1")

    def test_tamanho_sha256_hex(self):
        assert len(hash_cpf("12345678901", salt="s1")) == 64
