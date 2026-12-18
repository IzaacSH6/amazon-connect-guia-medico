"""
Módulo de construção de respostas no formato Amazon Lex V2, com suporte nativo a:
- Amazon Connect Interactive Messages (QuickReply e ListPicker via CustomPayload) no Chat
- Texto fluido e acessível (otimizado para Amazon Polly Neural - Camila) na Voz
- Fallback limpo em PlainText quando testado diretamente no Console do Lex V2
"""

from __future__ import annotations

import json
import os
from typing import Any

from interpretacao import dia_semana_curto

MESES_EXTENSO = [
    "",
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
]


def suporta_interativo(event: dict[str, Any], session_attrs: dict[str, str], canal: str) -> bool:
    """
    Decide se deve enviar Interactive Messages (QuickReply / ListPicker) no formato
    CustomPayload do Amazon Connect Chat.
    - VOICE / Speech: SEMPRE False (Polly precisa de PlainText).
    - INTERACTIVE_MESSAGES=off: False.
    - INTERACTIVE_MESSAGES=always: True no Chat.
    - INTERACTIVE_MESSAGES=auto (padrão): True quando o evento vem do Amazon Connect Chat
      (via requestAttributes 'x-amz-lex:channels:platform' ou sessionAttribute 'gm_origem').
    """
    if canal.upper() == "VOICE" or event.get("inputMode") == "Speech":
        return False

    modo = os.environ.get("INTERACTIVE_MESSAGES", "auto").strip().lower()
    if modo == "off":
        return False
    if modo == "always":
        return True

    req_attrs = event.get("requestAttributes") or {}
    platform = str(req_attrs.get("x-amz-lex:channels:platform") or "").lower()
    if "connect" in platform:
        return True
    if session_attrs.get("gm_origem") == "omnichannel_connect":
        return True
    if session_attrs.get("gm_suporta_interativo", "").lower() == "true":
        return True
    return False


def _truncar(texto: str, limite: int) -> str:
    t = " ".join((texto or "").split())
    if len(t) <= limite:
        return t
    return t[: limite - 1].rstrip() + "…"


def construir_quick_reply(titulo: str, opcoes: list[str]) -> dict[str, Any] | None:
    """
    Monta um CustomPayload QuickReply válido para o Amazon Connect Chat Widget.
    AWS Connect exige entre 2 e 10 elementos (cada elemento com 'title').
    """
    limpas: list[str] = []
    for op in opcoes:
        t = _truncar(str(op), 80)
        if t and t not in limpas:
            limpas.append(t)
    if len(limpas) < 2:
        return None
    limpas = limpas[:10]

    payload = {
        "templateType": "QuickReply",
        "version": "1.0",
        "data": {
            "content": {
                "title": _truncar(titulo, 2000),
                "elements": [{"title": item} for item in limpas],
            }
        },
    }
    return {
        "contentType": "CustomPayload",
        "content": json.dumps(payload, ensure_ascii=False),
    }


def construir_list_picker(
    titulo: str,
    subtitulo: str,
    elementos: list[dict[str, str]],
) -> dict[str, Any] | None:
    """
    Monta um CustomPayload ListPicker válido para o Amazon Connect Chat Widget.
    Cada elemento recebe 'title' (enviado de volta ao Lex ao clicar) e 'subtitle' opcional.
    Garante entre 2 e 10 elementos para respeitar a validação estrita do Connect.
    """
    itens: list[dict[str, str]] = []
    vistos: set[str] = set()
    for el in elementos:
        t = _truncar(str(el.get("title") or ""), 120)
        if not t or t in vistos:
            continue
        vistos.add(t)
        entry: dict[str, str] = {"title": t}
        sub = _truncar(str(el.get("subtitle") or ""), 240)
        if sub:
            entry["subtitle"] = sub
        itens.append(entry)

    if len(itens) < 2:
        return None
    itens = itens[:10]

    conteudo: dict[str, Any] = {
        "title": _truncar(titulo, 500),
        "elements": itens,
    }
    if subtitulo:
        conteudo["subtitle"] = _truncar(subtitulo, 500)

    payload = {
        "templateType": "ListPicker",
        "version": "1.0",
        "data": {
            "content": conteudo,
        },
    }
    return {
        "contentType": "CustomPayload",
        "content": json.dumps(payload, ensure_ascii=False),
    }


def _montar_mensagens(
    mensagem_texto: str,
    interativo: dict[str, Any] | None = None,
    prefixo_texto: str | None = None,
) -> list[dict[str, Any]]:
    """
    Retorna a lista de mensagens Lex V2:
    - Se houver interativo (Connect Chat), envia opcionalmente um PlainText introdutório + CustomPayload.
    - Caso contrário (Voz ou Lex Test Console), envia apenas PlainText limpo.
    """
    if interativo:
        msgs: list[dict[str, Any]] = []
        if prefixo_texto and prefixo_texto.strip():
            msgs.append({"contentType": "PlainText", "content": prefixo_texto.strip()})
        msgs.append(interativo)
        return msgs
    return [{"contentType": "PlainText", "content": mensagem_texto}]


def fechar_intencao(
    intent_name: str,
    state: str,
    mensagem: str,
    session_attributes: dict[str, str] | None = None,
    slots: dict[str, Any] | None = None,
    interativo: dict[str, Any] | None = None,
    prefixo_texto: str | None = None,
) -> dict[str, Any]:
    """Monta resposta Lex V2 com dialogAction.type = 'Close'."""
    return {
        "sessionState": {
            "sessionAttributes": session_attributes or {},
            "dialogAction": {"type": "Close"},
            "intent": {
                "name": intent_name,
                "slots": slots or {},
                "state": state,
            },
        },
        "messages": _montar_mensagens(mensagem, interativo=interativo, prefixo_texto=prefixo_texto),
    }


def solicitar_intencao(
    mensagem: str,
    session_attributes: dict[str, str] | None = None,
    interativo: dict[str, Any] | None = None,
    prefixo_texto: str | None = None,
) -> dict[str, Any]:
    """Monta resposta Lex V2 com dialogAction.type = 'ElicitIntent'."""
    return {
        "sessionState": {
            "sessionAttributes": session_attributes or {},
            "dialogAction": {"type": "ElicitIntent"},
        },
        "messages": _montar_mensagens(mensagem, interativo=interativo, prefixo_texto=prefixo_texto),
    }


def solicitar_slot(
    intent_name: str,
    slot_to_elicit: str,
    mensagem: str,
    session_attributes: dict[str, str] | None = None,
    slots: dict[str, Any] | None = None,
    interativo: dict[str, Any] | None = None,
    prefixo_texto: str | None = None,
) -> dict[str, Any]:
    """Monta resposta Lex V2 com dialogAction.type = 'ElicitSlot'."""
    return {
        "sessionState": {
            "sessionAttributes": session_attributes or {},
            "dialogAction": {
                "type": "ElicitSlot",
                "slotToElicit": slot_to_elicit,
            },
            "intent": {
                "name": intent_name,
                "slots": slots or {},
                "state": "InProgress",
            },
        },
        "messages": _montar_mensagens(mensagem, interativo=interativo, prefixo_texto=prefixo_texto),
    }


# ----------------------------------------------------------------------------------------------
# Formatação humana (datas, horários, médicos, confirmação)
# ----------------------------------------------------------------------------------------------
def formatar_data_br(data_iso: str) -> str:
    texto = (data_iso or "").strip()
    partes = texto.split("-")
    if len(partes) == 3 and len(partes[0]) == 4:
        return f"{partes[2]}/{partes[1]}/{partes[0]}"
    return texto


def formatar_data_chip(data_iso: str) -> str:
    """Ex.: '2026-11-10' -> '10/11 (Ter)' para botões clicáveis e leitura rápida."""
    texto = (data_iso or "").strip()
    partes = texto.split("-")
    if len(partes) == 3 and len(partes[0]) == 4:
        sem = dia_semana_curto(texto)
        curta = f"{partes[2]}/{partes[1]}"
        return f"{curta} ({sem})" if sem else curta
    return texto


def formatar_data_voz(data_iso: str) -> str:
    """Converte '2026-11-10' em '10 de novembro' (leitura natural pela Polly)."""
    partes = (data_iso or "").strip().split("-")
    if len(partes) == 3 and len(partes[0]) == 4 and partes[1].isdigit() and 1 <= int(partes[1]) <= 12:
        return f"{int(partes[2])} de {MESES_EXTENSO[int(partes[1])]}"
    return data_iso


def nome_curto(nome: str) -> str:
    """'Dra. Mariana Rios Fictícia' -> 'Mariana Rios'"""
    return (nome or "").replace("Dra. ", "").replace("Dr. ", "").split(" Fict")[0].strip()


def formatar_horario_voz(horario: str) -> str:
    """Converte '08:30' ou '09:00' em texto fluido para síntese de voz."""
    partes = (horario or "").split(":")
    if len(partes) != 2:
        return horario
    hora = int(partes[0])
    minuto = int(partes[1])
    if minuto == 0:
        return f"{hora} horas"
    if minuto == 30:
        return f"{hora} e meia"
    return f"{hora} horas e {minuto} minutos"


def montar_list_picker_medicos(
    especialistas: list[dict[str, Any]],
    titulo: str,
    subtitulo: str,
) -> dict[str, Any] | None:
    """Cria um ListPicker clicável para os médicos encontrados + atalhos de troca."""
    elementos: list[dict[str, str]] = []
    for esp in especialistas[:3]:
        disp_lista = esp.get("disponibilidade", [])
        resumo_agenda: list[str] = []
        for d in disp_lista[:2]:
            dt_chip = formatar_data_chip(d.get("data", ""))
            hrs = ", ".join(d.get("horarios", [])[:3])
            if dt_chip and hrs:
                resumo_agenda.append(f"{dt_chip}: {hrs}")
        agenda_txt = " | ".join(resumo_agenda) if resumo_agenda else "Consultar agenda"
        end_curto = esp.get("bairro") or esp.get("endereco", "")
        elementos.append({
            "title": esp["nome"],
            "subtitle": f"{end_curto} • {agenda_txt}",
        })

    elementos.append({
        "title": "Buscar em outra cidade",
        "subtitle": "Consultar disponibilidade em outra cidade",
    })
    elementos.append({
        "title": "Trocar especialidade",
        "subtitle": "Escolher outra especialidade",
    })
    return construir_list_picker(titulo=titulo, subtitulo=subtitulo, elementos=elementos)


def formatar_resposta_busca(
    especialistas: list[dict[str, Any]],
    especialidade_display: str,
    cidade: str,
    canal: str = "CHAT",
    cidades_alternativas: list[str] | None = None,
    nome_usuario: str | None = None,
    nota_abertura: str | None = None,
) -> str:
    """Formata a lista de até 3 especialistas encontrados em texto (Voz e Chat PlainText)."""
    canal_upper = (canal or "CHAT").upper()
    saudacao = f"{nome_usuario}, " if nome_usuario else ""

    if not especialistas:
        alt_txt = ""
        if cidades_alternativas:
            alt_txt = f" Temos atendimento de {especialidade_display} em: {', '.join(cidades_alternativas[:5])}."
        if canal_upper == "VOICE":
            return (
                f"No momento não temos {especialidade_display} em {cidade}."
                f"{alt_txt} Qual cidade você prefere?"
            )
        return (
            f"No momento não temos {especialidade_display} em {cidade}.{alt_txt} "
            "Em qual cidade prefere buscar?"
        )

    selecionados = especialistas[:3]
    qtd_txt = "1 opção" if len(selecionados) == 1 else f"{len(selecionados)} opções"

    if canal_upper == "VOICE":
        abertura = f"{nota_abertura} " if nota_abertura else ""
        frases = [f"{abertura}Encontrei {qtd_txt} de {especialidade_display} em {cidade}."]
        for idx, esp in enumerate(selecionados, start=1):
            disp_lista = esp.get("disponibilidade", [])
            agenda_voz = []
            for d in disp_lista[:2]:
                dt = formatar_data_voz(d.get("data", ""))
                hrs = [formatar_horario_voz(h) for h in d.get("horarios", [])[:3]]
                if dt and hrs:
                    agenda_voz.append(f"dia {dt}, às {', '.join(hrs)}")
            agenda_str = "; ou ".join(agenda_voz) if agenda_voz else "sem horários livres"
            frases.append(
                f"Opção {idx}: {esp['nome']}, em {esp['endereco']}, com horários no {agenda_str}."
            )
        frases.append("Com qual profissional você prefere agendar?")
        return " ".join(frases)

    linhas: list[str] = []
    if nota_abertura:
        linhas.append(nota_abertura)
    linhas.append(f"Encontrei {qtd_txt} de {especialidade_display} em {cidade}:\n")
    for idx, esp in enumerate(selecionados, start=1):
        disp_lista = esp.get("disponibilidade", [])
        agenda_chat = []
        for d in disp_lista[:2]:
            dt = formatar_data_chip(d.get("data", ""))
            hrs = ", ".join(d.get("horarios", [])[:3])
            if dt and hrs:
                agenda_chat.append(f"{dt} ({hrs})")
        agenda_str = " ou ".join(agenda_chat) if agenda_chat else "Sem horários disponíveis"
        crm_txt = f" ({esp['crm']})" if esp.get("crm") else ""
        linhas.append(
            f"{idx}. {esp['nome']}{crm_txt}\n"
            f"   Endereço: {esp['endereco']}\n"
            f"   Próximas vagas: {agenda_str}\n"
        )
    linhas.append("Com qual profissional você prefere agendar?")
    return "\n".join(linhas)


def formatar_resposta_agendamento(
    resultado: dict[str, Any],
    canal: str = "CHAT",
    nome_usuario: str | None = None,
) -> str:
    """Formata a confirmação final do agendamento."""
    canal_upper = (canal or "CHAT").upper()
    chamar = f", {nome_usuario}" if nome_usuario else ""

    if not resultado.get("sucesso"):
        return resultado.get("mensagem", "Não foi possível concluir o agendamento. Tente escolher outro horário.")

    prof = resultado["profissional"]
    protocolo = resultado["protocolo"]
    data_br = formatar_data_br(resultado["data"])
    horario = resultado["horario"]

    if canal_upper == "VOICE":
        hora_falada = formatar_horario_voz(horario)
        protocolo_pausado = ", ".join(list(protocolo.replace("-", " ")))
        return (
            f"Agendamento confirmado{chamar}. "
            f"Consulta com {prof['nome']}, dia {formatar_data_voz(resultado['data'])}, às {hora_falada}, "
            f"em {prof['endereco']}, {prof['cidade']}. "
            f"Protocolo: {protocolo_pausado}. "
            f"Repetindo: {protocolo_pausado}. "
            "Precisa de mais alguma coisa?"
        )

    local_uf = f"/{prof['uf']}" if prof.get("uf") else ""
    return (
        f"Agendamento confirmado{chamar}:\n"
        f"• Protocolo: {protocolo}\n"
        f"• Paciente: {nome_usuario or 'Beneficiário'}\n"
        f"• Profissional: {prof['nome']} ({prof['especialidade']})\n"
        f"• Data e horário: {data_br} às {horario}\n"
        f"• Local: {prof['endereco']}, {prof['cidade']}{local_uf}"
    )
