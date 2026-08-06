"""Diagnóstico de disponibilidade das fontes externas, a partir DESTE ambiente.

Existe porque várias integrações do projeto dependem de APIs de terceiros que
falham de formas diferentes — e a diferença importa para o relatório: "zero
resultados porque a fonte não respondeu" não é a mesma conclusão que "zero
resultados porque não há o que achar". Rode isto ANTES de tentar sincronizar
qualquer fonte, para não gastar tentativa (nem tempo de rede de terceiros) num
bloqueio já conhecido.

Os estados possíveis são deliberadamente distintos:

- `ok`         — respondeu como esperado; dá para sincronizar.
- `sem_chave`  — a API está no ar e respondeu, mas exige credencial que não
                 está configurada. É acionável por você (cadastrar a chave),
                 não é bug.
- `bloqueado`  — a origem recusa ou ignora requisições automatizadas deste
                 ambiente (WAF, captcha, silêncio após o request completo).
                 Insistir não resolve; precisa rodar de outra rede.
- `erro`       — falha inesperada (DNS, TLS, 5xx). Vale reexaminar.

Uso:
    python -m scripts.verificar_fontes_externas
    python -m scripts.verificar_fontes_externas --timeout 8
"""

from __future__ import annotations

import argparse
import asyncio
import os
from dataclasses import dataclass

import httpx
from dotenv import load_dotenv

OK = "ok"
SEM_CHAVE = "sem_chave"
BLOQUEADO = "bloqueado"
ERRO = "erro"

# CNPJ real usado só como sonda do minha-receita (Petrobras). Escolhido por ser
# público, estável e não pertencer a ninguém do recorte do projeto.
CNPJ_SONDA = "33000167000101"


@dataclass
class Resultado:
    fonte: str
    estado: str
    detalhe: str

    @property
    def simbolo(self) -> str:
        return {OK: "OK ", SEM_CHAVE: "KEY", BLOQUEADO: "BLK", ERRO: "ERR"}[self.estado]


async def _verificar_minha_receita(client: httpx.AsyncClient) -> Resultado:
    url = f"https://minhareceita.org/{CNPJ_SONDA}"
    try:
        r = await client.get(url)
    except httpx.TimeoutException:
        return Resultado("minha-receita", BLOQUEADO, "timeout — sem resposta da origem")
    except httpx.HTTPError as exc:
        return Resultado("minha-receita", ERRO, f"{type(exc).__name__}: {exc}")

    if r.status_code == 200 and "razao_social" in r.text:
        tem_qsa = '"qsa"' in r.text
        return Resultado(
            "minha-receita",
            OK,
            f"HTTP 200, payload com razao_social{' e qsa' if tem_qsa else ''}",
        )
    return Resultado("minha-receita", ERRO, f"HTTP {r.status_code} inesperado")


async def _verificar_portal_transparencia(client: httpx.AsyncClient) -> Resultado:
    """CEIS/CNEP. Distingue 'sem chave' de 'fora do ar' — são acionáveis de forma
    diferente: a primeira depende de um cadastro seu, a segunda de esperar."""
    chave = os.getenv("PORTAL_TRANSPARENCIA_API_KEY", "").strip()
    url = "https://api.portaldatransparencia.gov.br/api-de-dados/ceis"
    headers = {"chave-api-dados": chave} if chave else {}
    try:
        r = await client.get(url, headers=headers, params={"pagina": 1})
    except httpx.TimeoutException:
        return Resultado("portal-transparencia (CEIS/CNEP)", BLOQUEADO, "timeout")
    except httpx.HTTPError as exc:
        return Resultado("portal-transparencia (CEIS/CNEP)", ERRO, f"{type(exc).__name__}: {exc}")

    if r.status_code == 200:
        return Resultado(
            "portal-transparencia (CEIS/CNEP)", OK, "HTTP 200 — chave aceita, dá para sincronizar"
        )
    if r.status_code in (401, 403):
        falta = "PORTAL_TRANSPARENCIA_API_KEY vazia no .env" if not chave else "chave configurada foi RECUSADA"
        return Resultado("portal-transparencia (CEIS/CNEP)", SEM_CHAVE, f"HTTP {r.status_code} — {falta}")
    return Resultado("portal-transparencia (CEIS/CNEP)", ERRO, f"HTTP {r.status_code} inesperado")


async def _verificar_pncp(client: httpx.AsyncClient) -> Resultado:
    """O padrão de falha do PNCP é peculiar: a raiz responde, mas qualquer coisa
    sob `/api/*` aceita a conexão, recebe o request inteiro e nunca responde —
    silêncio até o timeout. Por isso a sonda bate na raiz E no /api, senão um
    timeout isolado pareceria queda geral do site."""
    try:
        raiz = await client.get("https://pncp.gov.br/", follow_redirects=False)
        raiz_ok = raiz.status_code < 500
    except httpx.HTTPError:
        raiz_ok = False

    try:
        await client.get(
            "https://pncp.gov.br/api/consulta/v1/contratos",
            params={"dataInicial": "20240101", "dataFinal": "20240131", "pagina": 1},
        )
    except httpx.TimeoutException:
        detalhe = (
            "raiz responde, mas /api/* não devolve nada até o timeout "
            "(padrão de WAF/anti-bot)" if raiz_ok else "sem resposta nem na raiz"
        )
        return Resultado("pncp", BLOQUEADO, detalhe)
    except httpx.HTTPError as exc:
        return Resultado("pncp", ERRO, f"{type(exc).__name__}: {exc}")
    return Resultado("pncp", OK, "/api/consulta respondeu")


async def verificar_todas(timeout: float) -> list[Resultado]:
    limites = httpx.Timeout(timeout, connect=timeout)
    async with httpx.AsyncClient(timeout=limites, follow_redirects=True) as client:
        # Em paralelo: são origens independentes e o gargalo é espera de rede.
        return list(
            await asyncio.gather(
                _verificar_minha_receita(client),
                _verificar_portal_transparencia(client),
                _verificar_pncp(client),
            )
        )


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(
        prog="python -m scripts.verificar_fontes_externas",
        description=(
            "Verifica, deste ambiente, quais fontes externas estão utilizáveis. "
            "Distingue 'sem chave' (acionável por você) de 'bloqueado' "
            "(WAF/captcha — insistir não resolve)."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Segundos por sonda (default: 10). O PNCP fica em silêncio até estourar.",
    )
    args = parser.parse_args(argv)

    resultados = asyncio.run(verificar_todas(args.timeout))

    print()
    print(f"{'':4} {'fonte':<32} {'estado':<12} detalhe")
    print("-" * 100)
    for r in resultados:
        print(f"{r.simbolo:<4} {r.fonte:<32} {r.estado:<12} {r.detalhe}")
    print()

    utilizaveis = [r.fonte for r in resultados if r.estado == OK]
    travadas = [r for r in resultados if r.estado != OK]
    print(f"Utilizáveis agora: {', '.join(utilizaveis) if utilizaveis else 'nenhuma'}")
    for r in travadas:
        acao = {
            SEM_CHAVE: "cadastre a chave e ponha no .env",
            BLOQUEADO: "rode de outra rede — insistir daqui não resolve",
            ERRO: "reexamine, pode ser transitório",
        }[r.estado]
        print(f"  - {r.fonte}: {r.estado} → {acao}")

    # Sempre 0: isto é diagnóstico, não teste. Um bloqueio conhecido não é falha
    # do script, e sair diferente de zero faria pipeline quebrar por uma fonte
    # de terceiros que já sabemos estar fora.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
