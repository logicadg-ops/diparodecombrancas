"""Base de informações da Bia: fichas por condomínio que a equipe edita na
tela "Base da Bia" e a Bia consulta antes de responder (services/bot_api.py).

`condominio_id` nulo significa ficha GERAL, válida para todos os condomínios.
"""
from datetime import datetime, timezone

import requests
from flask import Blueprint, flash, redirect, render_template, request, session, url_for

import config
from services import supabase_client

bp = Blueprint("base_bia", __name__, url_prefix="/base-bia")

TABELA = "bia_fichas"
CAMPOS = "id,condominio_id,condominio_nome,assunto,resposta,pedir,encaminhar,ativo,atualizado_por,updated_at"
LIMITE_RESPOSTA = 3000


class TabelaNaoCriada(Exception):
    """A tabela bia_fichas ainda não existe no Supabase."""


# ---------------------------------------------------------------------------
# Supabase
# ---------------------------------------------------------------------------

def _url():
    return f"{config.SUPABASE_URL}/rest/v1/{TABELA}"


def _conferir(resp):
    if resp.status_code == 404 or (resp.status_code == 400 and "bia_fichas" in resp.text):
        raise TabelaNaoCriada(resp.text[:200])
    resp.raise_for_status()


def listar(condominio_ids=None, somente_ativas=False, incluir_gerais=True):
    """Fichas, opcionalmente só de alguns condomínios (mais as GERAIS)."""
    params = {"select": CAMPOS, "order": "condominio_nome.asc.nullsfirst,assunto.asc"}
    if somente_ativas:
        params["ativo"] = "eq.true"
    if condominio_ids is not None:
        ids = ",".join(str(int(i)) for i in condominio_ids)
        filtros = [f"condominio_id.in.({ids})"] if ids else []
        if incluir_gerais:
            filtros.append("condominio_id.is.null")
        params["or"] = f"({','.join(filtros)})" if filtros else "(id.eq.0)"
    resp = requests.get(_url(), headers=supabase_client._headers(), params=params, timeout=15)
    _conferir(resp)
    return resp.json()


def obter(id_ficha):
    resp = requests.get(
        _url(), headers=supabase_client._headers(),
        params={"select": CAMPOS, "id": f"eq.{int(id_ficha)}", "limit": 1}, timeout=15,
    )
    _conferir(resp)
    linhas = resp.json()
    return linhas[0] if linhas else None


def _gravar(metodo, params, dados):
    resp = requests.request(
        metodo, _url(), headers={**supabase_client._headers(), "Content-Type": "application/json"},
        params=params, json=dados, timeout=15,
    )
    _conferir(resp)


def criar(dados):
    _gravar("POST", None, dados)


def atualizar(id_ficha, dados):
    dados = {**dados, "updated_at": datetime.now(timezone.utc).isoformat()}
    _gravar("PATCH", {"id": f"eq.{int(id_ficha)}"}, dados)


def excluir(id_ficha):
    _gravar("DELETE", {"id": f"eq.{int(id_ficha)}"}, None)


# ---------------------------------------------------------------------------
# Tela (exige login, como o resto do sistema)
# ---------------------------------------------------------------------------

def _condominios():
    return sorted(supabase_client.get_condominios(), key=lambda c: (c["nome"] or "").lower())


def _dados_do_formulario():
    """Lê e valida o formulário. Devolve (dados, erro)."""
    alvo = (request.form.get("condominio") or "").strip()
    assunto = (request.form.get("assunto") or "").strip()
    resposta = (request.form.get("resposta") or "").strip()
    if not alvo or not assunto or not resposta:
        return None, "Preencha o condomínio, o assunto e o que a Bia deve responder."
    if len(resposta) > LIMITE_RESPOSTA:
        return None, f"A resposta tem {len(resposta)} caracteres; o máximo é {LIMITE_RESPOSTA}."
    condominio_id, condominio_nome = None, None
    if alvo != "geral":
        cond = next((c for c in _condominios() if str(c["id"]) == alvo), None)
        if not cond:
            return None, "Condomínio não encontrado."
        condominio_id, condominio_nome = int(cond["id"]), cond["nome"]
    return {
        "condominio_id": condominio_id,
        "condominio_nome": condominio_nome,
        "assunto": assunto[:200],
        "resposta": resposta,
        "pedir": (request.form.get("pedir") or "").strip()[:1000] or None,
        "encaminhar": request.form.get("encaminhar") == "1",
        "ativo": request.form.get("ativo") == "1",
        "atualizado_por": session.get("usuario_email"),
    }, None


@bp.route("/")
def lista():
    filtro = (request.args.get("condominio") or "").strip()
    tabela_ok = True
    try:
        fichas = listar()
    except TabelaNaoCriada:
        fichas, tabela_ok = [], False
    condominios = _condominios()
    ativas = [f for f in fichas if f["ativo"]]
    return render_template(
        "base_bia.html",
        fichas=fichas,
        condominios=condominios,
        filtro=filtro,
        tabela_ok=tabela_ok,
        total_ativas=len(ativas),
        total_gerais=sum(1 for f in ativas if f["condominio_id"] is None),
        condominios_com_ficha=len({f["condominio_id"] for f in ativas if f["condominio_id"] is not None}),
        total_condominios=len(condominios),
    )


@bp.route("/nova", methods=["GET", "POST"])
def nova():
    if request.method == "POST":
        dados, erro = _dados_do_formulario()
        if not erro:
            criar(dados)
            flash(f"Ficha \"{dados['assunto']}\" criada. A Bia já pode usar.", "success")
            if request.form.get("continuar") == "1":
                return redirect(url_for("base_bia.nova", condominio=request.form.get("condominio")))
            return redirect(url_for("base_bia.lista", condominio=request.form.get("condominio")))
        flash(erro, "error")
        ficha = {**request.form.to_dict(), "id": None, "_alvo": request.form.get("condominio"),
                 "encaminhar": request.form.get("encaminhar") == "1", "ativo": request.form.get("ativo") == "1"}
    else:
        # ?copiar=<id> abre o formulário preenchido com outra ficha (para replicar num condomínio)
        origem = obter(request.args["copiar"]) if request.args.get("copiar", "").isdigit() else None
        ficha = {**(origem or {}), "id": None, "ativo": True,
                 "_alvo": (request.args.get("condominio") or "").strip()}
    return render_template("base_bia_form.html", ficha=ficha, condominios=_condominios(), modo="nova")


@bp.route("/<int:id_ficha>/editar", methods=["GET", "POST"])
def editar(id_ficha):
    ficha = obter(id_ficha)
    if not ficha:
        flash("Ficha não encontrada.", "error")
        return redirect(url_for("base_bia.lista"))
    if request.method == "POST":
        dados, erro = _dados_do_formulario()
        if not erro:
            atualizar(id_ficha, dados)
            flash(f"Ficha \"{dados['assunto']}\" atualizada.", "success")
            return redirect(url_for("base_bia.lista", condominio=request.form.get("condominio")))
        flash(erro, "error")
        ficha = {**ficha, **{k: request.form.get(k) for k in ("assunto", "resposta", "pedir")},
                 "_alvo": request.form.get("condominio")}
    else:
        ficha["_alvo"] = "geral" if ficha.get("condominio_id") is None else str(ficha["condominio_id"])
    return render_template("base_bia_form.html", ficha=ficha, condominios=_condominios(), modo="editar")


@bp.route("/<int:id_ficha>/alternar", methods=["POST"])
def alternar(id_ficha):
    ficha = obter(id_ficha)
    if ficha:
        atualizar(id_ficha, {"ativo": not ficha["ativo"], "atualizado_por": session.get("usuario_email")})
        flash(f"Ficha \"{ficha['assunto']}\" {'ativada' if not ficha['ativo'] else 'desativada'}.", "success")
    return redirect(url_for("base_bia.lista", condominio=request.args.get("condominio", "")))


@bp.route("/<int:id_ficha>/excluir", methods=["POST"])
def excluir_ficha(id_ficha):
    ficha = obter(id_ficha)
    if ficha:
        excluir(id_ficha)
        flash(f"Ficha \"{ficha['assunto']}\" excluída.", "success")
    return redirect(url_for("base_bia.lista", condominio=request.args.get("condominio", "")))
