/**
 * Camada de acesso a dados das câmaras municipais — Server-only.
 *
 * Usada pelo seletor de câmara (`CamaraSelect`) para popular as opções e
 * validar o `camara_id` recebido via query string antes de repassá-lo às
 * demais funções de `lib/api/*.ts`.
 */
import { z } from "zod";

import { apiClient } from "./client";
import { MAX_PAGE_LIMIT, cursorPageSchema, walkAllPages } from "./pagination";

const municipioSchema = z.object({
  id: z.number(),
  codigo_ibge: z.string(),
  nome: z.string(),
  uf: z.string(),
  populacao_estimada: z.number().nullable(),
  ano_populacao: z.number().nullable(),
  sistema_legislativo: z.string().nullable(),
  indice_completude: z.number().nullable(),
  atualizado_em: z.string().nullable(),
});

const camaraSchema = z.object({
  id: z.number(),
  municipio_id: z.number(),
  nome_oficial: z.string(),
  numero_cadeiras_atual: z.number().nullable(),
  orgao_id_sapl: z.number().nullable(),
  municipio: municipioSchema,
});

export type Camara = z.infer<typeof camaraSchema>;

/** Lista todas as câmaras cadastradas (percorre todas as páginas). */
export async function getCamaras(): Promise<Camara[]> {
  return walkAllPages(async (cursor) => {
    const { data, error } = await apiClient.GET("/camaras", {
      params: { query: { cursor, limit: MAX_PAGE_LIMIT } },
    });
    if (error) throw new Error(`Falha ao buscar /camaras: ${JSON.stringify(error)}`);
    return cursorPageSchema(camaraSchema).parse(data);
  });
}

/** Resolve o `camara_id` selecionado a partir do query param `camara_id`: usa o
 * valor se for um id válido dentre `camaras`, senão cai para a primeira. */
export function resolveSelectedCamaraId(
  raw: string | string[] | undefined,
  camaras: Camara[],
): number | null {
  const value = Array.isArray(raw) ? raw[0] : raw;
  const requestedId = value ? Number(value) : NaN;
  if (Number.isInteger(requestedId) && camaras.some((camara) => camara.id === requestedId)) {
    return requestedId;
  }
  return camaras[0]?.id ?? null;
}
