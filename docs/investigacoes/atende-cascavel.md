# Atende.net (Câmara de Cascavel) — remuneração de vereadores

**Status: FONTE BLOQUEADA.** Investigada em julho/2026, sem caminho de automação
viável a partir deste ambiente. Este documento substitui quatro scripts
exploratórios temporários (`scripts/explore_atende_cascavel*.py`), removidos por
já terem cumprido sua função: registrar o que foi tentado e onde travou, para
que ninguém refaça o mesmo caminho.

## O que se queria

Remuneração/folha de pagamento dos vereadores, publicada no portal de
transparência da Câmara em `https://camaracascavel.atende.net/`. É dado
complementar ao SAPL — o SAPL cobre atividade legislativa, não remuneração.

A pergunta a responder antes de escrever qualquer cliente era: **o portal expõe
uma API JSON por trás da SPA, ou o dado só existe renderizado no DOM depois do
JavaScript rodar?** A resposta muda completamente o custo e a fragilidade da
integração — cliente de API limpo versus scraping de HTML renderizado.

## Como foi investigado

Chromium headless via Playwright, registrando toda requisição de rede
(XHR/fetch) disparada durante a navegação. Quatro rodadas, cada uma descendo um
nível:

1. **Carregamento inicial + busca de link** de "folha de pagamento" /
   "remuneração" / "vereadores" / "recursos humanos".
2. **Dentro de `/transparencia/grupo/pessoal`**, os dois sub-itens mais
   prováveis: "Salário" e "Agente Político" (a classificação jurídica de
   eleitos no Brasil — um vereador não aparece como "funcionário").
3. **Dentro do embed de "Salário"**, selecionando um período e submetendo o
   formulário, para ver se a grade de dados aparece.
4. **O link "Dados Abertos"** visto na tela de Salário, como possível caminho de
   exportação estruturada alternativo.

## O que foi encontrado

**O dado existe e é público, mas está atrás de um desafio anti-bot.** O
formulário de consulta de salários exige resolver um captcha (Cloudflare
Turnstile) antes de devolver a grade. Não há endpoint JSON alternativo exposto:
as requisições observadas durante a navegação são todas do próprio framework do
Atende.net, servindo HTML/embed, não uma API de dados separada.

O link "Dados Abertos" também não contorna — leva à mesma camada protegida.

## Por que não foi implementado

Um captcha é uma declaração explícita do operador do site de que não quer
tráfego automatizado naquele endpoint. Contorná-lo seria:

- **tecnicamente frágil** — qualquer solução quebra na próxima rotação do
  desafio, e o custo de manutenção recai sobre um projeto de transparência
  voluntário;
- **eticamente discutível** para um projeto cuja legitimidade depende de operar
  às claras, mesmo quando o dado por trás é legalmente público.

O caminho correto aqui não é técnico. É pedir o dado formalmente (LAI — Lei de
Acesso à Informação, Lei 12.527/2011) ou solicitar à Câmara a publicação em
formato aberto, que é justamente o que a LAI determina.

## Se alguém for retomar

- Não vale reescrever os scripts de Playwright: o bloqueio não é de navegação,
  é de captcha, e já foi confirmado nos quatro níveis acima.
- Vale checar se a Câmara passou a publicar o dado em formato aberto — nesse
  caso o caminho é um harvester comum, sem navegador.
- O Portal da Transparência federal **não** cobre remuneração de vereador
  municipal; não é fonte substituta.
