/**
 * Camada de acesso a dados das legislaturas de uma câmara — Server-only.
 *
 * Endpoint `GET /camaras/{id}/legislaturas` retorna uma lista simples (não
 * paginada): o conjunto é pequeno e `is_atual` é uma propriedade cross-row.
 */
import { z } from "zod";

import { apiClient } from "./client";

const legislaturaSchema = z.object({
  id: z.number(),
  numero: z.number(),
  data_inicio: z.string().nullable(),
  data_fim: z.string().nullable(),
  is_atual: z.boolean(),
});

export type Legislatura = z.infer<typeof legislaturaSchema>;

/** Legislaturas da câmara, mais recente primeiro. */
export async function getLegislaturas(camaraId: number): Promise<Legislatura[]> {
  const { data, error } = await apiClient.GET("/camaras/{camara_id}/legislaturas", {
    params: { path: { camara_id: camaraId } },
  });
  if (error) {
    throw new Error(`Falha ao buscar legislaturas da câmara ${camaraId}: ${JSON.stringify(error)}`);
  }
  return z.array(legislaturaSchema).parse(data);
}

/** A legislatura marcada como atual (fallback: a primeira/mais recente). */
export function legislaturaAtual(legislaturas: Legislatura[]): Legislatura | null {
  return legislaturas.find((l) => l.is_atual) ?? legislaturas[0] ?? null;
}

/** Resolve o `legislatura_id` selecionado a partir do query param
 * `legislatura_id`: usa o valor se for válido dentre `legislaturas`, senão
 * cai para a legislatura atual. */
export function resolveSelectedLegislaturaId(
  raw: string | string[] | undefined,
  legislaturas: Legislatura[],
): number | null {
  const value = Array.isArray(raw) ? raw[0] : raw;
  const requestedId = value ? Number(value) : NaN;
  if (Number.isInteger(requestedId) && legislaturas.some((leg) => leg.id === requestedId)) {
    return requestedId;
  }
  return legislaturaAtual(legislaturas)?.id ?? null;
}
