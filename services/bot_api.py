"""Endereços usados pela Bia (assistente de WhatsApp no n8n).

O n8n Cloud roda fora do Brasil e o Condomob só aceita acessos de alguns
países, então as consultas da Bia passam por aqui (Vercel, Brasil).

Todas as rotas exigem o cabeçalho `X-Bot-Key` igual à variável
`BOT_API_KEY`. Não é um repasse genérico: cada rota faz uma consulta
específica e devolve só o necessário para o atendimento.
"""
import hmac
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests
from flask import Blueprint, Response, current_app, jsonify, request

import config
from services import base_bia, condomob, supabase_client

bp = Blueprint("bot_api", __name__, url_prefix="/api/bot")

FUSO_RECIFE = timezone(timedelta(hours=-3))
LIMITE_UNIDADES = 40


@bp.before_request
def _exigir_chave():
    if not config.BOT_API_KEY:
        return jsonify(erro="BOT_API_KEY não configurada"), 503
    recebida = request.headers.get("X-Bot-Key", "")
    if not hmac.compare_digest(recebida.encode(), config.BOT_API_KEY.encode()):
        return jsonify(erro="não autorizado"), 401


def _get(caminho, params):
    resp = requests.get(
        f"{config.CONDOMOB_BASE_URL}/ws/chatbot{caminho}",
        headers=condomob._headers(),
        params={"administradora": config.CONDOMOB_ADMINISTRADORA_ID, **params},
        timeout=15,
    )
    return resp


def _lista(resp):
    """Lista de itens da resposta do Condomob, ou None se a resposta não for
    JSON válido (ex.: página de bloqueio)."""
    try:
        dados = resp.json()
    except ValueError:
        return None
    if isinstance(dados, list):
        return dados
    if isinstance(dados, dict) and isinstance(dados.get("list"), list):
        return dados["list"]
    return []


def variantes_telefone(telefone):
    """Telefone do WhatsApp (ex.: 558188123733) nos dois formatos que o
    cadastro do Condomob usa: com e sem o 9."""
    tel = re.sub(r"\D", "", str(telefone or ""))
    if tel.startswith("55") and len(tel) >= 12:
        tel = tel[2:]
    if len(tel) < 10:
        return []
    ddd, num = tel[:2], tel[2:]
    variantes = [tel]
    if len(num) == 8:
        variantes.append(ddd + "9" + num)
    if len(num) == 9 and num[0] == "9":
        variantes.append(ddd + num[1:])
    return variantes


def unidades_do_telefone(telefone):
    unidades, vistos = [], set()
    for v in variantes_telefone(telefone):
        try:
            itens = _lista(_get("/unidade/list/telefone", {"telefone": v})) or []
        except requests.RequestException:
            itens = []
        for u in itens:
            chave = f"{u.get('condominio')}|{u.get('unidade')}"
            if chave not in vistos:
                vistos.add(chave)
                unidades.append(u)
    return unidades


def _dv(base, pesos):
    s = sum(int(n) * p for n, p in zip(base, pesos)) % 11
    return 0 if s < 2 else 11 - s


def documento_valido(doc):
    if len(doc) == 11 and len(set(doc)) > 1:
        return _dv(doc[:9], range(10, 1, -1)) == int(doc[9]) and _dv(doc[:10], range(11, 1, -1)) == int(doc[10])
    if len(doc) == 14 and len(set(doc)) > 1:
        p1 = [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
        return _dv(doc[:12], p1) == int(doc[12]) and _dv(doc[:13], [6] + p1) == int(doc[13])
    return False


def _formatar_valor(valor):
    try:
        return "R$ " + f"{float(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (TypeError, ValueError):
        return str(valor or "-")


def _fim(motivo, orientacao):
    return jsonify(ok=False, motivo=motivo, orientacao=orientacao)


MSG_NAO_ATENDIDO = (
    "Este condomínio não é atendido pela Condomais. Informe isso com educação e "
    "oriente a pessoa a procurar a administradora ou o síndico do condomínio. "
    "NÃO informe valores, unidades nem boletos."
)


def _codigo(u):
    return str(u.get("condominio") or "").strip()


def _nao_atendidos():
    """Conjunto de códigos não atendidos. Se o Supabase falhar, devolve vazio
    (a Bia segue atendendo normalmente) e registra o erro no log."""
    try:
        return supabase_client.codigos_condominios_nao_atendidos()
    except Exception:
        current_app.logger.exception("Falha ao ler condominios_nao_atendidos")
        return set()


@bp.post("/unidades-telefone")
def rota_unidades_telefone():
    """Identifica o morador pelo número do WhatsApp (sem CPF: só nome do
    pagador, condomínio e unidades, sem valores)."""
    unidades = unidades_do_telefone((request.get_json(silent=True) or {}).get("telefone"))
    if not unidades:
        return jsonify(identificado=False, resumo="Nenhum cadastro encontrado no Condomob para este WhatsApp.")
    nomes = list(dict.fromkeys(u.get("nomePagador") for u in unidades if u.get("nomePagador")))
    por_cond = {}
    for u in unidades:
        por_cond.setdefault(u.get("nome"), []).append(u.get("unidade"))
    partes = []
    for cond, uns in por_cond.items():
        lista = ", ".join(uns[:8]) + (f" e mais {len(uns) - 8}" if len(uns) > 8 else "")
        partes.append(f"{cond} ({lista})")
    return jsonify(
        identificado=True,
        nome=" / ".join(nomes),
        condominios=list(por_cond),
        total_unidades=len(unidades),
        resumo=f"Cadastro encontrado pelo WhatsApp. Pagador: {' / '.join(nomes)}. "
               f"Condomínio(s) e unidade(s): {'; '.join(partes)}.",
    )


@bp.post("/consultar-debitos")
def rota_consultar_debitos():
    """Cobranças em aberto, só das unidades que aparecem TANTO no CPF/CNPJ
    informado quanto no telefone do WhatsApp."""
    dados = request.get_json(silent=True) or {}
    doc = re.sub(r"\D", "", str(dados.get("cpfCnpj") or ""))
    if not documento_valido(doc):
        return _fim("cpf_invalido", "O CPF/CNPJ informado é inválido. Peça para conferir e enviar só os números (11 dígitos no CPF, 14 no CNPJ).")

    try:
        resp_cpf = _get("/unidade/list/cpfCnpj", {"cpfCnpj": doc})
    except requests.RequestException:
        return _fim("erro_condomob", "O sistema financeiro não respondeu. Peça desculpas e ofereça encaminhar para um atendente.")
    do_cpf = _lista(resp_cpf)
    if do_cpf is None:
        return _fim("erro_condomob", "O sistema financeiro não respondeu. Peça desculpas e ofereça encaminhar para um atendente.")
    if resp_cpf.status_code >= 400 or not do_cpf:
        return _fim("cpf_nao_encontrado", "Nenhuma unidade encontrada para este CPF/CNPJ. Peça para conferir o número; se estiver certo, ofereça encaminhar para um atendente.")

    # Condomínios que a Condomais não atende: se o CPF só tem unidades neles,
    # responde a mensagem padrão; se tem também em atendidos, ignora os outros.
    nao_atendidos = _nao_atendidos()
    if nao_atendidos:
        do_cpf = [u for u in do_cpf if _codigo(u) not in nao_atendidos]
        if not do_cpf:
            return _fim("condominio_nao_atendido", MSG_NAO_ATENDIDO)

    do_telefone = {f"{u.get('condominio')}|{u.get('unidade')}" for u in unidades_do_telefone(dados.get("telefone"))}
    confirmadas = [u for u in do_cpf if f"{u.get('condominio')}|{u.get('unidade')}" in do_telefone]
    if not confirmadas:
        return _fim("telefone_nao_confere", "Por segurança, este WhatsApp não está no cadastro deste CPF/CNPJ. NÃO informe nomes, unidades nem valores. Explique que o telefone precisa estar atualizado no cadastro e ofereça encaminhar para um atendente (encaminhar_atendente).")

    alvo = confirmadas[:LIMITE_UNIDADES]

    def consultar(u):
        try:
            return u, condomob.listar_cobrancas_abertas(u.get("condominio"), u.get("unidade"), doc), None
        except requests.RequestException as e:
            return u, None, str(e)

    with ThreadPoolExecutor(max_workers=5) as pool:
        resultados = list(pool.map(consultar, alvo))

    hoje = datetime.now(FUSO_RECIFE).date()
    com_cobranca, sem_cobranca, com_erro = [], [], []
    for u, cobrancas, erro in resultados:
        nome = f"{u.get('nome')} - {u.get('unidade')}"
        if erro is not None:
            com_erro.append(nome)
            continue
        if not cobrancas:
            sem_cobranca.append(nome)
            continue
        itens = []
        for c in cobrancas:
            try:
                venc = datetime.strptime((c.get("vencimento") or "")[:10], "%Y-%m-%d").date()
                dias = (hoje - venc).days
                venc_txt = venc.strftime("%d/%m/%Y")
            except ValueError:
                dias, venc_txt = 0, c.get("vencimento") or "-"
            itens.append({
                "vencimento": venc_txt,
                "valor": _formatar_valor(c.get("valor")),
                "situacao": f"vencida há {dias} dia(s)" if dias > 0 else "a vencer",
                "precisa_atualizar": dias > 30,
                "linha_digitavel": c.get("linhaDigitavel") or None,
                "link_boleto": c.get("link") or None,
                "pix_copia_e_cola": c.get("pix") or None,
            })
        com_cobranca.append({"condominio": u.get("nome"), "codigo_condominio": _codigo(u), "unidade": u.get("unidade"), "cobrancas": itens})

    return jsonify(
        ok=True,
        hoje=hoje.strftime("%d/%m/%Y"),
        pagador=confirmadas[0].get("nomePagador"),
        total_unidades=len(confirmadas),
        unidades_com_cobranca=com_cobranca,
        unidades_sem_cobranca=sem_cobranca,
        unidades_com_erro_na_consulta=com_erro,
        nao_consultadas=max(0, len(confirmadas) - len(alvo)),
    )


LIMITE_FICHAS = 60


def _normalizar(texto):
    import unicodedata
    t = unicodedata.normalize("NFD", str(texto or "").lower())
    return re.sub(r"[^a-z0-9 ]", "", "".join(c for c in t if unicodedata.category(c) != "Mn")).strip()


def _condominio_pelo_nome(nome):
    """Acha o condomínio do cadastro pelo nome dito pelo morador (quando o
    telefone não está no Condomob). Só devolve se houver um único resultado."""
    alvo = _normalizar(nome)
    if len(alvo) < 4:
        return None
    achados = [c for c in supabase_client.get_condominios() if alvo in _normalizar(c["nome"])]
    return achados[0] if len(achados) == 1 else None


@bp.post("/consultar-informacoes")
def rota_consultar_informacoes():
    """Fichas da tela "Base da Bia": as do(s) condomínio(s) do morador,
    identificado pelo telefone do WhatsApp, mais as gerais. Informações de
    regras e processos, sem dados pessoais nem valores de débitos."""
    dados = request.get_json(silent=True) or {}
    nao_atendidos = _nao_atendidos()
    conds = {}
    for u in unidades_do_telefone(dados.get("telefone")):
        if _codigo(u) and _codigo(u) not in nao_atendidos:
            conds[_codigo(u)] = u.get("nome")
    if not conds and dados.get("condominio"):
        c = _condominio_pelo_nome(dados.get("condominio"))
        if c and str(c["id"]) not in nao_atendidos:
            conds[str(c["id"])] = c["nome"]

    try:
        fichas = base_bia.listar(condominio_ids=list(conds), somente_ativas=True)
    except base_bia.TabelaNaoCriada:
        fichas = []
    except requests.RequestException:
        current_app.logger.exception("Falha ao ler bia_fichas")
        return _fim("erro_base", "Não foi possível consultar as informações agora. Peça desculpas e ofereça encaminhar para um atendente.")

    itens = [{
        "condominio": "GERAL (todos)" if f["condominio_id"] is None else (f["condominio_nome"] or conds.get(str(f["condominio_id"]))),
        "assunto": f["assunto"],
        "resposta": f["resposta"],
        "pedir_ao_morador": f["pedir"],
        "encaminhar_depois": f["encaminhar"],
    } for f in fichas[:LIMITE_FICHAS]]

    if not conds:
        orientacao = ("Não foi possível saber o condomínio pelo telefone. Se a pergunta for sobre regras de um "
                      "condomínio, pergunte o nome do condomínio e chame a tool de novo com o campo condominio. "
                      "As fichas abaixo são gerais.")
    else:
        orientacao = ("Responda só com base nas fichas abaixo, usando a do condomínio do morador antes das gerais. "
                      "Se pedir_ao_morador tiver algo, peça. Se encaminhar_depois for true, chame encaminhar_atendente "
                      "depois de responder e colher os dados.")
    orientacao += (" Se nenhuma ficha responder a pergunta, NÃO invente: diga que vai verificar com a equipe e chame "
                   "encaminhar_atendente com motivo duvida_sem_ficha e a pergunta no assunto.")
    return jsonify(ok=True, condominios_do_morador=list(conds.values()), fichas=itens, orientacao=orientacao)


_LINK_BOLETO = re.compile(r"^https://financeiro\.condomob\.net/public/boleto(?:/download)?\?token=([A-Za-z0-9_\-=%]+)$")


@bp.post("/boleto-pdf")
def rota_boleto_pdf():
    """Baixa o PDF de um boleto do Condomob (só links do próprio Condomob)."""
    m = _LINK_BOLETO.match(str((request.get_json(silent=True) or {}).get("link_boleto") or "").strip())
    if not m:
        return jsonify(erro="link de boleto inválido"), 400
    try:
        resp = requests.get(
            f"https://financeiro.condomob.net/public/boleto/download?token={m.group(1)}", timeout=30
        )
    except requests.RequestException as e:
        return jsonify(erro=f"falha ao baixar o boleto: {e}"), 502
    if resp.status_code not in (200, 202) or not resp.content.startswith(b"%PDF"):
        return jsonify(erro=f"o Condomob não devolveu um PDF (HTTP {resp.status_code})"), 502
    return Response(resp.content, mimetype="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="boleto.pdf"'})
