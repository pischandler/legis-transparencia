"use client";

import { Bar, BarChart, CartesianGrid, XAxis, YAxis } from "recharts";

import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";
import { colorForKey } from "@/lib/categorical-colors";

export type StackedItem = {
  nome: string;
  porTipo: Record<string, number>;
};

const ALTURA_POR_ITEM = 30;
const ALTURA_MINIMA = 220;

/** Composição de tipos de matéria por parlamentar — uma barra horizontal
 * empilhada por parlamentar, um segmento por tipo de matéria. */
export function StackedBarChart({ data }: { data: StackedItem[] }) {
  if (data.length === 0) {
    return <p className="text-sm text-muted-foreground">Sem dados nesta legislatura.</p>;
  }

  const tipos = Array.from(new Set(data.flatMap((item) => Object.keys(item.porTipo)))).sort();

  if (tipos.length === 0) {
    return <p className="text-sm text-muted-foreground">Nenhuma matéria classificada por tipo nesta legislatura.</p>;
  }

  const config: ChartConfig = Object.fromEntries(
    tipos.map((tipo) => [tipo, { label: tipo, color: colorForKey(tipo) }]),
  );

  const chartData = data.map((item) => ({ nome: item.nome, ...item.porTipo }));
  const height = Math.max(ALTURA_MINIMA, data.length * ALTURA_POR_ITEM);

  return (
    <ChartContainer config={config} className="aspect-auto w-full" style={{ height }}>
      <BarChart data={chartData} layout="vertical" margin={{ left: 8, right: 16 }}>
        <CartesianGrid horizontal={false} strokeDasharray="3 3" />
        <XAxis type="number" tickLine={false} axisLine={false} tick={{ fontSize: 11 }} allowDecimals={false} />
        <YAxis
          type="category"
          dataKey="nome"
          tickLine={false}
          axisLine={false}
          width={150}
          interval={0}
          tick={{ fontSize: 11 }}
        />
        <ChartTooltip content={<ChartTooltipContent />} />
        {tipos.map((tipo) => (
          <Bar key={tipo} dataKey={tipo} stackId="tipos" fill={colorForKey(tipo)} radius={0} />
        ))}
      </BarChart>
    </ChartContainer>
  );
}
