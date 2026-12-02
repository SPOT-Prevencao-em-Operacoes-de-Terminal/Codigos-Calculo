"""
Consultas e regras do relatório semanal.

ATENÇÃO: estas regras são as MESMAS da dashboard (site: src/models/historicoModel.js e
src/controllers/historicoController.js). Se uma regra mudar lá, mude aqui também,
senão o PDF e a tela vão mostrar números diferentes.

  - componentes: 1 = CPU, 2 = Disco, 3 = RAM
  - estados: Crítico >= limite | Atenção >= limite - 5 | Normal < limite - 5
  - ocorrência: alertas do mesmo servidor + componente separados por < 10 min contam como 1
  - tempo de recuperação: da ocorrência até a 1ª leitura seguinte em estado Normal
  - turnos: manhã 06-14h | tarde 14-22h | madrugada 22-06h
  - semana analisada: segunda 00h -> segunda 00h seguinte (gerada na segunda às 08h)
"""
from datetime import datetime, timedelta

import pymysql
import pymysql.cursors

# Quem recebe o relatório por e-mail (cargo gravado em usuario.cargo) — precisa estar com status Ativo
CARGOS_DESTINATARIOS = ("Administrador", "Gestor de TI")

COMPONENTES_SQL = "1, 2, 3"
MARGEM_ATENCAO = 5
JANELA_OCORRENCIA_MIN = 10

COMPONENTES = [(1, "cpu", "CPU"), (3, "ram", "Memória RAM"), (2, "disco", "Disco")]
TURNOS = [("manha", "Manhã (06h–14h)"), ("tarde", "Tarde (14h–22h)"), ("madrugada", "Madrugada (22h–06h)")]
DIAS_SEMANA = ["Segunda-feira", "Terça-feira", "Quarta-feira", "Quinta-feira", "Sexta-feira", "Sábado", "Domingo"]
DIAS_CURTOS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


# ---------------------------------------------------------------- janelas
def janela_semanal(agora: datetime) -> dict:
    """Mesma lógica do Node: semana anterior completa em relação à última segunda 08h00."""
    geracao = agora.replace(hour=8, minute=0, second=0, microsecond=0)
    geracao -= timedelta(days=agora.weekday())          # volta até a segunda-feira
    if geracao > agora:                                  # ainda não deu 08h de segunda
        geracao -= timedelta(days=7)
    fim = geracao.replace(hour=0)
    inicio = fim - timedelta(days=7)
    return {"inicio": inicio, "fim": fim, "anterior_inicio": inicio - timedelta(days=7),
            "anterior_fim": inicio, "geracao": geracao}


def _sql_data(d: datetime) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S")


def _dm(d): return d.strftime("%d/%m")
def _dma(d): return d.strftime("%d/%m/%Y")
def _hora(d): return d.strftime("%Hh%M")


# ---------------------------------------------------------------- SQL
def _turno_sql(coluna):
    return (f"CASE WHEN HOUR({coluna}) >= 6 AND HOUR({coluna}) < 14 THEN 'manha' "
            f"WHEN HOUR({coluna}) >= 14 AND HOUR({coluna}) < 22 THEN 'tarde' ELSE 'madrugada' END")


def _base_ocorrencias():
    # parâmetros: (id_empresa, inicio, fim)
    return f"""
        SELECT a.id_alerta, a.grau_alerta, l.dia_hora,
               s.id_servidor, s.hostname, l.fk_configComponente AS id_componente,
               TIMESTAMPDIFF(MINUTE, l.dia_hora, (
                   SELECT MIN(l2.dia_hora) FROM leitura l2
                   WHERE l2.fk_configServidor = l.fk_configServidor
                     AND l2.fk_configComponente = l.fk_configComponente
                     AND l2.dia_hora > l.dia_hora
                     AND l2.valor < cf.limite - {MARGEM_ATENCAO}
               )) AS min_recuperacao
        FROM alerta a
        JOIN leitura l ON l.id_leitura = a.fk_leitura
        JOIN servidor s ON s.id_servidor = l.fk_configServidor
        JOIN configuracao cf ON cf.fk_componente = l.fk_configComponente
                            AND cf.fk_servidor = l.fk_configServidor
        WHERE s.fk_empresa = %s
          AND l.fk_configComponente IN ({COMPONENTES_SQL})
          AND l.dia_hora >= %s AND l.dia_hora < %s
          AND NOT EXISTS (
              SELECT 1 FROM alerta a0
              JOIN leitura l0 ON l0.id_leitura = a0.fk_leitura
              WHERE l0.fk_configServidor = l.fk_configServidor
                AND l0.fk_configComponente = l.fk_configComponente
                AND l0.dia_hora < l.dia_hora
                AND l0.dia_hora >= DATE_SUB(l.dia_hora, INTERVAL {JANELA_OCORRENCIA_MIN} MINUTE)
          )
    """


def conectar(cfg: dict):
    return pymysql.connect(**cfg, charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor, autocommit=True)


def _q(conn, sql, params):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _geral(conn, emp, ini, fim):
    return _q(conn, f"SELECT COUNT(*) AS total, ROUND(AVG(min_recuperacao)) AS tmr FROM ({_base_ocorrencias()}) o", (emp, ini, fim))


def _por_componente(conn, emp, ini, fim):
    return _q(conn, f"SELECT id_componente, COUNT(*) AS alertas, ROUND(AVG(min_recuperacao)) AS tmr "
                    f"FROM ({_base_ocorrencias()}) o GROUP BY id_componente", (emp, ini, fim))


def _por_servidor(conn, emp, ini, fim):
    return _q(conn, f"SELECT id_servidor, hostname, COUNT(*) AS total, ROUND(AVG(min_recuperacao)) AS tmr "
                    f"FROM ({_base_ocorrencias()}) o GROUP BY id_servidor, hostname ORDER BY total DESC, hostname", (emp, ini, fim))


def _por_servidor_componente(conn, emp, ini, fim):
    return _q(conn, f"SELECT id_servidor, id_componente, COUNT(*) AS alertas "
                    f"FROM ({_base_ocorrencias()}) o GROUP BY id_servidor, id_componente", (emp, ini, fim))


def _por_dia(conn, emp, ini, fim):
    return _q(conn, f"SELECT DATE_FORMAT(dia_hora, '%%Y-%%m-%%d') AS dia, grau_alerta, COUNT(*) AS alertas "
                    f"FROM ({_base_ocorrencias()}) o GROUP BY dia, grau_alerta", (emp, ini, fim))


def _por_turno(conn, emp, ini, fim):
    return _q(conn, f"SELECT {_turno_sql('dia_hora')} AS turno, COUNT(*) AS alertas "
                    f"FROM ({_base_ocorrencias()}) o GROUP BY turno", (emp, ini, fim))


def _consumo_por_turno(conn, emp, ini, fim):
    return _q(conn, f"""
        SELECT {_turno_sql('l.dia_hora')} AS turno, l.fk_configComponente AS id_componente,
               ROUND(AVG(l.valor), 1) AS media
        FROM leitura l JOIN servidor s ON s.id_servidor = l.fk_configServidor
        WHERE s.fk_empresa = %s AND l.fk_configComponente IN ({COMPONENTES_SQL})
          AND l.dia_hora >= %s AND l.dia_hora < %s
        GROUP BY turno, l.fk_configComponente""", (emp, ini, fim))


# ---------------------------------------------------------------- utilitários
def _int(v):
    return None if v is None else int(v)


def _pct(parte, total):
    return int(parte / total * 1000 + 0.5) / 10 if total > 0 else 0


def _chave_grau(grau):
    return "criticos" if str(grau or "").lower().startswith("cr") else "atencao"


def _montar_turnos(linhas):
    turnos = {"manha": {}, "tarde": {}, "madrugada": {}}
    for l in linhas:
        comp = next((c for c in COMPONENTES if c[0] == int(l["id_componente"])), None)
        if comp and l["turno"] in turnos:
            turnos[l["turno"]][comp[1]] = float(l["media"])
    melhor = None
    for chave, nome in TURNOS:
        vals = [turnos[chave][k] for k in ("cpu", "ram", "disco") if k in turnos[chave]]
        if not vals:
            continue
        media = sum(vals) / len(vals)
        if melhor is None or media > melhor["media"]:
            melhor = {"chave": chave, "nome": nome, "media": media,
                      "cpu": turnos[chave].get("cpu"), "ram": turnos[chave].get("ram"), "disco": turnos[chave].get("disco")}
    return turnos, melhor


# ---------------------------------------------------------------- dados do relatório
def montar_dados(conn, id_empresa: int, janela: dict) -> dict:
    ini, fim = _sql_data(janela["inicio"]), _sql_data(janela["fim"])
    a_ini, a_fim = _sql_data(janela["anterior_inicio"]), _sql_data(janela["anterior_fim"])

    geral = (_geral(conn, id_empresa, ini, fim) or [{"total": 0, "tmr": None}])[0]
    geral_ant = (_geral(conn, id_empresa, a_ini, a_fim) or [{"total": 0, "tmr": None}])[0]
    por_comp = _por_componente(conn, id_empresa, ini, fim)
    por_srv = _por_servidor(conn, id_empresa, ini, fim)
    por_srv_ant = _por_servidor(conn, id_empresa, a_ini, a_fim)
    por_srv_comp = _por_servidor_componente(conn, id_empresa, ini, fim)
    por_dia = _por_dia(conn, id_empresa, ini, fim)
    por_turno = _por_turno(conn, id_empresa, ini, fim)
    consumo = _consumo_por_turno(conn, id_empresa, ini, fim)

    total = int(geral["total"])
    tmr_geral = _int(geral["tmr"])

    componentes = []
    for cid, chave, nome in COMPONENTES:
        linha = next((x for x in por_comp if int(x["id_componente"]) == cid), None)
        alertas = int(linha["alertas"]) if linha else 0
        componentes.append({"chave": chave, "nome": nome, "alertas": alertas,
                            "percentual": _pct(alertas, total), "tmr": _int(linha["tmr"]) if linha else None})

    dias = []
    for i in range(7):
        d = janela["inicio"] + timedelta(days=i)
        item = {"data": d.strftime("%Y-%m-%d"), "rotulo": DIAS_CURTOS[d.weekday()], "dataCurta": _dm(d),
                "diaSemana": DIAS_SEMANA[d.weekday()], "criticos": 0, "atencao": 0}
        for x in por_dia:
            if x["dia"] == item["data"]:
                item[_chave_grau(x["grau_alerta"])] += int(x["alertas"])
        item["total"] = item["criticos"] + item["atencao"]
        dias.append(item)
    total_crit = sum(d["criticos"] for d in dias)
    total_aten = sum(d["atencao"] for d in dias)
    dia_top = max(dias, key=lambda d: d["total"])
    dia_crit = max(dias, key=lambda d: d["criticos"])

    turno_top = None
    for chave, nome in TURNOS:
        linha = next((x for x in por_turno if x["turno"] == chave), None)
        qtd = int(linha["alertas"]) if linha else 0
        if qtd > 0 and (turno_top is None or qtd > turno_top["alertas"]):
            turno_top = {"chave": chave, "nome": nome, "alertas": qtd, "percentual": _pct(qtd, total)}

    comp_tmr = None
    com_tmr = sorted([c for c in componentes if c["tmr"] is not None], key=lambda c: -c["tmr"])
    if com_tmr:
        comp_tmr = {"nome": com_tmr[0]["nome"], "tmr": com_tmr[0]["tmr"]}

    srv_top = por_srv[0] if por_srv else None
    srv_top_ant = next((x for x in por_srv_ant if srv_top and x["id_servidor"] == srv_top["id_servidor"]), None)

    tabela = []
    for s in por_srv:
        linha = {"hostname": s["hostname"], "cpu": 0, "ram": 0, "disco": 0, "total": int(s["total"]), "tmr": _int(s["tmr"])}
        for c in por_srv_comp:
            if c["id_servidor"] == s["id_servidor"]:
                comp = next((x for x in COMPONENTES if x[0] == int(c["id_componente"])), None)
                if comp:
                    linha[comp[1]] = int(c["alertas"])
        tabela.append(linha)

    turnos, turno_maior = _montar_turnos(consumo)
    ultimo = janela["fim"] - timedelta(days=1)
    return {
        "periodo": {
            "rotulo": f"{DIAS_CURTOS[janela['inicio'].weekday()]} {_dm(janela['inicio'])} a "
                      f"{DIAS_CURTOS[ultimo.weekday()]} {_dma(ultimo)}",
            "anterior": f"{_dm(janela['anterior_inicio'])} a {_dm(janela['anterior_fim'] - timedelta(days=1))}",
            "geradoEm": f"{_dma(janela['geracao'])} às {_hora(janela['geracao'])}",
        },
        "kpis": {
            "tmrGeral": tmr_geral, "tmrGeralAnterior": _int(geral_ant["tmr"]),
            "componenteMaiorTmr": comp_tmr,
            "servidorMaisAlertas": ({"hostname": srv_top["hostname"], "alertas": int(srv_top["total"]),
                                     "percentual": _pct(int(srv_top["total"]), total),
                                     "anterior": int(srv_top_ant["total"]) if srv_top_ant else 0} if srv_top else None),
            "diaMaisAlertas": ({"diaSemana": dia_top["diaSemana"], "data": dia_top["dataCurta"], "alertas": dia_top["total"],
                                "percentual": _pct(dia_top["total"], total), "criticos": dia_top["criticos"]}
                               if dia_top["total"] > 0 else None),
        },
        "resumo": {
            "total": total, "criticos": total_crit, "atencao": total_aten, "turnoMaisAlertas": turno_top,
            "picoCriticos": ({"diaSemana": dia_crit["diaSemana"], "data": dia_crit["dataCurta"], "qtd": dia_crit["criticos"]}
                             if dia_crit["criticos"] > 0 else None),
        },
        "alertasPorDia": dias,
        "componentes": componentes,
        "tmrServidores": sorted([{"hostname": s["hostname"], "tmr": int(s["tmr"]), "alertas": int(s["total"])}
                                 for s in por_srv if s["tmr"] is not None], key=lambda x: -x["tmr"]),
        "servidores": tabela,
        "turnos": turnos,
        "turnoMaiorUso": turno_maior,
    }


# ---------------------------------------------------------------- empresas e destinatários
def listar_empresas(conn, so_esta=None):
    sql = ("SELECT e.id_empresa, e.nome_fantasia FROM empresa e "
           "WHERE EXISTS (SELECT 1 FROM servidor s WHERE s.fk_empresa = e.id_empresa)")
    params = ()
    if so_esta:
        sql += " AND e.id_empresa = %s"
        params = (so_esta,)
    return _q(conn, sql + " ORDER BY e.id_empresa", params)


def listar_destinatarios(conn, id_empresa):
    """Usuários da MESMA empresa, com cargo Administrador ou Gestor de TI e status Ativo, com e-mail cadastrado."""
    marcadores = ", ".join(["%s"] * len(CARGOS_DESTINATARIOS))
    return _q(conn, f"""
        SELECT DISTINCT u.nome, c.contatocol AS email
        FROM usuario u
        JOIN contato c ON c.fk_usuario = u.id_usuario
        JOIN tipo_contato tc ON tc.idtipo_contato = c.fk_tipo_contato
        WHERE u.fk_empresa = %s AND u.cargo IN ({marcadores}) AND u.status = 'Ativo'
          AND tc.nome = 'E-mail'""", (id_empresa, *CARGOS_DESTINATARIOS))


# ---------------------------------------------------------------- tabela relatorio
def buscar_relatorio(conn, id_empresa, periodo_inicio):
    r = _q(conn, "SELECT id_relatorio, enviado_em, nome_arquivo, arquivo FROM relatorio "
                 "WHERE fk_empresa = %s AND tipo = 'semanal' AND periodo_inicio = %s", (id_empresa, _sql_data(periodo_inicio)))
    return r[0] if r else None


def apagar_relatorio(conn, id_relatorio):
    _q(conn, "DELETE FROM relatorio WHERE id_relatorio = %s", (id_relatorio,))


def salvar_relatorio(conn, id_empresa, janela, nome_arquivo, pdf_bytes):
    with conn.cursor() as cur:
        cur.execute("INSERT INTO relatorio (fk_empresa, tipo, periodo_inicio, periodo_fim, gerado_em, nome_arquivo, arquivo) "
                    "VALUES (%s, 'semanal', %s, %s, %s, %s, %s)",
                    (id_empresa, _sql_data(janela["inicio"]), _sql_data(janela["fim"]),
                     _sql_data(janela["geracao"]), nome_arquivo, pdf_bytes))
        return cur.lastrowid


def marcar_enviado(conn, id_relatorio, quando: datetime):
    _q(conn, "UPDATE relatorio SET enviado_em = %s WHERE id_relatorio = %s", (_sql_data(quando), id_relatorio))
