"use client";

import { Cell, Pie, PieChart } from "recharts";

import { ChartContainer, ChartLegend, ChartLegendContent, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";
import { colorForKey } from "@/lib/categorical-colors";

import { HorizontalBarChart } from "./HorizontalBarChart";

/** Acima disso, fatias de pizza ficam finas demais para ler — troca para
 * barra horizontal (mesmo critério do enunciado do dashboard). */
const MAX_CATEGORIAS_PIZZA = 8;

/** Distribuição de matérias por tema: pizza/donut até 8 categorias, barra
 * horizontal acima disso (fatias finas demais não ficam legíveis). */
export function TemaChart({ porTema }: { porTema: Record<string, number> }) {
  const entradas = Object.entries(porTema).sort((a, b) => b[1] - a[1]);

  if (entradas.length === 0) {
    return <p className="text-sm text-muted-foreground">Sem matérias classificadas nesta legislatura.</p>;
  }

  if (entradas.length > MAX_CATEGORIAS_PIZZA) {
    return (
      <HorizontalBarChart
        seriesLabel="Matérias"
        data={entradas.map(([tema, total]) => ({ id: tema, nome: tema, valor: total, cor: colorForKey(tema) }))}
      />
    );
  }

  const data = entradas.map(([tema, total]) => ({ tema, total }));
  const config: ChartConfig = Object.fromEntries(
    entradas.map(([tema]) => [tema, { label: tema, color: colorForKey(tema) }]),
  );

  return (
    <ChartContainer config={config} className="mx-auto aspect-square max-h-80">
      <PieChart>
        <ChartTooltip content={<ChartTooltipContent nameKey="tema" hideLabel />} />
        <Pie data={data} dataKey="total" nameKey="tema" innerRadius={56} outerRadius={100} paddingAngle={1}>
          {data.map((item) => (
            <Cell key={item.tema} fill={colorForKey(item.tema)} />
          ))}
        </Pie>
        <ChartLegend content={<ChartLegendContent nameKey="tema" />} />
      </PieChart>
    </ChartContainer>
  );
}
