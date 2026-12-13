"""Acompanhamento da fila de atendimento (CRM).

A Bia grava os pedidos na tabela `Atendimentos` com situação "Aguardando" e o
texto "[motivo] assunto | Condomínio/unidade: ...". Aqui a equipe acompanha
cada pedido até o fim: situação, responsável, respostas com data e métricas.
Colunas novas e a tabela `atendimento_historico`: sql/atendimentos_crm.sql.
"""
import re
from datetime import date, datetime, timedelta, timezone
from statistics import median

import requests
from flask import Blueprint, flash, redirect, render_template, request, session, url_for

import config
from services import supabase_client

bp = Blueprint("atendimentos", __name__, url_prefix="/atendimentos")

FUSO = timezone(timedelta(hours=-3))

AGUARDANDO, ANDAMENTO, MORADOR = "Aguardando", "Em andamento", "Aguardando morador"
ENCERRADO, CANCELADO, TESTE = "Encerrado", "Cancelado", "Teste"
SITUACOES = [AGUARDANDO, ANDAMENTO, MORADOR, ENCERRADO, CANCELADO, TESTE]
ABERTAS = {AGUARDANDO, ANDAMENTO, MORADOR}
PRIORIDADES = ["Alta", "Normal", "Baixa"]
DESFECHOS = ["Resolvido", "Não resolvido", "Morador não retornou", "Pedido repetido"]
TIPOS = {"resposta": "Resposta ao morador", "retorno": "Retorno do morador", "nota": "Nota interna"}

# Metas, em horas corridas
META_RESPOSTA_H = 24
META_CONCLUSAO_H = 120

MOTIVOS = {
    "pediu_atendente": "Pediu atendente", "pedido_atendente": "Pediu atendente",
    "duvida_sem_ficha": "Dúvida sem ficha", "dados_nao_conferem": "Dados não conferem",
    "troca_titularidade": "Troca de titularidade", "acordo_debitos": "Acordo de débitos",
    "reclamacao": "Reclamação", "reserva": "Reserva", "nada_consta": "Nada consta", "outro": "Outro",
}
MOTIVOS_FORM = {k: v for k, v in MOTIVOS.items() if k != "pedido_atendente"}


class SqlPendente(Exception):
    """sql/atendimentos_crm.sql ainda não foi rodado no Supabase."""


# ---------------------------------------------------------------------------
# Supabase
# ---------------------------------------------------------------------------

def _req(metodo, tabela, params=None, dados=None, devolver=False):
    headers = {**supabase_client._headers(), "Content-Type": "application/json"}
    if devolver:
        headers["Prefer"] = "return=representation"
    resp = requests.request(metodo, f"{config.SUPABASE_URL}/rest/v1/{tabela}",
                            headers=headers, params=params, json=dados, timeout=15)
    # PGRST205 = tabela não existe; PGRST204/42703 = coluna não existe
    if resp.status_code in (400, 404) and any(c in resp.text for c in ("PGRST205", "PGRST204", "42703", "42P01")):
        raise SqlPendente(resp.text[:200])
    resp.raise_for_status()
    return resp.json() if metodo == "GET" or devolver else None


def _paginar(tabela, params):
    """O Supabase devolve no máximo 1000 linhas por vez."""
    linhas = []
    while True:
        lote = _req("GET", tabela, {**params, "limit": 1000, "offset": len(linhas)})
        linhas += lote
        if len(lote) < 1000:
            return linhas


def ler_todos():
    return _paginar("Atendimentos", {"select": "*", "order": "id.asc"})


def ler_um(id_):
    linhas = _req("GET", "Atendimentos", {"select": "*", "id": f"eq.{int(id_)}"})
    return linhas[0] if linhas else None


def ler_historico(id_):
    return _req("GET", "atendimento_historico",
                {"select": "*", "atendimento_id": f"eq.{int(id_)}", "order": "ocorrido_em.asc,id.asc"})


def sql_aplicado():
    try:
        _req("GET", "atendimento_historico", {"select": "id", "limit": 1})
        _req("GET", "Atendimentos", {"select": "id,primeira_resposta_em,desfecho,prioridade", "limit": 1})
        return True
    except SqlPendente:
        return False


def inserir(dados):
    return _req("POST", "Atendimentos", dados=dados, devolver=True)[0]


def gravar(id_, dados):
    dados = {**dados, "atualizado_em": _agora().isoformat()}
    _req("PATCH", "Atendimentos", {"id": f"eq.{int(id_)}"}, dados)


def registrar(id_, tipo, texto=None, de=None, para=None, quando=None):
    _req("POST", "atendimento_historico", dados={
        "atendimento_id": int(id_), "tipo": tipo, "texto": texto, "de": de, "para": para,
        "usuario": session.get("usuario_email"), "ocorrido_em": (quando or _agora()).isoformat(),
    })


# ---------------------------------------------------------------------------
# Leitura e formatação
# ---------------------------------------------------------------------------

def _agora():
    return datetime.now(timezone.utc)


def _data(valor):
    if not valor:
        return None
    # frações de segundo vêm com tamanho variável; não são necessárias aqui
    d = datetime.fromisoformat(re.sub(r"\.\d+", "", valor).replace("Z", "+00:00"))
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(FUSO)


def duracao(horas):
    """Ex.: 0.5 -> '30 min', 5.2 -> '5 h', 50 -> '2 d 2 h'."""
    if horas is None:
        return "—"
    minutos = max(0, round(horas * 60))
    if minutos < 60:
        return f"{minutos} min"
    h = round(minutos / 60)
    if h < 24:
        return f"{h} h"
    return f"{h // 24} d" + (f" {h % 24} h" if h % 24 else "")


def _horas(inicio, fim):
    return (fim - inicio).total_seconds() / 3600 if inicio and fim else None


def _fone_legivel(fone):
    d = re.sub(r"\D", "", fone or "")
    n = d[2:] if d.startswith("55") and len(d) in (12, 13) else d
    return f"({n[:2]}) {n[2:-4]}-{n[-4:]}" if len(n) in (10, 11) else (fone or "—")


def montar(linha, agora=None):
    """Linha do banco -> dados prontos para as telas e métricas."""
    agora = agora or _agora()
    texto = linha.get("atendimento") or ""
    m = re.match(r"\s*\[(\w+)\]\s*", texto)
    chave = m.group(1) if m else "outro"
    corpo = texto[m.end():] if m else texto
    assunto, _, local = corpo.partition(" | Condomínio/unidade:")
    local = local.strip()
    if local.lower() in ("", "não identificado", "nao identificado"):
        local = " - ".join(str(x) for x in (linha.get("condominio"), linha.get("unidade")) if x)
    situacao = linha.get("situacao") or AGUARDANDO
    aberto_em = _data(linha["created_at"])
    respondido, encerrado = _data(linha.get("primeira_resposta_em")), _data(linha.get("encerrado_em"))
    aberta = situacao in ABERTAS
    h_resposta = _horas(aberto_em, respondido)
    h_conclusao = _horas(aberto_em, encerrado)
    h_aberto = _horas(aberto_em, agora) if aberta else None
    retorno = date.fromisoformat(linha["proximo_contato"]) if linha.get("proximo_contato") else None
    sem_resposta = aberta and not respondido
    return {
        "id": linha["id"], "fone": re.sub(r"\D", "", linha.get("fone") or ""),
        "fone_legivel": _fone_legivel(linha.get("fone")),
        "nome": linha.get("Nomecontato") or "Sem nome", "assunto": assunto.strip() or "—", "local": local,
        "motivo": chave, "motivo_nome": MOTIVOS.get(chave, chave.replace("_", " ").capitalize()),
        "situacao": situacao, "aberta": aberta, "atendente": linha.get("atendente") or "",
        "prioridade": linha.get("prioridade") or "Normal", "desfecho": linha.get("desfecho"),
        "proximo_contato": retorno, "aberto_em": aberto_em, "respondido_em": respondido, "encerrado_em": encerrado,
        "h_resposta": h_resposta, "h_conclusao": h_conclusao, "h_aberto": h_aberto,
        "resposta_atrasada": sem_resposta and h_aberto > META_RESPOSTA_H,
        "conclusao_atrasada": aberta and h_aberto > META_CONCLUSAO_H,
        "retorno_vencido": bool(aberta and retorno and retorno <= agora.astimezone(FUSO).date()),
        "sem_resposta": sem_resposta,
    }


def calcular_metricas(itens, inicio, fim):
    """Métricas do período (datas inclusivas). Testes não entram."""
    itens = [i for i in itens if i["situacao"] != TESTE]
    no_periodo = lambda d: d is not None and inicio <= d.date() <= fim
    recebidos = [i for i in itens if no_periodo(i["aberto_em"])]
    encerrados = [i for i in itens if i["situacao"] == ENCERRADO and no_periodo(i["encerrado_em"])]
    tempos_resp = [i["h_resposta"] for i in recebidos if i["h_resposta"] is not None]
    tempos_conc = [i["h_conclusao"] for i in encerrados if i["h_conclusao"] is not None]
    # Só entra na meta quem já foi respondido ou já estourou o prazo
    avaliados = [i for i in recebidos if i["situacao"] != CANCELADO and
                 (i["h_resposta"] is not None or i["resposta_atrasada"])]
    na_meta = sum(1 for i in avaliados if i["h_resposta"] is not None and i["h_resposta"] <= META_RESPOSTA_H)

    def agrupar(lista, campo):
        grupos = {}
        for i in lista:
            grupos[i[campo] or "Sem responsável"] = grupos.get(i[campo] or "Sem responsável", 0) + 1
        return sorted(grupos.items(), key=lambda g: (-g[1], g[0]))

    semanas, dia = [], inicio - timedelta(days=inicio.weekday())
    while dia <= fim:
        ate = dia + timedelta(days=6)
        dentro = lambda d: no_periodo(d) and dia <= d.date() <= ate
        semanas.append({"de": max(dia, inicio), "ate": min(ate, fim),
                        "recebidos": sum(1 for i in recebidos if dentro(i["aberto_em"])),
                        "encerrados": sum(1 for i in encerrados if dentro(i["encerrado_em"]))})
        dia += timedelta(days=7)

    equipe = []
    for nome in sorted({i["atendente"] for i in itens if i["atendente"]}):
        meus = [i for i in encerrados if i["atendente"] == nome]
        resp = [i["h_resposta"] for i in recebidos if i["atendente"] == nome and i["h_resposta"] is not None]
        conc = [i["h_conclusao"] for i in meus if i["h_conclusao"] is not None]
        equipe.append({"nome": nome, "abertos": sum(1 for i in itens if i["aberta"] and i["atendente"] == nome),
                       "encerrados": len(meus), "resposta": duracao(median(resp) if resp else None),
                       "conclusao": duracao(median(conc) if conc else None)})
    return {
        "recebidos": len(recebidos), "encerrados": len(encerrados),
        "resolvidos": sum(1 for i in encerrados if i["desfecho"] == "Resolvido"),
        "pct_meta": round(100 * na_meta / len(avaliados)) if avaliados else None,
        "avaliados": len(avaliados), "na_meta": na_meta,
        "mediana_resposta": duracao(median(tempos_resp) if tempos_resp else None),
        "mediana_conclusao": duracao(median(tempos_conc) if tempos_conc else None),
        "por_motivo": agrupar(recebidos, "motivo_nome"), "por_desfecho": agrupar(
            [{**i, "desfecho": i["desfecho"] or "Não informado"} for i in encerrados], "desfecho"),
        "semanas": semanas, "equipe": equipe,
    }


@bp.app_template_filter("datahora")
def _f_datahora(d):
    return d.strftime("%d/%m/%Y %H:%M") if d else "—"


@bp.app_template_filter("duracao")
def _f_duracao(h):
    return duracao(h)


# ---------------------------------------------------------------------------
# Telas (exigem login, como o resto do sistema)
# ---------------------------------------------------------------------------

def _resumo(itens):
    abertos = [i for i in itens if i["aberta"]]
    return {
        "abertos": len(abertos), "sem_resposta": sum(i["sem_resposta"] for i in abertos),
        "atrasados": sum(i["resposta_atrasada"] for i in abertos),
        "retornos": sum(i["retorno_vencido"] for i in abertos),
        "sem_responsavel": sum(1 for i in abertos if not i["atendente"]),
    }


@bp.route("/")
def lista():
    itens = [montar(l) for l in ler_todos()]
    ordem = {p: n for n, p in enumerate(PRIORIDADES)}
    itens.sort(key=lambda i: (ordem.get(i["prioridade"], 1), i["aberto_em"]))
    limite = _agora() - timedelta(days=30)
    recentes = [i for i in itens if i["situacao"] == ENCERRADO and i["encerrado_em"] and i["encerrado_em"] >= limite]
    recentes.sort(key=lambda i: i["encerrado_em"], reverse=True)
    colunas = [(s, [i for i in itens if i["situacao"] == s]) for s in (AGUARDANDO, ANDAMENTO, MORADOR)]
    colunas.append((ENCERRADO, recentes))
    return render_template(
        "atendimentos.html", itens=sorted(itens, key=lambda i: i["aberto_em"], reverse=True), colunas=colunas,
        resumo=_resumo(itens), situacoes=SITUACOES, motivos=sorted({i["motivo_nome"] for i in itens}),
        atendentes=sorted({i["atendente"] for i in itens if i["atendente"]}),
        ver="lista" if request.args.get("ver") == "lista" else "quadro",
        meta_resposta=META_RESPOSTA_H, sql_ok=sql_aplicado(),
    )


@bp.route("/metricas")
def metricas():
    hoje = _agora().astimezone(FUSO).date()
    try:
        inicio = date.fromisoformat(request.args.get("inicio", ""))
        fim = date.fromisoformat(request.args.get("fim", ""))
    except ValueError:
        inicio, fim = hoje - timedelta(days=29), hoje
    if inicio > fim:
        inicio, fim = fim, inicio
    if (fim - inicio).days > 366:
        inicio = fim - timedelta(days=366)
        flash("O período máximo é de um ano; ajustei a data inicial.", "error")
    itens = [montar(l) for l in ler_todos()]
    atalhos = [(f"{n} dias", hoje - timedelta(days=n - 1), hoje) for n in (7, 30, 90)]
    return render_template("atendimentos_metricas.html", m=calcular_metricas(itens, inicio, fim),
                           resumo=_resumo(itens), inicio=inicio, fim=fim, atalhos=atalhos,
                           meta_resposta=META_RESPOSTA_H, sql_ok=sql_aplicado())


@bp.route("/novo", methods=["GET", "POST"])
def novo():
    if request.method == "POST":
        f = {k: (request.form.get(k) or "").strip() for k in ("nome", "fone", "local", "assunto", "motivo")}
        fone = re.sub(r"\D", "", f["fone"])
        if len(fone) in (10, 11):
            fone = "55" + fone
        erro = None
        if not f["nome"] or not f["assunto"]:
            erro = "Preencha o nome e o assunto."
        elif len(fone) not in (12, 13):
            erro = "Informe o telefone com DDD."
        if not erro:
            motivo = f["motivo"] if f["motivo"] in MOTIVOS_FORM else "outro"
            try:
                if not sql_aplicado():
                    raise SqlPendente
                linha = inserir({"fone": fone, "Nomecontato": f["nome"][:200], "situacao": AGUARDANDO,
                                 "atendimento": f"[{motivo}] {f['assunto'][:1000]} | Condomínio/unidade: {f['local'][:200] or 'Não identificado'}"})
                registrar(linha["id"], "nota", "Atendimento cadastrado manualmente.")
                flash("Atendimento criado.", "success")
                return redirect(url_for("atendimentos.ver", id_=linha["id"]))
            except SqlPendente:
                erro = "Falta rodar o arquivo sql/atendimentos_crm.sql no Supabase."
        flash(erro, "error")
    return render_template("atendimento_novo.html", f=request.form, motivos=MOTIVOS_FORM)


@bp.route("/<int:id_>")
def ver(id_):
    linha = ler_um(id_)
    if not linha:
        flash("Atendimento não encontrado.", "error")
        return redirect(url_for("atendimentos.lista"))
    item = montar(linha)
    sql_ok = sql_aplicado()
    historico = [{**h, "quando": _data(h["ocorrido_em"]), "registrado": _data(h["created_at"])}
                 for h in (ler_historico(id_) if sql_ok else [])]
    todos = ler_todos()
    outros = sorted((montar(l) for l in todos if l["id"] != id_ and
                     re.sub(r"\D", "", l.get("fone") or "") == item["fone"]), key=lambda i: i["aberto_em"], reverse=True)
    atendentes = sorted({l["atendente"] for l in todos if l.get("atendente")} | {session.get("usuario_email") or ""})
    return render_template("atendimento_ver.html", a=item, historico=historico, outros=outros[:10],
                           situacoes=SITUACOES, prioridades=PRIORIDADES, desfechos=DESFECHOS, tipos=TIPOS,
                           atendentes=[x for x in atendentes if x], sql_ok=sql_ok,
                           agora=_agora().astimezone(FUSO), meta_resposta=META_RESPOSTA_H)


def _mudancas_de_situacao(item, nova, desfecho, quando):
    dados = {"situacao": nova}
    if nova in (ENCERRADO, CANCELADO):
        dados["encerrado_em"] = quando.isoformat()
        dados["desfecho"] = desfecho if nova == ENCERRADO else None
    elif not item["aberta"]:  # reabertura
        dados.update(encerrado_em=None, desfecho=None)
    return dados


@bp.route("/<int:id_>/andamento", methods=["POST"])
def andamento(id_):
    """Registra resposta, retorno ou nota e, se for o caso, muda a situação."""
    destino = redirect(url_for("atendimentos.ver", id_=id_))
    linha = ler_um(id_)
    if not linha:
        return redirect(url_for("atendimentos.lista"))
    item = montar(linha)
    tipo = request.form.get("tipo") if request.form.get("tipo") in TIPOS else "nota"
    texto = (request.form.get("texto") or "").strip()[:4000]
    nova = request.form.get("situacao") or item["situacao"]
    desfecho = request.form.get("desfecho") or None
    agora = _agora()
    try:
        quando = datetime.fromisoformat(request.form.get("quando") or "").replace(tzinfo=FUSO)
    except ValueError:
        quando = agora
    erro = None
    if nova not in SITUACOES:
        erro = "Situação inválida."
    elif not texto and nova == item["situacao"]:
        erro = "Escreva o que aconteceu ou escolha uma nova situação."
    elif tipo == "resposta" and not texto:
        erro = "Escreva o que foi respondido ao morador."
    elif nova == ENCERRADO and item["situacao"] != ENCERRADO and desfecho not in DESFECHOS:
        erro = "Para encerrar, informe o resultado."
    elif quando > agora + timedelta(minutes=5):
        erro = "A data não pode estar no futuro."
    elif quando < item["aberto_em"].replace(second=0, microsecond=0):
        erro = "A data não pode ser anterior à abertura do atendimento."
    if erro:
        flash(erro, "error")
        return destino

    quando = max(quando, item["aberto_em"])
    dados = {}
    if nova != item["situacao"]:
        dados.update(_mudancas_de_situacao(item, nova, desfecho, quando))
    if tipo == "resposta" and (not item["respondido_em"] or quando < item["respondido_em"]):
        dados["primeira_resposta_em"] = quando.isoformat()
    if not item["atendente"] and (tipo == "resposta" or nova == ANDAMENTO):
        dados["atendente"] = session.get("usuario_email")
    try:
        gravar(id_, dados)
        if texto:
            registrar(id_, tipo, texto, quando=quando)
        if nova != item["situacao"]:
            registrar(id_, "situacao", f"Resultado: {desfecho}" if nova == ENCERRADO else None,
                      de=item["situacao"], para=nova, quando=quando)
        flash("Andamento registrado.", "success")
    except SqlPendente:
        flash("Falta rodar o arquivo sql/atendimentos_crm.sql no Supabase.", "error")
    return destino


@bp.route("/<int:id_>/dados", methods=["POST"])
def dados(id_):
    """Responsável, prioridade e data do próximo contato."""
    linha = ler_um(id_)
    if not linha:
        return redirect(url_for("atendimentos.lista"))
    item = montar(linha)
    atendente = (request.form.get("atendente") or "").strip()[:120]
    prioridade = request.form.get("prioridade") if request.form.get("prioridade") in PRIORIDADES else "Normal"
    try:
        retorno = date.fromisoformat(request.form.get("proximo_contato") or "")
    except ValueError:
        retorno = None
    mudou = []
    if atendente != item["atendente"]:
        mudou.append(f"Responsável: {atendente or 'ninguém'}")
    if prioridade != item["prioridade"]:
        mudou.append(f"Prioridade: {prioridade}")
    if retorno != item["proximo_contato"]:
        mudou.append(f"Próximo contato: {retorno.strftime('%d/%m/%Y') if retorno else 'sem data'}")
    if mudou:
        try:
            gravar(id_, {"atendente": atendente or None, "prioridade": prioridade,
                         "proximo_contato": retorno.isoformat() if retorno else None})
            registrar(id_, "dados", " · ".join(mudou))
            flash("Dados atualizados.", "success")
        except SqlPendente:
            flash("Falta rodar o arquivo sql/atendimentos_crm.sql no Supabase.", "error")
    return redirect(url_for("atendimentos.ver", id_=id_))
