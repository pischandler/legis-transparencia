/**
 * Helpers de paginação por cursor compartilhados pelos clientes de API em
 * `lib/api/*.ts` — espelha o contrato do backend (ver `api/pagination.py`):
 * `{"items": [...], "next_cursor": "<opaco>" | null, "has_more": bool}`,
 * paginação só para frente.
 */
import { z } from "zod";

export function cursorPageSchema<Item extends z.ZodTypeAny>(item: Item) {
  return z.object({
    items: z.array(item),
    next_cursor: z.string().nullable().optional(),
    has_more: z.boolean(),
  });
}

export const MAX_PAGE_LIMIT = 200;
const MAX_PAGES_SAFETY = 200; // evita loop infinito se a API se comportar mal

/** Percorre todas as páginas de um endpoint cursor-paginado e concatena os itens. */
export async function walkAllPages<Item>(
  fetchPage: (cursor: string | undefined) => Promise<{
    items: Item[];
    next_cursor?: string | null;
    has_more: boolean;
  }>,
): Promise<Item[]> {
  const all: Item[] = [];
  let cursor: string | undefined;
  for (let i = 0; i < MAX_PAGES_SAFETY; i++) {
    const page = await fetchPage(cursor);
    all.push(...page.items);
    if (!page.has_more || !page.next_cursor) break;
    cursor = page.next_cursor;
  }
  return all;
}
