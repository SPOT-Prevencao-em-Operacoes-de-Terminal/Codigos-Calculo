"""Gera o PDF do relatório semanal (reportlab para o layout, matplotlib para os gráficos)."""
import io
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# DejaVu acompanha o matplotlib e tem acentos e símbolos (≤, ▲, ▼)
_FONTES = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
pdfmetrics.registerFont(TTFont("DejaVu", os.path.join(_FONTES, "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("DejaVu-Bold", os.path.join(_FONTES, "DejaVuSans-Bold.ttf")))
pdfmetrics.registerFontFamily("DejaVu", normal="DejaVu", bold="DejaVu-Bold")

NAVY = colors.HexColor("#0A2540")
AZUL = colors.HexColor("#0F3277")
CINZA = colors.HexColor("#64748B")
BORDA = colors.HexColor("#E2E8F0")
FUNDO = colors.HexColor("#F1F5F9")
COR = {"cpu": "#3B82F6", "ram": "#8B5CF6", "disco": "#10B981"}
LARGURA = A4[0] - 30 * mm  # área útil


def _st(nome, **kw):
    base = dict(fontName="DejaVu", fontSize=9, leading=12, textColor=colors.HexColor("#0F172A"))
    base.update(kw)
    return ParagraphStyle(nome, **base)


S_PEQ = _st("peq", fontSize=7.5, leading=10, textColor=CINZA)
S_TXT = _st("txt", fontSize=8.5)
S_SEC = _st("sec", fontName="DejaVu-Bold", fontSize=10.5, textColor=AZUL, spaceBefore=10, spaceAfter=5)
S_TIT = _st("tit", fontName="DejaVu-Bold", fontSize=8, textColor=AZUL)
S_VAL = _st("val", fontName="DejaVu-Bold", fontSize=11.5, leading=15)
S_NUM = _st("num", fontName="DejaVu-Bold", fontSize=15, leading=19)


# ------------------------------------------------------------------ gráficos
def _fig_para_imagem(fig, largura_mm):
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    w, h = fig.get_size_inches()
    img = Image(buf)
    prop = img.imageHeight / img.imageWidth
    img.drawWidth = largura_mm * mm
    img.drawHeight = largura_mm * mm * prop
    return img


def _estilo_eixo(ax):
    for lado in ("top", "right"):
        ax.spines[lado].set_visible(False)
    for lado in ("left", "bottom"):
        ax.spines[lado].set_color("#CBD5E1")
    ax.tick_params(colors="#475569", labelsize=7)
    ax.grid(axis="y", color="#E2E8F0", linewidth=0.6)
    ax.set_axisbelow(True)


def _grafico_turno(turnos):
    fig, ax = plt.subplots(figsize=(4.6, 2.5))
    rotulos = ["Manhã\n(06h–14h)", "Tarde\n(14h–22h)", "Madrugada\n(22h–06h)"]
    chaves = ["manha", "tarde", "madrugada"]
    larg = 0.25
    for i, (k, nome) in enumerate([("cpu", "CPU"), ("ram", "RAM"), ("disco", "Disco")]):
        vals = [turnos[t].get(k, 0) or 0 for t in chaves]
        barras = ax.bar([x + (i - 1) * larg for x in range(3)], vals, larg * 0.92, color=COR[k], label=nome)
        for b, v in zip(barras, vals):
            ax.text(b.get_x() + b.get_width() / 2, v + 1.5, f"{v:.0f}", ha="center", fontsize=6, color="#475569")
    ax.set_xticks(range(3))
    ax.set_xticklabels(rotulos)
    ax.set_ylim(0, 100)
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.set_yticklabels([f"{v}%" for v in (0, 25, 50, 75, 100)])
    _estilo_eixo(ax)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=3, frameon=False, fontsize=7)
    return fig


def _grafico_rosca(componentes, total):
    fig, ax = plt.subplots(figsize=(2.3, 2.3))
    valores = [c["alertas"] for c in componentes]
    if sum(valores) == 0:
        valores = [1]
        cores = ["#E2E8F0"]
    else:
        cores = [COR[c["chave"]] for c in componentes]
    ax.pie(valores, colors=cores, startangle=90, counterclock=False, wedgeprops=dict(width=0.34, edgecolor="white"))
    ax.text(0, 0.07, str(total), ha="center", va="center", fontsize=17, fontweight="bold", color="#0F172A")
    ax.text(0, -0.2, "alertas", ha="center", va="center", fontsize=7, color="#64748B")
    return fig


def _grafico_linha(dias):
    fig, ax = plt.subplots(figsize=(4.6, 2.3))
    x = range(len(dias))
    ax.plot(x, [d["criticos"] for d in dias], color="#EF4444", marker="o", markersize=3.5, linewidth=1.8, label="Críticos")
    ax.plot(x, [d["atencao"] for d in dias], color="#F59E0B", marker="o", markersize=3.5, linewidth=1.8, label="Atenção")
    ax.set_xticks(list(x))
    ax.set_xticklabels([f"{d['rotulo']}\n{d['dataCurta']}" for d in dias])
    topo = max([d["criticos"] for d in dias] + [d["atencao"] for d in dias] + [1])
    ax.set_ylim(0, topo + 1)
    ax.yaxis.get_major_locator().set_params(integer=True)
    _estilo_eixo(ax)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.25), ncol=2, frameon=False, fontsize=7)
    return fig


def _grafico_tmr(itens, media, cores, altura):
    """itens: [(rotulo, minutos)]; media: linha tracejada."""
    fig, ax = plt.subplots(figsize=(3.4, altura))
    rotulos = [i[0] for i in itens][::-1]
    vals = [i[1] for i in itens][::-1]
    cores = cores[::-1]
    maximo = max(vals + [media or 0, 30])
    ax.barh(rotulos, vals, color=cores, height=0.55)
    for y, v in enumerate(vals):
        ax.text(v + maximo * 0.02, y, f"{v} min", va="center", fontsize=7, color="#0F172A", fontweight="bold")
    if media is not None:
        ax.axvline(media, color="#64748B", linestyle="--", linewidth=1)
    ax.set_xlim(0, maximo * 1.25)
    for lado in ("top", "right", "bottom"):
        ax.spines[lado].set_visible(False)
    ax.spines["left"].set_color("#CBD5E1")
    ax.tick_params(axis="y", labelsize=7, colors="#0F172A", length=0)
    ax.set_xticks([])
    return fig


# ------------------------------------------------------------------ blocos
def _cor_tmr(m):
    return "#10B981" if m <= 12 else ("#F59E0B" if m <= 18 else "#EF4444")


def _kpi(titulo, valor, sub, detalhe):
    return [Paragraph(titulo, S_TIT), Paragraph(valor, S_VAL), Paragraph(sub, S_PEQ), Paragraph(detalhe, S_PEQ)]


def _variacao(atual, anterior, unidade):
    if atual is None or anterior is None:
        return "Sem comparação com a semana anterior"
    dif = atual - anterior
    if dif == 0:
        return "Igual à semana anterior"
    return f"{'▼' if dif < 0 else '▲'} {abs(dif)} {unidade} vs. semana anterior"


def _kpis(d):
    k = d["kpis"]
    fmin = lambda v: "—" if v is None else f"{v} min"
    c1 = _kpi("Tempo médio de recuperação", fmin(k["tmrGeral"]), "Todos os componentes e servidores",
              _variacao(k["tmrGeral"], k["tmrGeralAnterior"], "min"))
    if k["componenteMaiorTmr"]:
        acima = (k["componenteMaiorTmr"]["tmr"] - k["tmrGeral"]) if k["tmrGeral"] is not None else 0
        c2 = _kpi("Componente com maior recuperação", k["componenteMaiorTmr"]["nome"], f"{k['componenteMaiorTmr']['tmr']} min em média",
                  f"▲ {acima} min acima da média geral" if acima > 0 else "Na média geral")
    else:
        c2 = _kpi("Componente com maior recuperação", "—", "Sem recuperações no período", "")
    s = k["servidorMaisAlertas"]
    if s:
        unidade = "alerta" if abs(s["alertas"] - s["anterior"]) == 1 else "alertas"
        c3 = _kpi("Servidor com mais alertas", s["hostname"], f"{s['alertas']} ocorrências · {str(s['percentual']).replace('.', ',')}% do total",
                  _variacao(s["alertas"], s["anterior"], unidade))
    else:
        c3 = _kpi("Servidor com mais alertas", "—", "Sem alertas no período", "")
    dm = k["diaMaisAlertas"]
    if dm:
        c4 = _kpi("Dia com mais alertas", dm["diaSemana"], f"{dm['alertas']} alertas · {str(dm['percentual']).replace('.', ',')}% das ocorrências",
                  f"{dm['criticos']} deles críticos")
    else:
        c4 = _kpi("Dia com mais alertas", "—", "Sem alertas no período", "")
    larg = LARGURA / 4
    t = Table([[c1, c2, c3, c4]], colWidths=[larg] * 4)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOX", (0, 0), (-1, -1), 0.6, BORDA),
                           ("LINEAFTER", (0, 0), (-2, -1), 0.6, BORDA), ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                           ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                           ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7)]))
    return t


def _legenda_rosca(componentes):
    linhas = []
    for c in componentes:
        linhas.append([Paragraph(f'<font color="{COR[c["chave"]]}">●</font> {c["nome"]}', S_PEQ),
                       Paragraph(f'<b>{c["alertas"]} · {str(c["percentual"]).replace(".", ",")}%</b>', S_PEQ)])
    t = Table(linhas, colWidths=[28 * mm, 22 * mm])
    t.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
    return t


def _resumo(d):
    r = d["resumo"]
    turno = (f'<b>{r["turnoMaisAlertas"]["nome"]}</b><br/>{r["turnoMaisAlertas"]["alertas"]} alertas · '
             f'{str(r["turnoMaisAlertas"]["percentual"]).replace(".", ",")}% do total') if r["turnoMaisAlertas"] else "<b>—</b><br/>Sem alertas"
    pico = (f'<b>{r["picoCriticos"]["diaSemana"]} ({r["picoCriticos"]["data"]})</b><br/>{r["picoCriticos"]["qtd"]} críticos · maior do período'
            ) if r["picoCriticos"] else "<b>—</b><br/>Nenhum alerta crítico"
    linhas = [[Paragraph("TOTAL DE ALERTAS", S_PEQ)],
              [[Paragraph(str(r["total"]), S_NUM), Paragraph(f'{r["criticos"]} críticos · {r["atencao"]} atenção', S_TXT)]],
              [Paragraph("TURNO COM MAIS ALERTAS", S_PEQ)], [Paragraph(turno, S_TXT)],
              [Paragraph("PICO DE ALERTAS CRÍTICOS", S_PEQ)], [Paragraph(pico, S_TXT)]]
    t = Table(linhas, colWidths=[LARGURA * 0.33 - 6 * mm])
    t.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                           ("LINEBELOW", (0, 1), (0, 1), 0.5, BORDA), ("LINEBELOW", (0, 3), (0, 3), 0.5, BORDA)]))
    return t


def _tabela_servidores(linhas):
    cab = ["Servidor", "CPU", "Memória RAM", "Disco", "Total", "Tempo médio de recuperação"]
    dados = [[Paragraph(f"<b>{c}</b>", _st("th", fontSize=7.5, textColor=CINZA, alignment=1 if i else 0)) for i, c in enumerate(cab)]]
    estilos = [("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (1, 0), (-1, -1), "CENTER"),
               ("FONTNAME", (0, 1), (-1, -1), "DejaVu-Bold"), ("FONTSIZE", (0, 1), (-1, -1), 8),
               ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]
    if not linhas:
        dados.append(["Nenhum alerta no período", "", "", "", "", ""])
        estilos.append(("SPAN", (0, 1), (-1, 1)))
    maximo = max([max(l["cpu"], l["ram"], l["disco"]) for l in linhas] + [1])
    for i, l in enumerate(linhas, start=1):
        tmr = "—" if l["tmr"] is None else f'{l["tmr"]} min'
        dados.append([l["hostname"], l["cpu"], l["ram"], l["disco"], l["total"], tmr])
        for j, k in enumerate(("cpu", "ram", "disco"), start=1):
            frac = l[k] / maximo
            fundo = colors.Color(1 - (1 - 29 / 255) * (0.08 + frac * 0.8), 1 - (1 - 78 / 255) * (0.08 + frac * 0.8),
                                 1 - (1 - 216 / 255) * (0.08 + frac * 0.8))
            estilos.append(("BACKGROUND", (j, i), (j, i), fundo))
            estilos.append(("TEXTCOLOR", (j, i), (j, i), colors.white if frac >= 0.5 else colors.HexColor("#0F172A")))
        if l["tmr"] is not None:
            cor = colors.HexColor(_cor_tmr(l["tmr"]))
            estilos.append(("TEXTCOLOR", (5, i), (5, i), cor))
    t = Table(dados, colWidths=[34 * mm, 20 * mm, 26 * mm, 20 * mm, 20 * mm, LARGURA - 120 * mm], hAlign="LEFT")
    estilos += [("LINEBELOW", (0, 0), (-1, 0), 0.6, BORDA), ("INNERGRID", (1, 1), (3, -1), 1.5, colors.white),
                ("ALIGN", (0, 0), (0, -1), "LEFT")]
    t.setStyle(TableStyle(estilos))
    return t


def _cabecalho(empresa, d, logo_path):
    esq = []
    if logo_path and os.path.exists(logo_path):
        logo = Image(logo_path)
        prop = logo.imageHeight / logo.imageWidth
        logo.drawWidth, logo.drawHeight = 26 * mm, 26 * mm * prop
        esq.append(logo)
    else:
        esq.append(Paragraph("<font color='white'><b>SPOT</b></font>", _st("lg", fontName="DejaVu-Bold", fontSize=20, leading=24)))
    meio = [Paragraph("<font color='white'><b>Relatório semanal de desempenho e confiabilidade</b></font>",
                      _st("h", fontName="DejaVu-Bold", fontSize=11.5, leading=15)),
            Paragraph(f"<font color='#BFD3FF'>{empresa}</font>", _st("h2", fontSize=9))]
    dir_ = Paragraph(f"<font color='#BFD3FF'>Período analisado</font><br/><font color='white'><b>{d['periodo']['rotulo']}</b></font>",
                     _st("h3", fontSize=8, leading=11, alignment=2))
    t = Table([[esq, meio, dir_]], colWidths=[34 * mm, LARGURA - 34 * mm - 52 * mm, 52 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), NAVY), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                           ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
    return t


def _rodape(canvas, doc):
    canvas.saveState()
    canvas.setFont("DejaVu", 7)
    canvas.setFillColor(CINZA)
    canvas.drawString(15 * mm, 9 * mm, "SPOT · Sistema de Prevenção Operacional de Terminais")
    canvas.drawRightString(A4[0] - 15 * mm, 9 * mm, f"Página {doc.page}")
    canvas.restoreState()


# ------------------------------------------------------------------ principal
def gerar_pdf(empresa: str, d: dict, logo_path: str = "") -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=12 * mm, bottomMargin=16 * mm,
                            title=f"SPOT - Relatório semanal - {empresa}", author="SPOT")
    h = []
    h.append(_cabecalho(empresa, d, logo_path))
    h.append(Spacer(1, 4 * mm))
    h.append(Paragraph(f"Período analisado: <b>{d['periodo']['rotulo']}</b> · comparado à semana anterior ({d['periodo']['anterior']}) · "
                       f"Gerado em <b>{d['periodo']['geradoEm']}</b> · Fonte: histórico MySQL.", S_PEQ))
    h.append(Spacer(1, 3 * mm))
    h.append(_kpis(d))

    # 1 · Desempenho
    h.append(Paragraph("1 · DESEMPENHO — quando os recursos são mais usados?", S_SEC))
    t = d["turnoMaiorUso"]
    if t:
        partes = []
        if t.get("ram") is not None: partes.append(f"RAM média de {round(t['ram'])}%")
        if t.get("cpu") is not None: partes.append(f"CPU média de {round(t['cpu'])}%")
        chamada = f"Turno que exige mais atenção: <b>{t['nome']}</b> · {' e '.join(partes)} nos últimos 7 dias."
    else:
        chamada = "Sem leituras no período."
    esq = [Paragraph("<b>Desempenho por turno</b> <font color='#64748B'>· consumo médio, últimos 7 dias</font>", S_TXT),
           _fig_para_imagem(_grafico_turno(d["turnos"]), 108), Paragraph(chamada, S_PEQ)]
    dir_ = [Paragraph("<b>Componentes com mais alertas</b>", S_TXT), _fig_para_imagem(_grafico_rosca(d["componentes"], d["resumo"]["total"]), 38),
            _legenda_rosca(d["componentes"])]
    h.append(Table([[esq, dir_]], colWidths=[LARGURA * 0.64, LARGURA * 0.36], style=[("VALIGN", (0, 0), (-1, -1), "TOP")]))

    # 2 · Confiabilidade
    h.append(Paragraph("2 · CONFIABILIDADE — o que falha mais e demora mais para voltar?", S_SEC))
    esq = [Paragraph("<b>Alertas no período</b> <font color='#64748B'>· evolução diária por gravidade</font>", S_TXT),
           _fig_para_imagem(_grafico_linha(d["alertasPorDia"]), 108)]
    dir_ = [Paragraph("<b>Resumo do período</b>", S_TXT), Spacer(1, 2 * mm), _resumo(d)]
    h.append(Table([[esq, dir_]], colWidths=[LARGURA * 0.64, LARGURA * 0.36], style=[("VALIGN", (0, 0), (-1, -1), "TOP")]))

    media = d["kpis"]["tmrGeral"]
    sub = f"linha tracejada = média geral ({media} min)" if media is not None else "sem recuperações no período"
    comp = [(c["nome"], c["tmr"]) for c in d["componentes"] if c["tmr"] is not None]
    srv = [(s["hostname"], s["tmr"]) for s in d["tmrServidores"]]
    col_comp = [COR[c["chave"]] for c in d["componentes"] if c["tmr"] is not None]
    blocos = []
    for titulo, itens, cores in (("Tempo médio de recuperação por componente", comp, col_comp),
                                 ("Tempo médio de recuperação por servidor", srv, [_cor_tmr(v) for _, v in srv])):
        corpo = (_fig_para_imagem(_grafico_tmr(itens, media, cores, max(1.0, 0.42 * len(itens) + 0.3)), 80)
                 if itens else Paragraph("Nenhuma recuperação registrada no período.", S_PEQ))
        blocos.append([Paragraph(f"<b>{titulo}</b><br/><font size='7' color='#64748B'>{sub}</font>", S_TXT), corpo])
    h.append(Spacer(1, 3 * mm))
    h.append(Table([blocos], colWidths=[LARGURA / 2, LARGURA / 2], style=[("VALIGN", (0, 0), (-1, -1), "TOP")]))

    h.append(KeepTogether([
        Paragraph("Servidores com maior recorrência de alertas <font size='7.5' color='#64748B'>· servidor × componente "
                  "(quanto mais escuro, mais alertas)</font>", S_SEC),
        _tabela_servidores(d["servidores"]),
        Spacer(1, 3 * mm),
        Paragraph("Tempo de recuperação: ≤ 12 min (verde) · 13–18 min (amarelo) · &gt; 18 min (vermelho). "
                  "Relatório gerado automaticamente a partir do histórico de leituras e alertas do SPOT.", S_PEQ)]))

    doc.build(h, onFirstPage=_rodape, onLaterPages=_rodape)
    return buf.getvalue()
