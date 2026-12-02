from dotenv import load_dotenv

load_dotenv()

"""Configurações do relatório semanal (tudo vem de variáveis de ambiente / arquivo .env)."""
import os

try:  # opcional: lê o arquivo .env se python-dotenv estiver instalado
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _env(nome, padrao=None):
    valor = os.environ.get(nome, padrao)
    if valor is None:
        raise RuntimeError(f"Variável de ambiente obrigatória não definida: {nome}")
    return valor


# Banco (o MESMO MySQL usado pelo site)
DB = {
    "host": _env("DB_HOST", "127.0.0.1"),
    "port": int(_env("DB_PORT", "3306")),
    "user": _env("DB_USER"),
    "password": _env("DB_PASSWORD"),
    "database": _env("DB_DATABASE", "spot_bd"),
}

# E-mail (SMTP). SMTP_MODO: starttls (porta 587) | ssl (porta 465) | nenhum
SMTP = {
    "host": _env("SMTP_HOST", "smtp.gmail.com"),
    "port": int(_env("SMTP_PORT", "587")),
    "usuario": os.environ.get("SMTP_USUARIO", ""),
    "senha": os.environ.get("SMTP_SENHA", ""),
    "remetente": _env("SMTP_REMETENTE", "SPOT <no-reply@spot.com>"),
    "modo": _env("SMTP_MODO", "starttls").lower(),
}

# Logo opcional no cabeçalho do PDF (PNG com fundo transparente, de preferência branca)
LOGO_PATH = os.environ.get("LOGO_PATH", "")
