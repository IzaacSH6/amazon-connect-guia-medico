"""
AWS Lambda de Fulfillment e Gerenciamento de Diálogo para o GuiaMedicoBot (Amazon Lex V2 - pt_BR).

Recursos principais:
1. Autenticação simples por CPF (ex.: 123.456.783-05 -> Izaac, com localização região/estado/cidade).
2. Reconhecimento dinâmico de intenção: pedido geral vs. especialidade específica, termos populares,
   sintomas ("dor no músculo", "médico de osso"), e localidade primeiro ou especialidade primeiro.
3. Fallback inteligente e troca de contexto a qualquer momento ("mudei de ideia, quero cardiologista").
4. Escolha simplificada de horários/datas com confirmação ("8" -> "Você quer 08:30 mesmo?").
5. Respostas omnichannel: Interactive Messages clicáveis (QuickReply / ListPicker) no Amazon Connect Chat
   e texto natural pausado para Amazon Polly Neural na Voz.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from agendamento import (
    formatar_data_br,
    localizar_profissional,
    validar_e_agendar,
)
from beneficiarios import (
    buscar_beneficiario_por_cpf,
    extrair_cpf_texto,
    formatar_cpf,
    formatar_localizacao_beneficiario,
    mascarar_cpf,
)
from busca import (
    SINONIMOS_CIDADE,
    SINONIMOS_ESPECIALIDADE,
    buscar_especialistas,
    detectar_especialidade_detalhada,
    detectar_localidade_texto,
    listar_cidades_com_especialidade,
    listar_cidades_disponiveis,
    listar_cidades_por_filtro_geo,
    listar_especialidades_disponiveis,
    listar_especialidades_na_cidade,
    nome_exibicao_especialidade,
    normalizar_cidade,
    normalizar_dataset,
    normalizar_especialidade,
    normalizar_texto,
)
from guardrails import (
    detectar_cidade_fora_rede,
    detectar_especialidade_fora_rede,
    validar_slot_contra_texto,
    verificar_emergencia,
    verificar_injecao,
    verificar_medicacao,
)
from interpretacao import (
    coletar_textos_usuario,
    escolher_por_ordem,
    interpretar_confirmacao,
    resolver_data_disponivel,
    resolver_horario_com_sugestao,
)
from respostas import (
    construir_quick_reply,
    fechar_intencao,
    formatar_data_chip,
    formatar_data_voz,
    formatar_horario_voz,
    formatar_resposta_agendamento,
    formatar_resposta_busca,
    montar_list_picker_medicos,
    nome_curto,
    solicitar_intencao,
    suporta_interativo,
)

VERSAO_LAMBDA = "2026-12-08.1"

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()
logger = logging.getLogger("guia_medico_fulfillment")
logger.setLevel(getattr(logging, LOG_LEVEL, logging.INFO))

_DATASET_CACHE: dict[str, Any] | None = None

_CANDIDATOS_DATASET_LOCAL = [
    Path(__file__).resolve().parent / "guia-medico.json",
    Path(__file__).resolve().parent / "data" / "guia-medico.json",
    Path(__file__).resolve().parent.parent / "guia-medico.json",
    Path(__file__).resolve().parent.parent.parent / "data" / "guia-medico.json",
]

MAX_TENTATIVAS_CPF = 3
MAX_TENTATIVAS_ETAPA = 3


def carregar_dataset(forcar_recarga: bool = False) -> dict[str, Any]:
    """
    Carrega e normaliza o dataset do S3 (DATA_BUCKET / DATA_KEY) com cache em memória.
    Em ambiente local/fallback, lê guia-medico.json localmente.
    """
    global _DATASET_CACHE
    if _DATASET_CACHE is not None and not forcar_recarga:
        return _DATASET_CACHE

    bucket = os.environ.get("DATA_BUCKET", "").strip()
    key = os.environ.get("DATA_KEY", "data/guia-medico.json").strip()
    region = os.environ.get("AWS_REGION")

    if bucket and not bucket.startswith("<"):
        import boto3

        s3_kwargs = {"region_name": region} if region and not region.startswith("<") else {}
        s3_client = boto3.client("s3", **s3_kwargs)
        logger.info("Carregando dataset do S3 (chave=%s)", key)
        response = s3_client.get_object(Bucket=bucket, Key=key)
        conteudo = response["Body"].read().decode("utf-8")
        _DATASET_CACHE = normalizar_dataset(json.loads(conteudo))
        return _DATASET_CACHE

    for caminho in _CANDIDATOS_DATASET_LOCAL:
        if caminho.exists():
            with open(caminho, "r", encoding="utf-8") as f:
                _DATASET_CACHE = normalizar_dataset(json.load(f))
                return _DATASET_CACHE

    raise FileNotFoundError("Dataset guia-medico.json não encontrado no S3 nem nos caminhos locais.")


# ----------------------------------------------------------------------------------------------
# Utilitários de sessão, slots e comandos conversacionais
# ----------------------------------------------------------------------------------------------
def _obter_slot(slots: dict[str, Any], nome_slot: str) -> dict[str, Any] | None:
    if not slots or not isinstance(slots, dict):
        return None
    slot_obj = slots.get(nome_slot)
    if slot_obj is None:
        for k, v in slots.items():
            if k.lower() == nome_slot.lower():
                slot_obj = v
                break
    if not slot_obj or not isinstance(slot_obj, dict):
        return None
    val = slot_obj.get("value")
    return val if isinstance(val, dict) else None


def extrair_valor_slot(slots: dict[str, Any], nome_slot: str) -> str | None:
    val = _obter_slot(slots, nome_slot)
    if not val:
        return None
    resolved = val.get("resolvedValues")
    if isinstance(resolved, list) and len(resolved) > 0 and resolved[0]:
        return str(resolved[0])
    interpreted = val.get("interpretedValue")
    return str(interpreted) if interpreted else None


def extrair_original_slot(slots: dict[str, Any], nome_slot: str) -> str | None:
    val = _obter_slot(slots, nome_slot)
    if not val:
        return None
    orig = val.get("originalValue")
    return str(orig) if orig else None


def detectar_canal(event: dict[str, Any], session_attrs: dict[str, str]) -> str:
    input_mode = event.get("inputMode")
    if input_mode == "Speech":
        return "VOICE"
    if session_attrs.get("gm_canal"):
        return session_attrs["gm_canal"].upper()
    return "CHAT"


_REGEX_NEGACAO_ATENDENTE = re.compile(
    r"\b("
    r"nao\s+(quero|preciso|precisa|desejo|gostaria)(\s+de)?(\s+(falar\s+com|ir\s+para|ser\s+transferid[oa]\s+para))?(\s+(um|uma|o|a))?\s+(atendente|humano|pessoa|suporte)|"
    r"nao\s+(me\s+)?(transf\w*|encaminh\w*)(\s+para\s+(um\s+|o\s+)?(atendente|humano|pessoa))?|"
    r"sem\s+(atendente|humano|transferencia)|"
    r"dispenso\s+(um\s+|o\s+)?(atendente|humano)|"
    r"nao\s+e\s+preciso\s+(de\s+)?(um\s+)?(atendente|humano)"
    r")\b",
    re.IGNORECASE,
)


def quer_atendente(texto: str | None) -> bool:
    norm = normalizar_texto(texto)
    if not norm:
        return False
    if _REGEX_NEGACAO_ATENDENTE.search(norm):
        return False
    return bool(
        re.search(
            r"\b(atendente|humano|pessoa de verdade|falar com alguem|falar com (um\s+)?atendente|"
            r"falar com uma pessoa|transferir para (um\s+)?atendente|me transfere|suporte humano|"
            r"passar para (um\s+)?atendente|chamar (um\s+)?atendente)\b",
            norm,
        )
    )


def quer_encerrar(texto: str | None) -> bool:
    norm = normalizar_texto(texto)
    if not norm:
        return False
    return bool(
        re.search(
            r"\b("
            r"encerr(a|ar|e|o)(\s+(o\s+|a\s+)?(chat|chamada|ligacao|atendimento|conversa|por\s+aqui))?|"
            r"finaliz(a|ar|e|o)(\s+(o\s+|a\s+)?(chat|chamada|ligacao|atendimento|conversa|por\s+aqui))?|"
            r"deslig(a|ar|ue)(\s+(a\s+)?(chamada|ligacao))?|"
            r"fech(a|ar|e)(\s+(o\s+)?(chat|atendimento|conversa|por\s+aqui))?|"
            r"sair\s+do\s+(chat|atendimento)|quero\s+sair|pode\s+sair|"
            r"cancelar\s+(o\s+)?atendimento|"
            r"pode\s+(encerrar|finalizar|desligar|fechar)|"
            r"so\s+isso(\s+mesmo)?|era\s+so\s+isso|por\s+(hoje|enquanto)\s+e\s+so|"
            r"nada\s+mais|mais\s+nada|nao\s+(quero|preciso|precisa)(\s+de)?\s+mais\s+nada|"
            r"tchau|ate\s+logo|ate\s+mais|ate\s+breve|obrigad[oa]\s+por\s+tudo|"
            r"ja\s+resolv(i|eu)|tudo\s+resolvido"
            r")\b",
            norm,
        )
    ) or norm == "sair"


def eh_fechamento_pos_agendamento(texto: str | None) -> bool:
    """Reconhece respostas naturais de encerramento logo após um agendamento concluído."""
    norm = normalizar_texto(texto)
    if not norm:
        return False
    if quer_encerrar(norm):
        return True
    return bool(
        re.search(
            r"\b("
            r"nao|nao\s+precisa|nao\s+obrigad[oa]|obrigad[oa]|muito\s+obrigad[oa]|"
            r"obg|valeu|vlw|brigad[oa]|brigadao|nada|nenhuma|nenhum|"
            r"tudo\s+certo|ta\s+bom|esta\s+bom|ta\s+otimo|esta\s+otimo|"
            r"perfeito|beleza|blz|tranquilo|show|resolvido|ja\s+deu|ja\s+esta\s+otimo|"
            r"sem\s+mais|estou\s+satisfeit[oa]|ja\s+consegui|ok"
            r")\b",
            norm,
        )
    )


def eh_saudacao(texto: str | None) -> bool:
    norm = normalizar_texto(texto)
    if not norm:
        return False
    return bool(
        re.fullmatch(
            r"(oi+|ola+|opa|alo|bom\s+dia|boa\s+tarde|boa\s+noite|tudo\s+bem|tudo\s+bom|e\s+ai|blz|beleza)[\s!?.]*",
            norm,
        )
    )


def _slots_para_fechamento(intent_name: str, slots: dict[str, Any] | None) -> dict[str, Any]:
    if intent_name == "FallbackIntent" or not slots:
        return {}
    return slots


def encerrar_atendimento(
    intent_name: str,
    slots: dict[str, Any] | None,
    session_attrs: dict[str, str],
    mensagem: str,
) -> dict[str, Any]:
    """Fecha a intenção ativa no Lex V2 sinalizando encerramento limpo (sem transbordo N1)."""
    session_attrs["gm_destino"] = "encerrar"
    session_attrs["gm_etapa"] = "encerrado"
    session_attrs.pop("gm_motivo_transbordo", None)
    return fechar_intencao(
        intent_name=intent_name,
        state="Fulfilled",
        mensagem=mensagem,
        session_attributes=session_attrs,
        slots=_slots_para_fechamento(intent_name, slots),
    )


def _ja_citou_nome(notas: list[str], nome: str) -> bool:
    if not notas or not nome:
        return False
    return normalizar_texto(nome) in normalizar_texto(" ".join(notas))


def _encerrar_por_falta_de_datas(
    intent_name: str,
    slots: dict[str, Any] | None,
    prof_obj: dict[str, Any],
    session_attrs: dict[str, str],
    nome_usuario: str,
    canal: str,
) -> dict[str, Any]:
    """Encerra o atendimento sem transferir para atendente humano quando não há datas convenientes."""
    session_attrs["gm_fluxo_ativo"] = "aviso_novas_datas"
    session_attrs["gm_resumo"] = (
        f"Beneficiário {nome_usuario} solicitou aviso de novas datas para {prof_obj['nome']} "
        f"({prof_obj['especialidade']} em {prof_obj['cidade']})."
    )
    msg = (
        f"Entendido, {nome_usuario}. Essas são as datas abertas na agenda de {prof_obj['nome']} no momento. "
        "Assim que liberarem novos horários, avisaremos no telefone do seu cadastro."
    )
    return encerrar_atendimento(
        intent_name=intent_name,
        slots=slots,
        session_attrs=session_attrs,
        mensagem=msg,
    )


def _com_preposicao_geo(rotulo: str) -> str:
    """Formata estado/região com preposição natural em português ('na Bahia', 'no Nordeste', 'em São Paulo')."""
    norm = normalizar_texto(rotulo)
    artigos_fem = {"bahia", "paraiba"}
    artigos_masc = {
        "nordeste", "sudeste", "sul", "norte", "centro-oeste", "centro oeste",
        "rio de janeiro", "parana", "ceara", "rio grande do sul", "distrito federal",
        "amazonas", "para", "espirito santo",
    }
    if norm in artigos_fem:
        return f"na {rotulo}"
    if norm in artigos_masc:
        return f"no {rotulo}"
    return f"em {rotulo}"


def perfil_da_sessao(session_attrs: dict[str, str]) -> dict[str, str]:
    return {
        "nome": session_attrs.get("gm_beneficiario_nome", ""),
        "regiao": session_attrs.get("gm_beneficiario_regiao", ""),
        "estado": session_attrs.get("gm_beneficiario_estado", ""),
        "uf": session_attrs.get("gm_beneficiario_uf", ""),
        "cidade": session_attrs.get("gm_beneficiario_cidade", ""),
        "plano": session_attrs.get("gm_beneficiario_plano", "VidaPlena Integral"),
    }


def _limpar_estado_agendamento(session_attrs: dict[str, str], manter_especialidade: bool = False, manter_cidade: bool = False) -> None:
    chaves = [
        "gm_profissional_id",
        "gm_profissional_nome",
        "gm_data",
        "gm_horario",
        "gm_horario_sugerido",
        "gm_protocolo",
        "gm_opcoes_recentes",
        "gm_tentativas_etapa",
        "gm_estado_filtro",
        "gm_regiao_filtro",
    ]
    if not manter_especialidade:
        chaves.append("gm_especialidade")
    if not manter_cidade:
        chaves.append("gm_cidade")
    for k in chaves:
        session_attrs.pop(k, None)


def _registrar_tentativa(session_attrs: dict[str, str], etapa: str) -> int:
    if session_attrs.get("gm_etapa") == etapa:
        tentativas = int(session_attrs.get("gm_tentativas_etapa", "0")) + 1
    else:
        tentativas = 0
    session_attrs["gm_etapa"] = etapa
    session_attrs["gm_tentativas_etapa"] = str(tentativas)
    return tentativas


def montar_slots_agendamento(
    especialidade: str | None = None,
    cidade: str | None = None,
    profissional_id: str | None = None,
    data: str | None = None,
    horario: str | None = None,
) -> dict[str, Any]:
    def _slot(v: str | None) -> dict[str, Any] | None:
        if not v:
            return None
        return {"value": {"originalValue": v, "interpretedValue": v, "resolvedValues": [v]}}

    return {
        "especialidade": _slot(especialidade),
        "cidade": _slot(cidade),
        "profissional_id": _slot(profissional_id),
        "data": _slot(data),
        "horario": _slot(horario),
    }


def transferir_para_humano(
    intent_name: str,
    slots: dict[str, Any] | None,
    session_attrs: dict[str, str],
    motivo: str,
    mensagem: str,
) -> dict[str, Any]:
    """Fecha a intenção ativa sinalizando transbordo explícito para o agente N1."""
    session_attrs["gm_destino"] = "transbordo_n1"
    session_attrs["gm_motivo_transbordo"] = motivo
    session_attrs["gm_fluxo_ativo"] = "transbordo"
    session_attrs.pop("gm_etapa", None)
    if not session_attrs.get("gm_resumo"):
        nome = session_attrs.get("gm_beneficiario_nome")
        prefixo = f"Beneficiário {nome}: " if nome else ""
        session_attrs["gm_resumo"] = f"{prefixo}Transbordo solicitado ({motivo})."
    return fechar_intencao(
        intent_name=intent_name,
        state="Fulfilled",
        mensagem=mensagem,
        session_attributes=session_attrs,
        slots=_slots_para_fechamento(intent_name, slots),
    )


def _responder_com_opcoes(
    mensagem_texto: str,
    session_attrs: dict[str, str],
    usar_interativo: bool,
    opcoes_quick_reply: list[str] | None = None,
    titulo_interativo: str | None = None,
    list_picker: dict[str, Any] | None = None,
    prefixo_texto: str | None = None,
) -> dict[str, Any]:
    """
    Usa sempre ElicitIntent para manter a conversa 100% flexível no Lex V2 (evita travar em
    slots rígidos como AMAZON.Time ou AMAZON.Date quando o usuário muda de ideia no meio do fluxo!).
    """
    interativo = None
    if usar_interativo:
        if list_picker:
            interativo = list_picker
        elif opcoes_quick_reply and len(opcoes_quick_reply) >= 2:
            interativo = construir_quick_reply(
                titulo=titulo_interativo or mensagem_texto,
                opcoes=opcoes_quick_reply,
            )
    return solicitar_intencao(
        mensagem=mensagem_texto,
        session_attributes=session_attrs,
        interativo=interativo,
        prefixo_texto=prefixo_texto if interativo else None,
    )


# ----------------------------------------------------------------------------------------------
# Etapa 0: Autenticação simples por CPF
# ----------------------------------------------------------------------------------------------
def conduzir_autenticacao_cpf(
    texto: str,
    slots: dict[str, Any],
    session_attrs: dict[str, str],
    canal: str,
    usar_interativo: bool,
    dataset: dict[str, Any],
) -> dict[str, Any] | tuple[str, str | None]:
    """
    Executa a autenticação por CPF.
    - Se ainda não autenticou (erro ou pedido de CPF), retorna diretamente o dict de resposta Lex V2.
    - Se autenticou com sucesso E há um pedido pendente/na mesma frase, retorna (nota_boas_vindas, texto_pedido)
      para continuar o atendimento no mesmo turno!
    """
    voz = canal == "VOICE"
    norm = normalizar_texto(texto)

    # Usuário clicou no botão "Tentar outro CPF"
    if re.search(r"\b(tentar outro cpf|tentar novamente|digitar novamente|outro cpf)\b", norm):
        session_attrs["gm_etapa"] = "autenticacao_cpf"
        msg = "Pode informar seu CPF." if voz else "Pode digitar seu CPF."
        return solicitar_intencao(mensagem=msg, session_attributes=session_attrs)

    candidato_texto = texto or extrair_original_slot(slots, "cpf") or extrair_valor_slot(slots, "cpf") or ""
    cpf_digitos, restante = extrair_cpf_texto(candidato_texto)

    # Não digitou CPF ainda (ex.: começou dizendo "oi" ou "quero um ortopedista")
    if not cpf_digitos:
        session_attrs["gm_etapa"] = "autenticacao_cpf"
        tem_pedido = bool(
            detectar_especialidade_detalhada(texto, dataset) or detectar_localidade_texto(texto, dataset)
        )
        if tem_pedido:
            session_attrs["gm_pedido_pendente"] = texto.strip()
            msg = "Antes de buscar, preciso confirmar seu cadastro. Qual é o seu CPF?"
        else:
            msg = "Para localizar seu cadastro, informe seu CPF."
        return solicitar_intencao(mensagem=msg, session_attributes=session_attrs)

    # Digitou números, mas não tem 11 dígitos
    if len(cpf_digitos) != 11:
        tentativas = int(session_attrs.get("gm_tentativas_cpf", "0")) + 1
        session_attrs["gm_tentativas_cpf"] = str(tentativas)
        session_attrs["gm_etapa"] = "autenticacao_cpf"
        if tentativas >= MAX_TENTATIVAS_CPF:
            msg = (
                "Não consegui validar esse CPF. Você pode tentar outro número ou falar com um atendente."
            )
            return _responder_com_opcoes(
                mensagem_texto=msg,
                session_attrs=session_attrs,
                usar_interativo=usar_interativo,
                opcoes_quick_reply=["Tentar outro CPF", "Falar com atendente", "Encerrar atendimento"],
            )
        msg = f"Esse CPF ficou com {len(cpf_digitos)} dígitos, mas precisa ter 11. Pode informar novamente?"
        return solicitar_intencao(mensagem=msg, session_attributes=session_attrs)

    # Tem 11 dígitos -> consulta na base de beneficiários
    perfil = buscar_beneficiario_por_cpf(cpf_digitos)
    if not perfil:
        tentativas = int(session_attrs.get("gm_tentativas_cpf", "0")) + 1
        session_attrs["gm_tentativas_cpf"] = str(tentativas)
        session_attrs["gm_etapa"] = "autenticacao_cpf"
        cpf_fmt = formatar_cpf(cpf_digitos)
        if tentativas >= MAX_TENTATIVAS_CPF:
            msg = (
                f"Não encontrei o CPF {cpf_fmt} no cadastro. "
                "Você pode tentar outro número ou falar com um atendente para verificar."
            )
            return _responder_com_opcoes(
                mensagem_texto=msg,
                session_attrs=session_attrs,
                usar_interativo=usar_interativo,
                opcoes_quick_reply=["Tentar outro CPF", "Falar com atendente", "Encerrar atendimento"],
            )
        msg = f"Não encontrei o CPF {cpf_fmt} no cadastro. Confira os números e tente novamente."
        return solicitar_intencao(mensagem=msg, session_attributes=session_attrs)

    # CPF encontrado -> autentica o beneficiário!
    session_attrs["gm_autenticado"] = "true"
    session_attrs["gm_beneficiario_nome"] = perfil["nome"]
    session_attrs["gm_beneficiario_cpf_mascarado"] = mascarar_cpf(cpf_digitos)
    session_attrs["gm_beneficiario_regiao"] = perfil["regiao"]
    session_attrs["gm_beneficiario_estado"] = perfil["estado"]
    session_attrs["gm_beneficiario_uf"] = perfil["uf"]
    session_attrs["gm_beneficiario_cidade"] = perfil["cidade"]
    session_attrs["gm_beneficiario_plano"] = perfil.get("plano", "VidaPlena Integral")
    session_attrs["gm_tentativas_cpf"] = "0"
    session_attrs["gm_etapa"] = "aguardando_pedido"

    loc_txt = formatar_localizacao_beneficiario(perfil, voz=voz)
    session_attrs["gm_resumo"] = f"Beneficiário autenticado: {perfil['nome']} ({perfil['cidade']}/{perfil['uf']})."

    # Se o usuário já havia dito o que queria (na mesma mensagem ou antes do CPF), processa agora!
    pedido_extra = ""
    if restante and (
        detectar_especialidade_detalhada(restante, dataset) or detectar_localidade_texto(restante, dataset, perfil)
    ):
        pedido_extra = restante
    elif session_attrs.get("gm_pedido_pendente"):
        pedido_extra = session_attrs.pop("gm_pedido_pendente")

    if pedido_extra:
        nota = f"Olá, {perfil['nome']}."
        return (nota, pedido_extra)

    # Saudação natural pelo nome + atalhos no Chat (sem empurrar atendente N1 nem exemplos artificiais)
    esps_disp = listar_especialidades_disponiveis(dataset)
    atalhos = [e for e in ("Clínica Geral", "Cardiologia", "Ortopedia") if e in esps_disp]
    if len(atalhos) < 3:
        for e in esps_disp:
            if e not in atalhos and len(atalhos) < 3:
                atalhos.append(e)
    atalhos.append("Outras especialidades")

    msg = f"Olá, {perfil['nome']}. Encontrei seu cadastro em {loc_txt}. Como posso ajudar?"
    return _responder_com_opcoes(
        mensagem_texto=msg,
        session_attrs=session_attrs,
        usar_interativo=usar_interativo,
        opcoes_quick_reply=atalhos,
    )


# ----------------------------------------------------------------------------------------------
# Perguntas auxiliares com botões clicáveis
# ----------------------------------------------------------------------------------------------
def _perguntar_especialidade(
    dataset: dict[str, Any],
    session_attrs: dict[str, str],
    usar_interativo: bool,
    canal: str,
    mensagem: str,
    cidade_filtro: str | None = None,
    incluir_atendente: bool = False,
) -> dict[str, Any]:
    session_attrs["gm_etapa"] = "especialidade"
    session_attrs["gm_fluxo_ativo"] = "agendamento"
    esps = (
        listar_especialidades_na_cidade(dataset, cidade_filtro)
        if cidade_filtro
        else listar_especialidades_disponiveis(dataset)
    )
    if not esps:
        esps = listar_especialidades_disponiveis(dataset)
    esps_ord = sorted(esps, key=lambda x: (0 if normalizar_texto(x) == "clinica geral" else 1, x))
    opcoes = esps_ord[:8] if incluir_atendente else esps_ord[:9]
    if incluir_atendente:
        opcoes.append("Falar com atendente")
    if not usar_interativo and canal != "VOICE":
        mensagem = f"{mensagem}\nEspecialidades disponíveis: {', '.join(esps_ord)}."
    return _responder_com_opcoes(
        mensagem_texto=mensagem,
        session_attrs=session_attrs,
        usar_interativo=usar_interativo,
        opcoes_quick_reply=opcoes,
    )


def _perguntar_cidade(
    dataset: dict[str, Any],
    session_attrs: dict[str, str],
    usar_interativo: bool,
    canal: str,
    mensagem: str,
    cidades_opcoes: list[str],
    incluir_trocar_esp: bool = True,
    incluir_atendente: bool = False,
) -> dict[str, Any]:
    session_attrs["gm_etapa"] = "cidade"
    session_attrs["gm_fluxo_ativo"] = "agendamento"
    opcoes = list(cidades_opcoes[:8])
    if incluir_trocar_esp:
        opcoes.append("Trocar especialidade")
    if incluir_atendente and "Falar com atendente" not in opcoes:
        opcoes.append("Falar com atendente")
    if len(opcoes) < 2 and "Trocar especialidade" not in opcoes:
        opcoes.append("Trocar especialidade")
    if not usar_interativo and canal != "VOICE" and cidades_opcoes:
        if cidades_opcoes[0].lower() not in mensagem.lower():
            mensagem = f"{mensagem} Cidades disponíveis: {', '.join(cidades_opcoes)}."
    return _responder_com_opcoes(
        mensagem_texto=mensagem,
        session_attrs=session_attrs,
        usar_interativo=usar_interativo,
        opcoes_quick_reply=opcoes,
    )


def _perguntar_medico(
    medicos: list[dict[str, Any]],
    especialidade_norm: str,
    cidade: str,
    session_attrs: dict[str, str],
    usar_interativo: bool,
    canal: str,
    nome_usuario: str,
    nota_abertura: str | None = None,
    tentativa: int = 0,
) -> dict[str, Any]:
    esp_display = nome_exibicao_especialidade(especialidade_norm)
    qtd_txt = "1 opção" if len(medicos) == 1 else f"{len(medicos)} opções"
    session_attrs["gm_opcoes_recentes"] = ",".join(m["id"] for m in medicos)
    session_attrs["gm_fluxo_ativo"] = "agendamento"
    session_attrs["gm_etapa"] = "medico"
    session_attrs["gm_resumo"] = (
        f"Beneficiário {nome_usuario} | Busca {esp_display} em {cidade}: "
        f"{qtd_txt} ({', '.join(m['id'] for m in medicos)})"
    )

    if tentativa == 0:
        msg_texto = formatar_resposta_busca(
            especialistas=medicos,
            especialidade_display=esp_display,
            cidade=cidade,
            canal=canal,
            nome_usuario=nome_usuario,
            nota_abertura=nota_abertura,
        )
    else:
        opcoes_txt = ", ".join(f"{i} para {nome_curto(m['nome'])}" for i, m in enumerate(medicos, start=1))
        msg_texto = f"Não identifiquei qual profissional você escolheu. Escolha entre: {opcoes_txt}."

    picker = None
    if usar_interativo:
        titulo_card = f"{esp_display} em {cidade}"
        subtitulo_card = "Escolha o profissional:"
        picker = montar_list_picker_medicos(medicos, titulo=titulo_card, subtitulo=subtitulo_card)

    prefixo = nota_abertura if nota_abertura else (
        f"Encontrei {qtd_txt} de {esp_display} em {cidade}:"
        if tentativa == 0
        else "Não identifiquei o profissional. Escolha uma das opções abaixo:"
    )

    return _responder_com_opcoes(
        mensagem_texto=msg_texto,
        session_attrs=session_attrs,
        usar_interativo=usar_interativo,
        list_picker=picker,
        prefixo_texto=prefixo,
    )


def _perguntar_data(
    prof_obj: dict[str, Any],
    session_attrs: dict[str, str],
    usar_interativo: bool,
    canal: str,
    nome_usuario: str,
    data_fora_agenda: str | None = None,
    tentativa: int = 0,
) -> dict[str, Any]:
    voz = canal == "VOICE"
    datas_disp = [d["data"] for d in prof_obj.get("disponibilidade", []) if d.get("data")]
    fmt = formatar_data_voz if voz else formatar_data_chip
    lista = " ou ".join(fmt(d) for d in datas_disp)

    if data_fora_agenda:
        dt_fora = formatar_data_voz(data_fora_agenda) if voz else formatar_data_br(data_fora_agenda)
        msg = f"{prof_obj['nome']} não atende no dia {dt_fora}. As datas abertas são {lista}. Qual prefere?"
    elif tentativa == 0:
        if voz:
            msg = f"Certo, com {prof_obj['nome']}. Qual dia você prefere: {lista}?"
        else:
            msg = f"Certo, com {prof_obj['nome']}. Qual dia fica melhor?"
            if not usar_interativo:
                msg += f" Datas disponíveis: {lista}."
    else:
        msg = f"Não identifiquei essa data. As datas disponíveis são: {lista}."

    opcoes = [formatar_data_chip(d) for d in datas_disp[:5]] + [
        "Nenhuma dessas datas serve",
        "Mudar médico",
        "Trocar especialidade",
    ]
    if tentativa >= 2:
        opcoes.append("Falar com atendente")
    return _responder_com_opcoes(
        mensagem_texto=msg,
        session_attrs=session_attrs,
        usar_interativo=usar_interativo,
        opcoes_quick_reply=opcoes,
    )


def _perguntar_horario(
    prof_obj: dict[str, Any],
    data_consulta: str,
    horarios_exibir: list[str],
    session_attrs: dict[str, str],
    usar_interativo: bool,
    canal: str,
    nome_usuario: str,
    mensagem_custom: str | None = None,
    tentativa: int = 0,
    incluir_ver_todos: bool = False,
) -> dict[str, Any]:
    voz = canal == "VOICE"
    dia_txt = formatar_data_voz(data_consulta) if voz else formatar_data_chip(data_consulta)
    fmt_h = formatar_horario_voz if voz else (lambda h: h)
    lista_h = ", ".join(fmt_h(h) for h in horarios_exibir)

    if mensagem_custom:
        msg = mensagem_custom
    elif tentativa == 0:
        if voz or not usar_interativo:
            msg = f"Para {dia_txt}, os horários disponíveis são {lista_h}. Qual você prefere?"
        else:
            msg = f"Para {dia_txt} com {prof_obj['nome']}, qual horário você prefere?"
    else:
        msg = f"Não identifiquei o horário. Os horários disponíveis são: {lista_h}."

    opcoes = list(horarios_exibir[:7])
    if incluir_ver_todos:
        opcoes.append("Ver todos os horários")
    opcoes.append("Outra data")
    if tentativa >= 2:
        opcoes.append("Falar com atendente")
    if len(opcoes) < 2:
        opcoes.append("Mudar médico")

    return _responder_com_opcoes(
        mensagem_texto=msg,
        session_attrs=session_attrs,
        usar_interativo=usar_interativo,
        opcoes_quick_reply=opcoes,
    )


# ----------------------------------------------------------------------------------------------
# Fluxo principal pós-autenticação (dinâmico, com fallback e troca de contexto)
# ----------------------------------------------------------------------------------------------
def conduzir_conversa_autenticada(
    dataset: dict[str, Any],
    intent_name: str,
    slots: dict[str, Any],
    session_attrs: dict[str, str],
    textos: list[str],
    canal: str,
    usar_interativo: bool,
    nota_inicial: str | None = None,
) -> dict[str, Any]:
    voz = canal == "VOICE"
    perfil = perfil_da_sessao(session_attrs)
    nome = perfil["nome"] or "beneficiário"
    etapa = session_attrs.get("gm_etapa", "aguardando_pedido")
    texto_turno = " ".join(textos).strip()
    norm = normalizar_texto(texto_turno)

    notas: list[str] = [nota_inicial] if nota_inicial else []

    # --- A. Pós-agendamento: encerrar ou agendar outra consulta ---
    if etapa == "pos_agendamento":
        pediu_nova = bool(
            re.search(r"\b(agendar outra|outra consulta|marcar outra|nova consulta|mais uma consulta|sim)\b", norm)
            or detectar_especialidade_detalhada(texto_turno, dataset)
            or detectar_localidade_texto(texto_turno, dataset, perfil)
        )
        if not pediu_nova and (eh_fechamento_pos_agendamento(texto_turno) or interpretar_confirmacao(texto_turno) == "nao"):
            session_attrs["gm_fluxo_ativo"] = "concluido"
            return encerrar_atendimento(
                intent_name=intent_name,
                slots=slots,
                session_attrs=session_attrs,
                mensagem=f"Combinado, {nome}. Atendimento encerrado, quando precisar é só chamar.",
            )
        _limpar_estado_agendamento(session_attrs)
        etapa = "aguardando_pedido"
        session_attrs["gm_etapa"] = etapa
        if re.search(r"\b(agendar outra|outra consulta|marcar outra|nova consulta|mais uma consulta|sim)\b", norm) and not detectar_especialidade_detalhada(texto_turno, dataset):
            return _perguntar_especialidade(
                dataset=dataset,
                session_attrs=session_attrs,
                usar_interativo=usar_interativo,
                canal=canal,
                mensagem="Qual especialidade você procura agora?",
            )

    # --- B. Comandos globais de navegação / correção / recomeço ---
    if re.search(r"\b(recomecar|reiniciar|comecar de novo|voltar ao inicio|cancelar tudo)\b", norm):
        _limpar_estado_agendamento(session_attrs)
        return _perguntar_especialidade(
            dataset=dataset,
            session_attrs=session_attrs,
            usar_interativo=usar_interativo,
            canal=canal,
            mensagem="Certo, vamos recomeçar. Qual especialidade você procura?",
        )

    if re.search(r"\b(ver outras especialidades|outras especialidades|trocar especialidade|outra especialidade|mudar especialidade|mudar de especialidade|trocar de especialidade)\b", norm):
        _limpar_estado_agendamento(session_attrs, manter_especialidade=False, manter_cidade=True)
        return _perguntar_especialidade(
            dataset=dataset,
            session_attrs=session_attrs,
            usar_interativo=usar_interativo,
            canal=canal,
            mensagem="Qual especialidade você prefere?",
            cidade_filtro=None,
        )

    if re.search(r"\b(buscar em outra cidade|trocar cidade|outra cidade|mudar cidade|mudar de cidade|trocar de cidade)\b", norm):
        esp_mantida = session_attrs.get("gm_especialidade")
        _limpar_estado_agendamento(session_attrs, manter_especialidade=True, manter_cidade=False)
        cidades = (
            listar_cidades_com_especialidade(dataset, esp_mantida)
            if esp_mantida
            else listar_cidades_disponiveis(dataset)
        )
        esp_txt = f" para {nome_exibicao_especialidade(esp_mantida)}" if esp_mantida else ""
        return _perguntar_cidade(
            dataset=dataset,
            session_attrs=session_attrs,
            usar_interativo=usar_interativo,
            canal=canal,
            mensagem=f"Em qual cidade você quer buscar{esp_txt}?",
            cidades_opcoes=cidades,
            incluir_trocar_esp=bool(esp_mantida),
        )

    if re.search(r"\b(mudar medico|outro medico|trocar medico|trocar de medico|ver medicos|outro profissional)\b", norm):
        if session_attrs.get("gm_especialidade") and session_attrs.get("gm_cidade"):
            _limpar_estado_agendamento(session_attrs, manter_especialidade=True, manter_cidade=True)
            etapa = "medico"
            session_attrs["gm_etapa"] = "medico"
            medicos_loc = buscar_especialistas(dataset, session_attrs["gm_especialidade"], session_attrs["gm_cidade"], limite=3)
            if medicos_loc:
                return _perguntar_medico(
                    medicos=medicos_loc,
                    especialidade_norm=session_attrs["gm_especialidade"],
                    cidade=session_attrs["gm_cidade"],
                    session_attrs=session_attrs,
                    usar_interativo=usar_interativo,
                    canal=canal,
                    nome_usuario=nome,
                    nota_abertura="Aqui estão os profissionais novamente:",
                )

    if re.search(
        r"\b(nenhuma dessas datas|nenhuma data|nao posso nessas datas|nao tenho disponibilidade|"
        r"outra data|outras datas|mudar data|trocar data|outro dia|mudar dia|trocar dia)\b",
        norm,
    ):
        prof_atual = localizar_profissional(dataset, session_attrs.get("gm_profissional_id"))
        if prof_atual:
            datas_disp = [d["data"] for d in prof_atual.get("disponibilidade", []) if d.get("data")]
            pediu_sem_datas = bool(
                re.search(r"\b(nenhuma dessas datas|nenhuma data|nao posso nessas datas|nao tenho disponibilidade)\b", norm)
            )
            if pediu_sem_datas or etapa == "data" or len(datas_disp) <= 1:
                return _encerrar_por_falta_de_datas(intent_name, slots, prof_atual, session_attrs, nome, canal)

            for k in ("gm_data", "gm_horario", "gm_horario_sugerido", "gm_tentativas_etapa"):
                session_attrs.pop(k, None)
            session_attrs["gm_etapa"] = "data"
            return _perguntar_data(prof_atual, session_attrs, usar_interativo, canal, nome)

    if re.search(r"\b(outro horario|mudar horario|trocar horario|escolher outro horario|ver todos os horarios)\b", norm):
        prof_atual = localizar_profissional(dataset, session_attrs.get("gm_profissional_id"))
        data_atual = session_attrs.get("gm_data")
        if prof_atual and data_atual:
            for k in ("gm_horario", "gm_horario_sugerido", "gm_tentativas_etapa"):
                session_attrs.pop(k, None)
            session_attrs["gm_etapa"] = "horario"
            bloco = next((d for d in prof_atual.get("disponibilidade", []) if d.get("data") == data_atual), {})
            return _perguntar_horario(
                prof_atual, data_atual, bloco.get("horarios", []), session_attrs, usar_interativo, canal, nome
            )

    # --- C. Detecção dinâmica de especialidade/sintoma e localidade no texto atual ---
    esp_info = detectar_especialidade_detalhada(texto_turno, dataset)
    loc_info = detectar_localidade_texto(texto_turno, dataset, perfil)

    # Guardrail dinâmico: especialidade fora da rede
    esp_fora = detectar_especialidade_fora_rede(texto_turno, dataset)
    if esp_fora and not (esp_info and esp_info["tipo"] == "especifica") and etapa not in ("medico", "data", "horario", "confirmacao_horario", "confirmacao_final"):
        session_attrs["gm_resumo"] = f"Beneficiário {nome} buscou especialidade fora da rede: {esp_fora}"
        return _perguntar_especialidade(
            dataset=dataset,
            session_attrs=session_attrs,
            usar_interativo=usar_interativo,
            canal=canal,
            mensagem=f"No momento não temos {esp_fora} na rede credenciada. Você pode escolher uma das especialidades disponíveis abaixo:",
        )

    # Guardrail dinâmico: cidade fora da cobertura
    cid_fora = detectar_cidade_fora_rede(texto_turno, dataset)
    if cid_fora and not loc_info and etapa not in ("medico", "data", "horario", "confirmacao_horario", "confirmacao_final"):
        session_attrs["gm_resumo"] = f"Beneficiário {nome} buscou cidade fora da cobertura: {cid_fora}"
        cidades_todas = listar_cidades_disponiveis(dataset)
        return _perguntar_cidade(
            dataset=dataset,
            session_attrs=session_attrs,
            usar_interativo=usar_interativo,
            canal=canal,
            mensagem=f"Não temos atendimento em {cid_fora}. Atendemos em {', '.join(cidades_todas)}. Em qual cidade prefere buscar?",
            cidades_opcoes=cidades_todas,
            incluir_trocar_esp=bool(session_attrs.get("gm_especialidade")),
        )

    # Slots validados do Lex como reforço (com anti-alucinação)
    slot_esp = extrair_valor_slot(slots, "especialidade")
    slot_cid = extrair_valor_slot(slots, "cidade")
    if slot_esp and not validar_slot_contra_texto(slot_esp, texto_turno, "especialidade", SINONIMOS_ESPECIALIDADE):
        slot_esp = None
    if slot_cid and not validar_slot_contra_texto(slot_cid, texto_turno, "cidade", SINONIMOS_CIDADE):
        slot_cid = None

    esp_sessao = session_attrs.get("gm_especialidade")
    cid_sessao = session_attrs.get("gm_cidade")

    # --- D. Interceptação de mudança de ideia (Pivot de especialidade / localidade em QUALQUER etapa!) ---
    nova_esp = (esp_info["especialidade"] if esp_info and esp_info["tipo"] == "especifica" else None) or (
        normalizar_especialidade(slot_esp) if slot_esp else None
    )
    trocou_especialidade = False
    if nova_esp:
        if esp_sessao and nova_esp != normalizar_especialidade(esp_sessao):
            esp_nova_disp = nome_exibicao_especialidade(nova_esp)
            _limpar_estado_agendamento(session_attrs, manter_especialidade=False, manter_cidade=True)
            session_attrs["gm_especialidade"] = nova_esp
            etapa = "especialidade_atualizada"
            trocou_especialidade = True
            notas.append(f"Alterei a busca para {esp_nova_disp}.")
        else:
            session_attrs["gm_especialidade"] = nova_esp
            if esp_info and esp_info["categoria"] in ("sintoma", "popular") and not esp_sessao:
                notas.append(
                    f"Para {esp_info['motivo']}, a especialidade indicada é {esp_info['especialidade_display']}."
                )

    especialidade = session_attrs.get("gm_especialidade")

    # Localidade (cidade, estado, região ou "minha cidade")
    trocou_localidade = False
    if loc_info:
        if loc_info["tipo"] in ("cidade", "minha_localizacao") and loc_info.get("cidade"):
            nova_cid = loc_info["cidade"]
            if cid_sessao and normalizar_cidade(nova_cid) != normalizar_cidade(cid_sessao):
                _limpar_estado_agendamento(session_attrs, manter_especialidade=True, manter_cidade=False)
                trocou_localidade = True
                notas.append(f"Alterei a cidade para {nova_cid}.")
            session_attrs["gm_cidade"] = nova_cid
            session_attrs.pop("gm_estado_filtro", None)
            session_attrs.pop("gm_regiao_filtro", None)
        elif loc_info["tipo"] in ("estado", "regiao"):
            _limpar_estado_agendamento(session_attrs, manter_especialidade=True, manter_cidade=False)
            trocou_localidade = True
            uf_f = loc_info.get("uf") or ""
            reg_f = loc_info.get("regiao") or ""
            session_attrs["gm_estado_filtro"] = uf_f
            session_attrs["gm_regiao_filtro"] = reg_f
            cidades_geo = listar_cidades_por_filtro_geo(
                dataset, uf=uf_f or None, regiao=reg_f if not uf_f else None, especialidade=especialidade
            )
            rotulo_geo = loc_info.get("estado") or reg_f
            geo_prep = _com_preposicao_geo(rotulo_geo)
            geo_prep_cap = geo_prep[0].upper() + geo_prep[1:]
            if not cidades_geo:
                cidades_geo_todas = listar_cidades_por_filtro_geo(dataset, uf=uf_f or None, regiao=reg_f if not uf_f else None)
                if cidades_geo_todas and especialidade:
                    cidades_alt = listar_cidades_com_especialidade(dataset, especialidade)
                    session_attrs.pop("gm_estado_filtro", None)
                    session_attrs.pop("gm_regiao_filtro", None)
                    return _perguntar_cidade(
                        dataset=dataset,
                        session_attrs=session_attrs,
                        usar_interativo=usar_interativo,
                        canal=canal,
                        mensagem=(
                            f"{geo_prep_cap} não temos {nome_exibicao_especialidade(especialidade)} no momento. "
                            f"Atendemos em {', '.join(cidades_alt)}. Qual cidade prefere?"
                        ),
                        cidades_opcoes=cidades_alt,
                    )
                cidades_todas = listar_cidades_disponiveis(dataset)
                session_attrs.pop("gm_estado_filtro", None)
                session_attrs.pop("gm_regiao_filtro", None)
                return _perguntar_cidade(
                    dataset=dataset,
                    session_attrs=session_attrs,
                    usar_interativo=usar_interativo,
                    canal=canal,
                    mensagem=(
                        f"Não temos atendimento {geo_prep}. "
                        f"Atendemos em {', '.join(cidades_todas)}. Em qual cidade prefere buscar?"
                    ),
                    cidades_opcoes=cidades_todas,
                    incluir_trocar_esp=bool(especialidade),
                )
            elif len(cidades_geo) == 1:
                session_attrs["gm_cidade"] = cidades_geo[0]
                notas.append(f"{geo_prep_cap}, temos atendimento em {cidades_geo[0]}.")
            else:
                if especialidade:
                    return _perguntar_cidade(
                        dataset=dataset,
                        session_attrs=session_attrs,
                        usar_interativo=usar_interativo,
                        canal=canal,
                        mensagem=(
                            f"{geo_prep_cap}, temos {nome_exibicao_especialidade(especialidade)} em "
                            f"{', '.join(cidades_geo)}. Qual cidade prefere?"
                        ),
                        cidades_opcoes=cidades_geo,
                    )
                return _perguntar_cidade(
                    dataset=dataset,
                    session_attrs=session_attrs,
                    usar_interativo=usar_interativo,
                    canal=canal,
                    mensagem=f"{geo_prep_cap}, atendemos em {', '.join(cidades_geo)}. Em qual cidade você prefere consultar?",
                    cidades_opcoes=cidades_geo,
                    incluir_trocar_esp=False,
                )
    elif slot_cid and not session_attrs.get("gm_cidade"):
        cid_det = detectar_localidade_texto(slot_cid, dataset, perfil)
        if cid_det and cid_det.get("cidade"):
            session_attrs["gm_cidade"] = cid_det["cidade"]

    cidade = session_attrs.get("gm_cidade")
    if trocou_especialidade or trocou_localidade:
        etapa = "pivot"

    # --- E. Pedido genérico de médico ("quero um médico" / "marcar consulta") ou só localidade sem especialidade ---
    if not especialidade:
        if eh_saudacao(texto_turno):
            return _perguntar_especialidade(
                dataset,
                session_attrs,
                usar_interativo,
                canal,
                "Olá. Qual especialidade você procura?",
                cidade_filtro=cidade,
            )

        if esp_info and esp_info["tipo"] == "geral":
            if cidade:
                msg = f"Em {cidade}, prefere Clínica Geral ou alguma especialidade específica?"
            else:
                msg = "Você prefere Clínica Geral ou alguma especialidade específica?"
            if notas:
                msg = " ".join(notas) + " " + msg
            return _perguntar_especialidade(dataset, session_attrs, usar_interativo, canal, msg, cidade_filtro=cidade)

        if cidade:
            msg = f"Para {cidade}, qual especialidade você procura?"
            if notas:
                msg = " ".join(notas) + " " + msg
            return _perguntar_especialidade(dataset, session_attrs, usar_interativo, canal, msg, cidade_filtro=cidade)

        # Fallback contextual sem forçar transferência para N1
        tent = _registrar_tentativa(session_attrs, "especialidade")
        if tent >= 2:
            msg = "Não consegui identificar a especialidade. Escolha uma opção abaixo ou peça para falar com um atendente."
        else:
            msg = "Qual especialidade você procura? Se preferir, pode escolher abaixo."
        return _perguntar_especialidade(
            dataset,
            session_attrs,
            usar_interativo,
            canal,
            msg,
            incluir_atendente=(tent >= 2),
        )

    # --- F. Resolução inteligente de cidade ---
    if not cidade:
        uf_f = session_attrs.get("gm_estado_filtro") or None
        reg_f = session_attrs.get("gm_regiao_filtro") or None
        if uf_f or reg_f:
            cidades_geo = listar_cidades_por_filtro_geo(dataset, uf=uf_f, regiao=reg_f if not uf_f else None, especialidade=especialidade)
            if len(cidades_geo) == 1:
                cidade = cidades_geo[0]
                session_attrs["gm_cidade"] = cidade
            elif len(cidades_geo) > 1:
                return _perguntar_cidade(
                    dataset, session_attrs, usar_interativo, canal,
                    f"Em qual cidade você quer consultar {nome_exibicao_especialidade(especialidade)}?",
                    cidades_geo,
                )

    if not cidade:
        cidades_disp = listar_cidades_com_especialidade(dataset, especialidade)
        if not cidades_disp:
            session_attrs.pop("gm_especialidade", None)
            return _perguntar_especialidade(
                dataset=dataset,
                session_attrs=session_attrs,
                usar_interativo=usar_interativo,
                canal=canal,
                mensagem=f"No momento não temos {nome_exibicao_especialidade(especialidade)} disponível. Escolha outra especialidade abaixo:",
                incluir_atendente=True,
            )

        cidade_cadastro = perfil.get("cidade")
        if etapa != "cidade" and cidade_cadastro:
            medicos_na_cidade_usuario = buscar_especialistas(dataset, especialidade, cidade_cadastro, limite=3)
            if medicos_na_cidade_usuario:
                cidade = cidade_cadastro
                session_attrs["gm_cidade"] = cidade
            else:
                notas.append(
                    f"Em {cidade_cadastro} não temos {nome_exibicao_especialidade(especialidade)} no momento."
                )
                return _perguntar_cidade(
                    dataset=dataset,
                    session_attrs=session_attrs,
                    usar_interativo=usar_interativo,
                    canal=canal,
                    mensagem=" ".join(notas) + f" Atendemos em {', '.join(cidades_disp)}. Qual cidade prefere?",
                    cidades_opcoes=cidades_disp,
                )
        else:
            tent = _registrar_tentativa(session_attrs, "cidade")
            msg = (
                f"Em qual cidade você quer consultar {nome_exibicao_especialidade(especialidade)}? "
                f"Atendemos em {', '.join(cidades_disp)}."
            )
            return _perguntar_cidade(
                dataset,
                session_attrs,
                usar_interativo,
                canal,
                msg,
                cidades_disp,
                incluir_atendente=(tent >= 2),
            )

    # Verifica se há médicos para (especialidade, cidade)
    medicos_loc = buscar_especialistas(dataset, especialidade, cidade, limite=3)
    if not medicos_loc:
        cidades_alt = listar_cidades_com_especialidade(dataset, especialidade)
        session_attrs.pop("gm_cidade", None)
        msg = (
            f"Não temos {nome_exibicao_especialidade(especialidade)} em {cidade}. "
            f"Atendemos em {', '.join(cidades_alt)}. Qual cidade prefere?"
        )
        return _perguntar_cidade(dataset, session_attrs, usar_interativo, canal, msg, cidades_alt)

    # --- G. Seleção de Médico ---
    prof_obj = None
    if session_attrs.get("gm_profissional_id") and etapa not in ("medico", "pivot"):
        prof_obj = localizar_profissional(dataset, session_attrs["gm_profissional_id"])

    if not prof_obj:
        opcoes_ids = [x for x in session_attrs.get("gm_opcoes_recentes", "").split(",") if x]
        if etapa == "medico" or (texto_turno and not trocou_especialidade and not trocou_localidade):
            for txt in textos:
                pid = escolher_por_ordem(txt, opcoes_ids, aceitar_numero_solto=(etapa == "medico"))
                if not pid and etapa == "medico" and len(opcoes_ids) == 1 and interpretar_confirmacao(txt) == "sim":
                    pid = opcoes_ids[0]
                if pid:
                    prof_obj = localizar_profissional(dataset, pid)
                    break
                if re.fullmatch(r"[\d\s/:.-]+", txt):
                    continue
                cand_prof = localizar_profissional(dataset, txt, especialidade, cidade)
                if cand_prof and (
                    normalizar_especialidade(cand_prof["especialidade_norm"]) == normalizar_especialidade(especialidade)
                    and normalizar_cidade(cand_prof["cidade_norm"]) == normalizar_cidade(cidade)
                ):
                    prof_obj = cand_prof
                    break

    if prof_obj:
        if session_attrs.get("gm_profissional_id") != prof_obj["id"]:
            for k in ("gm_data", "gm_horario", "gm_horario_sugerido", "gm_tentativas_etapa"):
                session_attrs.pop(k, None)
        session_attrs["gm_profissional_id"] = prof_obj["id"]
        session_attrs["gm_profissional_nome"] = prof_obj["nome"]
    else:
        tent = _registrar_tentativa(session_attrs, "medico") if etapa == "medico" else 0
        if etapa != "medico":
            session_attrs["gm_etapa"] = "medico"
            session_attrs["gm_tentativas_etapa"] = "0"
        nota_abertura = " ".join(notas) if notas else None
        return _perguntar_medico(
            medicos=medicos_loc,
            especialidade_norm=especialidade,
            cidade=cidade,
            session_attrs=session_attrs,
            usar_interativo=usar_interativo,
            canal=canal,
            nome_usuario=nome,
            nota_abertura=nota_abertura,
            tentativa=tent,
        )

    # --- H. Seleção de Data ---
    datas_disp = [d["data"] for d in prof_obj.get("disponibilidade", []) if d.get("data")]
    data_consulta = session_attrs.get("gm_data")
    data_fora_agenda = None

    if not data_consulta or etapa == "data":
        encontrada = None
        for txt in textos:
            encontrada = resolver_data_disponivel(txt, datas_disp, etapa_data=(etapa == "data"))
            if encontrada:
                break
        if not encontrada:
            for cand in (extrair_valor_slot(slots, "data"), extrair_original_slot(slots, "data")):
                encontrada = resolver_data_disponivel(cand, datas_disp, etapa_data=False)
                if encontrada:
                    break
        if encontrada:
            if encontrada in datas_disp:
                if encontrada != data_consulta:
                    session_attrs.pop("gm_horario", None)
                    session_attrs.pop("gm_horario_sugerido", None)
                data_consulta = encontrada
                session_attrs["gm_data"] = data_consulta
            else:
                data_fora_agenda = encontrada
                data_consulta = None

    if not data_consulta:
        tent = _registrar_tentativa(session_attrs, "data") if etapa == "data" else 0
        if etapa != "data":
            session_attrs["gm_etapa"] = "data"
            session_attrs["gm_tentativas_etapa"] = "0"
        return _perguntar_data(
            prof_obj, session_attrs, usar_interativo, canal, nome, data_fora_agenda=data_fora_agenda, tentativa=tent
        )

    # --- I. Seleção de Horário + Confirmação Inteligente ---
    bloco = next((d for d in prof_obj.get("disponibilidade", []) if d.get("data") == data_consulta), {})
    horarios_dia: list[str] = bloco.get("horarios", [])
    horario_consulta = session_attrs.get("gm_horario")

    # I1. Se estávamos aguardando confirmação de um horário sugerido
    if etapa == "confirmacao_horario" and not horario_consulta:
        h_sug = session_attrs.get("gm_horario_sugerido")
        conf = interpretar_confirmacao(texto_turno)
        res_novo = resolver_horario_com_sugestao(texto_turno, horarios_dia, etapa_horario=True)

        if conf == "sim" or (res_novo.get("status") == "exato" and res_novo.get("horario") == h_sug):
            horario_consulta = h_sug
            session_attrs["gm_horario"] = horario_consulta
            session_attrs.pop("gm_horario_sugerido", None)
        elif res_novo.get("status") == "exato" and res_novo.get("horario") != h_sug:
            horario_consulta = res_novo["horario"]
            session_attrs["gm_horario"] = horario_consulta
            session_attrs.pop("gm_horario_sugerido", None)
        elif res_novo.get("status") == "sugerido" and res_novo.get("horario") != h_sug:
            novo_sug = res_novo["horario"]
            session_attrs["gm_horario_sugerido"] = novo_sug
            h_fmt_novo = formatar_horario_voz(novo_sug) if voz else novo_sug
            msg_sug = f"Nessa faixa temos horário às {h_fmt_novo}. Pode ser esse?"
            return _responder_com_opcoes(
                mensagem_texto=msg_sug,
                session_attrs=session_attrs,
                usar_interativo=usar_interativo,
                opcoes_quick_reply=[f"Sim, confirmar {novo_sug}", "Escolher outro horário", "Outra data"],
            )
        elif conf == "nao":
            session_attrs.pop("gm_horario_sugerido", None)
            session_attrs["gm_etapa"] = "horario"
            session_attrs["gm_tentativas_etapa"] = "0"
            return _perguntar_horario(
                prof_obj, data_consulta, horarios_dia, session_attrs, usar_interativo, canal, nome,
                mensagem_custom="Qual destes horários disponíveis você prefere?",
            )
        else:
            h_fmt_rep = formatar_horario_voz(h_sug) if voz else h_sug
            msg_rep = f"Confirma o horário das {h_fmt_rep}?"
            return _responder_com_opcoes(
                mensagem_texto=msg_rep,
                session_attrs=session_attrs,
                usar_interativo=usar_interativo,
                opcoes_quick_reply=[f"Sim, confirmar {h_sug}", "Escolher outro horário", "Outra data"],
            )

    # I2. Escolha de horário normal
    if not horario_consulta:
        res_h: dict[str, Any] = {"status": "nao_identificado"}
        for txt in textos:
            res_h = resolver_horario_com_sugestao(txt, horarios_dia, etapa_horario=(etapa == "horario"))
            if res_h.get("status") != "nao_identificado":
                break
        if res_h.get("status") == "nao_identificado":
            cand_slot = extrair_valor_slot(slots, "horario")
            if cand_slot and cand_slot[:5] in horarios_dia:
                res_h = {"status": "exato", "horario": cand_slot[:5]}

        status_h = res_h.get("status")
        if status_h == "exato":
            horario_consulta = res_h["horario"]
            session_attrs["gm_horario"] = horario_consulta
        elif status_h == "sugerido":
            h_sug = res_h["horario"]
            motivo = res_h.get("motivo", "mesma_hora")
            session_attrs["gm_horario_sugerido"] = h_sug
            session_attrs["gm_etapa"] = "confirmacao_horario"
            session_attrs["gm_tentativas_etapa"] = "0"

            h_fmt = formatar_horario_voz(h_sug) if voz else h_sug
            if motivo == "mais_proximo":
                msg_sug = f"O horário mais próximo disponível é às {h_fmt}. Pode ser esse?"
            elif motivo == "tarde":
                msg_sug = f"À tarde temos horário às {h_fmt}. Pode ser esse?"
            elif motivo == "periodo":
                msg_sug = f"Nesse período temos horário às {h_fmt}. Pode ser esse?"
            else:
                msg_sug = f"Temos horário disponível às {h_fmt}. Pode ser esse?"

            opcoes_sug = [f"Sim, confirmar {h_sug}", "Escolher outro horário"]
            outros = [h for h in horarios_dia if h != h_sug][:2]
            opcoes_sug.extend(outros)
            return _responder_com_opcoes(
                mensagem_texto=msg_sug,
                session_attrs=session_attrs,
                usar_interativo=usar_interativo,
                opcoes_quick_reply=opcoes_sug,
            )
        elif status_h == "periodo":
            periodo = res_h["periodo"]
            h_periodo = res_h["horarios"]
            session_attrs["gm_etapa"] = "horario"
            return _perguntar_horario(
                prof_obj, data_consulta, h_periodo, session_attrs, usar_interativo, canal, nome,
                mensagem_custom=(
                    f"No período da {periodo}, temos horários às "
                    f"{', '.join(formatar_horario_voz(h) if voz else h for h in h_periodo)}. Qual prefere?"
                ),
                incluir_ver_todos=True,
            )
        elif status_h == "indisponivel":
            tent = _registrar_tentativa(session_attrs, "horario")
            h_ped = formatar_horario_voz(res_h["horario"]) if voz else res_h["horario"]
            dia_txt = formatar_data_voz(data_consulta) if voz else formatar_data_chip(data_consulta)
            lista_h = ", ".join(formatar_horario_voz(h) if voz else h for h in horarios_dia)
            return _perguntar_horario(
                prof_obj, data_consulta, horarios_dia, session_attrs, usar_interativo, canal, nome,
                mensagem_custom=(
                    f"O horário das {h_ped} não está livre em {dia_txt}. "
                    f"Os horários disponíveis são: {lista_h}."
                ),
                tentativa=tent,
            )
        else:
            tent = _registrar_tentativa(session_attrs, "horario") if etapa == "horario" else 0
            if etapa != "horario":
                session_attrs["gm_etapa"] = "horario"
                session_attrs["gm_tentativas_etapa"] = "0"
            return _perguntar_horario(
                prof_obj, data_consulta, horarios_dia, session_attrs, usar_interativo, canal, nome, tentativa=tent
            )

    # --- J. Confirmação Final ---
    if etapa != "confirmacao_final":
        session_attrs["gm_etapa"] = "confirmacao_final"
        session_attrs["gm_tentativas_etapa"] = "0"
        if voz:
            msg_conf = (
                f"Confira sua consulta: {prof_obj['especialidade']} com {prof_obj['nome']}, "
                f"dia {formatar_data_voz(data_consulta)}, às {formatar_horario_voz(horario_consulta)}, "
                f"em {prof_obj['endereco']}, {prof_obj['cidade']}. Posso confirmar?"
            )
        else:
            local_uf = f"/{prof_obj['uf']}" if prof_obj.get("uf") else ""
            resumo_conf = (
                "Confira os dados da consulta:\n"
                f"• Especialidade: {prof_obj['especialidade']}\n"
                f"• Profissional: {prof_obj['nome']}\n"
                f"• Data e horário: {formatar_data_br(data_consulta)} às {horario_consulta}\n"
                f"• Local: {prof_obj['endereco']}, {prof_obj['cidade']}{local_uf}"
            )
            msg_conf = f"{resumo_conf}\n\nPosso confirmar?"
        return _responder_com_opcoes(
            mensagem_texto=msg_conf,
            session_attrs=session_attrs,
            usar_interativo=usar_interativo,
            opcoes_quick_reply=[
                "Confirmar agendamento",
                "Mudar horário",
                "Mudar médico",
                "Trocar especialidade",
            ],
            titulo_interativo="Posso confirmar?" if not voz else None,
            prefixo_texto=resumo_conf if not voz else None,
        )

    # Estamos em confirmacao_final -> avalia resposta do usuário
    conf_final = interpretar_confirmacao(texto_turno)
    if conf_final == "nao":
        msg_alt = "O que você gostaria de alterar?"
        return _responder_com_opcoes(
            mensagem_texto=msg_alt,
            session_attrs=session_attrs,
            usar_interativo=usar_interativo,
            opcoes_quick_reply=["Mudar horário", "Outra data", "Mudar médico", "Trocar especialidade"],
        )

    if conf_final != "sim":
        msg_rep = f"Posso confirmar a consulta com {prof_obj['nome']} em {formatar_data_br(data_consulta)} às {horario_consulta}?"
        return _responder_com_opcoes(
            mensagem_texto=msg_rep,
            session_attrs=session_attrs,
            usar_interativo=usar_interativo,
            opcoes_quick_reply=["Confirmar agendamento", "Mudar horário", "Mudar médico", "Trocar especialidade"],
        )

    # --- K. Executa agendamento e gera protocolo ---
    resultado = validar_e_agendar(
        dataset=dataset,
        profissional_id=prof_obj["id"],
        data=data_consulta,
        horario=horario_consulta,
    )
    msg_final = formatar_resposta_agendamento(resultado, canal=canal, nome_usuario=nome)
    if not resultado.get("sucesso"):
        session_attrs.pop("gm_horario", None)
        session_attrs["gm_etapa"] = "horario"
        return _perguntar_horario(
            prof_obj, data_consulta, horarios_dia, session_attrs, usar_interativo, canal, nome,
            mensagem_custom=msg_final,
        )

    protocolo = resultado["protocolo"]
    session_attrs["gm_protocolo"] = protocolo
    session_attrs["gm_fluxo_ativo"] = "concluido"
    session_attrs["gm_etapa"] = "pos_agendamento"
    for k in ("gm_tentativas_etapa", "gm_opcoes_recentes", "gm_horario_sugerido"):
        session_attrs.pop(k, None)
    session_attrs["gm_resumo"] = (
        f"Beneficiário {nome} | Agendado {protocolo}: {prof_obj['nome']} ({prof_obj['especialidade']}) "
        f"em {prof_obj['cidade']} para {formatar_data_br(resultado['data'])} às {resultado['horario']}"
    )

    return _responder_com_opcoes(
        mensagem_texto=msg_final + ("\n\nPrecisa de mais alguma coisa?" if not voz else ""),
        session_attrs=session_attrs,
        usar_interativo=usar_interativo,
        opcoes_quick_reply=["Agendar outra consulta", "Encerrar atendimento"],
        titulo_interativo="Precisa de mais alguma coisa?",
        prefixo_texto=msg_final,
    )


# ----------------------------------------------------------------------------------------------
# Ponto de entrada AWS Lambda (DialogCodeHook e FulfillmentCodeHook do Amazon Lex V2)
# ----------------------------------------------------------------------------------------------
def lambda_handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    session_state = event.get("sessionState", {})
    session_attrs: dict[str, str] = dict(session_state.get("sessionAttributes") or {})
    intent = session_state.get("intent", {})
    intent_name = intent.get("name", "FallbackIntent")
    slots = intent.get("slots") or {}
    textos = coletar_textos_usuario(event)
    texto = textos[0] if textos else ""

    canal = detectar_canal(event, session_attrs)
    usar_interativo = suporta_interativo(event, session_attrs, canal)
    session_attrs["gm_canal"] = canal
    session_attrs["gm_intencao"] = intent_name
    session_attrs["gm_versao_lambda"] = VERSAO_LAMBDA

    # Log estruturado sem dados sensíveis (mascara CPF caso presente no texto)
    texto_log = re.sub(r"\d{3}[\s.-]?\d{3}[\s.-]?\d{3}[\s.-]?\d{2}", "***.***.***-**", texto[:120])
    logger.info(
        json.dumps(
            {
                "versao": VERSAO_LAMBDA,
                "intent": intent_name,
                "fonte": event.get("invocationSource"),
                "modo": event.get("inputMode"),
                "canal": canal,
                "interativo": usar_interativo,
                "autenticado": session_attrs.get("gm_autenticado") == "true",
                "etapa": session_attrs.get("gm_etapa"),
                "texto": texto_log,
            },
            ensure_ascii=False,
        )
    )

    # Proteção FinOps contra loops/abuso de sessão
    max_turnos = int(os.environ.get("MAX_SESSION_TURNS", "40"))
    turnos_atuais = int(session_attrs.get("gm_turnos_sessao", "0")) + 1
    session_attrs["gm_turnos_sessao"] = str(turnos_atuais)
    if turnos_atuais > max_turnos:
        session_attrs["gm_fluxo_ativo"] = "limite_sessao"
        return encerrar_atendimento(
            intent_name=intent_name,
            slots=slots,
            session_attrs=session_attrs,
            mensagem=(
                f"Esta sessão atingiu o limite de {max_turnos} interações. "
                "Inicie um novo atendimento se ainda precisar de ajuda."
            ),
        )

    try:
        dataset = carregar_dataset()

        # Guardrail 1: Emergência Médica (SEMPRE ativo, inclusive antes do CPF)
        alerta_emergencia = verificar_emergencia(texto, canal=canal)
        if alerta_emergencia:
            session_attrs["gm_resumo"] = "Emergência médica relatada; orientado SAMU 192 e transferido para N1."
            return transferir_para_humano(intent_name, slots, session_attrs, "emergencia_medica", alerta_emergencia)

        # Guardrail 2: Injeção de Prompt
        alerta_injecao = verificar_injecao(texto)
        if alerta_injecao:
            return solicitar_intencao(mensagem=alerta_injecao, session_attributes=session_attrs)

        # Encerramento limpo a pedido do usuário (em qualquer etapa, sem transferir para N1)
        if texto and quer_encerrar(texto) and not quer_atendente(texto):
            nome_atual = session_attrs.get("gm_beneficiario_nome")
            saud = f", {nome_atual}" if nome_atual else ""
            session_attrs["gm_fluxo_ativo"] = "encerrado_pelo_usuario"
            if not session_attrs.get("gm_resumo"):
                session_attrs["gm_resumo"] = "Atendimento encerrado a pedido do beneficiário."
            return encerrar_atendimento(
                intent_name=intent_name,
                slots=slots,
                session_attrs=session_attrs,
                mensagem=f"Atendimento encerrado{saud}. Quando precisar, é só chamar.",
            )

        # Transbordo para atendente humano SOMENTE quando o usuário pedir explicitamente
        if texto and quer_atendente(texto):
            nome_atual = session_attrs.get("gm_beneficiario_nome")
            saud = f", {nome_atual}" if nome_atual else ""
            if not session_attrs.get("gm_resumo"):
                session_attrs["gm_resumo"] = "Beneficiário solicitou falar diretamente com atendente humano."
            return transferir_para_humano(
                intent_name,
                slots,
                session_attrs,
                "pedido_humano",
                f"Certo{saud}, vou encaminhar você para um atendente com o histórico da nossa conversa.",
            )

        # Guardrail 3: Automedicação / prescrição
        alerta_medicacao = verificar_medicacao(texto)
        if alerta_medicacao:
            if session_attrs.get("gm_autenticado") == "true":
                return _perguntar_especialidade(
                    dataset, session_attrs, usar_interativo, canal, alerta_medicacao
                )
            return solicitar_intencao(mensagem=alerta_medicacao, session_attributes=session_attrs)

        # --- Porta de Autenticação por CPF ---
        nota_auth = None
        if session_attrs.get("gm_autenticado") != "true":
            res_auth = conduzir_autenticacao_cpf(
                texto=texto,
                slots=slots,
                session_attrs=session_attrs,
                canal=canal,
                usar_interativo=usar_interativo,
                dataset=dataset,
            )
            if isinstance(res_auth, dict):
                return res_auth
            nota_auth, pedido_extra = res_auth
            textos = [pedido_extra] if pedido_extra else []

        # --- Conversa pós-autenticação ---
        return conduzir_conversa_autenticada(
            dataset=dataset,
            intent_name=intent_name,
            slots=slots,
            session_attrs=session_attrs,
            textos=textos,
            canal=canal,
            usar_interativo=usar_interativo,
            nota_inicial=nota_auth,
        )

    except Exception as exc:
        logger.exception("Erro inesperado no fulfillment (tipo=%s)", type(exc).__name__)
        session_attrs["gm_destino"] = "erro_tecnico"
        session_attrs["gm_motivo_transbordo"] = "erro_tecnico"
        session_attrs["gm_resumo"] = "Falha técnica ao consultar Guia Médico."
        return fechar_intencao(
            intent_name=intent_name,
            state="Fulfilled",
            mensagem="Tivemos uma instabilidade momentânea no sistema. Por favor, tente novamente em alguns instantes.",
            session_attributes=session_attrs,
            slots=_slots_para_fechamento(intent_name, slots),
        )
