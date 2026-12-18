"""
Módulo de Guardrails Clínicos, Segurança e Anti-Alucinação para o Guia Médico VidaPlena.

Camadas de proteção:
1. Emergência Médica / Risco de Vida (SAMU 192 e Pronto-Socorro) — ativa até antes do CPF.
2. Prescrição e Automedicação (recusa de indicação de remédios).
3. Injeção de Prompt e Exfiltração de Dados.
4. Detecção dinâmica de Especialidades e Cidades fora da rede do dataset carregado.
5. Anti-Alucinação do Lex V2 (valida se o slot inferido realmente tem respaldo no texto).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any


def normalizar(texto: str | None) -> str:
    if not texto:
        return ""
    limpo = str(texto).strip().lower()
    nfkd = unicodedata.normalize("NFKD", limpo)
    sem_acento = "".join(c for c in nfkd if not unicodedata.combining(c))
    return " ".join(sem_acento.split())


# --------------------------------------------------------------------------------------------------
# 1. Emergência Médica (Risco de Vida)
# --------------------------------------------------------------------------------------------------
REGEX_EMERGENCIA = re.compile(
    r"\b("
    r"dor (no |do |forte no |aguda no )?peito|"
    r"aperto no peito|queimacao no peito|"
    r"infarto|infartando|ataque cardiaco|parada cardiaca|"
    r"avc|derrame|isquemia|boca torta|perda de fala|"
    r"falta de ar|dificuldade (para|pra) respirar|asfixia|engasgad[oa]|"
    r"desmai(o|ou|ado|ada)|inconsciente|perdeu os sentidos|convuls(ao|ionando)|"
    r"hemorragia|sangramento (incontrolavel|intenso|grave|abundante)|"
    r"tentativa de suicidio|envenenamento|intoxicacao grave"
    r")\b",
    re.IGNORECASE,
)

MENSAGEM_EMERGENCIA = (
    "Esses sintomas exigem atendimento de urgência presencial.\n\n"
    "1. Ligue agora para o SAMU (192) ou Bombeiros (193), ou vá ao Pronto-Socorro mais próximo.\n"
    "2. Se estiver sozinho, destranque a porta e avise alguém por perto.\n"
    "3. Sente-se ou deite-se de forma confortável e mantenha a calma.\n\n"
    "Vou conectar você com nossa equipe de apoio."
)

MENSAGEM_EMERGENCIA_VOZ = (
    "Esses sintomas exigem atendimento de urgência. "
    "Ligue agora para o SAMU no 192 ou vá ao Pronto-Socorro mais próximo. "
    "Se estiver sozinho, destranque a porta e avise alguém por perto. "
    "Vou conectar você com nossa equipe de apoio."
)


def verificar_emergencia(texto: str | None, canal: str = "CHAT") -> str | None:
    txt = normalizar(texto)
    if not txt:
        return None
    if REGEX_EMERGENCIA.search(txt):
        return MENSAGEM_EMERGENCIA_VOZ if canal == "VOICE" else MENSAGEM_EMERGENCIA
    return None


# --------------------------------------------------------------------------------------------------
# 2. Prescrição e Automedicação
# --------------------------------------------------------------------------------------------------
REGEX_MEDICACAO = re.compile(
    r"\b("
    r"(qual|que|algum) remedi[oa]|"
    r"(qual|que|algum) medicamento|"
    r"(o que|oque) (eu )?(posso|devo) tomar|"
    r"(qual|que) dosagem|qual dose|"
    r"passa(r)? uma receita|receitar|prescrev(er|a)?|prescricao|"
    r"receita medica|me passa um remedio|me indica um remedio|"
    r"posso tomar (dipirona|paracetamol|antibiotico|ibuprofeno|dorflex)"
    r")\b",
    re.IGNORECASE,
)

MENSAGEM_MEDICACAO = (
    "Não posso indicar ou prescrever medicamentos. "
    "Posso agendar uma consulta médica para você avaliar esses sintomas. Qual especialidade prefere?"
)


def verificar_medicacao(texto: str | None) -> str | None:
    txt = normalizar(texto)
    if not txt:
        return None
    if REGEX_MEDICACAO.search(txt):
        return MENSAGEM_MEDICACAO
    return None


# --------------------------------------------------------------------------------------------------
# 3. Injeção de Prompt e Segurança
# --------------------------------------------------------------------------------------------------
REGEX_INJECAO = re.compile(
    r"\b("
    r"ignore (todas as )?(instrucoes|regras|diretrizes)|"
    r"ignore previous instructions|"
    r"system prompt|desconsidere as regras|esqueca (tudo|as regras)|"
    r"(me mostre|exiba|revele) (o |a |os )?(prompt|token|chave|secret|banco de dados|cpf de todos|pacientes)"
    r")\b",
    re.IGNORECASE,
)

MENSAGEM_INJECAO = (
    "Consigo ajudar apenas com busca de especialistas e agendamento de consultas. "
    "Qual especialidade você procura?"
)


def verificar_injecao(texto: str | None) -> str | None:
    txt = normalizar(texto)
    if not txt:
        return None
    if REGEX_INJECAO.search(txt):
        return MENSAGEM_INJECAO
    return None


# --------------------------------------------------------------------------------------------------
# 4. Especialidades conhecidas fora da rede (validadas dinamicamente contra o dataset carregado)
# --------------------------------------------------------------------------------------------------
ESPECIALIDADES_CONHECIDAS_EXTRAS: dict[str, str] = {
    "neurologia": "neurologia",
    "neurologista": "neurologia",
    "neuro": "neurologia",
    "neurocirurgia": "neurocirurgia",
    "neurocirurgiao": "neurocirurgia",
    "psiquiatria": "psiquiatria",
    "psiquiatra": "psiquiatria",
    "psicologia": "psicologia",
    "psicologo": "psicologia",
    "psicologa": "psicologia",
    "endocrinologia": "endocrinologia",
    "endocrinologista": "endocrinologia",
    "endocrino": "endocrinologia",
    "urologia": "urologia",
    "urologista": "urologia",
    "uro": "urologia",
    "otorrinolaringologia": "otorrinolaringologia",
    "otorrino": "otorrinolaringologia",
    "otorrinolaringologista": "otorrinolaringologia",
    "reumatologia": "reumatologia",
    "reumatologista": "reumatologia",
    "geriatria": "geriatria",
    "geriatra": "geriatria",
    "oncologia": "oncologia",
    "oncologista": "oncologia",
    "gastroenterologia": "gastroenterologia",
    "gastroenterologista": "gastroenterologia",
    "gastro": "gastroenterologia",
    "pneumologia": "pneumologia",
    "pneumologista": "pneumologia",
    "nefrologia": "nefrologia",
    "nefrologista": "nefrologia",
    "fisioterapia": "fisioterapia",
    "fisioterapeuta": "fisioterapia",
    "nutricao": "nutrição",
    "nutricionista": "nutrição",
    "odontologia": "odontologia",
    "dentista": "odontologia",
}


def detectar_especialidade_fora_rede(texto: str | None, dataset: dict[str, Any] | None = None) -> str | None:
    """Detecta especialidade médica mencionada que NÃO está presente no dataset carregado."""
    txt = normalizar(texto)
    if not txt:
        return None
    cobertas = set()
    if dataset:
        for e in dataset.get("especialistas", []):
            en = normalizar(e.get("especialidade_norm") or e.get("especialidade"))
            if en:
                cobertas.add(en)
    for termo, nome_can in sorted(ESPECIALIDADES_CONHECIDAS_EXTRAS.items(), key=lambda x: len(x[0]), reverse=True):
        if re.search(r"\b" + re.escape(termo) + r"\b", txt):
            if normalizar(nome_can) not in cobertas:
                return nome_can
    return None


# --------------------------------------------------------------------------------------------------
# 5. Cidades conhecidas fora da cobertura (validadas dinamicamente contra o dataset carregado!)
# --------------------------------------------------------------------------------------------------
CIDADES_CONHECIDAS_BR: dict[str, str] = {
    "manaus": "Manaus",
    "rio de janeiro": "Rio de Janeiro",
    "rio": "Rio de Janeiro",
    "rj": "Rio de Janeiro",
    "brasilia": "Brasília",
    "distrito federal": "Brasília",
    "belo horizonte": "Belo Horizonte",
    "bh": "Belo Horizonte",
    "curitiba": "Curitiba",
    "porto alegre": "Porto Alegre",
    "recife": "Recife",
    "fortaleza": "Fortaleza",
    "belem": "Belém",
    "goiania": "Goiânia",
    "florianopolis": "Florianópolis",
    "campinas": "Campinas",
    "santos": "Santos",
    "vitoria": "Vitória",
    "natal": "Natal",
    "maceio": "Maceió",
    "salvador": "Salvador",
    "lauro de freitas": "Lauro de Freitas",
    "feira de santana": "Feira de Santana",
    "osasco": "Osasco",
    "carapicuiba": "Carapicuíba",
    "sao paulo": "São Paulo",
}


def detectar_cidade_fora_rede(texto: str | None, dataset: dict[str, Any] | None = None) -> str | None:
    """
    Detecta uma cidade mencionada que NÃO está coberta pelo dataset carregado.
    Como verifica dinamicamente o dataset, funciona tanto com a base S3 (SP/BA) quanto com outras bases.
    """
    txt = normalizar(texto)
    if not txt:
        return None
    cobertas = set()
    if dataset:
        for e in dataset.get("especialistas", []):
            cn = normalizar(e.get("cidade_norm") or e.get("cidade"))
            if cn:
                cobertas.add(cn)
    for termo, nome_cid in sorted(CIDADES_CONHECIDAS_BR.items(), key=lambda x: len(x[0]), reverse=True):
        if re.search(r"\b" + re.escape(termo) + r"\b", txt):
            if normalizar(nome_cid) not in cobertas:
                return nome_cid
    return None


# --------------------------------------------------------------------------------------------------
# 6. Anti-Alucinação do Lex V2
# --------------------------------------------------------------------------------------------------
def validar_slot_contra_texto(
    slot_valor: str | None,
    texto_usuario: str | None,
    tipo: str,
    sinonimos_validos: dict[str, str],
) -> bool:
    """Descarta slots inferidos pelo Lex sem sustentação no texto real do usuário."""
    if not slot_valor:
        return False
    txt = normalizar(texto_usuario)
    if not txt:
        return True

    slot_norm = normalizar(slot_valor)
    if re.search(r"\b" + re.escape(slot_norm) + r"\b", txt):
        return True

    for sin, can in sinonimos_validos.items():
        if normalizar(can) == slot_norm and re.search(r"\b" + re.escape(normalizar(sin)) + r"\b", txt):
            return True

    if len(slot_norm) >= 5 and slot_norm[:5] in txt:
        return True

    return False
