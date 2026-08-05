"""Hash de identificadores pessoais sensíveis (Seção 11 do relatório técnico).

CPF é sempre armazenado com hash, mesmo quando a fonte original já é pública
(ex.: doações de campanha do TSE) — princípio de minimização de dado do
projeto (CLAUDE.md), não uma exigência legal específica desse dataset. CNPJ
**não** é hasheado: é identificador de pessoa jurídica, não de pessoa física, e
o cruzamento com CNPJ do PNCP/Receita depende dele em claro.
"""

from __future__ import annotations

import hashlib
import os
import re

_NAO_DIGITOS = re.compile(r"\D")


def _normalizar_documento(documento: str) -> str:
    return _NAO_DIGITOS.sub("", documento)


def hash_cpf(cpf: str, *, salt: str | None = None) -> str:
    """SHA-256 de um CPF (só dígitos) com salt, em hex.

    O salt vem de `CPF_HASH_SALT` (`.env`) por padrão — nunca hardcoded, senão
    o hash seria reversível por força bruta (CPF tem só ~1 bilhão de
    combinações válidas). Determinístico para o mesmo CPF+salt, o que permite
    cruzar o mesmo doador em diferentes registros sem armazenar o CPF em claro.
    """
    if salt is None:
        salt = os.environ["CPF_HASH_SALT"]
    digitos = _normalizar_documento(cpf)
    return hashlib.sha256(f"{salt}{digitos}".encode()).hexdigest()


def normalizar_cnpj(cnpj: str) -> str:
    """CNPJ fica em claro (não é dado pessoal) — só remove máscara/pontuação."""
    return _normalizar_documento(cnpj)
