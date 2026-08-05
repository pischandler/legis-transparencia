"""Regras constitucionais fixas (texto legal, não vêm de API).

Fonte: Constituição Federal, art. 29, IV, com a redação dada pela Emenda
Constitucional nº 58, de 23 de setembro de 2009 (EC 58/2009), que fixa o número
máximo de vereadores por faixa de população do município.

Estes valores são texto legal — não são coletados de nenhuma fonte externa, são
transcritos aqui e citados. Se a Constituição mudar, esta tabela muda junto.

NÃO inclui o limite de gasto do art. 29-A (percentual da receita do município
sobre a folha/despesa da câmara): esse cálculo depende de dado de despesa da
câmara que o pipeline ainda não coleta, e materializá-lo agora produziria um
indicador incompleto disfarçado de completo. Fica para quando houver a fonte.
"""

from __future__ import annotations

# Cada tupla é (população_máxima_da_faixa, teto_de_vereadores). A faixa vale
# para população estritamente maior que o limite da faixa anterior e menor ou
# igual ao limite desta faixa. A última faixa (float("inf")) cobre qualquer
# população acima de 8.000.000. Redação do art. 29, IV, "a" a "x" (EC 58/2009).
TETO_VEREADORES: list[tuple[float, int]] = [
    (15_000, 9),
    (30_000, 11),
    (50_000, 13),
    (80_000, 15),
    (120_000, 17),
    (160_000, 19),
    (300_000, 21),
    (450_000, 23),
    (600_000, 25),
    (750_000, 27),
    (900_000, 29),
    (1_050_000, 31),
    (1_200_000, 33),
    (1_350_000, 35),
    (1_500_000, 37),
    (1_800_000, 39),
    (2_400_000, 41),
    (3_000_000, 43),
    (4_000_000, 45),
    (5_000_000, 47),
    (6_000_000, 49),
    (7_000_000, 51),
    (8_000_000, 53),
    (float("inf"), 55),
]


def teto_vereadores(populacao: int) -> int:
    """Número máximo legal de vereadores para um município com `populacao`.

    Percorre as faixas em ordem crescente e retorna o teto da primeira faixa
    cujo limite superior contém a população (`populacao <= limite`). Como a
    última faixa é `float("inf")`, sempre há um resultado para população >= 0.
    """
    for limite, teto in TETO_VEREADORES:
        if populacao <= limite:
            return teto
    # Inalcançável: a última faixa é float("inf"). Mantido por robustez.
    return TETO_VEREADORES[-1][1]
