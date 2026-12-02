#!/usr/bin/env python3
"""
SPOT - Relatório semanal (rodar toda segunda-feira às 08h00).

Para cada empresa que tem servidores:
  1. calcula a semana anterior (segunda 00h -> segunda 00h) com as mesmas regras da dashboard
  2. gera o PDF
  3. grava o PDF na tabela `relatorio` (é de lá que o site entrega o download)
  4. envia o PDF por e-mail para os usuários da MESMA empresa com cargo Administrador ou Gestor de TI
     e status Ativo

Pode rodar de novo sem duplicar nada: se a semana já foi gerada e enviada, ele pula;
se foi gerada mas o e-mail falhou, ele só reenvia.

Uso:
  python relatorio_semanal.py                      # execução normal (cron)
  python relatorio_semanal.py --empresa 2          # só uma empresa
  python relatorio_semanal.py --sem-email          # gera e grava, mas não envia
  python relatorio_semanal.py --forcar             # apaga e refaz a semana atual
  python relatorio_semanal.py --agora "2026-11-23 08:00"   # simula outra data (testes)
"""
import argparse
import logging
import sys
from datetime import datetime

import config
import consultas
import envio_email
import pdf_relatorio

log = logging.getLogger("relatorio_semanal")


def nome_do_arquivo(janela):
    ini = janela["inicio"].strftime("%Y-%m-%d")
    fim = (janela["fim"].replace(hour=0)).strftime("%Y-%m-%d")
    return f"SPOT_relatorio-semanal_{ini}_a_{fim}.pdf"


def processar_empresa(conn, empresa, janela, args):
    id_empresa, nome = empresa["id_empresa"], empresa["nome_fantasia"] or f"Empresa {empresa['id_empresa']}"
    log.info("Empresa %s - %s", id_empresa, nome)

    existente = consultas.buscar_relatorio(conn, id_empresa, janela["inicio"])
    if existente and args.forcar:
        consultas.apagar_relatorio(conn, existente["id_relatorio"])
        existente = None

    dados = None
    if existente:
        if existente["enviado_em"]:
            log.info("  semana já gerada e enviada, nada a fazer")
            return
        log.info("  PDF já estava salvo, só falta enviar")
        id_relatorio, pdf_bytes, arquivo = existente["id_relatorio"], existente["arquivo"], existente["nome_arquivo"]
    else:
        dados = consultas.montar_dados(conn, id_empresa, janela)
        arquivo = nome_do_arquivo(janela)
        pdf_bytes = pdf_relatorio.gerar_pdf(nome, dados, config.LOGO_PATH)
        id_relatorio = consultas.salvar_relatorio(conn, id_empresa, janela, arquivo, pdf_bytes)
        log.info("  PDF gerado e salvo (%d KB) - id_relatorio=%s", len(pdf_bytes) // 1024, id_relatorio)

    if args.sem_email:
        log.info("  envio de e-mail desativado (--sem-email)")
        return

    destinatarios = consultas.listar_destinatarios(conn, id_empresa)
    if not destinatarios:
        log.warning("  nenhum administrador/gestor de TI ativo com e-mail nesta empresa; nada enviado")
        return
    if dados is None:  # reenvio: precisamos do resumo para o corpo do e-mail
        dados = consultas.montar_dados(conn, id_empresa, janela)

    enviados = envio_email.enviar_relatorio(config.SMTP, destinatarios, nome, dados, arquivo, pdf_bytes)
    if enviados > 0:
        consultas.marcar_enviado(conn, id_relatorio, datetime.now())
    log.info("  %d/%d e-mails enviados", enviados, len(destinatarios))
    if enviados < len(destinatarios):
        raise RuntimeError("alguns e-mails falharam (rode de novo para tentar reenviar)")


def main():
    ap = argparse.ArgumentParser(description="Relatório semanal SPOT")
    ap.add_argument("--empresa", type=int, help="processa só esta empresa (id)")
    ap.add_argument("--sem-email", action="store_true", help="gera e grava no banco, mas não envia e-mail")
    ap.add_argument("--forcar", action="store_true", help="apaga e refaz o relatório da semana")
    ap.add_argument("--agora", help='simula a data/hora de execução, ex.: "2026-11-23 08:00"')
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    agora = datetime.strptime(args.agora, "%Y-%m-%d %H:%M") if args.agora else datetime.now()
    janela = consultas.janela_semanal(agora)
    log.info("Semana analisada: %s a %s", janela["inicio"], janela["fim"])

    conn = consultas.conectar(config.DB)
    falhas = 0
    try:
        for empresa in consultas.listar_empresas(conn, args.empresa):
            try:
                processar_empresa(conn, empresa, janela, args)
            except Exception:
                falhas += 1
                log.exception("Falha ao processar a empresa %s", empresa["id_empresa"])
    finally:
        conn.close()

    log.info("Concluído com %d falha(s)", falhas)
    sys.exit(1 if falhas else 0)


if __name__ == "__main__":
    main()
