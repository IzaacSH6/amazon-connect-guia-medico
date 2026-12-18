"""
Módulo de autenticação simples de beneficiários (dados simulados) do Guia Médico VidaPlena.

Permite autenticar por CPF (com ou sem pontuação, ou dígitos falados por extenso na Voz),
retorna os dados cadastrais do beneficiário (nome e localização: região, estado, UF, cidade)
e mascara o CPF para logs e atributos de transbordo (LGPD).
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from typing import Any

logger = logging.getLogger("guia_medico_fulfillment")

# Base simulada de beneficiários (pode ser estendida via arquivo JSON no S3 usando BENEFICIARIOS_KEY)
BENEFICIARIOS_PADRAO: dict[str, dict[str, str]] = {
    "12345678305": {
        "cpf": "123.456.783-05",
        "nome": "Izaac",
        "nome_completo": "Izaac",
        "regiao": "Sudeste",
        "estado": "São Paulo",
        "uf": "SP",
        "cidade": "São Paulo",
        "plano": "VidaPlena Integral",
    },
}

_BENEFICIARIOS_CACHE: dict[str, dict[str, str]] | None = None

_DIGITOS_EXTENSO: dict[str, str] = {
    "zero": "0",
    "um": "1",
    "uma": "1",
    "dois": "2",
    "duas": "2",
    "tres": "3",
    "quatro": "4",
    "cinco": "5",
    "seis": "6",
    "meia": "6",  # comum ao ditar CPF em português ("meia" = 6)
    "sete": "7",
    "oito": "8",
    "nove": "9",
}


def _normalizar_simples(texto: str | None) -> str:
    if not texto:
        return ""
    limpo = texto.strip().lower()
    nfkd = unicodedata.normalize("NFKD", limpo)
    sem_acento = "".join(c for c in nfkd if not unicodedata.combining(c))
    return " ".join(sem_acento.split())


def limpar_cpf(valor: str | None) -> str:
    """Remove pontuação e retorna apenas os dígitos encontrados."""
    return re.sub(r"\D", "", valor or "")


def formatar_cpf(digitos: str) -> str:
    """Formata 11 dígitos como XXX.XXX.XXX-XX."""
    d = limpar_cpf(digitos)
    if len(d) != 11:
        return d
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"


def mascarar_cpf(digitos: str) -> str:
    """Mascara o CPF para exposição segura em logs e tela do agente N1 (***.***.783-05)."""
    d = limpar_cpf(digitos)
    if len(d) != 11:
        return "***.***.***-**"
    return f"***.***.{d[6:9]}-{d[9:]}"


def extrair_cpf_texto(texto: str | None) -> tuple[str | None, str]:
    """
    Extrai um possível CPF do texto digitado ou transcrito por voz.

    Retorna (cpf_digitos_ou_None, texto_restante_sem_cpf).
    Suporta:
    - "123.456.783-05", "12345678305", "123 456 783 05"
    - "meu cpf é 123.456.783-05 e quero um ortopedista"
    - voz por extenso: "um dois três quatro cinco seis sete oito três zero cinco"
    """
    if not texto:
        return None, ""

    bruto = str(texto).strip()

    # 1. Padrão explícito com pontuação ou espaços (11 dígitos agrupados)
    m_fmt = re.search(r"(?<!\d)(\d{3}[\s.-]?\d{3}[\s.-]?\d{3}[\s.-]?\d{2})(?!\d)", bruto)
    if m_fmt:
        digitos = limpar_cpf(m_fmt.group(1))
        if len(digitos) == 11:
            restante = (bruto[: m_fmt.start()] + " " + bruto[m_fmt.end() :]).strip()
            restante = re.sub(r"\b(meu\s+)?cpf\s*(e|é|:)?\s*", " ", restante, flags=re.IGNORECASE)
            return digitos, " ".join(restante.split())

    # 2. Sequência de números falados por extenso (Voz) ou mistura de dígitos soltos
    tokens = re.findall(r"[a-z0-9]+", _normalizar_simples(bruto))
    digitos_tokens: list[str] = []
    nao_digitos: list[str] = []
    for tok in tokens:
        if tok.isdigit():
            digitos_tokens.append(tok)
        elif tok in _DIGITOS_EXTENSO:
            digitos_tokens.append(_DIGITOS_EXTENSO[tok])
        elif tok not in ("meu", "cpf", "e", "numero", "do", "ponto", "traco", "hifen"):
            nao_digitos.append(tok)

    junto = "".join(digitos_tokens)
    if len(junto) == 11:
        return junto, " ".join(nao_digitos)

    # 3. Detecta tentativa parcial de CPF (entre 5 e 14 dígitos) para retornar erro claro de formato
    if 5 <= len(junto) <= 14:
        return junto, " ".join(nao_digitos)

    return None, bruto


def carregar_beneficiarios(forcar_recarga: bool = False) -> dict[str, dict[str, str]]:
    """
    Carrega o cadastro de beneficiários.
    Usa BENEFICIARIOS_PADRAO e, se DATA_BUCKET + BENEFICIARIOS_KEY estiverem configurados,
    mescla registros adicionais do S3.
    """
    global _BENEFICIARIOS_CACHE
    if _BENEFICIARIOS_CACHE is not None and not forcar_recarga:
        return _BENEFICIARIOS_CACHE

    base: dict[str, dict[str, str]] = {k: dict(v) for k, v in BENEFICIARIOS_PADRAO.items()}

    bucket = os.environ.get("DATA_BUCKET", "").strip()
    ben_key = os.environ.get("BENEFICIARIOS_KEY", "").strip()
    region = os.environ.get("AWS_REGION")

    if bucket and not bucket.startswith("<") and ben_key:
        try:
            import boto3

            s3_kwargs = {"region_name": region} if region and not region.startswith("<") else {}
            s3_client = boto3.client("s3", **s3_kwargs)
            resp = s3_client.get_object(Bucket=bucket, Key=ben_key)
            dados = json.loads(resp["Body"].read().decode("utf-8"))
            lista = dados.get("beneficiarios", dados) if isinstance(dados, dict) else dados
            if isinstance(lista, list):
                for item in lista:
                    cpf_limpo = limpar_cpf(item.get("cpf"))
                    if len(cpf_limpo) == 11:
                        base[cpf_limpo] = {
                            "cpf": formatar_cpf(cpf_limpo),
                            "nome": str(item.get("nome") or "Beneficiário"),
                            "nome_completo": str(item.get("nome_completo") or item.get("nome") or "Beneficiário"),
                            "regiao": str(item.get("regiao") or "Sudeste"),
                            "estado": str(item.get("estado") or "São Paulo"),
                            "uf": str(item.get("uf") or "SP"),
                            "cidade": str(item.get("cidade") or "São Paulo"),
                            "plano": str(item.get("plano") or "VidaPlena Integral"),
                        }
        except Exception as exc:
            logger.warning("Não foi possível carregar beneficiários extras do S3 (%s); usando base padrão.", type(exc).__name__)

    _BENEFICIARIOS_CACHE = base
    return _BENEFICIARIOS_CACHE


def buscar_beneficiario_por_cpf(cpf: str | None) -> dict[str, str] | None:
    """Retorna o perfil do beneficiário caso o CPF de 11 dígitos exista na base."""
    digitos = limpar_cpf(cpf)
    if len(digitos) != 11:
        return None
    base = carregar_beneficiarios()
    perfil = base.get(digitos)
    return dict(perfil) if perfil else None


def formatar_localizacao_beneficiario(perfil: dict[str, str], voz: bool = False) -> str:
    """Formata cidade e UF/estado do beneficiário de forma natural e enxuta."""
    cidade = (perfil.get("cidade") or "").strip()
    estado = (perfil.get("estado") or "").strip()
    uf = (perfil.get("uf") or "").strip()
    regiao = (perfil.get("regiao") or "").strip()

    if voz:
        if cidade and estado and cidade.lower() != estado.lower():
            return f"{cidade}, {estado}"
        return cidade or estado or regiao

    if cidade and uf:
        return f"{cidade}/{uf}"
    if cidade and estado:
        return f"{cidade} - {estado}"
    return cidade or estado or regiao
