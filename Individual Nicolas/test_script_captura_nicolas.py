import datetime as dt
import os
import re
import tempfile
import unittest
import zlib
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import script_captura_nicolas as scn


class FakeCursor:
    """Cursor em memória que responde às queries do spot_bd usadas nos testes."""

    def __init__(self, incluir_dados=True):
        self.incluir_dados = incluir_dados
        self.lastrowid = 0
        self.insercoes_leitura = []
        self.insercoes_alerta = []
        self._resultados = []

    def execute(self, sql, params=None):
        sql_norm = " ".join(sql.split()).lower()

        if sql_norm.startswith("insert into leitura"):
            self.lastrowid += 1
            self.insercoes_leitura.append((self.lastrowid, params))
            self._resultados = []
        elif sql_norm.startswith("insert into alerta"):
            self.insercoes_alerta.append(params)
            self._resultados = []
        elif "from servidor where id_servidor" in sql_norm:
            self._resultados = [(1, "srv-terminal-01", "Linux Ubuntu 24.04", "Santos - T1", 10)]
        elif "select distinct c.contatocol" in sql_norm:
            self._resultados = [("infra@spot.com.br",), ("nicolas@spot.com.br",)]
        elif "select fk_componente, limite from configuracao" in sql_norm:
            self._resultados = [
                (7, Decimal("13.60")),
                (8, Decimal("2.40")),
                (9, Decimal("9.60")),
                (10, Decimal("20.00")),
                (11, Decimal("2.00")),
                (12, Decimal("8192.00")),
            ]
        elif "from componente c left join configuracao cfg" in sql_norm:
            self._resultados = [
                (3, "RAM - Porcentagem", "%", Decimal("85.00")),
                (7, "RAM Usada", "GB", Decimal("13.60")),
                (8, "RAM Disponível", "GB", Decimal("2.40")),
                (9, "RAM Cache/Buffers", "GB", Decimal("9.60")),
                (10, "Swap Uso", "%", Decimal("20.00")),
                (11, "Swap Usado", "GB", Decimal("2.00")),
                (12, "Maior Processo RAM", "MB", Decimal("4096.00")),
            ]
        elif "from leitura where fk_configservidor" in sql_norm:
            if not self.incluir_dados:
                self._resultados = []
                return
            comp_id = params[1]
            agora = dt.datetime(2026, 12, 1, 11, 30, 0)
            base_por_comp = {
                3: 78.0,
                7: 11.2,
                8: 2.1 if comp_id == 8 else 4.8,
                9: 3.1,
                10: 24.5,
                11: 1.2,
                12: 2450.0,
            }
            base = base_por_comp.get(comp_id, 10.0)
            # Retorna em ordem DESC como o SQL real faz
            self._resultados = [
                (
                    round(base + ((10 - i) * 0.15), 2),
                    agora - dt.timedelta(seconds=i * 5),
                )
                for i in range(15)
            ]
        elif "from alerta a join leitura l" in sql_norm:
            if not self.incluir_dados:
                self._resultados = []
                return
            agora = dt.datetime(2026, 12, 1, 11, 29, 30)
            self._resultados = [
                (101, "Crítico", Decimal("2.10"), agora, 8, "RAM Disponível", "GB", Decimal("2.40")),
                (100, "Atenção", Decimal("24.50"), agora - dt.timedelta(minutes=2), 10, "Swap Uso", "%", Decimal("20.00")),
            ]
        else:
            self._resultados = []

    def fetchone(self):
        return self._resultados[0] if self._resultados else None

    def fetchall(self):
        return list(self._resultados)


class FakeConnection:
    def __init__(self):
        self.commits = 0

    def is_connected(self):
        return True

    def commit(self):
        self.commits += 1

    def ping(self, reconnect=True, attempts=3, delay=2):
        return None


class TestScriptCapturaNicolas(unittest.TestCase):
    def test_classificar_estado_regra_invertida_componente_8(self):
        # Suporta Decimal vindo do MySQL sem erro de tipo
        self.assertEqual(scn.classificar_estado(8, 2.40, Decimal("2.40"), "GB"), "Crítico")
        self.assertEqual(scn.classificar_estado(8, 1.80, Decimal("2.40"), "GB"), "Crítico")
        # 2.40 * 1.25 = 3.00 -> faixa de atenção
        self.assertEqual(scn.classificar_estado(8, 2.80, Decimal("2.40"), "GB"), "Atenção")
        self.assertEqual(scn.classificar_estado(8, 3.50, Decimal("2.40"), "GB"), "Normal")

    def test_classificar_estado_regra_padrao_e_porcentagem(self):
        # Percentual (Swap 10 / RAM 3): atenção em limite - 5.0
        self.assertEqual(scn.classificar_estado(10, 14.9, Decimal("20.0"), "%"), "Normal")
        self.assertEqual(scn.classificar_estado(10, 15.0, Decimal("20.0"), "%"), "Atenção")
        self.assertEqual(scn.classificar_estado(10, 20.0, Decimal("20.0"), "%"), "Crítico")

        # GB/MB: atenção em limite * 0.90
        self.assertEqual(scn.classificar_estado(7, 8.9, Decimal("10.0"), "GB"), "Normal")
        self.assertEqual(scn.classificar_estado(7, 9.0, Decimal("10.0"), "GB"), "Atenção")
        self.assertEqual(scn.classificar_estado(7, 10.5, Decimal("10.0"), "GB"), "Crítico")

    def test_coletar_metricas_ram_reais(self):
        leituras_6, resumo = scn.coletar_metricas_ram(incluir_ram_pct=False)
        ids_6 = [item[1] for item in leituras_6]
        self.assertEqual(ids_6, [7, 8, 9, 10, 11, 12])
        self.assertGreater(resumo["ram_usada_gb"], 0)
        self.assertGreaterEqual(resumo["maior_proc_mb"], 0)

        leituras_7, _ = scn.coletar_metricas_ram(incluir_ram_pct=True)
        ids_7 = [item[1] for item in leituras_7]
        self.assertEqual(ids_7, [3, 7, 8, 9, 10, 11, 12])

    def test_obter_uuid_maquina(self):
        self.assertEqual(scn.obter_uuid_maquina("uuid-custom-123"), "uuid-custom-123")
        uuid_local = scn.obter_uuid_maquina()
        self.assertTrue(bool(uuid_local))

    def test_insert_leitura_ciclo_unico_e_alerta(self):
        cursor = FakeCursor()
        conexao = FakeConnection()

        metricas_forcadas = (
            [
                (14.0, 7, "RAM Usada", "GB"),          # >= 13.60 -> Crítico
                (1.9, 8, "RAM Disponível", "GB"),      # <= 2.40 -> Crítico (regra invertida)
                (2.0, 9, "RAM Cache/Buffers", "GB"),   # Normal
                (18.0, 10, "Swap Uso", "%"),           # >= 15.0 -> Atenção
                (0.5, 11, "Swap Usado", "GB"),         # Normal
                (1024.0, 12, "Maior Processo RAM", "MB"),
            ],
            {
                "ram_pct": 88.0,
                "ram_usada_gb": 14.0,
                "ram_disp_gb": 1.9,
                "ram_cache_gb": 2.0,
                "swap_pct": 18.0,
                "swap_usado_gb": 0.5,
                "maior_proc_mb": 1024.0,
                "maior_proc_desc": "python.exe (PID 123)",
            },
        )

        with patch.object(scn, "coletar_metricas_ram", return_value=metricas_forcadas), \
             patch.object(scn, "enviar_email", return_value=True) as mock_email:
            scn.insert_leitura(
                conexao,
                cursor,
                fk_maquina=1,
                hostname_servidor="srv-terminal-01",
                fk_empresa=10,
                intervalo_seg=0,
                max_ciclos=1,
            )

        self.assertEqual(len(cursor.insercoes_leitura), 6)
        # Componentes 7 (Crítico), 8 (Crítico) e 10 (Atenção) devem gerar alertas
        self.assertEqual(
            cursor.insercoes_alerta,
            [("Crítico", 1), ("Crítico", 2), ("Atenção", 4)],
        )
        self.assertEqual(mock_email.call_count, 3)

    def test_gerar_e_enviar_relatorio_pdf_com_anexo_e_fallback(self):
        cursor = FakeCursor(incluir_dados=True)
        with tempfile.TemporaryDirectory() as tmp_dir:
            smtp_mock = MagicMock()
            smtp_ctx = MagicMock()
            smtp_ctx.__enter__.return_value = smtp_mock
            smtp_ctx.__exit__.return_value = False

            with patch.dict(
                os.environ,
                {
                    "SPOT_EMAIL_REMETENTE": "spot@example.com",
                    "SPOT_EMAIL_SENHA": "abcd efgh ijkl mnop",
                },
            ), patch("script_captura_nicolas.smtplib.SMTP_SSL", return_value=smtp_ctx):
                caminho_pdf, enviado = scn.gerar_e_enviar_relatorio_ram(
                    cursor, fk_maquina=1, diretorio_saida=tmp_dir, enviar_por_email=True
                )

            self.assertTrue(enviado)
            self.assertTrue(Path(caminho_pdf).is_file())
            conteudo = Path(caminho_pdf).read_bytes()
            self.assertTrue(conteudo.startswith(b"%PDF-1.4"))
            self.assertTrue(conteudo.rstrip().endswith(b"%%EOF"))
            self.assertGreater(len(conteudo), 2000)

            # Descomprime os fluxos FlateDecode para validar conteúdo textual e vetorial do PDF
            streams = re.findall(b"stream\n(.*?)\nendstream", conteudo, flags=re.DOTALL)
            self.assertGreaterEqual(len(streams), 1)
            texto_descomprimido = b"\n".join(zlib.decompress(s) for s in streams).decode(
                "cp1252", errors="replace"
            )
            self.assertIn("srv-terminal-01", texto_descomprimido)
            self.assertIn("1. Resumo de KPIs", texto_descomprimido)
            self.assertIn("Swap", texto_descomprimido)

            smtp_mock.login.assert_called_once_with("spot@example.com", "abcdefghijklmnop")
            smtp_mock.send_message.assert_called_once()
            msg_enviada = smtp_mock.send_message.call_args[0][0]
            anexos = list(msg_enviada.iter_attachments())
            self.assertEqual(len(anexos), 1)
            self.assertEqual(anexos[0].get_filename(), Path(caminho_pdf).name)

    def test_gerar_relatorio_pdf_sem_leituras_e_fallback_sem_credenciais(self):
        cursor = FakeCursor(incluir_dados=False)
        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch.dict(os.environ, {"SPOT_EMAIL_REMETENTE": "", "SPOT_EMAIL_SENHA": ""}):
                caminho_pdf, enviado = scn.gerar_e_enviar_relatorio_ram(
                    cursor, fk_maquina=1, diretorio_saida=tmp_dir, enviar_por_email=True
                )

            self.assertFalse(enviado)
            self.assertTrue(Path(caminho_pdf).is_file())
            self.assertTrue(Path(caminho_pdf).read_bytes().startswith(b"%PDF-"))


if __name__ == "__main__":
    unittest.main()
