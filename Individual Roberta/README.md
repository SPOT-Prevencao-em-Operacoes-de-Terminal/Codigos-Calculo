# Relatório semanal SPOT (PDF + e-mail)

Roda **toda segunda-feira às 08h00**. Para cada empresa com servidores:
gera o PDF da semana anterior → grava na tabela `relatorio` (o site entrega o download de lá)
→ envia por e-mail aos usuários da **mesma empresa**, com cargo **Administrador** ou **Gestor de TI** e status **Ativo**.

## Instalação
```bash
pip install -r requirements.txt
cp .env.example .env      # preencha banco e SMTP
```
O usuário do MySQL precisa de SELECT nas tabelas do SPOT e SELECT/INSERT/UPDATE/DELETE em `relatorio`.
(A tabela é criada pelo script `1-BANCO/01-criar-tabela-relatorio.sql`, rodado uma vez.)

## Executar
```bash
python relatorio_semanal.py                 # normal (é o que o agendador roda)
python relatorio_semanal.py --empresa 2     # só uma empresa
python relatorio_semanal.py --sem-email     # gera e grava, sem enviar
python relatorio_semanal.py --forcar        # apaga e refaz a semana
python relatorio_semanal.py --agora "2026-11-23 08:00"   # simula outra data
```
Pode rodar mais de uma vez sem duplicar: semana já enviada é pulada; PDF salvo mas e-mail
que falhou é só reenviado.

## Agendamento (segunda 08h, horário de Brasília)
**Linux (cron)** — `crontab -e`:
```
CRON_TZ=America/Sao_Paulo
0 8 * * 1   cd /caminho/relatorio_semanal && /usr/bin/python3 relatorio_semanal.py >> /var/log/spot-relatorio.log 2>&1
30 8 * * 1  cd /caminho/relatorio_semanal && /usr/bin/python3 relatorio_semanal.py >> /var/log/spot-relatorio.log 2>&1
```
A 2ª linha é uma "segunda chance": se a primeira falhou (banco fora do ar, SMTP), ela tenta de novo;
se deu certo, o script apenas pula.
**Windows**: Agendador de Tarefas, gatilho semanal, segunda 08:00.
**GitHub Actions / servidor em UTC**: 08h de Brasília = 11:00 UTC (`0 11 * * 1`).

## Regras (iguais às da dashboard — mantenha sincronizado!)
Estão em `consultas.py`; a referência no site é `src/models/historicoModel.js` e
`src/controllers/historicoController.js`. Se mudar uma regra lá, mude aqui (e vice-versa),
senão o PDF e a tela mostram números diferentes.
- Estados: Crítico ≥ limite · Atenção ≥ limite − 5 · Normal < limite − 5
- Ocorrência: alertas do mesmo servidor + componente com menos de 10 min entre si contam como 1
- Tempo de recuperação: da ocorrência até a 1ª leitura seguinte em estado Normal
- Turnos: manhã 06–14h · tarde 14–22h · madrugada 22–06h
- Semana: segunda 00h → segunda 00h (a anterior à execução)
