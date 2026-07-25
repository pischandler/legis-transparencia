/**
 * Paleta qualitativa para categorias dinâmicas (partidos, tipos de matéria,
 * temas) — o tema padrão do shadcn só define 5 cores neutras (`--chart-1`..
 * `--chart-5`, escala de cinza), insuficientes para distinguir visualmente
 * dezenas de partidos/tipos. Cores fixas, escolhidas para contraste razoável
 * em claro e escuro; a atribuição por `colorForKey` é estável (mesma chave →
 * mesma cor) via hash simples, então a cor de um partido não muda entre
 * gráficos nem quando a lista é reordenada.
 */
const PALETTE = [
  "#2563eb", // blue-600
  "#dc2626", // red-600
  "#16a34a", // green-600
  "#d97706", // amber-600
  "#7c3aed", // violet-600
  "#0891b2", // cyan-600
  "#db2777", // pink-600
  "#65a30d", // lime-600
  "#ea580c", // orange-600
  "#4f46e5", // indigo-600
  "#0d9488", // teal-600
  "#c026d3", // fuchsia-600
];

function hashString(value: string): number {
  let hash = 0;
  for (let i = 0; i < value.length; i++) {
    hash = (hash * 31 + value.charCodeAt(i)) | 0;
  }
  return Math.abs(hash);
}

/** Cor estável para uma chave categórica (sigla de partido, tipo de matéria,
 * tema...). Mesma chave sempre recebe a mesma cor nesta sessão. */
export function colorForKey(key: string): string {
  return PALETTE[hashString(key) % PALETTE.length];
}
