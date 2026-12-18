"""
Interpretação de linguagem natural (Chat e Voz) para o agendamento do Guia Médico VidaPlena.

Entende como o beneficiário realmente escreve ou fala:
- médico: "Helena", "Dra. Mariana Rios", "opção 1", "o primeiro", "mais próximo", "qualquer um"
- data:   "10/11/2026", "10/11", "10/11 (Ter)", "dia 10", "10", "terça", "10 de novembro", "primeira data"
- horário: "08:30", "8:30", "8h30", "oito e meia", "às 10", "de manhã", "à tarde"
           + detecção aproximada com confirmação ("8" -> sugere "08:30" e pede confirmação!)
- confirmação: "sim", "isso", "pode ser", "confirmar", "não", "outro horário"
"""

from __future__ import annotations

import datetime
import json
import re
from typing import Any

from busca import normalizar_texto

PALAVRAS_TITULO = {"dr", "dra", "doutor", "doutora", "ficticio", "ficticia", "medico", "medica"}

NUMEROS_POR_EXTENSO: dict[str, int] = {
    "zero": 0, "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5,
    "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12, "treze": 13,
    "catorze": 14, "quatorze": 14, "quinze": 15, "dezesseis": 16, "dezessete": 17, "dezoito": 18,
    "dezenove": 19, "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50,
}

MESES: dict[str, int] = {
    "janeiro": 1, "fevereiro": 2, "marco": 3, "abril": 4, "maio": 5, "junho": 6, "julho": 7,
    "agosto": 8, "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
}

ORDINAIS: dict[str, int] = {
    "primeiro": 0, "primeira": 0, "segundo": 1, "segunda": 1, "terceiro": 2, "terceira": 2,
    "quarto": 3, "quarta": 3, "quinto": 4, "quinta": 4,
}

DIAS_SEMANA_NOMES = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]
DIAS_SEMANA_ABREV = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]

DIAS_SEMANA_BUSCA: dict[str, int] = {
    "segunda": 0, "segunda-feira": 0, "seg": 0,
    "terca": 1, "terca-feira": 1, "ter": 1,
    "quarta": 2, "quarta-feira": 2, "qua": 2,
    "quinta": 3, "quinta-feira": 3, "qui": 3,
    "sexta": 4, "sexta-feira": 4, "sex": 4,
    "sabado": 5, "sab": 5,
    "domingo": 6, "dom": 6,
}

ANO_PADRAO = datetime.date.today().year


def _palavras(texto: str | None) -> list[str]:
    return re.findall(r"[a-z0-9]+", normalizar_texto(texto))


def converter_numeros_extenso(texto: str | None) -> str:
    """
    Converte números falados em dígitos ("oito e meia" -> "8 e 30", "vinte e um" -> "21",
    "dez de novembro" -> "10 de novembro"), facilitando o reconhecimento na Voz e no Chat.
    """
    palavras = _palavras(texto)
    saida: list[str] = []
    i = 0
    while i < len(palavras):
        p = palavras[i]
        if p in NUMEROS_POR_EXTENSO:
            valor = NUMEROS_POR_EXTENSO[p]
            if (
                valor in (20, 30, 40, 50)
                and i + 2 < len(palavras)
                and palavras[i + 1] == "e"
                and palavras[i + 2] in NUMEROS_POR_EXTENSO
                and NUMEROS_POR_EXTENSO[palavras[i + 2]] < 10
            ):
                valor += NUMEROS_POR_EXTENSO[palavras[i + 2]]
                i += 2
            saida.append(str(valor))
        elif p == "meia":
            saida.append("30")
        else:
            saida.append(p)
        i += 1
    return " ".join(saida)


def _parse_iso_date(data_iso: str) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(data_iso)
    except Exception:
        return None


def dia_semana_curto(data_iso: str) -> str:
    dt = _parse_iso_date(data_iso)
    return DIAS_SEMANA_ABREV[dt.weekday()] if dt else ""


def dia_semana_completo(data_iso: str) -> str:
    dt = _parse_iso_date(data_iso)
    return DIAS_SEMANA_NOMES[dt.weekday()] if dt else ""


# ----------------------------------------------------------------------------------------------
# Confirmação natural (Sim / Não)
# ----------------------------------------------------------------------------------------------
_REGEX_SIM = re.compile(
    r"\b("
    r"sim|s|isso|isso mesmo|exato|exatamente|confirmo|confirmar|confirmado|"
    r"pode ser|pode marcar|pode agendar|pode confirmar|quero sim|quero esse|quero essa|"
    r"beleza|ok|okay|certo|perfeito|combinado|fechado|claro|com certeza|positivo|bora|manda ver|"
    r"aceito|tudo certo|ta bom|esta bom|ta otimo|otimo"
    r")\b",
    re.IGNORECASE,
)

_REGEX_NAO = re.compile(
    r"\b("
    r"nao|n|negativo|errado|cancela|cancelar|nao quero|outro|outra|escolher outro|mudar|alterar|trocar"
    r")\b",
    re.IGNORECASE,
)


def interpretar_confirmacao(texto: str | None) -> str | None:
    """Retorna 'sim', 'nao' ou None a partir de uma resposta livre ou clique de QuickReply."""
    txt = normalizar_texto(texto)
    if not txt:
        return None
    # Checa negação explícita primeiro quando contém "não" ou "escolher outro" / "mudar"
    if _REGEX_NAO.search(txt) and not re.search(r"\b(sim|confirmar agendamento|sim confirmar)\b", txt):
        return "nao"
    if _REGEX_SIM.search(txt):
        return "sim"
    return None


# ----------------------------------------------------------------------------------------------
# Médico
# ----------------------------------------------------------------------------------------------
def tokens_nome_medico(nome: str | None) -> list[str]:
    """'Dra. Mariana Rios Fictícia' -> ['mariana', 'rios']"""
    return [t for t in _palavras(nome) if t not in PALAVRAS_TITULO and len(t) >= 3 and not t.isdigit()]


def pontuar_nome(texto: str | None, nome_medico: str | None) -> int:
    """Quantos tokens do nome do médico aparecem na fala do usuário (aceita nome colado)."""
    tokens_med = tokens_nome_medico(nome_medico)
    if not tokens_med:
        return 0
    palavras_usuario = set(_palavras(texto))
    pontos = sum(1 for t in tokens_med if t in palavras_usuario)
    if pontos == 0:
        colado = "".join(_palavras(texto))
        if "".join(tokens_med) in colado:
            pontos = len(tokens_med)
    return pontos


def escolher_por_ordem(texto: str | None, opcoes_ids: list[str], aceitar_numero_solto: bool) -> str | None:
    """Reconhece 'opção 1', 'o primeiro', 'mais próximo', 'qualquer um', 'número 2' ou '1'."""
    if not opcoes_ids:
        return None
    norm = normalizar_texto(texto)
    if re.search(r"\b(qualquer um|qualquer uma|tanto faz|mais proximo|mais proxima|mais cedo|o mais rapido)\b", norm):
        return opcoes_ids[0]

    palavras = converter_numeros_extenso(texto).split()
    if not palavras:
        return None
    for idx, p in enumerate(palavras):
        if p in ORDINAIS and ORDINAIS[p] < len(opcoes_ids):
            return opcoes_ids[ORDINAIS[p]]
        if p in ("opcao", "numero") and idx + 1 < len(palavras) and palavras[idx + 1].isdigit():
            n = int(palavras[idx + 1])
            if 1 <= n <= len(opcoes_ids):
                return opcoes_ids[n - 1]
    if aceitar_numero_solto and len(palavras) <= 2 and palavras[-1].isdigit():
        n = int(palavras[-1])
        if 1 <= n <= len(opcoes_ids):
            return opcoes_ids[n - 1]
    return None


# ----------------------------------------------------------------------------------------------
# Data
# ----------------------------------------------------------------------------------------------
def _iso(ano: int, mes: int, dia: int) -> str | None:
    try:
        return datetime.date(ano, mes, dia).isoformat()
    except ValueError:
        return None


def extrair_data_texto(texto: str | None, ano_referencia: int | None = None) -> str | None:
    """
    Extrai data explícita em padrão brasileiro e devolve 'YYYY-MM-DD'.
    Aceita: 10/11/2026, 10-11-2026, 10/11, '10/11 (Ter)', 2026-11-10, '10 de novembro'.
    """
    if not texto:
        return None
    bruto = str(texto)
    ano_pad = ano_referencia or ANO_PADRAO

    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", bruto)
    if m:
        return _iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.search(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b", bruto)
    if m:
        return _iso(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    m = re.search(r"\b(\d{1,2})/(\d{1,2})\b", bruto)
    if m:
        return _iso(ano_pad, int(m.group(2)), int(m.group(1)))
    convertido = converter_numeros_extenso(bruto)
    m = re.search(r"\b(\d{1,2}) de (" + "|".join(MESES) + r")(?: de (\d{4}))?\b", convertido)
    if m:
        ano = int(m.group(3)) if m.group(3) else ano_pad
        return _iso(ano, MESES[m.group(2)], int(m.group(1)))
    return None


def resolver_data_disponivel(texto: str | None, datas_disponiveis: list[str], etapa_data: bool) -> str | None:
    """
    Resolve a data escolhida comparando com a agenda real do médico.
    Aceita datas completas, '10/11 (Ter)', 'dia 10', '10', dia da semana ('terça', 'quinta'),
    e ordinais ('primeira', 'mais próxima').
    """
    if not texto or not datas_disponiveis:
        return None

    ano_ref = int(datas_disponiveis[0].split("-")[0]) if datas_disponiveis[0][:4].isdigit() else ANO_PADRAO

    explicita = extrair_data_texto(texto, ano_referencia=ano_ref)
    if explicita:
        if explicita in datas_disponiveis:
            return explicita
        # Desfaz eventual inversão dia/mês do AMAZON.Date (ex.: 2026-10-11 -> 2026-11-10)
        a, m, d = explicita.split("-")
        invertida = f"{a}-{d}-{m}"
        if invertida in datas_disponiveis:
            return invertida
        return explicita

    if not etapa_data:
        return None

    norm = normalizar_texto(texto)

    # "mais próxima", "mais cedo", "qualquer dia", "amanhã"
    if re.search(r"\b(mais proxima|mais proximo|mais cedo|qualquer dia|tanto faz|primeira data|o quanto antes)\b", norm):
        return datas_disponiveis[0]

    # Dia da semana ("terça", "quinta", "sexta") — evita ambiguidade com "segunda opção" / "quarta opção"
    palavras_norm = _palavras(norm)
    for token in palavras_norm:
        if token in DIAS_SEMANA_BUSCA:
            # Se veio seguido de "opcao"/"data", trata como ordinal (ex.: "segunda data")
            idx_tok = palavras_norm.index(token)
            eh_ordinal_explicito = (
                idx_tok + 1 < len(palavras_norm)
                and palavras_norm[idx_tok + 1] in ("data", "opcao", "escolha")
            )
            if not eh_ordinal_explicito:
                alvo_wd = DIAS_SEMANA_BUSCA[token]
                for d_iso in datas_disponiveis:
                    dt = _parse_iso_date(d_iso)
                    if dt and dt.weekday() == alvo_wd:
                        return d_iso

    palavras = converter_numeros_extenso(texto).split()
    for p in palavras:
        if p in ORDINAIS and ORDINAIS[p] < len(datas_disponiveis):
            return datas_disponiveis[ORDINAIS[p]]

    numeros = [int(p) for p in palavras if p.isdigit() and 1 <= int(p) <= 31]
    if numeros:
        dia = numeros[0]
        for d in datas_disponiveis:
            if int(d.split("-")[2]) == dia:
                return d
        # Se digitou "1" ou "2" como índice quando nenhum dia do mês tem esse número
        if len(numeros) == 1 and 1 <= dia <= len(datas_disponiveis):
            return datas_disponiveis[dia - 1]
    return None


# ----------------------------------------------------------------------------------------------
# Horário (exato + aproximado com confirmação natural!)
# ----------------------------------------------------------------------------------------------
def _hhmm(h: int, m: int) -> str | None:
    if 0 <= h <= 23 and 0 <= m <= 59:
        return f"{h:02d}:{m:02d}"
    return None


def _minutos(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def extrair_horario_texto(texto: str | None, etapa_horario: bool) -> tuple[str | None, bool]:
    """
    Extrai horário em 'HH:MM' e indica se os minutos foram informados explicitamente.
    Retorna (horario_hhmm, minutos_explicitos).
    Ex.:
    - "08:30" / "8h30" / "oito e meia" -> ("08:30", True)
    - "8" / "8h" / "às 8" / "oito" -> ("08:00", False)
    """
    if not texto:
        return None, False
    bruto = str(texto)

    m = re.search(r"\b(\d{1,2}):(\d{2})(?::\d{2})?\b", bruto)
    if m:
        return _hhmm(int(m.group(1)), int(m.group(2))), True

    convertido = converter_numeros_extenso(bruto)

    m = re.search(r"\b(\d{1,2})\s*h(?:oras?)?(?:\s*e)?\s*(\d{1,2})(?:\s*minutos?)?\b", convertido)
    if m:
        return _hhmm(int(m.group(1)), int(m.group(2))), True

    m = re.search(r"\b(\d{1,2})\s*h(?:oras?)?\b", convertido)
    if m:
        return _hhmm(int(m.group(1)), 0), False

    m = re.search(r"\bas\s+(\d{1,2})\s+e\s+(\d{1,2})\b", convertido)
    if m:
        return _hhmm(int(m.group(1)), int(m.group(2))), True

    m = re.search(r"\bas\s+(\d{1,2})\b", convertido)
    if m:
        return _hhmm(int(m.group(1)), 0), False

    if etapa_horario:
        m = re.search(r"\b(\d{1,2})\s+e\s+(\d{1,2})\b", convertido)
        if m:
            return _hhmm(int(m.group(1)), int(m.group(2))), True
        numeros = [p for p in convertido.split() if p.isdigit()]
        if len(numeros) == 1:
            n = int(numeros[0])
            if 0 <= n <= 23:
                return _hhmm(n, 0), False

    return None, False


def resolver_horario_com_sugestao(
    texto: str | None,
    horarios_dia: list[str],
    etapa_horario: bool,
) -> dict[str, Any]:
    """
    Interpreta o horário pedido pelo usuário e decide entre:
    - status='exato': corresponde exatamente a um horário livre (ex.: '08:30', '8h30', 'oito e meia', 'primeiro')
    - status='sugerido': usuário digitou forma abreviada/próxima (ex.: '8' quando há '08:30', ou '2' quando há '14:30',
      ou '9' próximo de '08:30') -> o bot deve perguntar: 'Você quer 08:30 mesmo?'
    - status='periodo': usuário disse 'de manhã' ou 'à tarde' e há mais de 1 horário nesse período
    - status='indisponivel': horário fora da agenda e distante dos disponíveis
    - status='nao_identificado': não mencionou horário
    """
    if not texto:
        return {"status": "nao_identificado"}

    norm = normalizar_texto(texto)

    # 1. Ordinais e preferências diretas na etapa de horário
    if etapa_horario and horarios_dia:
        if re.search(r"\b(mais cedo|primeiro horario|o primeiro|primeira opcao)\b", norm):
            return {"status": "exato", "horario": horarios_dia[0]}
        if re.search(r"\b(mais tarde|ultimo horario|o ultimo)\b", norm):
            return {"status": "exato", "horario": horarios_dia[-1]}
        for p in converter_numeros_extenso(texto).split():
            if p in ORDINAIS and ORDINAIS[p] < len(horarios_dia):
                return {"status": "exato", "horario": horarios_dia[ORDINAIS[p]]}

        # Filtro por período ("manhã" / "tarde")
        if re.search(r"\b(manha|de manha|pela manha|cedinho|cedo)\b", norm):
            manha = [h for h in horarios_dia if int(h.split(":")[0]) < 12]
            if len(manha) == 1:
                return {"status": "sugerido", "horario": manha[0], "pedido": "manhã", "motivo": "periodo"}
            if len(manha) > 1:
                return {"status": "periodo", "periodo": "manhã", "horarios": manha}
        if re.search(r"\b(tarde|a tarde|de tarde|pela tarde)\b", norm):
            tarde = [h for h in horarios_dia if int(h.split(":")[0]) >= 12]
            if len(tarde) == 1:
                return {"status": "sugerido", "horario": tarde[0], "pedido": "tarde", "motivo": "periodo"}
            if len(tarde) > 1:
                return {"status": "periodo", "periodo": "tarde", "horarios": tarde}

    # 2. Extração de horário numérico/por extenso
    hr, min_explicitos = extrair_horario_texto(texto, etapa_horario)
    if not hr:
        return {"status": "nao_identificado"}

    if not horarios_dia:
        return {"status": "exato", "horario": hr}

    # 2a. Correspondência exata direta (ex.: "08:30" ou "10" quando "10:00" existe)
    if hr in horarios_dia:
        return {"status": "exato", "horario": hr}

    # 2b. Correspondência exata convertendo para tarde (+12h) — ex.: "2 e meia" -> "14:30"
    h_num, m_num = (int(x) for x in hr.split(":"))
    hr_tarde = _hhmm(h_num + 12, m_num) if 1 <= h_num <= 7 else None
    if hr_tarde and hr_tarde in horarios_dia:
        if min_explicitos:
            return {"status": "exato", "horario": hr_tarde}
        return {"status": "sugerido", "horario": hr_tarde, "pedido": str(h_num), "motivo": "tarde"}

    # 2c. Mesmo bloco de hora (CASO PRINCIPAL: usuário digita "8" ou "8h" e há "08:30"!)
    horas_alvo = [h_num]
    if 1 <= h_num <= 7:
        horas_alvo.append(h_num + 12)

    mesma_hora = [h for h in horarios_dia if int(h.split(":")[0]) in horas_alvo]
    if len(mesma_hora) == 1:
        return {
            "status": "sugerido",
            "horario": mesma_hora[0],
            "pedido": texto.strip(),
            "motivo": "mesma_hora",
        }
    if len(mesma_hora) > 1:
        # Se houver dois na mesma hora (ex.: 08:00 e 08:30), pega o mais próximo
        mais_prox = min(mesma_hora, key=lambda h: abs(_minutos(h) - _minutos(hr)))
        return {
            "status": "sugerido",
            "horario": mais_prox,
            "pedido": texto.strip(),
            "motivo": "mesma_hora",
        }

    # 2d. Se digitou apenas 1 número pequeno (ex.: "1" ou "2") que não bate com nenhuma hora,
    #     mas corresponde ao índice da lista de horários, sugere com confirmação!
    if etapa_horario and not min_explicitos and 1 <= h_num <= len(horarios_dia):
        return {
            "status": "sugerido",
            "horario": horarios_dia[h_num - 1],
            "pedido": texto.strip(),
            "motivo": "indice",
        }

    # 2e. Horário aproximado (diferença de até 60 minutos de algum horário disponível)
    melhor_prox = None
    menor_diff = 999
    for h_alvo in horas_alvo:
        ref_min = h_alvo * 60 + m_num
        for disp in horarios_dia:
            diff = abs(_minutos(disp) - ref_min)
            if diff < menor_diff:
                menor_diff = diff
                melhor_prox = disp

    if melhor_prox and menor_diff <= 60:
        return {
            "status": "sugerido",
            "horario": melhor_prox,
            "pedido": texto.strip(),
            "motivo": "mais_proximo",
        }

    return {"status": "indisponivel", "horario": hr}


def resolver_horario_disponivel(texto: str | None, horarios_dia: list[str], etapa_horario: bool) -> str | None:
    """Wrapper de compatibilidade: retorna o horário apenas quando há correspondência exata."""
    res = resolver_horario_com_sugestao(texto, horarios_dia, etapa_horario)
    if res.get("status") == "exato":
        return res.get("horario")
    return None


# ----------------------------------------------------------------------------------------------
# Extração do texto real do turno (compatível com Chat, Voz e Interactive Response)
# ----------------------------------------------------------------------------------------------
def _desembrulhar_interativo(texto: str) -> str:
    """Se um canal enviar JSON de interactive.response como transcript, extrai o título escolhido."""
    s = texto.strip()
    if s.startswith("{") and s.endswith("}"):
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                data = obj.get("data")
                if isinstance(data, dict):
                    conteudo = data.get("content")
                    if isinstance(conteudo, str) and conteudo.strip():
                        return conteudo.strip()
                    if isinstance(conteudo, dict) and conteudo.get("title"):
                        return str(conteudo["title"]).strip()
                    if data.get("title"):
                        return str(data["title"]).strip()
        except Exception:
            pass
    return s


def coletar_textos_usuario(event: dict[str, Any]) -> list[str]:
    """
    Retorna o que o usuário disse/digitou/clicou NESTE turno:
    inputTranscript (chat, interactive click e voz) ou transcriptions[0].
    """
    textos: list[str] = []

    def _add(v: Any) -> None:
        if isinstance(v, str) and v.strip():
            limpo = _desembrulhar_interativo(v)
            if limpo and limpo not in textos:
                textos.append(limpo)

    _add(event.get("inputTranscript"))
    transcricoes = event.get("transcriptions") or []
    if transcricoes and isinstance(transcricoes[0], dict):
        _add(transcricoes[0].get("transcription"))
    return textos
