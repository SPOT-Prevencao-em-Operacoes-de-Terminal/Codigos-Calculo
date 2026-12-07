#!/usr/bin/env python3
"""SPOT - Relatório de Eficiência dos Recursos (PDF + e-mail).

Gera um PDF com a mesma leitura da dashboard "Eficiência dos Recursos" (mesmos critérios de
sobrecarga, atenção, ociosidade e as mesmas recomendações) e, se pedido, envia para os usuários ativos da empresa.

Arquivo independente: precisa apenas do pdf_spot.py (mesma pasta) e de mysql-connector-python (+ python-dotenv, opcional).

Variáveis de ambiente. Valem as DB_* (as mesmas do Node, no .env.dev); se não existirem, usa as SPOT_DB_*:
    DB_HOST, DB_PORT, DB_USER, DB_PASSWORD (obrigatória), DB_DATABASE
    SPOT_EMAIL_REMETENTE, SPOT_EMAIL_SENHA (senha de app do Gmail)
O script mostra em qual banco conectou ("Banco: host:porta/nome") e confere se a tabela servidor tem as colunas necessárias.

Códigos de saída: 0 ok | 1 sem leituras no período | 2 PDF gerado, e-mail não enviado | 3 erro (banco, etc.)

Modos de envio:
    manual  (padrão)  gera e envia agora (é o que o botão da dashboard usa)
    alerta            avisa sobre atenção ou sobrecarga recorrente, sem repetir o mesmo aviso continuamente
    semanal           envia o relatório completo e registra a data do envio
    --agendar         fica rodando: confere alertas a cada --intervalo-min e envia o semanal no dia/hora escolhidos

Exemplos:
    python emitir_relatorio_eficiencia.py --empresa 1
    python emitir_relatorio_eficiencia.py --empresa 1 --modo alerta
    python emitir_relatorio_eficiencia.py --empresa 1 --agendar --dia-semana seg --hora 8
    python emitir_relatorio_eficiencia.py --empresa 1 --sem-email
    python emitir_relatorio_eficiencia.py --empresa 1 --dias 30 --destinatarios a@x.com,b@y.com
"""
import argparse
import datetime as dt
import json
import os
import re
import smtplib
import sys
import time
from email.message import EmailMessage
from pathlib import Path

import mysql.connector

try:
    from dotenv import load_dotenv

    # Lê o .env da pasta do script, mesmo se executado de outro diretório
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

from pdf_spot import CanvasPDF, largura_aprox_texto


def _env(*nomes, padrao=None):
    for nome in nomes:
        valor = os.getenv(nome)
        if valor:
            return valor
    return padrao


ALVO_BANCO = ""


def conectar_banco():
    """Conecta usando DB_* (as do Node); se faltar alguma, usa a SPOT_DB_* equivalente."""
    global ALVO_BANCO
    senha = _env("DB_PASSWORD", "SPOT_DB_PASSWORD")
    if not senha:
        raise RuntimeError("Defina DB_PASSWORD (ou SPOT_DB_PASSWORD) no ambiente ou no arquivo .env.")
    host = _env("DB_HOST", "SPOT_DB_HOST", padrao="localhost")
    porta = int(_env("DB_PORT", "SPOT_DB_PORT", padrao="3306"))
    usuario = _env("DB_USER", "SPOT_DB_USER", padrao="user_SPOT")
    banco = _env("DB_DATABASE", "SPOT_DB_NAME", padrao="spot_bd")
    ALVO_BANCO = f"{host}:{porta}/{banco} (usuário {usuario})"
    return mysql.connector.connect(host=host, port=porta, user=usuario, password=senha, database=banco)


def detectar_esquema(cursor_simples):
    """O relatório se adapta ao banco: origem (servidor.tipo_origem) e capacidade física (colunas em servidor
    OU tabela capacidade_servidor_componente) são opcionais."""
    cursor_simples.execute("SHOW COLUMNS FROM servidor")
    colunas = {linha[0].lower() for linha in cursor_simples.fetchall()}
    cursor_simples.execute(
        "SELECT COUNT(*) FROM information_schema.tables "
        "WHERE table_schema = DATABASE() AND table_name = 'capacidade_servidor_componente'")
    return {
        "origem": "tipo_origem" in colunas,
        "capacidade_tabela": cursor_simples.fetchone()[0] > 0,
        "capacidade_colunas": all(c in colunas for c in ("cpu_logicos", "ram_total_bytes", "disco_raiz_total_bytes", "disco_raiz")),
    }


def buscar_emails_empresa(cursor, id_empresa):
    """E-mails dos usuários ativos da empresa (mesmo padrão do script_captura.py)."""
    cursor.execute(
        """
        SELECT DISTINCT c.contatocol
        FROM usuario u
        JOIN contato c ON c.fk_usuario = u.id_usuario
        JOIN tipo_contato tc ON tc.idtipo_contato = c.fk_tipo_contato
        WHERE u.fk_empresa = %s AND u.status = 'Ativo' AND tc.nome = 'E-mail'
        """,
        (id_empresa,),
    )
    return [linha[0].strip() for linha in cursor.fetchall() if linha and linha[0]]


def enviar_email(destinatarios, assunto, mensagem, anexos=None):
    """Envia via Gmail SMTP SSL. Retorna (ok, motivo): sem_credenciais | sem_destinatarios | autenticacao | conexao | falha_envio."""
    remetente = os.getenv("SPOT_EMAIL_REMETENTE")
    senha = (os.getenv("SPOT_EMAIL_SENHA") or "").replace(" ", "")
    if not remetente or not senha:
        print("AVISO: configure SPOT_EMAIL_REMETENTE e SPOT_EMAIL_SENHA para enviar e-mails.", file=sys.stderr)
        return False, "sem_credenciais"
    if not destinatarios:
        print("AVISO: não há usuários ativos com e-mail cadastrado nesta empresa.", file=sys.stderr)
        return False, "sem_destinatarios"

    email = EmailMessage()
    email["From"] = remetente
    email["To"] = remetente
    email["Bcc"] = ", ".join(destinatarios)
    email["Subject"] = assunto
    email.set_content(mensagem)
    for caminho in anexos or []:
        caminho = Path(caminho)
        if caminho.is_file():
            email.add_attachment(caminho.read_bytes(), maintype="application", subtype="pdf", filename=caminho.name)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as servidor:
            servidor.login(remetente, senha)
            servidor.send_message(email)
        return True, None
    except smtplib.SMTPAuthenticationError as erro:
        print(f"ERRO ao enviar e-mail: o Gmail recusou o login ({erro.smtp_code}). "
              f"Use uma senha de app da conta {remetente}.", file=sys.stderr)
        return False, "autenticacao"
    except smtplib.SMTPException as erro:
        print(f"ERRO ao enviar e-mail: {erro}", file=sys.stderr)
        return False, "falha_envio"
    except OSError as erro:  # rede, porta 465 bloqueada, tempo esgotado
        print(f"ERRO ao enviar e-mail: não foi possível conectar a smtp.gmail.com:465 ({erro}).", file=sys.stderr)
        return False, "conexao"
    except Exception as erro:  # noqa: BLE001
        print(f"ERRO ao enviar e-mail: {erro}", file=sys.stderr)
        return False, "falha_envio"


def _sanitizar_nome_arquivo(texto):
    limpo = re.sub(r"[^A-Za-z0-9_-]+", "_", texto or "empresa")
    return limpo.strip("_") or "empresa"


NOME = {"cpu": "CPU", "ram": "Memória RAM", "disco": "Disco", "rede": "Rede"}
ORDEM = ("cpu", "ram", "disco", "rede")
CHAVE_POR_ID = {1: "cpu", 2: "disco", 3: "ram"}
# estado -> (rótulo, cor). Mesmas cores da dashboard.
ESTADOS = {
    "pressao": ("Sobrecarga", "#DC2626"),
    "verificar": ("Atenção", "#D97706"),
    "baixa": ("Ocioso", "#2563EB"),
    "adequado": ("Normal", "#16A34A"),
    "sem_dados": ("Sem dados", "#64748B"),
}
ORIGEM_TXT = {"REAL": "Real", "SIMULADO": "Simulado", None: "Não informada"}


# ---------------------------------------------------------------- formatação
def fmt(valor, casas=1):
    """Número no padrão brasileiro, sem zeros desnecessários (15,5 | 5 | 35,1)."""
    if valor is None:
        return "—"
    texto = f"{round(float(valor), casas):.{casas}f}"
    if "." in texto:
        texto = texto.rstrip("0").rstrip(".")
    return texto.replace(".", ",")


def fmt_inteiro(valor):
    return f"{int(valor):,}".replace(",", ".")


def fmt_valor(valor, unidade):
    return f"{fmt(valor)} {unidade}" if unidade else fmt(valor)


def cortar(texto, largura, tamanho):
    texto = str(texto)
    while len(texto) > 3 and largura_aprox_texto(texto, tamanho) > largura:
        texto = texto[:-4] + "..."
    return texto


def teto_agradavel(valor):
    """Menor 1, 2, 5 x 10^k que comporta o valor (eixo do gráfico)."""
    if valor <= 0:
        return 1.0
    base = 10 ** (len(str(int(valor))) - 1) if valor >= 1 else 0.1
    for passo in (1, 2, 5, 10):
        if base * passo >= valor:
            return base * passo
    return base * 10


# ---------------------------------------------------------------- dados
def buscar_empresa(cursor, id_empresa):
    cursor.execute("SELECT nome_fantasia, razao_social FROM empresa WHERE id_empresa = %s", (id_empresa,))
    linha = cursor.fetchone()
    if not linha:
        return f"Empresa {id_empresa}"
    return linha["nome_fantasia"] or linha["razao_social"] or f"Empresa {id_empresa}"


def buscar_resumo(cursor, id_empresa, dias, esquema):
    """Mesma consulta do eficienciaModel.resumo (o '%' do LIKE é duplicado por causa dos parâmetros),
    adaptada ao esquema detectado."""
    origem_sql = "s.tipo_origem" if esquema["origem"] else "NULL"
    origem_group = ", s.tipo_origem" if esquema["origem"] else ""
    if esquema["capacidade_tabela"]:
        cap_sel = ("cap.capacidade_fisica AS capacidade_fisica, cap.unidade_capacidade AS unidade_capacidade, "
                   "cap.identificador_capacidade AS identificador_capacidade")
        cap_join = ("LEFT JOIN capacidade_servidor_componente cap ON cap.fk_servidor = s.id_servidor "
                    "AND cap.fk_componente = c.id_componente")
        cap_group = ", cap.capacidade_fisica, cap.unidade_capacidade, cap.identificador_capacidade"
    elif esquema["capacidade_colunas"]:
        cap_sel = """CASE WHEN c.id_componente = 1 THEN s.cpu_logicos
                    WHEN c.id_componente = 3 THEN s.ram_total_bytes / 1073741824.0
                    WHEN c.id_componente = 2 THEN s.disco_raiz_total_bytes / 1073741824.0
                    ELSE NULL END AS capacidade_fisica,
               CASE WHEN c.id_componente = 1 THEN 'núcleos lógicos'
                    WHEN c.id_componente IN (2, 3) THEN 'GiB'
                    ELSE NULL END AS unidade_capacidade,
               CASE WHEN c.id_componente = 2 THEN s.disco_raiz ELSE NULL END AS identificador_capacidade"""
        cap_join = ""
        cap_group = ", s.cpu_logicos, s.ram_total_bytes, s.disco_raiz_total_bytes, s.disco_raiz"
    else:
        cap_sel = "NULL AS capacidade_fisica, NULL AS unidade_capacidade, NULL AS identificador_capacidade"
        cap_join = ""
        cap_group = ""
    cursor.execute(
        f"""
        SELECT s.id_servidor, s.hostname, {origem_sql} AS tipo_origem,
               c.id_componente, c.nome AS componente,
               MAX(l.dia_hora) AS ultima_leitura,
               CASE WHEN c.nome LIKE 'Rede%%' THEN 'MiB/s' ELSE c.unidade_medida END AS unidade_medida,
               cf.limite AS limite_operacional,
               AVG(l.valor) AS media,
               MAX(l.valor) AS pico,
               COUNT(l.valor) AS total_leituras,
               SUM(CASE WHEN l.valor >= cf.limite THEN 1 ELSE 0 END) AS leituras_acima_limite,
               COUNT(DISTINCT DATE(l.dia_hora)) AS dias_com_leitura,
               COUNT(DISTINCT CASE WHEN l.valor >= cf.limite THEN DATE(l.dia_hora) END) AS dias_com_excedencia,
               {cap_sel}
        FROM leitura l
        JOIN configuracao cf ON cf.fk_componente = l.fk_configComponente
                            AND cf.fk_servidor = l.fk_configServidor
        JOIN servidor s ON s.id_servidor = l.fk_configServidor
        JOIN componente c ON c.id_componente = l.fk_configComponente
        {cap_join}
        WHERE s.fk_empresa = %s
          AND l.dia_hora >= NOW() - INTERVAL %s DAY
          AND l.valor IS NOT NULL
          AND (c.id_componente IN (1, 2, 3) OR c.nome LIKE 'Rede%%')
        GROUP BY s.id_servidor, s.hostname{origem_group}, c.id_componente, c.nome, c.unidade_medida, cf.limite{cap_group}
        ORDER BY s.hostname, c.id_componente
        """,
        (id_empresa, dias),
    )
    return cursor.fetchall()


def buscar_tendencia(cursor, id_empresa, dias):
    """Série diária (média e pico) por servidor e componente, para o gráfico de tendência."""
    cursor.execute(
        """
        SELECT DATE(l.dia_hora) AS dia, s.id_servidor, c.id_componente, c.nome AS componente,
               AVG(l.valor) AS media_diaria, MAX(l.valor) AS pico_diario
        FROM leitura l
        JOIN configuracao cf ON cf.fk_componente = l.fk_configComponente
                            AND cf.fk_servidor = l.fk_configServidor
        JOIN servidor s ON s.id_servidor = l.fk_configServidor
        JOIN componente c ON c.id_componente = l.fk_configComponente
        WHERE s.fk_empresa = %s
          AND l.dia_hora >= NOW() - INTERVAL %s DAY
          AND (c.id_componente IN (1, 2, 3) OR c.nome LIKE 'Rede%%')
        GROUP BY DATE(l.dia_hora), s.id_servidor, c.id_componente, c.nome
        ORDER BY dia
        """,
        (id_empresa, dias),
    )
    series = {}
    for linha in cursor.fetchall():
        chave = chave_de(linha["id_componente"], linha["componente"])
        if chave:
            series.setdefault((linha["id_servidor"], chave), []).append(
                (linha["dia"], float(linha["media_diaria"]), float(linha["pico_diario"]))
            )
    return series


def chave_de(id_componente, nome):
    if id_componente in CHAVE_POR_ID:
        return CHAVE_POR_ID[id_componente]
    if (nome or "").lower().startswith("rede"):
        return "rede"
    return None


def _num(valor):
    return None if valor is None else float(valor)


# ---------------------------------------------------------------- critérios (iguais aos da dashboard)
def agrupar(linhas):
    mapa = {}
    for linha in linhas:
        chave = chave_de(linha["id_componente"], linha["componente"])
        if not chave:
            continue
        idx = int(linha["id_servidor"])
        servidor = mapa.setdefault(idx, {
            "id": idx,
            "nome": linha["hostname"] or f"Servidor {idx}",
            "origem": linha["tipo_origem"] if linha["tipo_origem"] in ("REAL", "SIMULADO") else None,
            "recursos": {},
        })
        limite = _num(linha["limite_operacional"])
        media, pico = _num(linha["media"]), _num(linha["pico"])
        total = int(linha["total_leituras"] or 0)
        acima = int(linha["leituras_acima_limite"] or 0)
        servidor["recursos"][chave] = {
            "unidade": linha["unidade_medida"] or ("MiB/s" if chave == "rede" else "%"),
            "media": media, "pico": pico, "limite": limite,
            "ultima": linha["ultima_leitura"],
            "total": total, "acima": acima,
            "pct_acima": (acima / total * 100) if total else 0.0,
            "dias_leitura": int(linha["dias_com_leitura"] or 0),
            "dias_acima": int(linha["dias_com_excedencia"] or 0),
            "media_vs_limite": (media / limite * 100) if limite and media is not None else None,
            "pico_vs_limite": (pico / limite * 100) if limite and pico is not None else None,
            "capacidade": _num(linha["capacidade_fisica"]),
            "unidade_capacidade": linha["unidade_capacidade"],
            "identificador_capacidade": linha["identificador_capacidade"],
        }

    servidores = []
    for servidor in mapa.values():
        recursos = servidor["recursos"]
        for chave, r in recursos.items():
            r["pressao"] = r["pct_acima"] >= 20 and r["dias_acima"] >= 2
            r["excedencia"] = r["acima"] > 0 and not r["pressao"]
            r["baixa"] = (chave in ("cpu", "ram") and r["unidade"] == "%" and r["media"] is not None
                          and r["media"] < 30 and r["pct_acima"] < 5 and r["dias_leitura"] >= 2)
            r["estado"] = ("pressao" if r["pressao"] else "verificar" if r["acima"] > 0
                           else "baixa" if r["baixa"] else "adequado")
        servidor["pressao"] = any(r["pressao"] for r in recursos.values())
        servidor["excedencia"] = any(r["excedencia"] for r in recursos.values())
        servidor["subutilizacao"] = any(r["baixa"] for r in recursos.values())
        servidor["baixa"] = not servidor["pressao"] and not servidor["excedencia"] and servidor["subutilizacao"]
        servidor["estado"] = ("pressao" if servidor["pressao"] else "verificar" if servidor["excedencia"]
                              else "baixa" if servidor["baixa"] else "adequado")
        servidor["prioridade"] = max([0] + [r["pct_acima"] for r in recursos.values() if r["pressao"]])
        servidor["maior_relativo"] = max([0] + [r["media_vs_limite"] or 0 for r in recursos.values()])
        servidor["total_leituras"] = sum(r["total"] for r in recursos.values())
        datas = [r["ultima"] for r in recursos.values() if r["ultima"]]
        servidor["ultima_leitura"] = max(datas) if datas else None
        servidores.append(servidor)

    # Ordem de criticidade da dashboard
    servidores.sort(key=lambda s: (not s["pressao"], -s["prioridade"], not s["excedencia"],
                                   not s["baixa"], -s["maior_relativo"], s["nome"]))
    return servidores


INVESTIGACAO = {
    "cpu": "Identifique processos de maior consumo e verifique tarefas dispensáveis. Se a demanda legítima continuar recorrente, avalie otimização ou capacidade adicional.",
    "ram": "Identifique processos que mais usam memória e investigue possíveis vazamentos. Considere ampliar RAM somente se a demanda recorrente justificar.",
    "disco": "Verifique arquivos, logs e temporários que ocupam espaço; avalie arquivamento ou expansão conforme a necessidade observada.",
    "rede": "Investigue o volume e as origens do tráfego e verifique gargalos de comunicação antes de considerar mudanças na infraestrutura.",
}


def texto_investigacao(chave, estado):
    if estado == "pressao":
        return INVESTIGACAO[chave]
    if estado == "verificar":
        return ("Houve leitura acima do limite, mas sem recorrência suficiente para classificar como sobrecarga. "
                "Confira o histórico e monitore novas ocorrências.")
    if estado == "baixa":
        return ("A média ficou baixa em vários dias. Confira a finalidade e os períodos de pico antes de considerar "
                "reduzir recursos; os dados não confirmam desperdício.")
    return ""


def componentes_em_alerta(servidor):
    em_alerta = [NOME[k] for k in ORDEM if k in servidor["recursos"]
                 and servidor["recursos"][k]["estado"] in ("pressao", "verificar")]
    if em_alerta:
        return ", ".join(em_alerta)
    baixos = [NOME[k] for k in ORDEM if k in servidor["recursos"] and servidor["recursos"][k]["baixa"]]
    return ("Média baixa: " + ", ".join(baixos)) if baixos else "—"


def componente_destaque(servidor):
    """Componente usado no gráfico de tendência: o mais afetado."""
    ordem_estado = {"pressao": 0, "verificar": 1, "baixa": 2, "adequado": 3}
    candidatos = sorted(
        ((k, r) for k, r in servidor["recursos"].items()),
        key=lambda kr: (ordem_estado[kr[1]["estado"]], -kr[1]["pct_acima"], -(kr[1]["media_vs_limite"] or 0)),
    )
    return candidatos[0][0] if candidatos else None


def situacao_geral(servidores):
    if any(s["pressao"] for s in servidores):
        return "pressao"
    if any(s["excedencia"] for s in servidores):
        return "verificar"
    if any(s["subutilizacao"] for s in servidores):
        return "baixa"
    return "adequado"


# ---------------------------------------------------------------- desenho do PDF
def pilula(pdf, x, y_topo, estado, largura_min=0):
    rotulo, cor = ESTADOS[estado]
    w = max(largura_min, largura_aprox_texto(rotulo, 7.2) + 12)
    pdf.retangulo(x, y_topo, w, 12, cor_preench=cor)
    pdf.texto(x + w / 2.0, y_topo + 8.6, rotulo, tamanho=7.2, negrito=True, cor="#FFFFFF", alinhamento="center")
    return w


def desenhar_tendencia(pdf, titulo, pontos, limite, unidade):
    """Gráfico de linhas: média diária, pico diário e limite operacional."""
    altura_grafico = 92.0
    pdf.garantir_espaco(altura_grafico + 40)
    pdf.y += 4
    pdf.texto(pdf.MARGEM_ESQ, pdf.y + 8, titulo, tamanho=8.6, negrito=True, cor="#1E293B")
    # legenda
    xl = pdf.LARGURA - pdf.MARGEM_DIR - 176
    for rotulo, cor, tracejado, desloc in (("Média", "#2563EB", False, 0), ("Pico", "#F59E0B", False, 52), ("Limite", "#DC2626", True, 100)):
        pdf.linha(xl + desloc, pdf.y + 5.5, xl + desloc + 14, pdf.y + 5.5, cor=cor, espessura=1.6, tracejado=tracejado)
        pdf.texto(xl + desloc + 18, pdf.y + 8, rotulo, tamanho=7.2, cor="#475569")
    pdf.y += 16

    if not pontos:
        pdf.paragrafo("Sem série diária disponível para este componente no período.", tamanho=8, cor="#64748B")
        return

    x0 = pdf.MARGEM_ESQ + 38
    w = pdf.largura_util - 38 - 8
    y0 = pdf.y + 4
    maximo = max([p[2] for p in pontos] + [limite or 0])
    teto = 100.0 if (unidade == "%" and maximo <= 100) else teto_agradavel(maximo * 1.08)

    def y_de(valor):
        return y0 + altura_grafico - (min(valor, teto) / teto) * altura_grafico

    def x_de(i):
        return x0 + (w * i / (len(pontos) - 1) if len(pontos) > 1 else w / 2.0)

    for fracao in (0, 0.5, 1):
        yy = y_de(teto * fracao)
        pdf.linha(x0, yy, x0 + w, yy, cor="#E2E8F0", espessura=0.5)
        pdf.texto(x0 - 4, yy + 2.5, fmt(teto * fracao), tamanho=6.8, cor="#64748B", alinhamento="right")
    if limite:
        pdf.linha(x0, y_de(limite), x0 + w, y_de(limite), cor="#DC2626", espessura=1.1, tracejado=True)

    for indice, cor in ((1, "#2563EB"), (2, "#F59E0B")):
        coords = [(x_de(i), y_de(p[indice])) for i, p in enumerate(pontos)]
        pdf.polilinha(coords, cor=cor, espessura=1.6)
        for cx, cy in coords:
            pdf.retangulo(cx - 1.6, cy - 1.6, 3.2, 3.2, cor_preench=cor)

    passo = max(1, len(pontos) // 7)
    for i, p in enumerate(pontos):
        if i % passo == 0 or i == len(pontos) - 1:
            pdf.texto(x_de(i), y0 + altura_grafico + 11, p[0].strftime("%d/%m"), tamanho=6.8, cor="#64748B", alinhamento="center")
    pdf.y = y0 + altura_grafico + 18


def desenhar_barras_componentes(pdf, servidores, limite_servidores=12):
    """Barra = média (% do limite); traço = pico; linha tracejada = 100% do limite."""
    exibidos = servidores[:limite_servidores]
    linhas = [(s, k) for s in exibidos for k in ORDEM if k in s["recursos"]]
    if not linhas:
        return
    maximo = max([100.0] + [r["pico_vs_limite"] or 0 for s in exibidos for r in s["recursos"].values()])
    escala = max(120.0, float(int(maximo / 20 + 1) * 20))
    x_rot, w_rot = pdf.MARGEM_ESQ, 168.0
    x_bar = pdf.MARGEM_ESQ + w_rot
    w_bar = pdf.largura_util - w_rot - 62
    for s, k in linhas:
        pdf.garantir_espaco(16)
        r = s["recursos"][k]
        y = pdf.y
        pdf.texto(x_rot, y + 9, cortar(f"{s['nome']} · {NOME[k]}", w_rot - 6, 7.6), tamanho=7.6, cor="#1E293B")
        pdf.retangulo(x_bar, y + 2, w_bar, 8, cor_preench="#EEF2F7")
        media = min(r["media_vs_limite"] or 0, escala)
        pdf.retangulo(x_bar, y + 2, max(0.6, w_bar * media / escala), 8, cor_preench=ESTADOS[r["estado"]][1])
        xp = x_bar + w_bar * min(r["pico_vs_limite"] or 0, escala) / escala
        pdf.linha(xp, y, xp, y + 12, cor="#0F172A", espessura=1.4)
        x100 = x_bar + w_bar * 100 / escala
        pdf.linha(x100, y, x100, y + 12, cor="#64748B", espessura=0.8, tracejado=True)
        pdf.texto(x_bar + w_bar + 6, y + 9, f"{fmt(r['media_vs_limite'], 0)}% / {fmt(r['pico_vs_limite'], 0)}%", tamanho=7.2, cor="#475569")
        pdf.y += 14
    if len(servidores) > limite_servidores:
        pdf.paragrafo(f"Exibidos os {limite_servidores} servidores de maior prioridade (de {len(servidores)}).", tamanho=7.6, cor="#64748B")


def gerar_pdf(dados, caminho):
    servidores, series = dados["servidores"], dados["series"]
    gerado, dias = dados["gerado_em"], dados["dias"]
    inicio = gerado - dt.timedelta(days=dias)
    geral = situacao_geral(servidores)
    rotulo_geral, cor_geral = ESTADOS[geral]
    rotulo_badge = {"pressao": "SOBRECARGA", "verificar": "ATENÇÃO", "baixa": "OCIOSO", "adequado": "NORMAL"}[geral]

    pdf = CanvasPDF(titulo=f"SPOT - Relatório de Eficiência ({dados['empresa']})")

    # Cabeçalho institucional (mesmo padrão do relatório de RAM)
    h_header, w_badge = 56.0, 104.0
    w_info = pdf.largura_util - w_badge
    pdf.retangulo(pdf.MARGEM_ESQ, pdf.y, w_info, h_header, cor_preench="#0F172A")
    pdf.retangulo(pdf.MARGEM_ESQ + w_info, pdf.y, w_badge, h_header, cor_preench=cor_geral)
    pdf.texto(pdf.MARGEM_ESQ + 12, pdf.y + 19, "SPOT — Relatório de Eficiência dos Recursos", tamanho=13.0, negrito=True, cor="#FFFFFF")
    pdf.texto(pdf.MARGEM_ESQ + 12, pdf.y + 34,
              f"Empresa: {dados['empresa']}" + (f" | Origem dos dados: {dados['origem_txt']}" if dados["tem_origem"] else ""), tamanho=8.2, cor="#CBD5E1")
    pdf.texto(pdf.MARGEM_ESQ + 12, pdf.y + 47,
              f"Período: últimos {dias} dias ({inicio:%d/%m/%Y} a {gerado:%d/%m/%Y}) | {len(servidores)} servidor(es) com dados",
              tamanho=8.2, cor="#CBD5E1")
    cx = pdf.MARGEM_ESQ + w_info + w_badge / 2.0
    pdf.texto(cx, pdf.y + 23, "SITUAÇÃO GERAL", tamanho=7.8, negrito=True, cor="#E2E8F0", alinhamento="center")
    pdf.texto(cx, pdf.y + 39, rotulo_badge, tamanho=10.5, negrito=True, cor="#FFFFFF", alinhamento="center")
    pdf.y += h_header + 10

    simulados = [s for s in servidores if s["origem"] == "SIMULADO"]
    sem_origem = [s for s in servidores if s["origem"] is None]
    if dados["tem_origem"] and (simulados or sem_origem):
        partes = []
        if simulados:
            partes.append(f"{len(simulados)} servidor(es) com dados simulados")
        if sem_origem:
            partes.append(f"{len(sem_origem)} com origem não informada")
        pdf.paragrafo("Atenção: este relatório inclui " + " e ".join(partes) + ". Dados simulados não representam equipamentos reais.",
                      tamanho=8.2, negrito=True, cor="#B45309")

    # 1. Resumo
    pdf.titulo_secao("1. Resumo da infraestrutura")
    kpis = [
        ("Servidores analisados", len(servidores), "#0F172A"),
        ("Sobrecarga recorrente", sum(s["pressao"] for s in servidores), ESTADOS["pressao"][1]),
        ("Requerem atenção", sum(s["excedencia"] for s in servidores), ESTADOS["verificar"][1]),
        ("Possível subutilização", sum(s["subutilizacao"] for s in servidores), ESTADOS["baixa"][1]),
    ]
    pdf.garantir_espaco(56)
    gap = 8.0
    w_kpi = (pdf.largura_util - 3 * gap) / 4.0
    for i, (rotulo, valor, cor) in enumerate(kpis):
        x = pdf.MARGEM_ESQ + i * (w_kpi + gap)
        pdf.retangulo(x, pdf.y, w_kpi, 46, cor_preench="#F8FAFC", cor_borda="#CBD5E1", espessura=0.6)
        pdf.retangulo(x, pdf.y, 3, 46, cor_preench=cor)
        pdf.texto(x + 12, pdf.y + 24, str(valor), tamanho=18, negrito=True, cor=cor)
        pdf.texto(x + 12, pdf.y + 38, rotulo, tamanho=7.4, cor="#475569")
    pdf.y += 56

    def nomes(lista):
        return ", ".join(s["nome"] for s in lista)

    for estado, titulo in (("pressao", "Sobrecarga recorrente"), ("verificar", "Requerem atenção"), ("baixa", "Possível subutilização")):
        lista = [s for s in servidores if s["estado"] == estado]
        if lista:
            pdf.paragrafo(f"{titulo}: {nomes(lista)}.", tamanho=8.6, cor="#1E293B")
    if geral == "adequado":
        pdf.paragrafo("Nenhuma ocorrência de sobrecarga, atenção ou subutilização foi identificada no período.", tamanho=8.6)

    # 2. Prioridades
    pdf.titulo_secao("2. Prioridades de dimensionamento")
    linhas, cores = [], {}
    for idx, s in enumerate(servidores):
        rotulo, cor = ESTADOS[s["estado"]]
        linhas.append([
            cortar(s["nome"], 106, 7.6), (ORIGEM_TXT[s["origem"]] if dados["tem_origem"] else "—"), rotulo,
            cortar(componentes_em_alerta(s), 144, 7.6), fmt_inteiro(s["total_leituras"]),
            s["ultima_leitura"].strftime("%d/%m %H:%M") if s["ultima_leitura"] else "—",
        ])
        cores[(idx, 2)] = (cor, True)
    pdf.tabela(["Servidor", "Origem", "Situação", "Componentes em alerta", "Leituras", "Última leitura"],
               linhas, [116, 58, 64, 150, 56, 75], ["left", "left", "left", "left", "right", "right"], cores)

    # 3. Gráfico comparativo
    pdf.titulo_secao("3. Média e pico por componente (% do limite operacional)")
    pdf.paragrafo("A barra mostra a média do período; o traço escuro, o pico; a linha tracejada marca 100% do limite configurado. "
                  "À direita: média / pico em % do limite.", tamanho=7.8, cor="#64748B")
    desenhar_barras_componentes(pdf, servidores)

    # 4. Detalhamento
    pdf.titulo_secao("4. Detalhamento dos servidores que exigem acompanhamento")
    prioritarios = [s for s in servidores if s["estado"] != "adequado"][: dados["max_detalhes"]]
    if not prioritarios:
        pdf.paragrafo("Nenhum servidor exige acompanhamento no período.", tamanho=8.6)
    for s in prioritarios:
        pdf.garantir_espaco(150)
        pdf.retangulo(pdf.MARGEM_ESQ, pdf.y, pdf.largura_util, 18, cor_preench="#F1F5F9")
        pdf.texto(pdf.MARGEM_ESQ + 8, pdf.y + 12.5, s["nome"], tamanho=9.6, negrito=True, cor="#0F172A")
        xp = pdf.MARGEM_ESQ + 16 + largura_aprox_texto(s["nome"], 9.6) + 6
        pilula(pdf, xp, pdf.y + 3, s["estado"])
        ultima = s["ultima_leitura"].strftime("%d/%m/%Y %H:%M") if s["ultima_leitura"] else "—"
        pdf.texto(pdf.LARGURA - pdf.MARGEM_DIR - 8, pdf.y + 12, (f"{ORIGEM_TXT[s['origem']]} · " if dados["tem_origem"] else "") + f"última leitura {ultima}",
                  tamanho=7.4, cor="#64748B", alinhamento="right")
        pdf.y += 24

        linhas, cores = [], {}
        presentes = [k for k in ORDEM if k in s["recursos"]]
        for idx, k in enumerate(presentes):
            r = s["recursos"][k]
            rotulo, cor = ESTADOS[r["estado"]]
            linhas.append([
                NOME[k], fmt_valor(r["media"], r["unidade"]), fmt_valor(r["pico"], r["unidade"]), fmt_valor(r["limite"], r["unidade"]),
                f"{fmt_inteiro(r['acima'])}/{fmt_inteiro(r['total'])} ({fmt(r['pct_acima'])}%)", str(r["dias_acima"]), rotulo,
            ])
            cores[(idx, 6)] = (cor, True)
        pdf.tabela(["Componente", "Média", "Pico", "Limite", "Acima do limite", "Dias c/ exced.", "Situação"],
                   linhas, [84, 72, 72, 64, 96, 60, 71], ["left", "right", "right", "right", "right", "right", "left"], cores)

        capacidades = []
        for k in presentes:
            r = s["recursos"][k]
            if r["capacidade"] is not None:
                extra = f" ({r['identificador_capacidade']})" if r["identificador_capacidade"] else ""
                capacidades.append(f"{NOME[k]} {fmt(r['capacidade'])} {r['unidade_capacidade']}{extra}")
        ausentes = [NOME[k] for k in ORDEM if k not in s["recursos"]]
        if capacidades:
            pdf.paragrafo("Capacidade física informada: " + " · ".join(capacidades), tamanho=7.8, cor="#475569")
        if ausentes:
            pdf.paragrafo("Sem leituras no período: " + ", ".join(ausentes) + ".", tamanho=7.8, cor="#64748B")

        destaque = componente_destaque(s)
        if destaque:
            r = s["recursos"][destaque]
            desenhar_tendencia(pdf, f"{s['nome']} · Tendência diária — {NOME[destaque]} ({r['unidade']})",
                               series.get((s["id"], destaque), []), r["limite"], r["unidade"])

        ordem = {"pressao": 0, "verificar": 1, "baixa": 2}
        recomendaveis = sorted(
            [(k, s["recursos"][k]) for k in presentes if s["recursos"][k]["estado"] in ordem],
            key=lambda kr: (ordem[kr[1]["estado"]], -kr[1]["pct_acima"]),
        )
        if recomendaveis:
            pdf.paragrafo("Recomendações de ação", tamanho=8.8, negrito=True, cor="#0F172A")
        for k, r in recomendaveis:
            prioridade = {"pressao": "Alta", "verificar": "Média", "baixa": "Análise"}[r["estado"]]
            cor = ESTADOS[r["estado"]][1]
            pdf.paragrafo(f"{NOME[k]} — {ESTADOS[r['estado']][0]} (prioridade {prioridade}). "
                          f"Média {fmt_valor(r['media'], r['unidade'])}; acima do limite em {fmt_inteiro(r['acima'])} de {fmt_inteiro(r['total'])} leituras.",
                          tamanho=8.2, negrito=True, cor=cor, recuo=6)
            pdf.paragrafo(texto_investigacao(k, r["estado"]), tamanho=8.2, cor="#334155", recuo=6)
        pdf.y += 8

    if len([s for s in servidores if s["estado"] != "adequado"]) > len(prioritarios):
        pdf.paragrafo(f"Detalhamento limitado aos {len(prioritarios)} servidores de maior prioridade.", tamanho=7.8, cor="#64748B")

    # 5. Critérios
    pdf.titulo_secao("5. Critérios e observações")
    for texto in (
        "Sobrecarga: leituras iguais ou acima do limite operacional em pelo menos 20% das amostras e em 2 ou mais dias distintos.",
        "Atenção: houve leitura igual ou acima do limite, sem recorrência suficiente para classificar como sobrecarga.",
        "Ocioso (baixa utilização): CPU ou memória RAM com média abaixo de 30%, menos de 5% das leituras acima do limite e dados em 2 ou mais dias.",
        "Normal: demais casos. Os limites operacionais vêm da configuração de cada servidor e componente; a rede é medida em MiB/s.",
        "As recomendações orientam a investigação. Os dados não identificam sozinhos a causa de um consumo elevado nem comprovam desperdício.",
    ):
        pdf.paragrafo("• " + texto, tamanho=8.2, cor="#334155", recuo=4)

    Path(caminho).parent.mkdir(parents=True, exist_ok=True)
    pdf.salvar(caminho, rodape_esquerda=f"SPOT - Relatório de Eficiência | {dados['empresa']} | gerado em {gerado:%d/%m/%Y %H:%M}")


# ---------------------------------------------------------------- e-mail
def _mensagem_base(dados):
    servidores, gerado, dias = dados["servidores"], dados["gerado_em"], dados["dias"]
    inicio = gerado - dt.timedelta(days=dias)
    linhas = [
        "Olá!",
        "",
        f"Segue o relatório de eficiência dos recursos do SPOT ({dados['empresa']}), referente aos últimos {dias} dias "
        f"({inicio:%d/%m/%Y} a {gerado:%d/%m/%Y}).",
        "",
        "Resumo:",
        f"- Servidores analisados: {len(servidores)}",
        f"- Com sobrecarga recorrente: {sum(s['pressao'] for s in servidores)}",
        f"- Que requerem atenção: {sum(s['excedencia'] for s in servidores)}",
        f"- Com possível subutilização: {sum(s['subutilizacao'] for s in servidores)}",
    ]
    prioritarios = [s for s in servidores if s["estado"] != "adequado"][:5]
    if prioritarios:
        linhas += ["", "Prioridades:"]
        linhas += [f"- {s['nome']}: {ESTADOS[s['estado']][0]} ({componentes_em_alerta(s)})" for s in prioritarios]
    if dados["tem_origem"] and any(s["origem"] != "REAL" for s in servidores):
        linhas += ["", "Observação: o relatório inclui servidores com dados simulados ou de origem não informada."]
    linhas += [
        "",
        "O relatório completo, com gráficos e recomendações, está em anexo (PDF). "
        "As recomendações orientam a investigação e não comprovam desperdício.",
        "",
        "Esta é uma notificação automática do sistema SPOT.",
    ]
    return "\n".join(linhas)


def montar_mensagem(dados, alertas=None):
    corpo = _mensagem_base(dados)
    if not alertas:
        return corpo
    tem_pressao = any(situacao["estado"] == "pressao" for _, situacao in alertas)
    tem_atencao = any(situacao["estado"] == "verificar" for _, situacao in alertas)
    tipos = []
    if tem_pressao:
        tipos.append("sobrecarga recorrente")
    if tem_atencao:
        tipos.append("leituras acima do limite que precisam de verificação")
    linhas = ["Olá!", "", "ALERTA: o SPOT identificou " + " e ".join(tipos) + " nos servidores abaixo."]
    for servidor, situacao in alertas:
        rotulo = "novo alerta" if situacao["tipo"] == "novo" else "mudança de situação" if situacao["tipo"] == "mudanca" else "situação persistente"
        linhas.append(f"\n{servidor['nome']} — {ESTADOS[situacao['estado']][0]} ({rotulo})")
        for k in ORDEM:
            r = servidor["recursos"].get(k)
            if not r or r["estado"] not in ("pressao", "verificar"):
                continue
            status = "Sobrecarga recorrente" if r["pressao"] else "Atenção"
            linhas.append(f"- {NOME[k]} — {status}: média {fmt(r['media'])}{r['unidade']}; "
                          f"{fmt_inteiro(r['acima'])}/{fmt_inteiro(r['total'])} leituras acima do limite "
                          f"({fmt(r['limite'])}{r['unidade']}; {fmt(r['pct_acima'])}%).")
            if r["pressao"]:
                linhas.append("  Justificativa: pelo menos 20% das leituras excederam o limite em 2 ou mais dias.")
            else:
                linhas.append("  Justificativa: houve leitura acima do limite, mas sem recorrência suficiente para classificar como sobrecarga.")
    linhas += ["", "Investigue a tendência e as condições de operação antes de alterar a capacidade. Os dados indicam uso acima do limite, mas não identificam sua causa.", ""]
    return "\n".join(linhas) + "\n" + corpo.split("Olá!\n\n", 1)[1]


# ---------------------------------------------------------------- execução
DIAS_SEMANA = {"seg": 0, "ter": 1, "qua": 2, "qui": 3, "sex": 4, "sab": 5, "dom": 6}


def caminho_estado(args):
    return Path(args.estado) if args.estado else Path(__file__).resolve().with_name("estado_relatorio_eficiencia.json")


def carregar_estado(caminho):
    try:
        return json.loads(Path(caminho).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def salvar_estado(caminho, estado):
    caminho = Path(caminho)
    temporario = caminho.with_suffix(".tmp")
    temporario.write_text(json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8")
    temporario.replace(caminho)


def executar(args, modo):
    """Uma execução. modo: manual | semanal | alerta. Retorna o código de saída (0 ok, 1 sem leituras, 2 e-mail não enviado, 3 erro)."""
    def resultado(codigo, **dados):
        if args.json:
            print("SPOT_RESULTADO " + json.dumps({"codigo": codigo, **dados}, ensure_ascii=False))
        return codigo

    try:
        conexao = conectar_banco()
    except Exception as erro:  # noqa: BLE001
        print(f"ERRO ao conectar no banco: {erro}", file=sys.stderr)
        return resultado(3, motivo="banco")

    cursor = conexao.cursor(dictionary=True)
    cursor_simples = conexao.cursor()
    try:
        print(f"Banco: {ALVO_BANCO} | modo: {modo}")
        esquema = detectar_esquema(cursor_simples)
        empresa = buscar_empresa(cursor, args.empresa)
        servidores = agrupar(buscar_resumo(cursor, args.empresa, args.dias, esquema))
        if args.origem != "TODOS":
            if esquema["origem"]:
                alvo = None if args.origem == "SEM_ORIGEM" else args.origem
                servidores = [s for s in servidores if s["origem"] == alvo]
            else:
                print("AVISO: este banco não tem a coluna servidor.tipo_origem; o filtro --origem foi ignorado.")
        if not servidores:
            print(f"Sem leituras para a empresa {args.empresa} nos últimos {args.dias} dias. Nenhum relatório foi gerado.")
            return resultado(1, motivo="sem_leituras")

        agora = dt.datetime.now()
        alertas, estado, notificados, registro = None, None, None, None
        if modo == "alerta":
            estado = carregar_estado(caminho_estado(args))
            registro = estado.setdefault(str(args.empresa), {})
            notificados = registro.setdefault("pressao", {})
            em_alerta = {str(s["id"]): s for s in servidores if s["pressao"] or s["excedencia"]}
            for sid in [k for k in notificados if k not in em_alerta]:
                del notificados[sid]  # resolvido: se voltar a ocorrer, enviará um novo alerta
            alertas = []
            for sid, servidor in em_alerta.items():
                situacao_atual = "pressao" if servidor["pressao"] else "verificar"
                salvo = notificados.get(sid)
                # Migra estado antigo, que guardava apenas a data da última sobrecarga.
                ultimo = salvo if isinstance(salvo, str) else (salvo or {}).get("enviado_em")
                estado_anterior = "pressao" if isinstance(salvo, str) else (salvo or {}).get("estado")
                if ultimo is None:
                    alertas.append((servidor, {"estado": situacao_atual, "tipo": "novo"}))
                elif estado_anterior != situacao_atual:
                    alertas.append((servidor, {"estado": situacao_atual, "tipo": "mudanca"}))
                elif (agora - dt.datetime.fromisoformat(ultimo)).days >= args.renotificar_dias:
                    alertas.append((servidor, {"estado": situacao_atual, "tipo": "persistente"}))
            if not alertas:
                print("Nenhum novo alerta ou mudança de situação. Nada a enviar.")
                if not args.sem_email:
                    salvar_estado(caminho_estado(args), estado)
                return resultado(0, enviado=False, motivo="sem_novidade")
            print("Alerta para: " + ", ".join(f"{s['nome']} ({situacao})" for s, situacao in alertas))

        dados = {
            "empresa": empresa, "dias": args.dias, "gerado_em": agora, "tem_origem": esquema["origem"],
            "servidores": servidores, "series": buscar_tendencia(cursor, args.empresa, args.dias),
            "max_detalhes": args.max_detalhes,
            "origem_txt": {"TODOS": "Todas", "REAL": "Reais", "SIMULADO": "Simulados", "SEM_ORIGEM": "Não informada"}[args.origem],
        }
        if args.saida:
            caminho = Path(args.saida)
        else:
            nome = f"relatorio_eficiencia_{_sanitizar_nome_arquivo(empresa)}_{agora:%Y%m%d_%H%M%S}.pdf"
            caminho = Path(args.diretorio) / nome
        gerar_pdf(dados, caminho)
        print(f"PDF gerado: {caminho}")

        if args.sem_email:
            return resultado(0, pdf=str(caminho), enviado=False)
        if args.destinatarios:
            destinatarios = [e.strip() for e in args.destinatarios.split(",") if e.strip()]
        else:
            destinatarios = buscar_emails_empresa(cursor_simples, args.empresa)
        if alertas:
            tipos_alerta = {situacao["estado"] for _, situacao in alertas}
            rotulo_alerta = "sobrecarga e atenção" if len(tipos_alerta) > 1 else ("sobrecarga recorrente" if "pressao" in tipos_alerta else "atenção")
            assunto = f"SPOT | ALERTA de eficiência: {rotulo_alerta} em {len(alertas)} servidor(es) — {empresa}"
        else:
            assunto = f"SPOT | Relatório de eficiência dos recursos — {empresa} ({agora:%d/%m/%Y})"
        ok, motivo = enviar_email(destinatarios, assunto, montar_mensagem(dados, alertas), anexos=[caminho])
        if not ok:
            print("O PDF foi gerado, mas o e-mail não foi enviado.")
            return resultado(2, pdf=str(caminho), enviado=False, motivo=motivo)

        print(f"Relatório enviado por e-mail para {len(destinatarios)} usuário(s).")
        if modo == "alerta":
            for servidor, situacao in alertas:
                notificados[str(servidor["id"])] = {
                    "estado": situacao["estado"],
                    "enviado_em": agora.isoformat(timespec="seconds"),
                }
            salvar_estado(caminho_estado(args), estado)
        elif modo == "semanal":
            estado = carregar_estado(caminho_estado(args))
            estado.setdefault(str(args.empresa), {})["ultimo_semanal"] = agora.date().isoformat()
            salvar_estado(caminho_estado(args), estado)
        return resultado(0, pdf=str(caminho), enviado=True, destinatarios=len(destinatarios))
    except Exception as erro:  # noqa: BLE001
        print(f"ERRO ao gerar o relatório: {erro}", file=sys.stderr)
        return resultado(3, motivo="erro")
    finally:
        cursor.close()
        cursor_simples.close()
        conexao.close()


def agendar(args):
    """Fica rodando: confere alertas a cada --intervalo-min e envia o relatório semanal no dia/hora escolhidos."""
    dia = DIAS_SEMANA[args.dia_semana]
    print(f"Agendador ativo: alertas a cada {args.intervalo_min} min; relatório semanal: {args.dia_semana} às {args.hora:02d}h. Ctrl+C para parar.")
    while True:
        agora = dt.datetime.now()
        try:
            executar(args, "alerta")
            ultimo = carregar_estado(caminho_estado(args)).get(str(args.empresa), {}).get("ultimo_semanal")
            if agora.weekday() == dia and agora.hour >= args.hora and ultimo != agora.date().isoformat():
                executar(args, "semanal")
        except Exception as erro:  # noqa: BLE001  (o agendador não deve morrer por um ciclo com erro)
            print(f"ERRO no ciclo do agendador: {erro}", file=sys.stderr)
        time.sleep(max(60, args.intervalo_min * 60))


def main():
    parser = argparse.ArgumentParser(description="SPOT — Gera o relatório de eficiência dos recursos em PDF e envia por e-mail.")
    parser.add_argument("--empresa", type=int, default=int(os.getenv("SPOT_ID_EMPRESA", "0") or 0) or None,
                        help="id da empresa (ou defina SPOT_ID_EMPRESA no .env)")
    parser.add_argument("--modo", choices=("manual", "alerta", "semanal"), default="manual",
                        help="manual: envia agora | alerta: envia ao surgir atenção/sobrecarga | semanal: relatório periódico")
    parser.add_argument("--agendar", action="store_true", help="fica rodando: alertas a cada --intervalo-min + relatório semanal")
    parser.add_argument("--intervalo-min", type=int, default=60, help="intervalo da verificação de alertas no --agendar (mín. 1; padrão 60)")
    parser.add_argument("--dia-semana", choices=tuple(DIAS_SEMANA), default="seg", help="dia do relatório semanal no --agendar")
    parser.add_argument("--hora", type=int, choices=range(24), default=8, metavar="0-23", help="hora do relatório semanal no --agendar")
    parser.add_argument("--renotificar-dias", type=int, default=7, help="repete o aviso se a mesma situação continuar após N dias")
    parser.add_argument("--estado", help="arquivo JSON com o estado dos alertas (padrão: ao lado do script)")
    parser.add_argument("--dias", type=int, choices=(7, 14, 30), default=7, help="período analisado (padrão: 7, igual à dashboard)")
    parser.add_argument("--origem", choices=("TODOS", "REAL", "SIMULADO", "SEM_ORIGEM"), default="TODOS",
                        help="filtra pela origem dos dados (só se o banco tiver servidor.tipo_origem)")
    parser.add_argument("--destinatarios", help="e-mails separados por vírgula (padrão: usuários ativos da empresa)")
    parser.add_argument("--sem-email", action="store_true", help="gera apenas o PDF, sem enviar (e sem gravar o estado dos alertas)")
    parser.add_argument("--diretorio", default=os.getenv("SPOT_RELATORIO_DIR", "relatorios"), help="pasta de saída do PDF")
    parser.add_argument("--saida", help="caminho exato do PDF (substitui --diretorio)")
    parser.add_argument("--json", action="store_true", help="imprime uma linha final 'SPOT_RESULTADO {...}' para uso por outros programas")
    parser.add_argument("--max-detalhes", type=int, default=8, help="máximo de servidores detalhados (padrão: 8)")
    args = parser.parse_args()
    if not args.empresa:
        parser.error("informe --empresa (ou SPOT_ID_EMPRESA no .env)")
    if args.agendar:
        try:
            agendar(args)
        except KeyboardInterrupt:
            print("\nAgendador encerrado.")
        return 0
    return executar(args, args.modo)


if __name__ == "__main__":
    sys.exit(main())
