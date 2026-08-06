# Testes de regra de negócio

Testes desta pasta verificam **invariantes do domínio** — afirmações que
precisam ser verdadeiras sobre o sistema inteiro, independentemente de qual
função as produziu. São diferentes dos testes de `tests/` na raiz, que exercitam
o comportamento de um módulo específico.

A distinção não é organizacional, é sobre o que cada um pega:

- Um teste de unidade prova que `confirmar_vinculo` grava `parlamentar_id`.
- Um teste de regra de negócio prova que **nada além dela** grava — inclusive um
  script avulso, um `UPDATE` manual em produção, ou um harvester futuro escrito
  por quem nunca leu `db/vinculos.py`.

Por isso vários destes testes consultam o **estado real do banco**, não uma
fixture sintética. Uma violação encontrada aqui não é necessariamente bug de
código: pode ser dado que entrou por fora. Nos dois casos é exatamente o que
queremos saber, porque num produto de transparência a consequência é publicar
uma afirmação falsa sobre uma pessoa real.

Convenções:

- Toda regra tem docstring dizendo **o que quebra no mundo real** se ela falhar,
  não só o que ela verifica.
- Regra que passa vaziamente (banco sem dados) é aceitável — banco vazio não tem
  violação. O que não é aceitável é regra que passa por estar mal escrita.
- Se uma regra falhar por dado legítimo, o erro está na regra: corrija-a e
  documente o contraexemplo (ver `test_mesclagem.py`, que registra por que a
  forma ingênua da regra de `mesclado_em_parlamentar_id` foi rejeitada).
