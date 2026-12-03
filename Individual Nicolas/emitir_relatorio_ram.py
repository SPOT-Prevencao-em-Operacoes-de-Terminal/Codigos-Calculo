#!/usr/bin/env python3
import argparse
import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    # Garante leitura do .env da pasta do script mesmo se executado de outro diretório
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

from script_captura_nicolas import (
    conectar_banco,
    gerar_e_enviar_relatorio_ram,
    obter_id_maquina,
    obter_uuid_maquina,
)


def main():
    parser = argparse.ArgumentParser(
        description="SPOT — Emite imediatamente o relatório diário de Memória RAM em PDF."
    )
    parser.add_argument(
        "uuid_posicional",
        nargs="?",
        help="UUID do servidor (opcional; substitui o /etc/machine-id local).",
    )
    parser.add_argument(
        "--uuid",
        dest="uuid_flag",
        help="UUID do servidor (alternativa explícita ao argumento posicional).",
    )
    parser.add_argument(
        "--sem-email",
        action="store_true",
        help="Gera apenas o PDF localmente sem enviar por e-mail.",
    )
    parser.add_argument(
        "--diretorio",
        default=os.getenv("SPOT_RELATORIO_DIR", "relatorios"),
        help="Pasta onde o PDF será salvo (padrão: relatorios).",
    )
    args = parser.parse_args()

    uuid_informado = args.uuid_flag or args.uuid_posicional
    uuid_maquina = obter_uuid_maquina(uuid_informado)

    conexao = conectar_banco()
    cursor = conexao.cursor()

    try:
        fk_maquina = obter_id_maquina(cursor, uuid_maquina)
        caminho_pdf, enviado = gerar_e_enviar_relatorio_ram(
            cursor,
            fk_maquina,
            diretorio_saida=args.diretorio,
            enviar_por_email=not args.sem_email,
        )
        status_email = "enviado por e-mail" if enviado else "salvo apenas localmente"
        print(f"Concluído! Relatório diário ({status_email}): {caminho_pdf}")
    finally:
        cursor.close()
        conexao.close()


if __name__ == "__main__":
    main()