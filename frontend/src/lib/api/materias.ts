/**
 * Camada de acesso a dados agregados de matérias — Server-only.
 *
 * `GET /camaras/{id}/materias/distribuicao` já agrega em SQL (uma legislatura
 * pode ter milhares de matérias); a resposta é um objeto único, não paginado.
 */
import { z } from "zod";

import { apiClient } from "./client";

const materiasDistribuicaoSchema = z.object({
  por_tema: z.record(z.string(), z.number()),
  por_mes: z.array(z.object({ mes: z.string(), total: z.number() })),
});

export type MateriasDistribuicao = z.infer<typeof materiasDistribuicaoSchema>;

/** Distribuição das matérias de uma legislatura, por tema e por mês de
 * apresentação. Sem `legislaturaId`, a API usa a legislatura atual da câmara. */
export async function getMateriasDistribuicao(
  camaraId: number,
  legislaturaId?: number,
): Promise<MateriasDistribuicao> {
  const { data, error } = await apiClient.GET("/camaras/{camara_id}/materias/distribuicao", {
    params: {
      path: { camara_id: camaraId },
      query: { legislatura_id: legislaturaId },
    },
  });
  if (error) {
    throw new Error(
      `Falha ao buscar distribuição de matérias da câmara ${camaraId}: ${JSON.stringify(error)}`,
    );
  }
  return materiasDistribuicaoSchema.parse(data);
}
