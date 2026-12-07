import argparse
import csv
import math
import os
import smtplib
import statistics
import time as tempo
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from pathlib import Path
from ssl import create_default_context
import ssl
import machineid
import mysql.connector
import psutil

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

COMPONENTES_REDE = [
    "Rede | Trafego",
    "Rede | Download",
    "Rede | Upload",
    "Rede | Retransmissões TCP",
    "Rede | Pacotes descartados",
]

PASTA_RELATORIOS = Path(__file__).resolve().parent / "relatorios_rede"


def conectar_banco():
    senha = os.getenv("DB_PASSWORD")
    if not senha:
        raise RuntimeError("Configure DB_PASSWORD no arquivo .env.")

    return mysql.connector.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER"),
        password=senha,
        database=os.getenv("DB_DATABASE", "spot_bd"),
    )

def buscar_servidor(cursor):
    uuid_maquina = machineid.id()

    cursor.execute(
        "SELECT id_servidor, hostname, fk_empresa "
        "FROM servidor WHERE UUID = %s LIMIT 1",
        (uuid_maquina,),
    )
    servidor = cursor.fetchone()

    if not servidor:
        raise RuntimeError(
            "Este computador não foi encontrado na tabela servidor pelo UUID. "
            "Confira se o Java e o Python identificam a mesma máquina."
        )

    return servidor


def buscar_leituras_rede(cursor, id_servidor, dia):
    inicio = datetime.combine(dia, time.min)
    fim = inicio + timedelta(days=1)
    marcadores = ", ".join(["%s"] * len(COMPONENTES_REDE))

    sql = f"""
        SELECT
            l.id_leitura,
            l.dia_hora,
            c.nome,
            l.valor,
            c.unidade_medida,
            cfg.limite,
            GROUP_CONCAT(DISTINCT a.grau_alerta SEPARATOR ', ') AS alertas
        FROM leitura l
        JOIN configuracao cfg
          ON cfg.fk_componente = l.fk_configComponente
         AND cfg.fk_servidor = l.fk_configServidor
        JOIN componente c
          ON c.id_componente = cfg.fk_componente
        LEFT JOIN alerta a
          ON a.fk_leitura = l.id_leitura
        WHERE cfg.fk_servidor = %s
          AND c.nome IN ({marcadores})
          AND l.dia_hora >= %s
          AND l.dia_hora < %s
        GROUP BY
            l.id_leitura, l.dia_hora, c.nome, l.valor,
            c.unidade_medida, cfg.limite
        ORDER BY l.dia_hora
    """

    cursor.execute(
        sql,
        (id_servidor, *COMPONENTES_REDE, inicio, fim),
    )
    return cursor.fetchall()


def capturar_interfaces():
    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    estatisticas = psutil.net_if_stats()
    linhas = []

    for nome, estado in estatisticas.items():
        linhas.append({
            "capturado_em": agora,
            "interface": nome,
            "estado": "Ativa" if estado.isup else "Inativa",
            "velocidade_mbps": estado.speed if estado.speed > 0 else "Não informada",
        })

    if not linhas:
        linhas.append({
            "capturado_em": agora,
            "interface": "Nenhuma interface encontrada",
            "estado": "Indisponível",
            "velocidade_mbps": "Não informada",
        })

    return linhas


def gravar_csv_leituras(caminho, leituras):
    with caminho.open("w", newline="", encoding="utf-8-sig") as arquivo:
        escritor = csv.writer(arquivo, delimiter=";")
        escritor.writerow([
            "ID leitura",
            "Data e hora",
            "Componente",
            "Valor",
            "Unidade",
            "Limite configurado",
            "Alertas registrados",
        ])

        for leitura in leituras:
            id_leitura, momento, nome, valor, unidade, limite, alertas = leitura
            escritor.writerow([
                id_leitura,
                momento,
                nome,
                valor,
                unidade,
                limite,
                alertas or "Nenhum",
            ])


def gravar_csv_interfaces(caminho, interfaces):
    with caminho.open("w", newline="", encoding="utf-8-sig") as arquivo:
        escritor = csv.writer(arquivo, delimiter=";")
        escritor.writerow([
            "Capturado em",
            "Interface",
            "Estado",
            "Velocidade do link (Mbps)",
        ])

        for interface in interfaces:
            escritor.writerow([
                interface["capturado_em"],
                interface["interface"],
                interface["estado"],
                interface["velocidade_mbps"],
            ])


def _resumir_metricas(registros):
    valores = [float(registro[3]) for registro in registros]
    ordenados = sorted(valores)
    indice_p95 = max(0, math.ceil(0.95 * len(ordenados)) - 1)
    pico = max(registros, key=lambda registro: float(registro[3]))
    limite = registros[0][5]
    acima_limite = (
        sum(1 for valor in valores if limite is not None and valor > float(limite))
    )
    amostras_com_alerta = sum(1 for registro in registros if registro[6])

    horas = defaultdict(list)
    for registro in registros:
        horas[registro[1].hour].append(float(registro[3]))
    hora_pico_media = max(horas, key=lambda hora: sum(horas[hora]) / len(horas[hora]))

    momentos = sorted({registro[1] for registro in registros})
    intervalos = [
        (fim - inicio).total_seconds()
        for inicio, fim in zip(momentos, momentos[1:])
        if fim > inicio
    ]
    if intervalos:
        intervalo_tipico = statistics.median(intervalos)
        limite_lacuna = max(intervalo_tipico * 3, intervalo_tipico + 1)
        lacunas = [intervalo for intervalo in intervalos if intervalo > limite_lacuna]
        maior_intervalo = max(intervalos)
    else:
        intervalo_tipico = None
        lacunas = []
        maior_intervalo = None

    return {
        "media": statistics.fmean(valores),
        "p95": ordenados[indice_p95],
        "pico": pico,
        "limite": limite,
        "acima_limite": acima_limite,
        "amostras_com_alerta": amostras_com_alerta,
        "percentual_acima": acima_limite / len(valores) * 100,
        "hora_pico_media": hora_pico_media,
        "intervalo_tipico": intervalo_tipico,
        "lacunas": len(lacunas),
        "maior_intervalo": maior_intervalo,
    }


def montar_resumo(leituras):
    agrupadas = defaultdict(list)
    for leitura in leituras:
        agrupadas[leitura[2]].append(leitura)

    linhas = [
        "RELATÓRIO DIÁRIO DE REDE",
        f"Total de amostras de rede: {len(leituras)}",
        "",
        "ANÁLISE POR MÉTRICA",
    ]
    alertas_total = sum(1 for leitura in leituras if leitura[6])
    ultrapassagens_total = 0
    metricas_sem_dados = []

    for nome in COMPONENTES_REDE:
        registros = agrupadas.get(nome, [])
        if not registros:
            metricas_sem_dados.append(nome)
            linhas.append(f"\n{nome}: sem dados no período; não é possível avaliar a condição.")
            continue

        resumo = _resumir_metricas(registros)
        pico = resumo["pico"]
        unidade = registros[0][4] or "unidade não informada"
        linhas.append(f"\n{nome} — {len(registros)} amostras")
        linhas.append(
            f"  Média: {resumo['media']:.3f} {unidade}; "
            f"percentil 95: {resumo['p95']:.3f} {unidade}."
        )
        linhas.append(
            f"  Pico: {float(pico[3]):.3f} {unidade}, às {pico[1]:%H:%M:%S}; "
            f"maior média horária na faixa {resumo['hora_pico_media']:02d}:00–"
            f"{(resumo['hora_pico_media'] + 1) % 24:02d}:00."
        )

        if resumo["limite"] is None:
            linhas.append("  Sem limite configurado; a comparação de capacidade não foi feita.")
        else:
            limite = float(resumo["limite"])
            utilizacao_pico = float(pico[3]) / limite * 100 if limite > 0 else None
            ultrapassagens_total += resumo["acima_limite"]
            if utilizacao_pico is None:
                comparacao = "limite configurado igual a zero; percentual indisponível"
            else:
                comparacao = f"pico equivalente a {utilizacao_pico:.1f}% do limite"
            linhas.append(
                f"  Limite: {limite:g} {unidade}; {comparacao}. "
                f"{resumo['acima_limite']} amostra(s) acima do limite "
                f"({resumo['percentual_acima']:.1f}% das amostras)."
            )

        linhas.append(
            f"  Leituras com alerta registrado: {resumo['amostras_com_alerta']}."
        )
        if resumo["intervalo_tipico"] is not None:
            linhas.append(
                f"  Intervalo típico entre amostras: {resumo['intervalo_tipico']:.1f}s; "
                f"lacunas acima de 3× esse intervalo: {resumo['lacunas']}; "
                f"maior intervalo observado: {resumo['maior_intervalo']:.1f}s."
            )

    linhas.extend(["", "INTERPRETAÇÃO E AÇÃO SUGERIDA"])
    if not leituras:
        linhas.append(
            "Não houve captura de rede no período. Verifique se o coletor Java "
            "estava em execução e conseguia gravar no banco."
        )
    else:
        if alertas_total:
            linhas.append(
                f"Foram encontradas {alertas_total} leitura(s) associada(s) a alerta(s). "
                "Consulte os horários no CSV detalhado para verificar se ocorreram "
                "em sequência ou de forma isolada."
            )
        else:
            linhas.append(
                "Não há alertas associados às leituras deste período. Isso indica "
                "ausência de alertas registrados, não prova por si só que todos "
                "os serviços do terminal estavam disponíveis."
            )

        if ultrapassagens_total:
            linhas.append(
                f"Houve {ultrapassagens_total} leitura(s) acima dos limites configurados. "
                "Revise os picos e a duração antes de concluir que é necessária "
                "uma ampliação de capacidade."
            )
        elif metricas_sem_dados:
            linhas.append(
                "As métricas sem dados precisam ser verificadas; ausência de amostras "
                "não deve ser interpretada como condição normal."
            )
        else:
            linhas.append(
                "Nenhuma leitura ultrapassou os limites configurados. Acompanhe "
                "o percentil 95 e os horários de maior média para observar tendências."
            )

    return "\n".join(linhas)


def gerar_pdf(caminho, hostname, dia, resumo, interfaces):
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    estilos = getSampleStyleSheet()
    titulo = ParagraphStyle(
        "SpotTitle", parent=estilos["Title"], fontName="Helvetica-Bold",
        fontSize=19, leading=24, textColor=colors.HexColor("#0F3277"),
        alignment=TA_LEFT, spaceAfter=5,
    )
    subtitulo = ParagraphStyle(
        "SpotSubtitle", parent=estilos["Normal"], fontSize=10,
        leading=14, textColor=colors.HexColor("#52657A"), spaceAfter=3,
    )
    secao = ParagraphStyle(
        "SpotSection", parent=estilos["Heading2"], fontName="Helvetica-Bold",
        fontSize=12, leading=16, textColor=colors.HexColor("#0F3277"),
        spaceBefore=11, spaceAfter=5,
    )
    metrica = ParagraphStyle(
        "SpotMetric", parent=estilos["Heading3"], fontName="Helvetica-Bold",
        fontSize=10, leading=13, textColor=colors.HexColor("#0A2540"),
        spaceBefore=7, spaceAfter=2,
    )
    corpo = ParagraphStyle(
        "SpotBody", parent=estilos["BodyText"], fontSize=9,
        leading=13, textColor=colors.HexColor("#263445"), spaceAfter=3,
    )
    pequeno = ParagraphStyle(
        "SpotSmall", parent=corpo, fontSize=8, leading=10,
    )

    doc = SimpleDocTemplate(
        str(caminho), pagesize=A4,
        rightMargin=17 * mm, leftMargin=17 * mm,
        topMargin=16 * mm, bottomMargin=18 * mm,
        title=f"SPOT - Relatório diário de rede - {hostname} - {dia}",
        author="SPOT",
    )
    elementos = [
        Paragraph("SPOT | Relatório diário de rede", titulo),
        Paragraph(f"Servidor: {escape(str(hostname))}", subtitulo),
        Paragraph(f"Período analisado: {dia}", subtitulo),
        Paragraph(
            f"Gerado em: {datetime.now():%d/%m/%Y %H:%M:%S}", subtitulo
        ),
        Spacer(1, 5 * mm),
    ]

    for linha in resumo.splitlines():
        texto = linha.strip().replace("—", "-").replace("×", "x")
        if not texto:
            elementos.append(Spacer(1, 2 * mm))
        elif texto in ("ANÁLISE POR MÉTRICA", "INTERPRETAÇÃO E AÇÃO SUGERIDA"):
            elementos.append(Paragraph(escape(texto), secao))
        elif texto.startswith("RELATÓRIO DIÁRIO DE REDE"):
            continue
        elif texto.startswith("Total de amostras de rede:"):
            elementos.append(Paragraph(f"<b>{escape(texto)}</b>", corpo))
        elif any(texto.startswith(nome) for nome in COMPONENTES_REDE):
            elementos.append(Paragraph(escape(texto), metrica))
        else:
            elementos.append(Paragraph(escape(texto), corpo))

    elementos.append(Paragraph("Interfaces detectadas na geração", secao))
    dados_tabela = [[
        Paragraph("Interface", pequeno),
        Paragraph("Estado", pequeno),
        Paragraph("Velocidade do link (Mbps)", pequeno),
        Paragraph("Capturada em", pequeno),
    ]]
    for interface in interfaces:
        dados_tabela.append([
            Paragraph(escape(str(interface["interface"])), pequeno),
            Paragraph(escape(str(interface["estado"])), pequeno),
            Paragraph(escape(str(interface["velocidade_mbps"])), pequeno),
            Paragraph(escape(str(interface["capturado_em"])), pequeno),
        ])

    tabela = Table(
        dados_tabela,
        colWidths=[55 * mm, 25 * mm, 48 * mm, 45 * mm],
        repeatRows=1,
        hAlign="LEFT",
    )
    tabela.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF0F8")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0F3277")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D5DEEA")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    elementos.extend([
        tabela,
        Spacer(1, 3 * mm),
        Paragraph(
            "As métricas e alertas vêm das leituras armazenadas no SPOT. "
            "Os dados de interface são uma fotografia feita no momento da geração; "
            "não representam um histórico do dia nem identificam qual interface "
            "originou cada leitura.",
            pequeno,
        ),
    ])

    def rodape(canvas, documento):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#64748B"))
        canvas.drawString(17 * mm, 10 * mm, "SPOT - Sistema de monitoramento")
        canvas.drawRightString(
            A4[0] - 17 * mm, 10 * mm, f"Página {documento.page}"
        )
        canvas.restoreState()

    doc.build(elementos, onFirstPage=rodape, onLaterPages=rodape)


def buscar_destinatarios(cursor, id_empresa):
    sql = """
        SELECT DISTINCT c.contatocol
        FROM usuario u
        JOIN contato c ON c.fk_usuario = u.id_usuario
        JOIN tipo_contato tc ON tc.idtipo_contato = c.fk_tipo_contato
        WHERE u.fk_empresa = %s
          AND u.status = 'Ativo'
          AND u.cargo IN ('Administrador', 'Gestor de TI')
          AND tc.nome = 'E-mail'
    """
    cursor.execute(sql, (id_empresa,))
    return [linha[0] for linha in cursor.fetchall() if linha[0]]


def enviar_email(destinatarios, hostname, dia, resumo, caminhos_arquivos):
    usuario = os.getenv("SMTP_USUARIO")
    senha = os.getenv("SMTP_SENHA")
    remetente = os.getenv("SMTP_REMETENTE")
    host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    porta = int(os.getenv("SMTP_PORT", "587"))
    modo = os.getenv("SMTP_MODO", "starttls").lower()

    if not usuario or not senha or not remetente:
        raise RuntimeError(
            "Configure SMTP_USUARIO, SMTP_SENHA e SMTP_REMETENTE no .env."
        )

    if not destinatarios:
        raise RuntimeError(
            "Não encontrei e-mails de administradores ou gestores ativos da empresa."
        )

    mensagem = EmailMessage()
    mensagem["From"] = remetente
    mensagem["To"] = usuario
    mensagem["Bcc"] = ", ".join(destinatarios)
    mensagem["Subject"] = f"SPOT | Relatório diário de rede - {hostname} - {dia}"
    mensagem.set_content(
        f"Olá,\n\n"
        f"Segue o relatório diário de rede do servidor {hostname}, "
        f"referente a {dia}.\n\n"
        f"Resumo das métricas:\n{resumo}\n\n"
        f"O CSV de interfaces mostra o estado e a velocidade detectados "
        f"no momento da geração do relatório.\n\n"
        f"Mensagem automática do sistema SPOT."
    )

    for caminho in caminhos_arquivos:
        with caminho.open("rb") as arquivo:
            if caminho.suffix.lower() == ".pdf":
                tipo_principal, subtipo = "application", "pdf"
            else:
                tipo_principal, subtipo = "text", "csv"
            mensagem.add_attachment(
                arquivo.read(),
                maintype=tipo_principal,
                subtype=subtipo,
                filename=caminho.name,
            )

    if modo == "ssl":
        with smtplib.SMTP_SSL(
            host, porta, context=ssl.create_default_context(), timeout=30
        ) as smtp:
            smtp.login(usuario, senha.replace(" ", ""))
            smtp.send_message(mensagem)
    else:
        with smtplib.SMTP(host, porta, timeout=30) as smtp:
            smtp.ehlo()
            if modo == "starttls":
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
            smtp.login(usuario, senha.replace(" ", ""))
            smtp.send_message(mensagem)

def gerar_enviar_relatorio(dia):
    PASTA_RELATORIOS.mkdir(parents=True, exist_ok=True)

    conexao = conectar_banco()
    try:
        cursor = conexao.cursor()
        try:
            id_servidor, hostname, id_empresa = buscar_servidor(cursor)
            leituras = buscar_leituras_rede(cursor, id_servidor, dia)
            destinatarios = buscar_destinatarios(cursor, id_empresa)
        finally:
            cursor.close()
    finally:
        conexao.close()

    interfaces = capturar_interfaces()
    resumo = montar_resumo(leituras)

    data_texto = dia.strftime("%Y-%m-%d")
    nome_base = f"relatorio_rede_{hostname}_{data_texto}".replace(" ", "_")
    csv_leituras = PASTA_RELATORIOS / f"{nome_base}_leituras.csv"
    csv_interfaces = PASTA_RELATORIOS / f"{nome_base}_interfaces.csv"
    pdf_relatorio = PASTA_RELATORIOS / f"{nome_base}.pdf"

    gravar_csv_leituras(csv_leituras, leituras)
    gravar_csv_interfaces(csv_interfaces, interfaces)
    gerar_pdf(pdf_relatorio, hostname, data_texto, resumo, interfaces)

    enviar_email(
        destinatarios,
        hostname,
        data_texto,
        resumo,
        [pdf_relatorio, csv_leituras, csv_interfaces],
    )

    print(f"Relatório PDF enviado e arquivos salvos em: {PASTA_RELATORIOS}")


def segundos_ate_proxima_execucao():
    agora = datetime.now()
    proxima_execucao = datetime.combine(agora.date(), time(hour=6))

    if proxima_execucao <= agora:
        proxima_execucao += timedelta(days=1)

    return (proxima_execucao - agora).total_seconds(), proxima_execucao


def main():
    parser = argparse.ArgumentParser(
        description="Gera um relatório de rede ao iniciar e depois diariamente às 06h."
    )
    parser.add_argument(
        "--data",
        help="Gera somente o relatório da data informada (AAAA-MM-DD) e encerra.",
    )
    args = parser.parse_args()

    if args.data:
        gerar_enviar_relatorio(date.fromisoformat(args.data))
        return

    # Envio imediato ao iniciar: usa os dados do dia anterior já completo.
    ultima_data_enviada = None
    dia_inicial = date.today() - timedelta(days=1)
    try:
        gerar_enviar_relatorio(dia_inicial)
        ultima_data_enviada = dia_inicial
    except Exception as erro:
        print(f"Falha no envio inicial do relatório: {erro}")

    while True:
        segundos, proxima_execucao = segundos_ate_proxima_execucao()
        print(
            f"Próximo envio agendado para {proxima_execucao:%Y-%m-%d %H:%M:%S}. "
            "Mantenha este processo aberto."
        )
        tempo.sleep(segundos)

        dia_relatorio = date.today() - timedelta(days=1)
        if dia_relatorio == ultima_data_enviada:
            print(
                "O relatório desse dia já foi enviado ao iniciar; "
                "não enviarei uma cópia duplicada às 06h."
            )
            continue

        try:
            gerar_enviar_relatorio(dia_relatorio)
            ultima_data_enviada = dia_relatorio
        except Exception as erro:
            print(f"Falha no envio agendado do relatório: {erro}")


if __name__ == "__main__":
    main()
