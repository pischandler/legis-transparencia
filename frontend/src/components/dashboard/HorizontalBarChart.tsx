"use client";

import { Bar, BarChart, CartesianGrid, Cell, XAxis, YAxis } from "recharts";

import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";

export type BarItem = {
  /** Identificador único do item (ex.: parlamentar_id) — usado como key do
   * React. `nome` sozinho não serve: nomes podem colidir (mesma pessoa
   * cadastrada duas vezes no SAPL, ver `scripts/check_duplicate_parlamentares.py`),
   * e o eixo Y (`dataKey="nome"`) também exige valores únicos por categoria. */
  id: number | string;
  nome: string;
  valor: number;
  /** Cor por barra (ex.: colorForKey(partido_sigla)); sem isso, usa `color`. */
  cor?: string;
};

const ALTURA_POR_ITEM = 28;
const ALTURA_MINIMA = 200;

/**
 * Ranking horizontal genérico — um item por linha, altura proporcional à
 * quantidade de itens (senão listas longas, como todos os parlamentares de
 * uma legislatura, ficam espremidas verticalmente e ilegíveis).
 */
export function HorizontalBarChart({
  data,
  seriesLabel,
  color = "var(--chart-1)",
  valueSuffix = "",
}: {
  data: BarItem[];
  seriesLabel: string;
  color?: string;
  valueSuffix?: string;
}) {
  const config: ChartConfig = { valor: { label: seriesLabel, color } };
  const height = Math.max(ALTURA_MINIMA, data.length * ALTURA_POR_ITEM);

  if (data.length === 0) {
    return <p className="text-sm text-muted-foreground">Sem dados nesta legislatura.</p>;
  }

  return (
    <ChartContainer config={config} className="aspect-auto w-full" style={{ height }}>
      <BarChart data={data} layout="vertical" margin={{ left: 8, right: 32 }}>
        <CartesianGrid horizontal={false} strokeDasharray="3 3" />
        <XAxis type="number" tickLine={false} axisLine={false} tick={{ fontSize: 11 }} />
        <YAxis
          type="category"
          dataKey="nome"
          tickLine={false}
          axisLine={false}
          width={150}
          interval={0}
          tick={{ fontSize: 11 }}
        />
        <ChartTooltip
          cursor={{ fill: "var(--muted)" }}
          content={
            <ChartTooltipContent
              formatter={(value) => (
                <span className="font-mono font-medium tabular-nums">
                  {Number(value).toLocaleString("pt-BR")}
                  {valueSuffix}
                </span>
              )}
            />
          }
        />
        <Bar dataKey="valor" radius={3}>
          {data.map((item) => (
            <Cell key={item.id} fill={item.cor ?? color} />
          ))}
        </Bar>
      </BarChart>
    </ChartContainer>
  );
}
