import argparse
import os
import platform
from pathlib import Path

import mysql.connector
import psutil


def uuid_linux():
    for caminho in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        arquivo = Path(caminho)
        if arquivo.exists():
            valor = arquivo.read_text(encoding="utf-8").strip()
            if valor:
                return valor
    return None


def disco_raiz():
    if platform.system() == "Windows":
        return os.environ.get("SystemDrive", "C:") + "\\"
    return "/"


def main():
    parser = argparse.ArgumentParser(description="Atualiza capacidade física no SPOT")
    parser.add_argument("--uuid", default=None, help="UUID igual ao campo servidor.UUID")
    args = parser.parse_args()

    uuid = args.uuid or uuid_linux()
    if not uuid:
        raise SystemExit("Informe --uuid com o valor cadastrado em servidor.UUID.")

    config = {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "3306")),
        "user": os.getenv("DB_USER", "user_SPOT"),
        "password": os.getenv("DB_PASSWORD"),
        "database": os.getenv("DB_DATABASE", "spot_bd"),
    }
    if not config["password"]:
        raise SystemExit("Defina DB_PASSWORD no ambiente antes de executar.")

    cpu_logicos = psutil.cpu_count(logical=True)
    ram_total_bytes = int(psutil.virtual_memory().total)
    mount = disco_raiz()
    disco_total_bytes = int(psutil.disk_usage(mount).total)
    if not cpu_logicos:
        raise SystemExit("Não foi possível obter a quantidade de CPUs lógicas.")

    conexao = mysql.connector.connect(**config)
    try:
        cursor = conexao.cursor()
        cursor.execute("SELECT id_servidor FROM servidor WHERE UUID = %s", (uuid,))
        servidor = cursor.fetchone()
        if not servidor:
            raise SystemExit("UUID não encontrado em servidor.UUID; confira o identificador cadastrado.")

        gib = 1024 ** 3
        capacidades = [
            (servidor[0], 1, cpu_logicos, "núcleos lógicos", None),
            (servidor[0], 2, disco_total_bytes / gib, "GiB", mount),
            (servidor[0], 3, ram_total_bytes / gib, "GiB", None),
        ]
        cursor.executemany(
            """INSERT INTO capacidade_servidor_componente
                   (fk_servidor, fk_componente, capacidade_fisica,
                    unidade_capacidade, identificador_capacidade)
               VALUES (%s, %s, %s, %s, %s)
               ON DUPLICATE KEY UPDATE
                   capacidade_fisica = VALUES(capacidade_fisica),
                   unidade_capacidade = VALUES(unidade_capacidade),
                   identificador_capacidade = VALUES(identificador_capacidade)""",
            capacidades,
        )
        conexao.commit()
        print(f"Inventário de capacidade atualizado para servidor {servidor[0]}.")
        print("Foram registrados CPU lógico, RAM total e disco raiz; nenhuma leitura periódica foi inserida.")
        print("Capacidade física de rede permanece indisponível no coletor atual.")
    finally:
        conexao.close()


if __name__ == "__main__":
    main()
