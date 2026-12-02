import argparse
import datetime as dt
import os
import platform
import re
import smtplib
import time
import zlib
from email.message import EmailMessage
from pathlib import Path

import mysql.connector
import psutil as p

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


COMPONENTES_RAM_META = {
    3: ("RAM - Porcentagem", "%"),
    7: ("RAM Usada", "GB"),
    8: ("RAM Disponível", "GB"),
    9: ("RAM Cache/Buffers", "GB"),
    10: ("Swap Uso", "%"),
    11: ("Swap Usado", "GB"),
    12: ("Maior Processo RAM", "MB"),
}

COMPONENTES_CAPTURA_NICOLAS = (7, 8, 9, 10, 11, 12)
COMPONENTES_RELATORIO_RAM = (3, 7, 8, 9, 10, 11, 12)


def obter_config_banco():
    """Retorna configurações de conexão MySQL a partir do ambiente com fallback padrão."""
    return {
        "host": os.getenv("SPOT_DB_HOST", "localhost"),
        "port": int(os.getenv("SPOT_DB_PORT", "3306")),
        "user": os.getenv("SPOT_DB_USER", "user_SPOT"),
        "password": os.getenv("SPOT_DB_PASSWORD", "Spot2026!"),
        "database": os.getenv("SPOT_DB_NAME", "spot_bd"),
    }


def conectar_banco():
    """Abre conexão com o banco spot_bd."""
    return mysql.connector.connect(**obter_config_banco())


def garantir_conexao_ativa(conexao, cursor):
    """Garante que a conexão MySQL esteja ativa antes de executar consultas/inserções."""
    if not conexao.is_connected():
        conexao.ping(reconnect=True, attempts=3, delay=2)
        cursor = conexao.cursor()
    return cursor


def obter_uuid_maquina(uuid_cli=None):
    """Obtém o identificador único da máquina via CLI, Linux machine-id ou Windows."""
    if uuid_cli and uuid_cli.strip():
        return uuid_cli.strip()

    sistema = platform.system()

    if sistema == "Linux":
        caminhos = ["/etc/machine-id", "/var/lib/dbus/machine-id"]
        for caminho in caminhos:
            if os.path.exists(caminho):
                with open(caminho, "r", encoding="utf-8") as arquivo:
                    identificador = arquivo.read().strip()
                if identificador:
                    return identificador
        raise ValueError("Não foi possível obter o machine-id do Linux.")

    try:
        import machineid

        return machineid.id()
    except ImportError:
        if sistema == "Windows":
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography"
            ) as chave:
                valor, _ = winreg.QueryValueEx(chave, "MachineGuid")
                if valor:
                    return str(valor).strip()
        raise


def obter_id_maquina(cursor, uuid_maquina):
    """Consulta o id_servidor correspondente ao UUID informado."""
    sql = "SELECT id_servidor FROM servidor WHERE uuid = %s"
    cursor.execute(sql, (uuid_maquina,))
    resultado = cursor.fetchone()

    print(f"Resultado da busca por UUID ({uuid_maquina}): {resultado}")
    if resultado:
        return resultado[0]

    raise ValueError(
        f"Máquina com uuid '{uuid_maquina}' não foi encontrada na tabela servidor."
    )


def obter_dados_servidor(cursor, fk_maquina):
    """Retorna metadados do servidor cadastrado no spot_bd."""
    sql = """
        SELECT id_servidor, hostname, sistema_operacional, localizacao, fk_empresa
        FROM servidor
        WHERE id_servidor = %s
    """
    cursor.execute(sql, (fk_maquina,))
    resultado = cursor.fetchone()

    if not resultado:
        raise ValueError(f"Servidor {fk_maquina} não encontrado.")

    return {
        "id_servidor": resultado[0],
        "hostname": resultado[1] or f"servidor_{fk_maquina}",
        "sistema_operacional": resultado[2] or platform.system(),
        "localizacao": resultado[3] or "Não informada",
        "fk_empresa": resultado[4],
    }


def buscar_emails_empresa(cursor, fk_empresa):
    """Busca e-mails de usuários ativos da empresa (mesmo padrão do script_captura.py)."""
    sql = """
        SELECT DISTINCT c.contatocol
        FROM usuario u
        JOIN contato c ON c.fk_usuario = u.id_usuario
        JOIN tipo_contato tc ON tc.idtipo_contato = c.fk_tipo_contato
        WHERE u.fk_empresa = %s
        AND u.status = 'Ativo'
        AND tc.nome = 'E-mail'
    """
    cursor.execute(sql, (fk_empresa,))
    resultado = cursor.fetchall()
    return [item[0].strip() for item in resultado if item and item[0]]


def enviar_email(destinatarios, assunto, mensagem, anexos=None):
    """Envia e-mail via Gmail SMTP SSL usando SPOT_EMAIL_REMETENTE e SPOT_EMAIL_SENHA."""
    remetente = os.getenv("SPOT_EMAIL_REMETENTE")
    senha = os.getenv("SPOT_EMAIL_SENHA")
    if senha:
        senha = senha.replace(" ", "")

    if not remetente or not senha:
        print("AVISO: Configure SPOT_EMAIL_REMETENTE e SPOT_EMAIL_SENHA para enviar e-mails.")
        return False

    if not destinatarios:
        print("AVISO: Não existem usuários ativos com e-mail cadastrado nesta empresa.")
        return False

    email = EmailMessage()
    email["From"] = remetente
    email["To"] = remetente
    email["Bcc"] = ", ".join(destinatarios)
    email["Subject"] = assunto
    email.set_content(mensagem)

    for caminho_anexo in anexos or []:
        caminho = Path(caminho_anexo)
        if caminho.is_file():
            with open(caminho, "rb") as arquivo_pdf:
                email.add_attachment(
                    arquivo_pdf.read(),
                    maintype="application",
                    subtype="pdf",
                    filename=caminho.name,
                )

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as servidor_email:
            servidor_email.login(remetente, senha)
            servidor_email.send_message(email)

        print(f"E-mail enviado para {len(destinatarios)} usuário(s).")
        return True

    except Exception as erro:
        print(f"ERRO ao enviar e-mail: {erro}")
        return False


def notificar_mudanca_estado(
    cursor, fk_empresa, hostname_servidor, nome, valor, limite, unidade, estado, estado_anterior, agora
):
    """Notifica os usuários ativos da empresa quando há transição de estado de alerta."""
    destinatarios = buscar_emails_empresa(cursor, fk_empresa)

    if estado == "Atenção":
        assunto = f"SPOT | Atenção: {nome} próximo do limite"
        situacao = "está próxima do limite configurado"
        recomendacao = (
            "Recomendamos acompanhar o comportamento da memória do servidor para evitar degradação."
        )
    elif estado == "Crítico":
        assunto = f"SPOT | ALERTA CRÍTICO: limite de {nome} atingido"
        situacao = "tocou ou ultrapassou o limite configurado"
        recomendacao = (
            "Recomendamos verificar imediatamente os processos do servidor para evitar uso excessivo de Swap ou travamentos."
        )
    else:
        assunto = f"SPOT | Normalização: {nome}"
        situacao = "retornou a uma condição normal de utilização"
        recomendacao = "A métrica voltou para a faixa segura. Continue acompanhando o servidor."

    mensagem = f"""Olá!

O sistema SPOT identificou uma mudança no estado de monitoramento de memória do servidor {hostname_servidor}.

Componente: {nome}
Valor atual: {valor} {unidade}
Limite configurado: {limite} {unidade}
Situação atual: {estado}
Situação anterior: {estado_anterior}
Data e horário: {agora}

A métrica {situacao}.

{recomendacao}

Esta é uma notificação automática do sistema SPOT.
"""

    enviar_email(destinatarios, assunto, mensagem)


def garantir_componentes_ram(cursor, conexao, componentes=COMPONENTES_RELATORIO_RAM):
    """Garante que os componentes de RAM estejam cadastrados antes de configurar limites."""
    sql = """
        INSERT IGNORE INTO componente (id_componente, nome, unidade_medida)
        VALUES (%s, %s, %s)
    """
    for id_comp in componentes:
        nome, unidade = COMPONENTES_RAM_META[id_comp]
        cursor.execute(sql, (id_comp, nome, unidade))
    conexao.commit()


def verificacao_limites(cursor, fk_maquina, fk_metrica):
    """Verifica se existe limite não nulo configurado para servidor e componente."""
    sql = "SELECT limite FROM configuracao WHERE fk_servidor = %s AND fk_componente = %s"
    cursor.execute(sql, (fk_maquina, fk_metrica))
    resultado = cursor.fetchone()
    return resultado is not None and resultado[0] is not None


def limites_default(cursor, conexao, fk_maquina, fk_metrica, limite):
    """Insere ou atualiza limite padrão na tabela configuracao."""
    sql = """
        INSERT INTO configuracao (fk_servidor, fk_componente, limite)
        VALUES (%s, %s, %s)
        ON DUPLICATE KEY UPDATE limite = VALUES(limite)
    """
    cursor.execute(sql, (fk_maquina, fk_metrica, limite))
    conexao.commit()


def bytes_para_gb(valor_bytes):
    """Converte bytes para gigabytes com 2 casas decimais."""
    return round(valor_bytes / (1024 ** 3), 2)


def _obter_swap_seguro():
    """Obtém métricas de Swap com fallback seguro caso contadores PDH do Windows estejam indisponíveis."""
    try:
        swap = p.swap_memory()
        return swap.total, swap.used, float(swap.percent)
    except (RuntimeError, OSError):
        return 0, 0, 0.0


def calcular_limites_padrao(incluir_ram_pct=False):
    """Calcula limites padrão proporcionais ao hardware atual do servidor."""
    mem_total = p.virtual_memory().total
    swap_total, _, _ = _obter_swap_seguro()

    ram_total_gb = bytes_para_gb(mem_total)
    ram_total_mb = round(mem_total / (1024 ** 2), 2)
    swap_total_gb = bytes_para_gb(swap_total)

    limites = []
    if incluir_ram_pct:
        limites.append((3, 85.0))

    limites.extend([
        (7, round(ram_total_gb * 0.85, 2)),
        (8, round(ram_total_gb * 0.15, 2)),
        (9, round(ram_total_gb * 0.60, 2)),
        (10, 20.0),
        (11, round(swap_total_gb * 0.50, 2) if swap_total_gb > 0 else 1.0),
        (12, round(ram_total_mb * 0.50, 2)),
    ])
    return limites


def configurar_limites_iniciais(cursor, conexao, fk_maquina, incluir_ram_pct=False):
    """Garante cadastro dos componentes e limites padrão ausentes no banco."""
    garantir_componentes_ram(cursor, conexao)
    for fk_metrica, limite in calcular_limites_padrao(incluir_ram_pct=incluir_ram_pct):
        if not verificacao_limites(cursor, fk_maquina, fk_metrica):
            print(f"Configurando limite padrão ({limite}) para o componente {fk_metrica}...")
            limites_default(cursor, conexao, fk_maquina, fk_metrica, limite)


def obter_top_processos_ram(limite=5):
    """Retorna os processos com maior uso de memória RSS em MB."""
    processos = []
    for proc in p.process_iter(["pid", "name", "memory_info"]):
        try:
            pid = proc.info.get("pid")
            mem_info = proc.info.get("memory_info")
            if not mem_info or pid == 0 or mem_info.rss <= 0:
                continue
            rss_mb = round(mem_info.rss / (1024 ** 2), 2)
            processos.append({
                "pid": pid,
                "nome": proc.info.get("name") or "Desconhecido",
                "rss_mb": rss_mb,
            })
        except (p.NoSuchProcess, p.AccessDenied, p.ZombieProcess):
            continue

    processos.sort(key=lambda item: item["rss_mb"], reverse=True)
    return processos[:limite]


def obter_maior_processo_mb():
    """Retorna o consumo (MB) e o nome do processo que mais consome RAM."""
    top = obter_top_processos_ram(limite=1)
    if not top:
        return 0.0, "N/A"
    return top[0]["rss_mb"], f"{top[0]['nome']} (PID {top[0]['pid']})"


def coletar_metricas_ram(incluir_ram_pct=False):
    """Coleta métricas reais de RAM, Swap e maior processo consumidor."""
    mem = p.virtual_memory()
    _, swap_used, swap_percent = _obter_swap_seguro()

    ram_pct = round(float(mem.percent), 2)
    ram_usada_gb = bytes_para_gb(mem.used)
    ram_disp_gb = bytes_para_gb(mem.available)
    cache_bytes = getattr(mem, "cached", 0) + getattr(mem, "buffers", 0)
    ram_cache_gb = bytes_para_gb(cache_bytes)
    swap_pct = round(swap_percent, 2)
    swap_usado_gb = bytes_para_gb(swap_used)
    maior_proc_mb, maior_proc_desc = obter_maior_processo_mb()

    leituras = []
    if incluir_ram_pct:
        leituras.append((ram_pct, 3, "RAM - Porcentagem", "%"))

    leituras.extend([
        (ram_usada_gb, 7, "RAM Usada", "GB"),
        (ram_disp_gb, 8, "RAM Disponível", "GB"),
        (ram_cache_gb, 9, "RAM Cache/Buffers", "GB"),
        (swap_pct, 10, "Swap Uso", "%"),
        (swap_usado_gb, 11, "Swap Usado", "GB"),
        (maior_proc_mb, 12, "Maior Processo RAM", "MB"),
    ])

    resumo = {
        "ram_pct": ram_pct,
        "ram_usada_gb": ram_usada_gb,
        "ram_disp_gb": ram_disp_gb,
        "ram_cache_gb": ram_cache_gb,
        "swap_pct": swap_pct,
        "swap_usado_gb": swap_usado_gb,
        "maior_proc_mb": maior_proc_mb,
        "maior_proc_desc": maior_proc_desc,
    }
    return leituras, resumo


def classificar_estado(fk_componente, valor, limite, unidade):
    """Classifica o estado da métrica aplicando a regra invertida no componente 8."""
    valor_num = float(valor)
    limite_num = float(limite)

    if fk_componente == 8:
        margem_atencao = round(limite_num * 1.25, 2)
        if valor_num <= limite_num:
            return "Crítico"
        if valor_num <= margem_atencao:
            return "Atenção"
        return "Normal"

    if unidade == "%":
        margem_atencao = max(0.0, round(limite_num - 5.0, 2))
    else:
        margem_atencao = round(limite_num * 0.90, 2)

    if valor_num >= limite_num:
        return "Crítico"
    if valor_num >= margem_atencao:
        return "Atenção"
    return "Normal"


def buscar_limites_servidor(cursor, fk_maquina, componentes):
    """Busca todos os limites configurados do servidor para os componentes informados."""
    placeholders = ", ".join(["%s"] * len(componentes))
    sql = f"""
        SELECT fk_componente, limite
        FROM configuracao
        WHERE fk_servidor = %s AND fk_componente IN ({placeholders})
    """
    cursor.execute(sql, (fk_maquina, *componentes))
    return {
        row[0]: float(row[1])
        for row in cursor.fetchall()
        if row[1] is not None
    }


def _amostrar_serie(pontos, max_pontos=60):
    """Reduz a quantidade de pontos para o gráfico mantendo o início e o fim do período."""
    total = len(pontos)
    if total <= max_pontos:
        return pontos
    passo = (total - 1) / (max_pontos - 1)
    return [pontos[round(i * passo)] for i in range(max_pontos)]


def coletar_dados_relatorio_ram(cursor, fk_maquina, max_pontos_grafico=60, limite_alertas=25):
    """Consulta o spot_bd para montar o resumo diário (00:00 até agora) do relatório PDF."""
    servidor = obter_dados_servidor(cursor, fk_maquina)
    agora = dt.datetime.now()
    inicio_dia = agora.replace(hour=0, minute=0, second=0, microsecond=0)

    placeholders = ", ".join(["%s"] * len(COMPONENTES_RELATORIO_RAM))

    sql_config = f"""
        SELECT c.id_componente, c.nome, c.unidade_medida, cfg.limite
        FROM componente c
        LEFT JOIN configuracao cfg
            ON cfg.fk_componente = c.id_componente
            AND cfg.fk_servidor = %s
        WHERE c.id_componente IN ({placeholders})
        ORDER BY c.id_componente
    """
    cursor.execute(sql_config, (fk_maquina, *COMPONENTES_RELATORIO_RAM))
    configs = {
        row[0]: {
            "id_componente": row[0],
            "nome": row[1],
            "unidade": row[2],
            "limite": float(row[3]) if row[3] is not None else None,
        }
        for row in cursor.fetchall()
    }

    for comp_id in COMPONENTES_RELATORIO_RAM:
        if comp_id not in configs:
            nome, unidade = COMPONENTES_RAM_META[comp_id]
            configs[comp_id] = {
                "id_componente": comp_id,
                "nome": nome,
                "unidade": unidade,
                "limite": None,
            }

    sql_leitura_dia = """
        SELECT valor, dia_hora
        FROM leitura
        WHERE fk_configServidor = %s
          AND fk_configComponente = %s
          AND dia_hora >= %s
        ORDER BY dia_hora ASC, id_leitura ASC
    """
    series_completas = {comp_id: [] for comp_id in COMPONENTES_RELATORIO_RAM}
    series_grafico = {comp_id: [] for comp_id in COMPONENTES_RELATORIO_RAM}

    for comp_id in COMPONENTES_RELATORIO_RAM:
        cursor.execute(sql_leitura_dia, (fk_maquina, comp_id, inicio_dia))
        pontos_comp = []
        for valor, dia_hora in cursor.fetchall():
            if isinstance(dia_hora, str):
                dia_hora = dt.datetime.strptime(dia_hora, "%Y-%m-%d %H:%M:%S")
            pontos_comp.append((dia_hora, float(valor)))

        series_completas[comp_id] = pontos_comp
        series_grafico[comp_id] = _amostrar_serie(pontos_comp, max_pontos=max_pontos_grafico)

    kpis = []
    pior_nivel = 0
    mapa_nivel = {"Normal": 0, "Sem dados": 0, "Atenção": 1, "Crítico": 2}

    for comp_id in COMPONENTES_RELATORIO_RAM:
        meta = configs[comp_id]
        pontos = series_completas[comp_id]
        valores = [v for _, v in pontos]

        if valores:
            atual = valores[-1]
            minimo = min(valores)
            medio = round(sum(valores) / len(valores), 2)
            maximo = max(valores)
            ultima_data = pontos[-1][0]
            if meta["limite"] is not None:
                status = classificar_estado(comp_id, atual, meta["limite"], meta["unidade"])
            else:
                status = "Normal"
        else:
            atual = minimo = medio = maximo = None
            ultima_data = None
            status = "Sem dados"

        pior_nivel = max(pior_nivel, mapa_nivel.get(status, 0))
        kpis.append({
            "id_componente": comp_id,
            "nome": meta["nome"],
            "unidade": meta["unidade"],
            "atual": atual,
            "minimo": minimo,
            "medio": medio,
            "maximo": maximo,
            "limite": meta["limite"],
            "status": status,
            "ultima_data": ultima_data,
        })

    sql_alertas = f"""
        SELECT a.id_alerta, a.grau_alerta, l.valor, l.dia_hora,
               c.id_componente, c.nome, c.unidade_medida, cfg.limite
        FROM alerta a
        JOIN leitura l ON l.id_leitura = a.fk_leitura
        JOIN componente c ON c.id_componente = l.fk_configComponente
        LEFT JOIN configuracao cfg
            ON cfg.fk_componente = l.fk_configComponente
            AND cfg.fk_servidor = l.fk_configServidor
        WHERE l.fk_configServidor = %s
          AND l.fk_configComponente IN ({placeholders})
          AND l.dia_hora >= %s
        ORDER BY l.dia_hora DESC, a.id_alerta DESC
        LIMIT %s
    """
    cursor.execute(sql_alertas, (fk_maquina, *COMPONENTES_RELATORIO_RAM, inicio_dia, limite_alertas))
    alertas = []
    for row in cursor.fetchall():
        data_alerta = row[3]
        if isinstance(data_alerta, str):
            data_alerta = dt.datetime.strptime(data_alerta, "%Y-%m-%d %H:%M:%S")
        alertas.append({
            "id_alerta": row[0],
            "grau_alerta": row[1],
            "valor": float(row[2]),
            "dia_hora": data_alerta,
            "id_componente": row[4],
            "componente": row[5],
            "unidade": row[6],
            "limite": float(row[7]) if row[7] is not None else None,
        })

    saude_geral = {0: "SAUDÁVEL", 1: "ATENÇÃO", 2: "CRÍTICO"}[pior_nivel]
    total_leituras_dia = max((len(pts) for pts in series_completas.values()), default=0)

    return {
        "gerado_em": agora,
        "inicio_periodo": inicio_dia,
        "total_leituras_dia": total_leituras_dia,
        "servidor": servidor,
        "saude_geral": saude_geral,
        "kpis": kpis,
        "configs": configs,
        "series": series_grafico,
        "alertas": alertas,
        "top_processos": obter_top_processos_ram(limite=5),
    }


def _hex_para_rgb(cor_hex):
    """Converte cor '#RRGGBB' para tupla RGB normalizada (0..1)."""
    cor = cor_hex.lstrip("#")
    return (
        int(cor[0:2], 16) / 255.0,
        int(cor[2:4], 16) / 255.0,
        int(cor[4:6], 16) / 255.0,
    )


def _escapar_pdf_bytes(texto):
    """Codifica texto em WinAnsi (cp1252) escapando parênteses e barras do PDF."""
    dados = str(texto).encode("cp1252", errors="replace")
    dados = dados.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
    return dados


def _largura_aprox_texto(texto, tamanho):
    """Estimativa conservadora da largura do texto em pontos para fonte Helvetica."""
    return len(str(texto)) * tamanho * 0.52


def _quebrar_texto(texto, largura_max, tamanho):
    """Quebra um texto em múltiplas linhas para caber na largura especificada."""
    palavras = str(texto).split()
    if not palavras:
        return [""]

    linhas = []
    atual = palavras[0]
    for palavra in palavras[1:]:
        candidato = f"{atual} {palavra}"
        if _largura_aprox_texto(candidato, tamanho) <= largura_max:
            atual = candidato
        else:
            linhas.append(atual)
            atual = palavra
    linhas.append(atual)
    return linhas


class _CanvasPDF:
    """Construtor PDF 1.4 em Python puro com gráficos vetoriais e sem dependências nativas."""

    LARGURA = 595.28
    ALTURA = 841.89
    MARGEM_ESQ = 38.0
    MARGEM_DIR = 38.0
    MARGEM_TOP = 32.0
    MARGEM_INF = 42.0

    def __init__(self, titulo="SPOT Relatório RAM"):
        self.titulo = titulo
        self.paginas = [[]]
        self.y = self.MARGEM_TOP

    @property
    def largura_util(self):
        return self.LARGURA - self.MARGEM_ESQ - self.MARGEM_DIR

    def _cmd(self, dados):
        if isinstance(dados, str):
            dados = dados.encode("ascii")
        self.paginas[-1].append(dados)

    def _y_pdf(self, y_topo):
        return self.ALTURA - y_topo

    def nova_pagina(self):
        self.paginas.append([])
        self.y = self.MARGEM_TOP

    def garantir_espaco(self, altura_necessaria):
        if self.y + altura_necessaria > (self.ALTURA - self.MARGEM_INF):
            self.nova_pagina()
            return True
        return False

    def retangulo(self, x, y_topo, w, h, cor_preench=None, cor_borda=None, espessura=0.6):
        y_inf = self._y_pdf(y_topo + h)
        if cor_preench and cor_borda:
            r, g, b = _hex_para_rgb(cor_preench)
            rb, gb, bb = _hex_para_rgb(cor_borda)
            self._cmd(
                f"{r:.3f} {g:.3f} {b:.3f} rg {rb:.3f} {gb:.3f} {bb:.3f} RG "
                f"{espessura:.2f} w {x:.2f} {y_inf:.2f} {w:.2f} {h:.2f} re B"
            )
        elif cor_preench:
            r, g, b = _hex_para_rgb(cor_preench)
            self._cmd(f"{r:.3f} {g:.3f} {b:.3f} rg {x:.2f} {y_inf:.2f} {w:.2f} {h:.2f} re f")
        elif cor_borda:
            rb, gb, bb = _hex_para_rgb(cor_borda)
            self._cmd(
                f"{rb:.3f} {gb:.3f} {bb:.3f} RG {espessura:.2f} w "
                f"{x:.2f} {y_inf:.2f} {w:.2f} {h:.2f} re S"
            )

    def linha(self, x1, y1, x2, y2, cor="#CBD5E1", espessura=0.6, tracejado=False):
        r, g, b = _hex_para_rgb(cor)
        padrao = "[4 3] 0 d" if tracejado else "[] 0 d"
        self._cmd(
            f"q {r:.3f} {g:.3f} {b:.3f} RG {espessura:.2f} w {padrao} "
            f"{x1:.2f} {self._y_pdf(y1):.2f} m {x2:.2f} {self._y_pdf(y2):.2f} l S Q"
        )

    def polilinha(self, pontos, cor="#2563EB", espessura=1.5, tracejado=False):
        if len(pontos) < 2:
            return
        r, g, b = _hex_para_rgb(cor)
        padrao = "[4 2] 0 d" if tracejado else "[] 0 d"
        cmds = [f"q {r:.3f} {g:.3f} {b:.3f} RG {espessura:.2f} w {padrao}"]
        x0, y0 = pontos[0]
        cmds.append(f"{x0:.2f} {self._y_pdf(y0):.2f} m")
        for px, py in pontos[1:]:
            cmds.append(f"{px:.2f} {self._y_pdf(py):.2f} l")
        cmds.append("S Q")
        self._cmd(" ".join(cmds))

    def texto(self, x, y_topo, conteudo, tamanho=9.0, negrito=False, cor="#0F172A", alinhamento="left"):
        fonte = "/F2" if negrito else "/F1"
        r, g, b = _hex_para_rgb(cor)
        x_final = x
        if alinhamento == "center":
            x_final = x - (_largura_aprox_texto(conteudo, tamanho) / 2.0)
        elif alinhamento == "right":
            x_final = x - _largura_aprox_texto(conteudo, tamanho)

        dados = _escapar_pdf_bytes(conteudo)
        y_pdf = self._y_pdf(y_topo)
        self._cmd(
            b"BT "
            + f"{fonte} {tamanho:.2f} Tf {r:.3f} {g:.3f} {b:.3f} rg "
            f"1 0 0 1 {x_final:.2f} {y_pdf:.2f} Tm (".encode("ascii")
            + dados
            + b") Tj ET"
        )

    def paragrafo(self, texto, tamanho=8.8, negrito=False, cor="#1E293B", recuo=0.0, espacamento=12.0):
        linhas = _quebrar_texto(texto, self.largura_util - recuo, tamanho)
        for linha_txt in linhas:
            self.garantir_espaco(espacamento + 4)
            self.texto(
                self.MARGEM_ESQ + recuo,
                self.y + tamanho,
                linha_txt,
                tamanho=tamanho,
                negrito=negrito,
                cor=cor,
            )
            self.y += espacamento

    def titulo_secao(self, texto):
        self.garantir_espaco(28)
        self.y += 6
        self.texto(self.MARGEM_ESQ, self.y + 11, texto, tamanho=11.0, negrito=True, cor="#0F172A")
        self.y += 15
        self.linha(self.MARGEM_ESQ, self.y, self.LARGURA - self.MARGEM_DIR, self.y, cor="#CBD5E1", espessura=0.8)
        self.y += 8

    def tabela(self, cabecalhos, linhas, larguras_colunas, alinhamentos=None, cores_celulas=None):
        altura_linha = 17.0
        alinhamentos = alinhamentos or ["left"] * len(cabecalhos)

        def _desenhar_cabecalho():
            self.garantir_espaco(altura_linha * 2)
            x_cur = self.MARGEM_ESQ
            self.retangulo(x_cur, self.y, sum(larguras_colunas), altura_linha, cor_preench="#1E293B")
            for idx, col in enumerate(cabecalhos):
                w = larguras_colunas[idx]
                al = alinhamentos[idx]
                tx = x_cur + 5 if al == "left" else (x_cur + w / 2.0 if al == "center" else x_cur + w - 5)
                self.texto(tx, self.y + 11.5, col, tamanho=7.8, negrito=True, cor="#FFFFFF", alinhamento=al)
                x_cur += w
            self.y += altura_linha

        _desenhar_cabecalho()

        for row_idx, linha_dados in enumerate(linhas):
            if self.garantir_espaco(altura_linha + 4):
                _desenhar_cabecalho()

            x_cur = self.MARGEM_ESQ
            fundo = "#FFFFFF" if row_idx % 2 == 0 else "#F8FAFC"
            self.retangulo(
                x_cur,
                self.y,
                sum(larguras_colunas),
                altura_linha,
                cor_preench=fundo,
                cor_borda="#CBD5E1",
                espessura=0.4,
            )
            for col_idx, valor in enumerate(linha_dados):
                w = larguras_colunas[col_idx]
                if col_idx > 0:
                    self.linha(x_cur, self.y, x_cur, self.y + altura_linha, cor="#CBD5E1", espessura=0.4)
                cor_txt, neg_txt = "#0F172A", False
                if cores_celulas and (row_idx, col_idx) in cores_celulas:
                    cor_txt, neg_txt = cores_celulas[(row_idx, col_idx)]
                al = alinhamentos[col_idx]
                tx = x_cur + 5 if al == "left" else (x_cur + w / 2.0 if al == "center" else x_cur + w - 5)
                self.texto(tx, self.y + 11.5, str(valor), tamanho=7.6, negrito=neg_txt, cor=cor_txt, alinhamento=al)
                x_cur += w
            self.y += altura_linha

        self.y += 6

    def salvar(self, caminho_pdf, rodape_esquerda):
        total_paginas = len(self.paginas)
        for idx in range(total_paginas):
            pagina_atual = idx + 1
            y_rodape = self.ALTURA - 22
            rodape_cmds = []
            r, g, b = _hex_para_rgb("#64748B")
            rodape_cmds.append(
                f"q {r:.3f} {g:.3f} {b:.3f} RG 0.5 w "
                f"{self.MARGEM_ESQ:.2f} {self.ALTURA - (y_rodape - 10):.2f} m "
                f"{self.LARGURA - self.MARGEM_DIR:.2f} {self.ALTURA - (y_rodape - 10):.2f} l S Q".encode("ascii")
            )
            rodape_cmds.append(
                b"BT /F1 7.5 Tf "
                + f"{r:.3f} {g:.3f} {b:.3f} rg 1 0 0 1 {self.MARGEM_ESQ:.2f} {self.ALTURA - y_rodape:.2f} Tm (".encode("ascii")
                + _escapar_pdf_bytes(rodape_esquerda)
                + b") Tj ET"
            )
            txt_pag = f"Página {pagina_atual} de {total_paginas}"
            x_pag = self.LARGURA - self.MARGEM_DIR - _largura_aprox_texto(txt_pag, 7.5)
            rodape_cmds.append(
                b"BT /F1 7.5 Tf "
                + f"{r:.3f} {g:.3f} {b:.3f} rg 1 0 0 1 {x_pag:.2f} {self.ALTURA - y_rodape:.2f} Tm (".encode("ascii")
                + _escapar_pdf_bytes(txt_pag)
                + b") Tj ET"
            )
            self.paginas[idx].extend(rodape_cmds)

        objetos = []

        def _adicionar_obj(conteudo_bytes):
            objetos.append(conteudo_bytes)
            return len(objetos)

        # 1: Catalog, 2: Pages (reservamos IDs 1 e 2)
        _adicionar_obj(b"")
        _adicionar_obj(b"")

        # 3: Fonte Helvetica, 4: Fonte Helvetica-Bold
        id_f1 = _adicionar_obj(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
        )
        id_f2 = _adicionar_obj(
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>"
        )

        ids_paginas = []
        for pagina_cmds in self.paginas:
            stream_bruto = b"\n".join(pagina_cmds)
            stream_comprimido = zlib.compress(stream_bruto)
            id_conteudo = _adicionar_obj(
                f"<< /Length {len(stream_comprimido)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
                + stream_comprimido
                + b"\nendstream"
            )
            id_pagina = _adicionar_obj(
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {self.LARGURA:.2f} {self.ALTURA:.2f}] "
                f"/Resources << /Font << /F1 {id_f1} 0 R /F2 {id_f2} 0 R >> >> "
                f"/Contents {id_conteudo} 0 R >>".encode("ascii")
            )
            ids_paginas.append(id_pagina)

        kids_str = " ".join(f"{pid} 0 R" for pid in ids_paginas)
        objetos[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
        objetos[1] = f"<< /Type /Pages /Kids [ {kids_str} ] /Count {len(ids_paginas)} >>".encode("ascii")

        saida = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = [0]
        for idx, obj_bytes in enumerate(objetos, start=1):
            offsets.append(len(saida))
            saida.extend(f"{idx} 0 obj\n".encode("ascii"))
            saida.extend(obj_bytes)
            saida.extend(b"\nendobj\n")

        xref_pos = len(saida)
        saida.extend(f"xref\n0 {len(objetos) + 1}\n".encode("ascii"))
        saida.extend(b"0000000000 65535 f \n")
        for off in offsets[1:]:
            saida.extend(f"{off:010d} 00000 n \n".encode("ascii"))

        saida.extend(
            f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
        )

        Path(caminho_pdf).write_bytes(bytes(saida))


def _mapear_pontos_serie(pontos, x0, y0, w, h, t_min, t_max, v_min, v_max):
    """Mapeia pares (datetime, float) para coordenadas PDF top-down no gráfico."""
    coordenadas = []
    span_t = (t_max - t_min).total_seconds() if t_max and t_min else 0.0
    span_v = (v_max - v_min) if (v_max > v_min) else 1.0
    n = len(pontos)

    for idx, (data_pt, val_pt) in enumerate(pontos):
        if span_t > 0:
            frac_x = (data_pt - t_min).total_seconds() / span_t
        elif n > 1:
            frac_x = idx / (n - 1)
        else:
            frac_x = 0.5
        frac_y = (val_pt - v_min) / span_v
        px = x0 + frac_x * w
        py = y0 + h - (frac_y * h)
        coordenadas.append((px, py))
    return coordenadas


def _desenhar_marcadores(canvas, coords, cor, tamanho=3.2):
    """Desenha pequenos marcadores quadrados para destacar leituras pontuais."""
    metade = tamanho / 2.0
    for px, py in coords:
        canvas.retangulo(px - metade, py - metade, tamanho, tamanho, cor_preench=cor)


def _desenhar_grafico_ram_gb(canvas, series, configs):
    """Desenha gráfico vetorial de Memória RAM (GB) — Usada, Disponível e Cache."""
    altura_box = 152.0
    canvas.garantir_espaco(altura_box + 8)

    x_box = canvas.MARGEM_ESQ
    y_box = canvas.y
    w_box = canvas.largura_util
    canvas.retangulo(x_box, y_box, w_box, altura_box, cor_preench="#F8FAFC", cor_borda="#CBD5E1", espessura=0.6)
    canvas.texto(x_box + 10, y_box + 15, "Memória RAM (GB) — Usada, Disponível e Cache", tamanho=9.2, negrito=True, cor="#0F172A")

    plot_x = x_box + 42
    plot_y = y_box + 34
    plot_w = w_box - 58
    plot_h = altura_box - 62

    canvas.retangulo(plot_x, plot_y, plot_w, plot_h, cor_preench="#FFFFFF", cor_borda="#94A3B8", espessura=0.5)

    meta_series = [
        (7, "#2563EB", "Usada (GB)"),
        (8, "#16A34A", "Disponível (GB)"),
        (9, "#F59E0B", "Cache/Buffers (GB)"),
    ]

    todas_datas = []
    todos_valores = []
    for comp_id, _, _ in meta_series:
        for d, v in series.get(comp_id, []):
            todas_datas.append(d)
            todos_valores.append(v)

    limite_disp = configs.get(8, {}).get("limite")
    if limite_disp is not None and todos_valores:
        todos_valores.append(limite_disp)

    # Legenda no topo do gráfico
    lx = x_box + 12
    ly = y_box + 26
    for _, cor, rotulo in meta_series:
        canvas.linha(lx, ly - 2.5, lx + 12, ly - 2.5, cor=cor, espessura=2.0)
        canvas.texto(lx + 15, ly, rotulo, tamanho=7.2, cor="#334155")
        lx += 95
    if limite_disp is not None:
        canvas.linha(lx, ly - 2.5, lx + 12, ly - 2.5, cor="#DC2626", espessura=1.2, tracejado=True)
        canvas.texto(lx + 15, ly, f"Limite Mín. Disp. ({limite_disp:.2f} GB)", tamanho=7.2, cor="#DC2626")

    if not todos_valores:
        canvas.texto(
            plot_x + plot_w / 2.0,
            plot_y + plot_h / 2.0,
            "Sem leituras suficientes no banco para este período",
            tamanho=8.5,
            cor="#64748B",
            alinhamento="center",
        )
        canvas.y += altura_box + 8
        return

    v_min = 0.0
    v_max = max(max(todos_valores) * 1.12, 1.0)
    t_min, t_max = min(todas_datas), max(todas_datas)

    # Linhas de grade e rótulos Y
    for passo in range(5):
        frac = passo / 4.0
        yg = plot_y + plot_h - frac * plot_h
        val_g = v_min + frac * (v_max - v_min)
        if 0 < passo < 4:
            canvas.linha(plot_x, yg, plot_x + plot_w, yg, cor="#E2E8F0", espessura=0.4)
        canvas.texto(plot_x - 4, yg + 2.5, f"{val_g:.1f}", tamanho=6.8, cor="#475569", alinhamento="right")

    if limite_disp is not None:
        y_lim = plot_y + plot_h - ((limite_disp - v_min) / (v_max - v_min)) * plot_h
        canvas.linha(plot_x, y_lim, plot_x + plot_w, y_lim, cor="#DC2626", espessura=1.0, tracejado=True)

    for comp_id, cor, _ in meta_series:
        pts = series.get(comp_id, [])
        if pts:
            coords = _mapear_pontos_serie(pts, plot_x, plot_y, plot_w, plot_h, t_min, t_max, v_min, v_max)
            canvas.polilinha(coords, cor=cor, espessura=1.5)
            _desenhar_marcadores(canvas, coords, cor=cor, tamanho=3.0)

    # Rótulos X (início, meio, fim)
    if t_max > t_min:
        canvas.texto(plot_x, plot_y + plot_h + 11, t_min.strftime("%H:%M:%S"), tamanho=6.8, cor="#475569", alinhamento="left")
        t_mid = t_min + (t_max - t_min) / 2
        canvas.texto(plot_x + plot_w / 2.0, plot_y + plot_h + 11, t_mid.strftime("%H:%M:%S"), tamanho=6.8, cor="#475569", alinhamento="center")
        canvas.texto(plot_x + plot_w, plot_y + plot_h + 11, t_max.strftime("%H:%M:%S"), tamanho=6.8, cor="#475569", alinhamento="right")
    else:
        canvas.texto(plot_x + plot_w / 2.0, plot_y + plot_h + 11, t_min.strftime("%H:%M:%S"), tamanho=6.8, cor="#475569", alinhamento="center")

    canvas.y += altura_box + 8


def _desenhar_grafico_swap_processo(canvas, series):
    """Desenha gráfico vetorial de Swap (%) × Maior Processo RAM (MB) com duplo eixo Y."""
    altura_box = 152.0
    canvas.garantir_espaco(altura_box + 8)

    x_box = canvas.MARGEM_ESQ
    y_box = canvas.y
    w_box = canvas.largura_util
    canvas.retangulo(x_box, y_box, w_box, altura_box, cor_preench="#F8FAFC", cor_borda="#CBD5E1", espessura=0.6)
    canvas.texto(x_box + 10, y_box + 15, "Swap (%) × Maior Processo RAM (MB)", tamanho=9.2, negrito=True, cor="#0F172A")

    plot_x = x_box + 42
    plot_y = y_box + 34
    plot_w = w_box - 92
    plot_h = altura_box - 62

    canvas.retangulo(plot_x, plot_y, plot_w, plot_h, cor_preench="#FFFFFF", cor_borda="#94A3B8", espessura=0.5)

    pts_swap = series.get(10, [])
    pts_proc = series.get(12, [])

    canvas.linha(x_box + 12, y_box + 23.5, x_box + 24, y_box + 23.5, cor="#7C3AED", espessura=2.0)
    canvas.texto(x_box + 27, y_box + 26, "Swap Uso (%) — Eixo Esq.", tamanho=7.2, cor="#7C3AED")
    canvas.linha(x_box + 150, y_box + 23.5, x_box + 162, y_box + 23.5, cor="#EA580C", espessura=1.8, tracejado=True)
    canvas.texto(x_box + 165, y_box + 26, "Maior Processo (MB) — Eixo Dir.", tamanho=7.2, cor="#EA580C")

    if not pts_swap and not pts_proc:
        canvas.texto(
            plot_x + plot_w / 2.0,
            plot_y + plot_h / 2.0,
            "Sem leituras de Swap / Maior Processo no período",
            tamanho=8.5,
            cor="#64748B",
            alinhamento="center",
        )
        canvas.y += altura_box + 8
        return

    todas_datas = [d for d, _ in pts_swap] + [d for d, _ in pts_proc]
    t_min, t_max = min(todas_datas), max(todas_datas)

    max_swap = max([v for _, v in pts_swap], default=0.0)
    swap_max_escala = max(25.0, max_swap * 1.15)
    max_proc = max([v for _, v in pts_proc], default=0.0)
    proc_max_escala = max(100.0, max_proc * 1.15)

    for passo in range(5):
        frac = passo / 4.0
        yg = plot_y + plot_h - frac * plot_h
        if 0 < passo < 4:
            canvas.linha(plot_x, yg, plot_x + plot_w, yg, cor="#E2E8F0", espessura=0.4)
        canvas.texto(plot_x - 4, yg + 2.5, f"{frac * swap_max_escala:.0f}%", tamanho=6.8, cor="#7C3AED", alinhamento="right")
        canvas.texto(plot_x + plot_w + 4, yg + 2.5, f"{frac * proc_max_escala:.0f}", tamanho=6.8, cor="#EA580C", alinhamento="left")

    if pts_swap:
        c_swap = _mapear_pontos_serie(pts_swap, plot_x, plot_y, plot_w, plot_h, t_min, t_max, 0.0, swap_max_escala)
        canvas.polilinha(c_swap, cor="#7C3AED", espessura=1.6)
        _desenhar_marcadores(canvas, c_swap, cor="#7C3AED", tamanho=3.0)

    if pts_proc:
        c_proc = _mapear_pontos_serie(pts_proc, plot_x, plot_y, plot_w, plot_h, t_min, t_max, 0.0, proc_max_escala)
        canvas.polilinha(c_proc, cor="#EA580C", espessura=1.5, tracejado=True)
        _desenhar_marcadores(canvas, c_proc, cor="#EA580C", tamanho=3.0)

    if t_max > t_min:
        canvas.texto(plot_x, plot_y + plot_h + 11, t_min.strftime("%H:%M:%S"), tamanho=6.8, cor="#475569", alinhamento="left")
        t_mid = t_min + (t_max - t_min) / 2
        canvas.texto(plot_x + plot_w / 2.0, plot_y + plot_h + 11, t_mid.strftime("%H:%M:%S"), tamanho=6.8, cor="#475569", alinhamento="center")
        canvas.texto(plot_x + plot_w, plot_y + plot_h + 11, t_max.strftime("%H:%M:%S"), tamanho=6.8, cor="#475569", alinhamento="right")
    else:
        canvas.texto(plot_x + plot_w / 2.0, plot_y + plot_h + 11, t_min.strftime("%H:%M:%S"), tamanho=6.8, cor="#475569", alinhamento="center")

    canvas.y += altura_box + 8


def _montar_diagnostico_ram(dados_relatorio):
    """Gera recomendações objetivas baseadas nos KPIs e alertas de RAM."""
    kpis_por_id = {item["id_componente"]: item for item in dados_relatorio["kpis"]}
    observacoes = []

    kpi_disp = kpis_por_id.get(8)
    if kpi_disp and kpi_disp["atual"] is not None:
        if kpi_disp["limite"] is not None:
            observacoes.append(
                f"- Disponibilidade Real (Comp. 8): {kpi_disp['atual']:.2f} GB livres "
                f"(limite mínimo: {kpi_disp['limite']:.2f} GB | status: {kpi_disp['status']})."
            )
        else:
            observacoes.append(
                f"- Disponibilidade Real (Comp. 8): {kpi_disp['atual']:.2f} GB livres."
            )

    kpi_swap = kpis_por_id.get(10)
    kpi_swap_gb = kpis_por_id.get(11)
    if kpi_swap and kpi_swap["atual"] is not None:
        swap_gb_txt = (
            f" ({kpi_swap_gb['atual']:.2f} GB)"
            if kpi_swap_gb and kpi_swap_gb["atual"] is not None
            else ""
        )
        observacoes.append(
            f"- Uso de Swap: {kpi_swap['atual']:.2f}%{swap_gb_txt} - status {kpi_swap['status']}."
        )

    kpi_proc = kpis_por_id.get(12)
    if kpi_proc and kpi_proc["atual"] is not None:
        observacoes.append(
            f"- Maior Ofensor de Memória (Comp. 12): pico registrado de {kpi_proc['maximo']:.2f} MB "
            f"(última leitura: {kpi_proc['atual']:.2f} MB)."
        )

    top_processos = dados_relatorio.get("top_processos") or []
    if top_processos:
        lista_top = ", ".join(
            f"{proc['nome']} ({proc['rss_mb']:.1f} MB)" for proc in top_processos[:3]
        )
        observacoes.append(f"- Top processos no momento da geração: {lista_top}.")

    qtd_alertas = len(dados_relatorio.get("alertas") or [])
    if qtd_alertas > 0:
        observacoes.append(
            f"- Alertas no dia: {qtd_alertas} ocorrência(s) listada(s) no histórico abaixo."
        )
    else:
        observacoes.append("- Alertas no dia: nenhum alerta de RAM registrado no período consultado.")

    return observacoes


def _sanitizar_nome_arquivo(texto):
    """Remove caracteres inválidos para nome de arquivo local."""
    limpo = re.sub(r"[^A-Za-z0-9_-]+", "_", texto or "servidor")
    return limpo.strip("_") or "servidor"


def gerar_relatorio_pdf_ram(dados_relatorio, diretorio_saida=None):
    """Gera o relatório PDF profissional de Memória RAM e salva em diretório local."""
    pasta_destino = Path(
        diretorio_saida or os.getenv("SPOT_RELATORIO_DIR", "relatorios")
    )
    pasta_destino.mkdir(parents=True, exist_ok=True)

    servidor = dados_relatorio["servidor"]
    gerado_em = dados_relatorio["gerado_em"]
    hostname_limpo = _sanitizar_nome_arquivo(servidor["hostname"])
    nome_arquivo = f"relatorio_ram_{hostname_limpo}_{gerado_em.strftime('%Y%m%d_%H%M%S')}.pdf"
    caminho_pdf = pasta_destino / nome_arquivo

    cor_saude = {
        "SAUDÁVEL": "#16A34A",
        "ATENÇÃO": "#D97706",
        "CRÍTICO": "#DC2626",
    }.get(dados_relatorio["saude_geral"], "#334155")

    pdf = _CanvasPDF(titulo=f"SPOT - Relatório de Memória RAM ({servidor['hostname']})")

    # Cabeçalho institucional
    h_header = 56.0
    w_badge = 104.0
    w_info = pdf.largura_util - w_badge
    pdf.retangulo(pdf.MARGEM_ESQ, pdf.y, w_info, h_header, cor_preench="#0F172A")
    pdf.retangulo(pdf.MARGEM_ESQ + w_info, pdf.y, w_badge, h_header, cor_preench=cor_saude)

    pdf.texto(
        pdf.MARGEM_ESQ + 12,
        pdf.y + 19,
        "SPOT — Relatório de Monitoramento de Memória RAM",
        tamanho=13.0,
        negrito=True,
        cor="#FFFFFF",
    )
    pdf.texto(
        pdf.MARGEM_ESQ + 12,
        pdf.y + 34,
        f"Servidor: {servidor['hostname']} (ID {servidor['id_servidor']}) | SO: {servidor['sistema_operacional']} | Local: {servidor['localizacao']}",
        tamanho=8.2,
        cor="#CBD5E1",
    )
    pdf.texto(
        pdf.MARGEM_ESQ + 12,
        pdf.y + 47,
        (
            f"Resumo do dia: {dados_relatorio['inicio_periodo'].strftime('%d/%m/%Y %H:%M')} "
            f"até {gerado_em.strftime('%H:%M:%S')} ({dados_relatorio['total_leituras_dia']} leituras)"
        ),
        tamanho=8.2,
        cor="#CBD5E1",
    )

    cx_badge = pdf.MARGEM_ESQ + w_info + w_badge / 2.0
    pdf.texto(cx_badge, pdf.y + 23, "SAÚDE GERAL", tamanho=7.8, negrito=True, cor="#E2E8F0", alinhamento="center")
    pdf.texto(cx_badge, pdf.y + 39, dados_relatorio["saude_geral"], tamanho=10.5, negrito=True, cor="#FFFFFF", alinhamento="center")
    pdf.y += h_header + 10

    # Seção 1: Tabela Resumo de KPIs
    pdf.titulo_secao("1. Resumo de KPIs e Saúde da Memória RAM (Dia Atual)")

    def _fmt(val, unidade):
        return f"{val:.2f} {unidade}" if val is not None else "--"

    linhas_kpi = []
    cores_kpi = {}
    for idx, item in enumerate(dados_relatorio["kpis"]):
        regra_txt = " (mín.)" if item["id_componente"] == 8 and item["limite"] is not None else ""
        limite_txt = f"{item['limite']:.2f} {item['unidade']}{regra_txt}" if item["limite"] is not None else "--"
        linhas_kpi.append([
            str(item["id_componente"]),
            item["nome"],
            _fmt(item["atual"], item["unidade"]),
            _fmt(item["minimo"], item["unidade"]),
            _fmt(item["medio"], item["unidade"]),
            _fmt(item["maximo"], item["unidade"]),
            limite_txt,
            item["status"],
        ])
        if item["status"] == "Crítico":
            cores_kpi[(idx, 7)] = ("#DC2626", True)
        elif item["status"] == "Atenção":
            cores_kpi[(idx, 7)] = ("#D97706", True)
        elif item["status"] == "Normal":
            cores_kpi[(idx, 7)] = ("#16A34A", False)

    pdf.tabela(
        cabecalhos=["ID", "Componente", "Atual", "Mín.", "Méd.", "Máx.", "Limite", "Status"],
        linhas=linhas_kpi,
        larguras_colunas=[26, 130, 62, 56, 56, 56, 78, 55.28],
        alinhamentos=["center", "left", "center", "center", "center", "center", "center", "center"],
        cores_celulas=cores_kpi,
    )

    # Seção 2: Diagnóstico Técnico
    pdf.titulo_secao("2. Diagnóstico Técnico")
    for linha_diag in _montar_diagnostico_ram(dados_relatorio):
        pdf.paragrafo(linha_diag, tamanho=8.5, cor="#1E293B", recuo=4.0, espacamento=12.0)

    # Seção 3: Gráficos Históricos
    pdf.titulo_secao("3. Comportamento no Dia (Série Histórica)")
    _desenhar_grafico_ram_gb(pdf, dados_relatorio["series"], dados_relatorio["configs"])
    _desenhar_grafico_swap_processo(pdf, dados_relatorio["series"])

    # Seção 4: Alertas de RAM
    pdf.titulo_secao("4. Alertas de RAM Registrados Hoje")
    alertas = dados_relatorio.get("alertas") or []
    if alertas:
        linhas_alerta = []
        cores_alerta = {}
        for idx, al in enumerate(alertas):
            data_txt = al["dia_hora"].strftime("%d/%m/%Y %H:%M:%S") if al["dia_hora"] else "--"
            limite_txt = f"{al['limite']:.2f} {al['unidade']}" if al["limite"] is not None else "--"
            linhas_alerta.append([
                data_txt,
                al["componente"],
                f"{al['valor']:.2f} {al['unidade']}",
                limite_txt,
                al["grau_alerta"],
            ])
            cor_grau = "#DC2626" if al["grau_alerta"] == "Crítico" else "#D97706"
            cores_alerta[(idx, 4)] = (cor_grau, True)

        pdf.tabela(
            cabecalhos=["Data / Hora", "Componente", "Valor Lido", "Limite", "Grau"],
            linhas=linhas_alerta,
            larguras_colunas=[112, 162, 90, 90, 65.28],
            alinhamentos=["left", "left", "center", "center", "center"],
            cores_celulas=cores_alerta,
        )
    else:
        pdf.paragrafo(
            "Nenhum alerta de RAM registrado até o momento no dia de hoje para este servidor.",
            tamanho=8.5,
            cor="#475569",
        )

    pdf.salvar(
        caminho_pdf,
        rodape_esquerda=f"SPOT | Monitoramento de Infraestrutura - {servidor['hostname']}",
    )
    return caminho_pdf


def gerar_e_enviar_relatorio_ram(
    cursor, fk_maquina, diretorio_saida=None, enviar_por_email=True
):
    """Consulta o spot_bd, gera o PDF localmente (fallback garantido) e envia por e-mail."""
    dados = coletar_dados_relatorio_ram(cursor, fk_maquina)
    caminho_pdf = gerar_relatorio_pdf_ram(dados, diretorio_saida=diretorio_saida)
    print(f"Relatório PDF salvo localmente em: {caminho_pdf.resolve()}")

    enviado = False
    if enviar_por_email:
        servidor = dados["servidor"]
        destinatarios = buscar_emails_empresa(cursor, servidor["fk_empresa"])
        assunto = (
            f"SPOT | Relatório Diário de Memória RAM - {servidor['hostname']} "
            f"[{dados['saude_geral']}]"
        )
        resumo_kpis = "\n".join(
            f"- {k['nome']}: {k['atual']:.2f} {k['unidade']} ({k['status']})"
            if k["atual"] is not None
            else f"- {k['nome']}: Sem dados"
            for k in dados["kpis"]
        )
        mensagem = f"""Olá!

Segue em anexo o relatório consolidado do dia de monitoramento de Memória RAM do servidor {servidor['hostname']}.

Saúde geral: {dados['saude_geral']}
Período analisado: {dados['inicio_periodo'].strftime('%d/%m/%Y %H:%M')} até {dados['gerado_em'].strftime('%d/%m/%Y %H:%M:%S')} ({dados['total_leituras_dia']} leituras)
Alertas registrados hoje: {len(dados['alertas'])}

Resumo dos indicadores:
{resumo_kpis}

Cópia de segurança salva em: {caminho_pdf}

Esta é uma mensagem automática do sistema SPOT.
"""
        enviado = enviar_email(destinatarios, assunto, mensagem, anexos=[caminho_pdf])
        if not enviado:
            print(f"FALLBACK: Relatório mantido localmente em {caminho_pdf.resolve()}")

    return caminho_pdf, enviado


def insert_leitura(
    conexao,
    cursor,
    fk_maquina,
    hostname_servidor,
    fk_empresa,
    intervalo_seg=5,
    incluir_ram_pct=False,
    intervalo_relatorio_seg=0,
    diretorio_relatorio=None,
    enviar_email_relatorio=True,
    relatorio_ao_sair=False,
    max_ciclos=None,
):
    """Executa o loop de captura contínua de memória RAM, grava leituras e avalia alertas."""
    print("Iniciando monitoramento detalhado de memória RAM...")

    estados_componentes = {}
    ultimo_relatorio_ts = time.monotonic()
    ciclos = 0
    componentes_ativos = (
        COMPONENTES_RELATORIO_RAM if incluir_ram_pct else COMPONENTES_CAPTURA_NICOLAS
    )

    try:
        while True:
            cursor = garantir_conexao_ativa(conexao, cursor)
            agora = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            leituras, resumo = coletar_metricas_ram(incluir_ram_pct=incluir_ram_pct)

            dados_para_verificacao = []
            sql_leitura = """
                INSERT INTO leitura (valor, dia_hora, fk_configComponente, fk_configServidor)
                VALUES (%s, %s, %s, %s)
            """
            for valor, fk_componente, nome, unidade in leituras:
                cursor.execute(sql_leitura, (valor, agora, fk_componente, fk_maquina))
                dados_para_verificacao.append({
                    "fk_componente": fk_componente,
                    "nome": nome,
                    "valor": valor,
                    "unidade": unidade,
                    "id_leitura": cursor.lastrowid,
                })
            conexao.commit()

            print(
                f"[{agora}] Leitura inserida -> Usada:{resumo['ram_usada_gb']}GB | "
                f"Disp:{resumo['ram_disp_gb']}GB | Cache:{resumo['ram_cache_gb']}GB | "
                f"Swap:{resumo['swap_pct']}% ({resumo['swap_usado_gb']}GB) | "
                f"TopProc:{resumo['maior_proc_mb']}MB [{resumo['maior_proc_desc']}]"
            )

            limites = buscar_limites_servidor(cursor, fk_maquina, componentes_ativos)

            for item in dados_para_verificacao:
                fk_componente = item["fk_componente"]
                nome = item["nome"]
                valor = item["valor"]
                unidade = item["unidade"]
                id_leitura_atual = item["id_leitura"]

                if fk_componente not in limites:
                    raise ValueError(
                        f"Erro crítico: O componente {fk_componente} não possui limite configurado!"
                    )

                limite_configurado = limites[fk_componente]
                estado_atual = classificar_estado(
                    fk_componente, valor, limite_configurado, unidade
                )
                estado_anterior = estados_componentes.get(fk_componente, "Normal")

                if estado_atual != estado_anterior:
                    if estado_atual != "Normal":
                        sql_alerta = (
                            "INSERT INTO alerta (grau_alerta, fk_leitura) VALUES (%s, %s)"
                        )
                        cursor.execute(sql_alerta, (estado_atual, id_leitura_atual))
                        conexao.commit()

                    notificar_mudanca_estado(
                        cursor,
                        fk_empresa,
                        hostname_servidor,
                        nome,
                        valor,
                        limite_configurado,
                        unidade,
                        estado_atual,
                        estado_anterior,
                        agora,
                    )
                    estados_componentes[fk_componente] = estado_atual

                if estado_atual == "Crítico":
                    print(
                        f"ALERTA CRÍTICO! {nome} atingiu {valor} {unidade} "
                        f"(Limite: {limite_configurado} {unidade})"
                    )
                elif estado_atual == "Atenção":
                    print(
                        f"ATENÇÃO! {nome} está em {valor} {unidade} "
                        f"(Próximo do limite de {limite_configurado} {unidade})"
                    )
                else:
                    print(f"{nome}: {valor} {unidade} (Normal)")

            if (
                intervalo_relatorio_seg
                and intervalo_relatorio_seg > 0
                and (time.monotonic() - ultimo_relatorio_ts) >= intervalo_relatorio_seg
            ):
                gerar_e_enviar_relatorio_ram(
                    cursor,
                    fk_maquina,
                    diretorio_saida=diretorio_relatorio,
                    enviar_por_email=enviar_email_relatorio,
                )
                ultimo_relatorio_ts = time.monotonic()

            ciclos += 1
            if max_ciclos is not None and ciclos >= max_ciclos:
                break

            time.sleep(intervalo_seg)

    except KeyboardInterrupt:
        print("\nLeitura encerrada pelo usuário")
        if relatorio_ao_sair:
            cursor = garantir_conexao_ativa(conexao, cursor)
            gerar_e_enviar_relatorio_ram(
                cursor,
                fk_maquina,
                diretorio_saida=diretorio_relatorio,
                enviar_por_email=enviar_email_relatorio,
            )


def construir_parser_cli():
    """Configura argumentos de linha de comando mantendo compatibilidade com UUID posicional."""
    parser = argparse.ArgumentParser(
        description="SPOT — Captura de métricas de Memória RAM e geração de relatório PDF."
    )
    parser.add_argument(
        "uuid_posicional",
        nargs="?",
        help="UUID da máquina (opcional; substitui o machine-id local).",
    )
    parser.add_argument(
        "--uuid",
        dest="uuid_flag",
        help="UUID da máquina (alternativa explícita ao argumento posicional).",
    )
    parser.add_argument(
        "--relatorio",
        action="store_true",
        help="Gera e envia imediatamente o relatório PDF com o resumo do dia do spot_bd e encerra.",
    )
    parser.add_argument(
        "--sem-email",
        action="store_true",
        help="Salva o relatório PDF apenas localmente (não tenta enviar por e-mail).",
    )
    parser.add_argument(
        "--diretorio-relatorio",
        default=os.getenv("SPOT_RELATORIO_DIR", "relatorios"),
        help="Diretório local de saída dos relatórios PDF (padrão: relatorios).",
    )
    parser.add_argument(
        "--intervalo",
        type=int,
        default=5,
        help="Intervalo em segundos entre capturas de RAM (padrão: 5).",
    )
    parser.add_argument(
        "--intervalo-relatorio",
        type=int,
        default=int(os.getenv("SPOT_RELATORIO_INTERVALO_SEG", "0")),
        help="Intervalo em segundos para envio automático de PDF durante o monitoramento (0 = desativado).",
    )
    parser.add_argument(
        "--relatorio-ao-sair",
        action="store_true",
        help="Gera e envia o relatório PDF ao encerrar o monitoramento com Ctrl+C.",
    )
    parser.add_argument(
        "--incluir-ram-pct",
        action="store_true",
        help="Inclui captura do componente 3 (RAM - Porcentagem) caso script_captura.py não esteja ativo.",
    )
    return parser


def main():
    parser = construir_parser_cli()
    args = parser.parse_args()

    uuid_informado = args.uuid_flag or args.uuid_posicional
    uuid_atual = obter_uuid_maquina(uuid_informado)

    conexao = conectar_banco()
    cursor = conexao.cursor()

    try:
        fk_maquina = obter_id_maquina(cursor, uuid_atual)
        servidor = obter_dados_servidor(cursor, fk_maquina)

        if args.relatorio:
            gerar_e_enviar_relatorio_ram(
                cursor,
                fk_maquina,
                diretorio_saida=args.diretorio_relatorio,
                enviar_por_email=not args.sem_email,
            )
            return

        configurar_limites_iniciais(
            cursor,
            conexao,
            fk_maquina,
            incluir_ram_pct=args.incluir_ram_pct,
        )

        insert_leitura(
            conexao,
            cursor,
            fk_maquina,
            servidor["hostname"],
            servidor["fk_empresa"],
            intervalo_seg=args.intervalo,
            incluir_ram_pct=args.incluir_ram_pct,
            intervalo_relatorio_seg=args.intervalo_relatorio,
            diretorio_relatorio=args.diretorio_relatorio,
            enviar_email_relatorio=not args.sem_email,
            relatorio_ao_sair=args.relatorio_ao_sair,
        )
    finally:
        cursor.close()
        conexao.close()


if __name__ == "__main__":
    main()