import csv
import datetime as dt
import os
import platform
import smtplib
import sys
from email.message import EmailMessage

import mysql.connector

# ==============================================================================
# DESTINATÁRIO E PARÂMETROS DO RELATÓRIO
# ==============================================================================
variavelcontato = "luiz.sobrinhono@sptech.school"
TOP_MAIORES_REGISTROS = 30

DB_CONFIG = {
    "host": "44.218.0.11",
    "port": 3306,
    "user": "user_SPOT",
    "password": "Spot2026!",
    "database": "spot_bd",
}

ID_COMPONENTE_IOWAIT = 21
ID_COMPONENTE_LOAD_1M = 22


def obter_uuid_maquina():
    """Obtém o UUID/machine-id do servidor via CLI, /etc/machine-id (Linux) ou machineid."""
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return sys.argv[1].strip()

    sistema = platform.system()
    if sistema == "Linux":
        for caminho in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            if os.path.exists(caminho):
                with open(caminho, "r", encoding="utf-8") as arquivo:
                    identificador = arquivo.read().strip()
                if identificador:
                    return identificador
        return None

    import machineid
    return machineid.id()


def buscar_servidor(cursor):
    """Identifica o servidor na tabela `servidor` pelo UUID ou fallback para id_servidor = 1."""
    uuid_maquina = obter_uuid_maquina()

    if uuid_maquina:
        cursor.execute(
            "SELECT id_servidor, hostname FROM servidor WHERE uuid = %s LIMIT 1",
            (uuid_maquina,),
        )
        resultado = cursor.fetchone()
        if resultado:
            return resultado[0], resultado[1]

    cursor.execute("SELECT id_servidor, hostname FROM servidor WHERE id_servidor = 1 LIMIT 1")
    resultado = cursor.fetchone()
    if resultado:
        return resultado[0], resultado[1]

    raise ValueError(
        f"Servidor não encontrado na tabela `servidor` (uuid={uuid_maquina or 'não disponível'})."
    )


def buscar_leituras_dia_atual(cursor, fk_servidor):
    """
    Busca as leituras do dia atual (DATE(l.dia_hora) = CURDATE()) para os componentes
    coletados pelo script_captCPU.py, cruzando com `alerta`.
    """
    sql = """
        SELECT
            l.dia_hora,
            l.fk_configComponente,
            l.valor,
            a.grau_alerta
        FROM leitura l
        LEFT JOIN alerta a
            ON a.fk_leitura = l.id_leitura
        WHERE l.fk_configServidor = %s
          AND DATE(l.dia_hora) = CURDATE()
          AND (l.fk_configComponente IN (20, 21, 22) OR l.fk_configComponente >= 50)
        ORDER BY l.dia_hora ASC, l.fk_configComponente ASC
    """
    cursor.execute(sql, (fk_servidor,))
    return cursor.fetchall()


def consolidar_e_selecionar_maiores(registros, data_atual, top_n=TOP_MAIORES_REGISTROS):
    """
    Consolida as leituras por instante (`dia_hora`) com IOWait, Load e cores em colunas próprias,
    preserva todas as linhas que possuam alerta no dia e seleciona os `top_n` maiores picos.
    """
    por_instante = {}
    cores_encontrados = set()

    for dia_hora, id_comp, valor, grau_alerta in registros:
        if isinstance(dia_hora, str):
            dia_hora_dt = dt.datetime.strptime(dia_hora, "%Y-%m-%d %H:%M:%S")
        else:
            dia_hora_dt = dia_hora

        if dia_hora_dt.date() != data_atual:
            continue

        chave = dia_hora_dt
        if chave not in por_instante:
            por_instante[chave] = {
                "dia_hora": dia_hora_dt,
                "iowait": None,
                "load_1m": None,
                "alerta_iowait": None,
                "alerta_load": None,
                "outros_alertas": [],
                "cores": {},
            }

        item = por_instante[chave]
        valor_float = float(valor)

        if id_comp == ID_COMPONENTE_IOWAIT:
            item["iowait"] = valor_float
            if grau_alerta:
                item["alerta_iowait"] = grau_alerta
        elif id_comp == ID_COMPONENTE_LOAD_1M:
            item["load_1m"] = valor_float
            if grau_alerta:
                item["alerta_load"] = grau_alerta
        elif id_comp >= 50:
            cores_encontrados.add(id_comp)
            item["cores"][id_comp] = valor_float
            if grau_alerta:
                item["outros_alertas"].append(f"Core {id_comp - 50}: {grau_alerta}")

    linhas_consolidadas = []
    for item in por_instante.values():
        # Mantém apenas instantes que tenham IOWait ou Load registrados
        if item["iowait"] is None and item["load_1m"] is None:
            continue

        tem_alerta = bool(
            item["alerta_iowait"] or item["alerta_load"] or item["outros_alertas"]
        )
        score_pico = max(item["iowait"] or 0.0, item["load_1m"] or 0.0)
        item["tem_alerta"] = tem_alerta
        item["score_pico"] = score_pico
        linhas_consolidadas.append(item)

    cores_ids = sorted(cores_encontrados)

    if not linhas_consolidadas:
        return [], 0, 0, cores_ids

    total_alertas = sum(1 for item in linhas_consolidadas if item["tem_alerta"])

    # Preserva todos os registros com alerta e completa com os maiores picos do dia
    com_alerta = [item for item in linhas_consolidadas if item["tem_alerta"]]
    sem_alerta = [item for item in linhas_consolidadas if not item["tem_alerta"]]
    sem_alerta.sort(key=lambda x: x["score_pico"], reverse=True)

    selecionados = com_alerta + sem_alerta[:top_n]
    selecionados.sort(key=lambda x: (x["tem_alerta"], x["score_pico"]), reverse=True)

    return selecionados, len(linhas_consolidadas), total_alertas, cores_ids


def gerar_csv_relatorio(hostname, data_atual, linhas_selecionadas, cores_ids):
    """
    Gera o arquivo CSV com IOWait primeiro, Load em colunas próprias em seguida,
    alertas e as colunas de cada core com seu respectivo processamento na ordem do SELECT.
    """
    hostname_limpo = "".join(
        ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in str(hostname)
    )
    nome_arquivo = f"relatorio_cpu_{hostname_limpo}_{data_atual.strftime('%Y-%m-%d')}.csv"
    caminho_arquivo = os.path.join(os.path.dirname(os.path.abspath(__file__)), nome_arquivo)

    cabecalho = [
        "Data",
        "Hora",
        "Data_Hora",
        "IOWait (%)",
        "Load Average 1m (load)",
        "Alerta_IOWait",
        "Alerta_Load",
    ]
    for id_comp in cores_ids:
        indice_core = id_comp - 50
        cabecalho.append(f"core_{indice_core}")
        cabecalho.append(f"uso_core_{indice_core} (%)")

    with open(caminho_arquivo, mode="w", newline="", encoding="utf-8-sig") as arquivo_csv:
        escritor = csv.writer(arquivo_csv, delimiter=";")
        escritor.writerow(cabecalho)

        for item in linhas_selecionadas:
            dia_hora_dt = item["dia_hora"]
            iowait_str = f"{item['iowait']:.2f}" if item["iowait"] is not None else "-"
            load_str = f"{item['load_1m']:.2f}" if item["load_1m"] is not None else "-"

            alerta_io = f"[ALERTA] {item['alerta_iowait']}" if item["alerta_iowait"] else "Sem alerta"
            alerta_ld = f"[ALERTA] {item['alerta_load']}" if item["alerta_load"] else "Sem alerta"

            linha = [
                dia_hora_dt.strftime("%Y-%m-%d"),
                dia_hora_dt.strftime("%H:%M:%S"),
                dia_hora_dt.strftime("%Y-%m-%d %H:%M:%S"),
                iowait_str,
                load_str,
                alerta_io,
                alerta_ld,
            ]
            for id_comp in cores_ids:
                indice_core = id_comp - 50
                valor_core = item["cores"].get(id_comp)
                linha.append(f"core_{indice_core}")
                linha.append(f"{valor_core:.2f}" if valor_core is not None else "-")

            escritor.writerow(linha)

    return caminho_arquivo, nome_arquivo


def buscar_destinatario_contato(cursor, email_alvo):
    """
    Consulta a tabela `contato` (com `usuario` e `tipo_contato`) filtrando por
    c.contatocol = variavelcontato.
    """
    sql = """
        SELECT DISTINCT c.contatocol
        FROM contato c
        JOIN usuario u ON u.id_usuario = c.fk_usuario
        JOIN tipo_contato tc ON tc.idtipo_contato = c.fk_tipo_contato
        WHERE c.contatocol = %s
          AND u.status = 'Ativo'
          AND tc.nome = 'E-mail'
        LIMIT 1
    """
    cursor.execute(sql, (email_alvo,))
    resultado = cursor.fetchone()

    if resultado and resultado[0]:
        return resultado[0], True

    print(
        f"AVISO: O e-mail '{email_alvo}' (variavelcontato) não foi encontrado ativo na tabela `contato`. "
        "Usando `variavelcontato` como fallback para envio de teste."
    )
    return email_alvo, False


def enviar_email_com_anexo(destinatario, assunto, mensagem, caminho_anexo, nome_anexo):
    """Reaproveita a lógica de envio via smtplib.SMTP_SSL e EmailMessage anexando o CSV."""
    remetente = os.getenv("SPOT_EMAIL_REMETENTE")
    senha = os.getenv("SPOT_EMAIL_SENHA")
    if senha:
        senha = senha.replace(" ", "")

    if not remetente or not senha:
        print("AVISO: Configure SPOT_EMAIL_REMETENTE e SPOT_EMAIL_SENHA para enviar e-mails.")
        return False

    email = EmailMessage()
    email["From"] = remetente
    email["To"] = destinatario
    email["Subject"] = assunto
    email.set_content(mensagem)

    with open(caminho_anexo, "rb") as arquivo:
        conteudo = arquivo.read()

    email.add_attachment(
        conteudo,
        maintype="text",
        subtype="csv",
        filename=nome_anexo,
    )

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as servidor_email:
            servidor_email.login(remetente, senha)
            servidor_email.send_message(email)
        print(f"E-mail enviado com sucesso para {destinatario} com o anexo {nome_anexo}.")
        return True
    except Exception as erro:
        print(f"ERRO ao enviar e-mail: {erro}")
        return False


def main():
    conexao = None
    cursor = None
    data_atual = dt.date.today()

    try:
        conexao = mysql.connector.connect(**DB_CONFIG)
        cursor = conexao.cursor()

        id_servidor, hostname = buscar_servidor(cursor)
        print(f"Servidor localizado: id_servidor={id_servidor} | hostname={hostname}")

        registros = buscar_leituras_dia_atual(cursor, id_servidor)
        selecionados, total_ciclos_dia, total_alertas, cores_ids = consolidar_e_selecionar_maiores(
            registros, data_atual, TOP_MAIORES_REGISTROS
        )

        if not selecionados:
            print(
                f"AVISO: Não houve registros relevantes de CPU no dia atual "
                f"({data_atual.strftime('%Y-%m-%d')}) para o servidor '{hostname}'."
            )

        caminho_csv, nome_csv = gerar_csv_relatorio(hostname, data_atual, selecionados, cores_ids)
        print(
            f"Relatório CSV gerado em: {caminho_csv} "
            f"({len(selecionados)} pico(s)/alerta(s) selecionado(s) de {total_ciclos_dia} ciclo(s) no dia)."
        )

        destinatario, veio_do_banco = buscar_destinatario_contato(cursor, variavelcontato)
        origem = "tabela `contato`" if veio_do_banco else "fallback `variavelcontato`"
        print(f"Destinatário selecionado ({origem}): {destinatario}")

        assunto = f"SPOT | Relatório Diário de CPU (Maiores Picos) - {hostname} ({data_atual.strftime('%Y-%m-%d')})"
        corpo = (
            f"Olá,\n\n"
            f"Segue em anexo o relatório diário de CPU do servidor {hostname} "
            f"referente à data {data_atual.strftime('%Y-%m-%d')}, contendo os maiores picos do dia "
            f"(Top {TOP_MAIORES_REGISTROS} maiores valores de IOWait/Load) e todos os registros com alerta.\n\n"
            f"Resumo do dia:\n"
            f"- Total de leituras (ciclos) registradas no dia: {total_ciclos_dia}\n"
            f"- Registros selecionados no anexo (maiores picos + alertas): {len(selecionados)}\n"
            f"- Total de ciclos com alerta no dia: {total_alertas}\n\n"
            f"Atenciosamente,\n"
            f"Sistema de Monitoramento SPOT"
        )

        enviar_email_com_anexo(destinatario, assunto, corpo, caminho_csv, nome_csv)

    except mysql.connector.Error as erro_db:
        print(f"ERRO de banco de dados: {erro_db}")
    except Exception as erro:
        print(f"ERRO inesperado: {erro}")
    finally:
        if cursor is not None:
            cursor.close()
        if conexao is not None and conexao.is_connected():
            conexao.close()


if __name__ == "__main__":
    main()
