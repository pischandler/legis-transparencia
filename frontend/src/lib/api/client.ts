/**
 * Cliente HTTP tipado para a API FastAPI do legis-transparencia.
 *
 * Os tipos em `./schema.d.ts` são gerados a partir do OpenAPI da API real —
 * rode `npm run gen:types` (com a API rodando em NEXT_PUBLIC_API_URL) sempre
 * que os endpoints/schemas do backend mudarem.
 *
 * `requestInitExt` é repassado como segundo argumento a `fetch()` (suportado
 * quando a runtime é Node ≥18 com undici, o caso de Server Components do
 * Next.js) — é o mecanismo do openapi-fetch para passar opções específicas do
 * Next.js como `next.revalidate`, que não fazem parte do `RequestInit` padrão.
 * `fetch` não é cacheado por padrão nesta versão do Next.js (ver
 * node_modules/next/dist/docs/01-app/02-guides/caching-without-cache-components.md),
 * então todo GET feito por este cliente é revalidado a cada 3600s.
 */
import createClient from "openapi-fetch";

import type { paths } from "./schema";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export const apiClient = createClient<paths>({
  baseUrl: API_URL,
  requestInitExt: { next: { revalidate: 3600 } },
});
