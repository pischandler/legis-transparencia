"use client";

import { CartesianGrid, Line, LineChart, XAxis, YAxis } from "recharts";

import { ChartContainer, ChartTooltip, ChartTooltipContent, type ChartConfig } from "@/components/ui/chart";

const config: ChartConfig = {
  total: { label: "Matérias apresentadas", color: "var(--chart-1)" },
};

function formatMes(mes: string): string {
  const [ano, m] = mes.split("-");
  const nomes = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"];
  const idx = Number(m) - 1;
  return `${nomes[idx] ?? m}/${ano.slice(2)}`;
}

/** Ritmo de atividade da câmara: matérias apresentadas por mês, já restrito
 * pela API ao intervalo de datas da legislatura selecionada. */
export function AtividadeMensalChart({ porMes }: { porMes: { mes: string; total: number }[] }) {
  if (porMes.length === 0) {
    return <p className="text-sm text-muted-foreground">Sem matérias registradas nesta legislatura.</p>;
  }

  const data = porMes.map((item) => ({ ...item, mesFormatado: formatMes(item.mes) }));

  return (
    <ChartContainer config={config} className="aspect-auto h-64 w-full">
      <LineChart data={data} margin={{ left: 8, right: 16 }}>
        <CartesianGrid vertical={false} strokeDasharray="3 3" />
        <XAxis
          dataKey="mesFormatado"
          tickLine={false}
          axisLine={false}
          tick={{ fontSize: 11 }}
          interval="preserveStartEnd"
        />
        <YAxis tickLine={false} axisLine={false} tick={{ fontSize: 11 }} allowDecimals={false} />
        <ChartTooltip content={<ChartTooltipContent />} />
        <Line
          dataKey="total"
          type="monotone"
          stroke="var(--color-total)"
          strokeWidth={2}
          dot={{ r: 2, fill: "var(--color-total)" }}
        />
      </LineChart>
    </ChartContainer>
  );
}
