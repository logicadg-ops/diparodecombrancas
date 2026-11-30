import requests

import config


class CobrancaNaoEncontrada(Exception):
    """Não há cobrança em aberto para a unidade/CPF informados."""


def _headers():
    return {
        "accept": "*/*",
        "administradora": config.CONDOMOB_ADMINISTRADORA_ID,
        "Authorization": config.CONDOMOB_AUTH_TOKEN,
    }


def listar_cobrancas_abertas(condominio_id, unidade, cpf_cnpj):
    """Todas as cobranças em aberto da unidade na Condomob, da mais antiga
    para a mais recente. Cada item tem: documento, unidade, vencimento,
    valor, link, linhaDigitavel.

    Usa o endpoint de lista porque o `cobranca/latest` não devolve boletos
    que ainda não venceram (ex: taxas de dezembro emitidas em novembro)."""
    resp = requests.get(
        f"{config.CONDOMOB_BASE_URL}/ws/chatbot/cobranca/list/cpfCnpj",
        headers=_headers(),
        params={
            "administradora": config.CONDOMOB_ADMINISTRADORA_ID,
            "condominio": condominio_id,
            "cpfCnpj": cpf_cnpj,
            "unidade": unidade,
        },
        timeout=20,
    )
    if resp.status_code in (400, 404):
        return []
    resp.raise_for_status()
    data = resp.json() or {}
    cobrancas = (data.get("list") if isinstance(data, dict) else data) or []
    for c in cobrancas:
        c["link"] = _link_download_direto(c.get("link", ""))
    return sorted(cobrancas, key=lambda c: c.get("vencimento") or "")


def escolher_cobranca(cobrancas, mes=None):
    """A cobrança do mês pedido (YYYY-MM) ou, sem mês, a de vencimento mais
    recente. None se não houver."""
    if mes:
        cobrancas = [c for c in cobrancas if (c.get("vencimento") or "")[:7] == mes]
    return cobrancas[-1] if cobrancas else None


def consultar_cobranca_aberta(condominio_id, unidade, cpf_cnpj, mes=None):
    """Cobrança em aberto de uma unidade: a do mês `mes` (YYYY-MM), se
    informado, senão a de vencimento mais recente. Levanta
    CobrancaNaoEncontrada se não houver."""
    cobranca = escolher_cobranca(listar_cobrancas_abertas(condominio_id, unidade, cpf_cnpj), mes)
    if not cobranca:
        raise CobrancaNaoEncontrada(
            f"Sem cobrança em aberto para a unidade {unidade}" + (f" no mês {mes}" if mes else "")
        )
    return cobranca


def _link_download_direto(link):
    """Insere /download antes da querystring para pular a tela de checkout
    e exibir o boleto diretamente."""
    if not link or "/boleto/download" in link:
        return link
    return link.replace("/boleto?", "/boleto/download?", 1)
