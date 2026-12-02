import datetime as dt
import logging
import os
import platform
import sys
import time
import mysql.connector
import psutil as p

# ==============================================================================
# CONFIGURAÇÃO DE LOGS E BANCO DE DADOS
# ==============================================================================
LOG_ARQUIVO = "monitoramento_cpu_tos.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_ARQUIVO, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("SPOT_CPU_TOS")

DB_CONFIG = {
    "host": "localhost",
    "port": 3306,
    "user": "user_SPOT",
    "password": "Spot2026!",
    "database": "spot_bd",
}

INTERVALO_SEGUNDOS = 10
ID_COMPONENTE_QTD_CORES = 20
ID_COMPONENTE_IOWAIT = 21
ID_COMPONENTE_LOAD_1M = 22
ID_COMPONENTE_BASE_CORE = 50


def conectar_banco():
    """Abre conexão com o banco spot_bd e retorna (conexao, cursor)."""
    conexao = mysql.connector.connect(**DB_CONFIG)
    cursor = conexao.cursor()
    return conexao, cursor


# ==============================================================================
# 1. BUSCA DO SERVIDOR 1 E LOG DE NÃO ENCONTRADO
# ==============================================================================
def obter_uuid_maquina():
    """Obtém o UUID/machine-id do servidor (argumento CLI ou /etc/machine-id no Linux)."""
    if len(sys.argv) > 1 and sys.argv[1].strip():
        return sys.argv[1].strip()

    sistema = platform.system()
    if sistema == "Linux":
        caminhos = ["/etc/machine-id", "/var/lib/dbus/machine-id"]
        for caminho in caminhos:
            if os.path.exists(caminho):
                with open(caminho, "r", encoding="utf-8") as arquivo:
                    identificador = arquivo.read().strip()
                if identificador:
                    return identificador

    return None


def buscar_servidor_alvo(cursor):
    """
    Busca o servidor 1 na tabela `servidor`.
    Se não encontrar, gera log claro de servidor não achado e retorna None.
    """
    uuid_maquina = obter_uuid_maquina()

    try:
        if uuid_maquina:
            sql_uuid = "SELECT id_servidor, hostname FROM servidor WHERE id_servidor = 1 OR uuid = %s LIMIT 1"
            cursor.execute(sql_uuid, (uuid_maquina,))
        else:
            sql_id = "SELECT id_servidor, hostname FROM servidor WHERE id_servidor = 1 LIMIT 1"
            cursor.execute(sql_id)

        resultado = cursor.fetchone()
        if not resultado:
            logger.error(
                "SERVIDOR NÃO ACHADO: Nenhum registro encontrado para o servidor 1 "
                "(uuid informado/detectado: %s). Encerrando o script com segurança.",
                uuid_maquina or "não disponível",
            )
            return None

        id_servidor, hostname = resultado
        logger.info("Servidor localizado com sucesso -> id_servidor=%s | hostname=%s", id_servidor, hostname)
        return id_servidor

    except mysql.connector.Error as erro:
        logger.error("Erro ao consultar a tabela `servidor`: %s", erro)
        return None


# ==============================================================================
# FUNÇÕES AUXILIARES DE COMPONENTE, CONFIGURAÇÃO, LEITURA E ALERTA
# ==============================================================================
def garantir_componente_com_id(cursor, conexao, id_componente, nome, unidade_medida):
    """Garante que o componente exista na tabela `componente` com o ID especificado."""
    sql_check = "SELECT id_componente FROM componente WHERE id_componente = %s"
    cursor.execute(sql_check, (id_componente,))
    if cursor.fetchone() is None:
        sql_insert = """
            INSERT INTO componente (id_componente, nome, unidade_medida)
            VALUES (%s, %s, %s)
        """
        cursor.execute(sql_insert, (id_componente, nome, unidade_medida))
        conexao.commit()


def garantir_configuracao(cursor, conexao, fk_componente, fk_servidor, limite, classificacao):
    """Garante que a configuração exista na tabela `configuracao` sem duplicar PK."""
    sql_check = """
        SELECT limite FROM configuracao
        WHERE fk_componente = %s AND fk_servidor = %s
    """
    cursor.execute(sql_check, (fk_componente, fk_servidor))
    existente = cursor.fetchone()

    if existente is None:
        sql_insert = """
            INSERT INTO configuracao (fk_componente, fk_servidor, limite, classificacao)
            VALUES (%s, %s, %s, %s)
        """
        cursor.execute(sql_insert, (fk_componente, fk_servidor, float(limite), classificacao))
        conexao.commit()
        return float(limite)

    return float(existente[0])


def registrar_leitura(cursor, conexao, valor, dia_hora, fk_config_componente, fk_config_servidor):
    """Insere um registro na tabela `leitura` e retorna o `id_leitura` gerado."""
    sql = """
        INSERT INTO leitura (valor, dia_hora, fk_configComponente, fk_configServidor)
        VALUES (%s, %s, %s, %s)
    """
    cursor.execute(sql, (float(valor), dia_hora, int(fk_config_componente), int(fk_config_servidor)))
    conexao.commit()
    return cursor.lastrowid


def registrar_alerta_critico(cursor, conexao, id_leitura, grau="CRITICO"):
    """Insere um registro na tabela `alerta` vinculado à leitura crítica."""
    grau_truncado = str(grau)[:10]
    sql = """
        INSERT INTO alerta (grau_alerta, fk_leitura)
        VALUES (%s, %s)
    """
    cursor.execute(sql, (grau_truncado, int(id_leitura)))
    conexao.commit()


# ==============================================================================
# 2, 3, 4, 5. PREPARAÇÃO DAS CONFIGURAÇÕES E CAPTURA DE MÉTRICAS
# ==============================================================================
def preparar_estrutura_monitoramento(cursor, conexao, fk_servidor, qtd_cores):
    """
    Prepara configurações base, registra a quantidade total de CPUs uma única vez
    e roda o loop `while` para cadastrar cada core a partir do id_componente = 50.
    """
    agora_inicial = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 2. Quantidade total de cores (componente 20, limite 1000) - capturada/registrada 1 vez
    garantir_componente_com_id(cursor, conexao, ID_COMPONENTE_QTD_CORES, "Quantidade de CPUs", "cores")
    limite_qtd_cores = garantir_configuracao(
        cursor,
        conexao,
        ID_COMPONENTE_QTD_CORES,
        fk_servidor,
        1000.0,
        "Quantida de cpu´s",
    )

    # Registra a quantidade de CPUs na tabela `leitura` apenas uma vez na inicialização
    sql_check_qtd = """
        SELECT id_leitura FROM leitura
        WHERE fk_configComponente = %s AND fk_configServidor = %s
        LIMIT 1
    """
    cursor.execute(sql_check_qtd, (ID_COMPONENTE_QTD_CORES, fk_servidor))
    if cursor.fetchone() is None:
        registrar_leitura(cursor, conexao, qtd_cores, agora_inicial, ID_COMPONENTE_QTD_CORES, fk_servidor)
        logger.info("Quantidade total de CPUs (%d) registrada uma única vez na tabela `leitura`.", qtd_cores)
    else:
        logger.info("Quantidade total de CPUs (%d) já registrada anteriormente; usando como referência.", qtd_cores)

    # 3. Loop `while` para cada core (id_componente = 50 + indice)
    limites_cores = {}
    indice = 0
    while indice < qtd_cores:
        id_comp_core = ID_COMPONENTE_BASE_CORE + indice
        nome_core = f"CPU Core {indice}"
        classificacao_core = f"Alerta - Uso alto no Core {indice}"

        garantir_componente_com_id(cursor, conexao, id_comp_core, nome_core, "%")
        limite_core = garantir_configuracao(
            cursor,
            conexao,
            id_comp_core,
            fk_servidor,
            70.0,
            classificacao_core,
        )
        limites_cores[indice] = (id_comp_core, nome_core, limite_core)
        indice += 1

    # 4. Métrica iowait (componente 21, limite 15.0)
    garantir_componente_com_id(cursor, conexao, ID_COMPONENTE_IOWAIT, "CPU IOWait", "%")
    limite_iowait = garantir_configuracao(
        cursor,
        conexao,
        ID_COMPONENTE_IOWAIT,
        fk_servidor,
        15.0,
        "Critico - Espera de I/O (iowait)",
    )

    # 5. Métrica Load Average 1m baseada na quantidade de cores (componente 22, limite = qtd_cores)
    limite_load_padrao = float(qtd_cores)
    garantir_componente_com_id(cursor, conexao, ID_COMPONENTE_LOAD_1M, "Load Average 1m", "load")
    limite_load_1m = garantir_configuracao(
        cursor,
        conexao,
        ID_COMPONENTE_LOAD_1M,
        fk_servidor,
        limite_load_padrao,
        "Critico - Load 1m acima dos nucleos",
    )

    return {
        "qtd_cores": (ID_COMPONENTE_QTD_CORES, "Quantidade de CPUs", limite_qtd_cores),
        "cores": limites_cores,
        "iowait": (ID_COMPONENTE_IOWAIT, "CPU IOWait", limite_iowait),
        "load_1m": (ID_COMPONENTE_LOAD_1M, "Load Average 1m", limite_load_1m),
    }


def executar_ciclo_monitoramento(cursor, conexao, fk_servidor, qtd_cores, metadados):
    """
    Captura uso por core (via loop `while`), `iowait` e `Load Average` a cada 10s,
    usando `qtd_cores` apenas como referência, registra em `leitura` e gera `alerta` se crítico.
    """
    agora = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    leituras_registradas = []

    # 3. Captura uso individual por core e registra usando loop `while`
    uso_por_core = p.cpu_percent(percpu=True, interval=None)
    indice = 0
    while indice < qtd_cores and indice < len(uso_por_core):
        id_comp_core, nome_core, lim_core = metadados["cores"][indice]
        valor_core = float(uso_por_core[indice])

        id_leitura_core = registrar_leitura(cursor, conexao, valor_core, agora, id_comp_core, fk_servidor)
        leituras_registradas.append((nome_core, valor_core, lim_core, id_leitura_core))
        indice += 1

    # 4. Captura iowait e registra na tabela `leitura`
    id_comp_io, nome_io, lim_io = metadados["iowait"]
    valor_iowait = float(p.cpu_times_percent().iowait)
    id_leitura_io = registrar_leitura(cursor, conexao, valor_iowait, agora, id_comp_io, fk_servidor)
    leituras_registradas.append((nome_io, valor_iowait, lim_io, id_leitura_io))

    # 5. Captura Load Average (1m) comparando com a quantidade de cores e registra em `leitura`
    id_comp_load, nome_load, _ = metadados["load_1m"]
    limite_load_atual = garantir_configuracao(
        cursor,
        conexao,
        id_comp_load,
        fk_servidor,
        float(qtd_cores),
        "Critico - Load 1m acima dos nucleos",
    )
    load_1m, _, _ = p.getloadavg()
    valor_load_1m = float(load_1m)
    id_leitura_load = registrar_leitura(cursor, conexao, valor_load_1m, agora, id_comp_load, fk_servidor)
    leituras_registradas.append((nome_load, valor_load_1m, limite_load_atual, id_leitura_load))

    # 6. Verificação de limites e registro na tabela `alerta` ao final do ciclo
    alertas_gerados = 0
    for nome_metrica, valor_capturado, limite_regra, id_leitura in leituras_registradas:
        if valor_capturado >= limite_regra:
            registrar_alerta_critico(cursor, conexao, id_leitura, grau="CRITICO")
            alertas_gerados += 1
            logger.warning(
                "CRÍTICO | %s=%.2f (limite=%.2f) -> leitura_id=%s registrada em `alerta`.",
                nome_metrica,
                valor_capturado,
                limite_regra,
                id_leitura,
            )

    logger.info(
        "Ciclo [%s] concluído | Ref. Cores=%d | iowait=%.2f%% | Load1m=%.2f (lim=%.2f) | Alertas críticos=%d",
        agora,
        qtd_cores,
        valor_iowait,
        valor_load_1m,
        limite_load_atual,
        alertas_gerados,)

# ==============================================================================
# LOOP PRINCIPAL A CADA 10 SEGUNDOS
# ==============================================================================
def iniciar_monitoramento():
    """Inicializa conexão, valida servidor 1 e executa o loop de 10 em 10 segundos."""
    conexao = None
    cursor = None

    try:
        conexao, cursor = conectar_banco()
        fk_servidor = buscar_servidor_alvo(cursor)

        if fk_servidor is None:
            return

        qtd_cores = p.cpu_count(logical=True) or 1
        metadados = preparar_estrutura_monitoramento(cursor, conexao, fk_servidor, qtd_cores)

        # Baseline inicial para que `cpu_percent(percpu=True, interval=None)` retorne deltas reais
        p.cpu_percent(percpu=True, interval=None)
        time.sleep(1)

        logger.info(
            "Monitoramento de CPU/IOWait/Load iniciado para servidor=%s (cores=%d) a cada %ds.",
            fk_servidor,
            qtd_cores,
            INTERVALO_SEGUNDOS,
        )

        while True:
            inicio_ciclo = time.monotonic()
            executar_ciclo_monitoramento(cursor, conexao, fk_servidor, qtd_cores, metadados)

            tempo_decorrido = time.monotonic() - inicio_ciclo
            tempo_espera = max(0.0, INTERVALO_SEGUNDOS - tempo_decorrido)
            time.sleep(tempo_espera)

    except KeyboardInterrupt:
        logger.info("Monitoramento encerrado manualmente pelo usuário.")
    except mysql.connector.Error as erro_db:
        logger.error("Erro de banco de dados durante o monitoramento: %s", erro_db)
    except Exception as erro:
        logger.exception("Erro inesperado durante o monitoramento: %s", erro)
    finally:
        if cursor is not None:
            cursor.close()
        if conexao is not None and conexao.is_connected():
            conexao.close()
            logger.info("Conexão com o banco encerrada.")


if __name__ == "__main__":
    iniciar_monitoramento()
