import zlib
from pathlib import Path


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


def largura_aprox_texto(texto, tamanho):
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
        if largura_aprox_texto(candidato, tamanho) <= largura_max:
            atual = candidato
        else:
            linhas.append(atual)
            atual = palavra
    linhas.append(atual)
    return linhas


class CanvasPDF:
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
            x_final = x - (largura_aprox_texto(conteudo, tamanho) / 2.0)
        elif alinhamento == "right":
            x_final = x - largura_aprox_texto(conteudo, tamanho)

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
            x_pag = self.LARGURA - self.MARGEM_DIR - largura_aprox_texto(txt_pag, 7.5)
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