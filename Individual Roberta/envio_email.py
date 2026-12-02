"""Envio do relatório por e-mail (SMTP) com o PDF em anexo."""
import logging
import smtplib
import ssl
from email.message import EmailMessage

log = logging.getLogger("relatorio_semanal")


def _abrir_conexao(cfg):
    if cfg["modo"] == "ssl":
        servidor = smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ssl.create_default_context(), timeout=30)
    else:
        servidor = smtplib.SMTP(cfg["host"], cfg["port"], timeout=30)
        if cfg["modo"] == "starttls":
            servidor.starttls(context=ssl.create_default_context())
    if cfg["usuario"]:
        servidor.login(cfg["usuario"], cfg["senha"])
    return servidor


def _montar_mensagem(cfg, destinatario, empresa, dados, nome_arquivo, pdf_bytes):
    p, r, k = dados["periodo"], dados["resumo"], dados["kpis"]
    tmr = "—" if k["tmrGeral"] is None else f"{k['tmrGeral']} min"
    nome = destinatario["nome"] or "administrador(a)"

    msg = EmailMessage()
    msg["From"] = cfg["remetente"]
    msg["To"] = destinatario["email"]
    msg["Subject"] = f"SPOT | Relatório semanal – {empresa} ({p['rotulo']})"
    msg.set_content(
        f"Olá, {nome}!\n\n"
        f"Segue em anexo o relatório semanal de desempenho e confiabilidade da infraestrutura de {empresa}.\n\n"
        f"Período analisado: {p['rotulo']}\n"
        f"Total de alertas: {r['total']} ({r['criticos']} críticos e {r['atencao']} de atenção)\n"
        f"Tempo médio de recuperação: {tmr}\n\n"
        f"O mesmo relatório também fica disponível para download na dashboard de Análise Histórica do SPOT.\n\n"
        f"Mensagem automática do SPOT – Sistema de Prevenção Operacional de Terminais.\n")
    msg.add_attachment(pdf_bytes, maintype="application", subtype="pdf", filename=nome_arquivo)
    return msg


def enviar_relatorio(cfg, destinatarios, empresa, dados, nome_arquivo, pdf_bytes):
    """Envia 1 e-mail por destinatário. Retorna quantos foram enviados com sucesso."""
    if not destinatarios:
        return 0
    enviados = 0
    with _abrir_conexao(cfg) as servidor:
        for dest in destinatarios:
            try:
                servidor.send_message(_montar_mensagem(cfg, dest, empresa, dados, nome_arquivo, pdf_bytes))
                enviados += 1
                log.info("  e-mail enviado para %s", dest["email"])
            except Exception as erro:  # um endereço ruim não pode impedir os outros
                log.error("  falha ao enviar para %s: %s", dest["email"], erro)
    return enviados
