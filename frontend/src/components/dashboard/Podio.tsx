import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";

export type PodioItem = {
  id: number;
  nome: string;
  foto: string | null;
  partido: string | null;
  valor: number;
  suplente?: boolean;
};

type Posicao = 1 | 2 | 3;

const ALTURA_PEDESTAL: Record<Posicao, string> = {
  1: "h-24",
  2: "h-16",
  3: "h-10",
};

const AVATAR_SIZE: Record<Posicao, "default" | "lg"> = {
  1: "lg",
  2: "default",
  3: "default",
};

const PALETA = {
  positivo: {
    1: "bg-emerald-500 dark:bg-emerald-600",
    2: "bg-emerald-400/80 dark:bg-emerald-700/70",
    3: "bg-emerald-300/70 dark:bg-emerald-800/60",
  },
  neutro: {
    1: "bg-amber-400 dark:bg-amber-600",
    2: "bg-amber-300/80 dark:bg-amber-700/70",
    3: "bg-amber-200/70 dark:bg-amber-800/60",
  },
} as const;

function PosicaoPodio({
  posicao,
  item,
  unidade,
  variante,
}: {
  posicao: Posicao;
  item: PodioItem;
  unidade: string;
  variante: "positivo" | "neutro";
}) {
  return (
    <div className="flex flex-1 flex-col items-center gap-2">
      <span className="text-xs font-semibold text-muted-foreground">{posicao}º</span>
      <Avatar size={AVATAR_SIZE[posicao]}>
        {item.foto && <AvatarImage src={item.foto} alt={item.nome} />}
        <AvatarFallback>{item.nome.charAt(0).toUpperCase()}</AvatarFallback>
      </Avatar>
      <div className="flex flex-col items-center gap-1 text-center">
        <span className="line-clamp-1 max-w-28 text-sm font-medium">{item.nome}</span>
        <div className="flex flex-wrap items-center justify-center gap-1">
          {item.partido && (
            <Badge variant="outline" className="text-[10px]">
              {item.partido}
            </Badge>
          )}
          {item.suplente && (
            <Badge variant="secondary" className="text-[10px]">
              Suplente
            </Badge>
          )}
        </div>
        <span className="text-sm font-semibold">
          {item.valor.toLocaleString("pt-BR")} {unidade}
        </span>
      </div>
      <div className={cn("w-full rounded-t-md", ALTURA_PEDESTAL[posicao], PALETA[variante][posicao])} />
    </div>
  );
}

/**
 * Pódio top 3 (2º-1º-3º, 1º ao centro e mais alto). `variante="neutro"` usa
 * paleta âmbar em vez de vermelho — para o pódio de faltas, que é um fato
 * (comparecimento), não uma acusação.
 */
export function Podio({
  titulo,
  descricao,
  itens,
  unidade,
  variante = "positivo",
}: {
  titulo: string;
  descricao?: string;
  itens: PodioItem[];
  unidade: string;
  variante?: "positivo" | "neutro";
}) {
  const [primeiro, segundo, terceiro] = itens;

  return (
    <Card>
      <CardHeader>
        <CardTitle>{titulo}</CardTitle>
        {descricao && <CardDescription>{descricao}</CardDescription>}
      </CardHeader>
      <CardContent>
        {primeiro ? (
          <div className="flex items-end justify-center gap-3 px-2 pt-4 sm:gap-6">
            {segundo && <PosicaoPodio posicao={2} item={segundo} unidade={unidade} variante={variante} />}
            <PosicaoPodio posicao={1} item={primeiro} unidade={unidade} variante={variante} />
            {terceiro && <PosicaoPodio posicao={3} item={terceiro} unidade={unidade} variante={variante} />}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">Sem dados suficientes nesta legislatura.</p>
        )}
      </CardContent>
    </Card>
  );
}
