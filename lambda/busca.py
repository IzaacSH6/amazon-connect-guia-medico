"""
Módulo de busca, normalização de dataset e reconhecimento semântico de especialidades,
sintomas e localidades (região, estado, UF, cidade e bairro) do Guia Médico VidaPlena.

Funções puras (sem dependência direta da AWS) para testes unitários rápidos e portabilidade
entre o dataset estruturado do S3 e o dataset simplificado do projeto.
"""

from __future__ import annotations

import datetime
import re
import unicodedata
from typing import Any

# ----------------------------------------------------------------------------------------------
# Nomes de exibição amigáveis por especialidade normalizada
# ----------------------------------------------------------------------------------------------
NOMES_ESPECIALIDADE: dict[str, str] = {
    "cardiologia": "Cardiologia",
    "ortopedia": "Ortopedia",
    "dermatologia": "Dermatologia",
    "pediatria": "Pediatria",
    "ginecologia": "Ginecologia",
    "oftalmologia": "Oftalmologia",
    "clinica geral": "Clínica Geral",
}

# Mapa de sinônimos diretos, termos populares e sintomas -> (especialidade_norm, categoria, descricao_amigavel)
# categoria: "direta" | "popular" | "sintoma"
MAPA_SEMANTICO_ESPECIALIDADE: dict[str, tuple[str, str, str]] = {
    # --- Ortopedia ---
    "ortopedia": ("ortopedia", "direta", "Ortopedia"),
    "ortopedista": ("ortopedia", "direta", "Ortopedia"),
    "orto": ("ortopedia", "direta", "Ortopedia"),
    "traumatologista": ("ortopedia", "direta", "Ortopedia"),
    "traumatologia": ("ortopedia", "direta", "Ortopedia"),
    "medico de osso": ("ortopedia", "popular", "médico de ossos"),
    "medico de ossos": ("ortopedia", "popular", "médico de ossos"),
    "medico dos ossos": ("ortopedia", "popular", "médico de ossos"),
    "medico do osso": ("ortopedia", "popular", "médico de ossos"),
    "doutor de osso": ("ortopedia", "popular", "médico de ossos"),
    "doutor dos ossos": ("ortopedia", "popular", "médico de ossos"),
    "medico do musculo": ("ortopedia", "popular", "médico muscular"),
    "medico de musculo": ("ortopedia", "popular", "médico muscular"),
    "medico muscular": ("ortopedia", "popular", "médico muscular"),
    "medico das articulacoes": ("ortopedia", "popular", "médico das articulações"),
    "medico da coluna": ("ortopedia", "popular", "médico da coluna"),
    "medico de coluna": ("ortopedia", "popular", "médico da coluna"),
    "osso": ("ortopedia", "sintoma", "problemas nos ossos"),
    "ossos": ("ortopedia", "sintoma", "problemas nos ossos"),
    "dor no osso": ("ortopedia", "sintoma", "dor nos ossos"),
    "dor nos ossos": ("ortopedia", "sintoma", "dor nos ossos"),
    "dor no musculo": ("ortopedia", "sintoma", "dor muscular"),
    "dor nos musculos": ("ortopedia", "sintoma", "dor muscular"),
    "dores nos musculos": ("ortopedia", "sintoma", "dor muscular"),
    "dor muscular": ("ortopedia", "sintoma", "dor muscular"),
    "dores musculares": ("ortopedia", "sintoma", "dor muscular"),
    "musculo": ("ortopedia", "sintoma", "dor muscular"),
    "musculos": ("ortopedia", "sintoma", "dor muscular"),
    "muscular": ("ortopedia", "sintoma", "dor muscular"),
    "dor nas costas": ("ortopedia", "sintoma", "dor nas costas"),
    "dor na coluna": ("ortopedia", "sintoma", "dor na coluna"),
    "coluna": ("ortopedia", "sintoma", "problemas na coluna"),
    "lombar": ("ortopedia", "sintoma", "dor lombar"),
    "dor lombar": ("ortopedia", "sintoma", "dor lombar"),
    "hernia de disco": ("ortopedia", "sintoma", "hérnia de disco"),
    "ciatico": ("ortopedia", "sintoma", "nervo ciático"),
    "joelho": ("ortopedia", "sintoma", "dor no joelho"),
    "dor no joelho": ("ortopedia", "sintoma", "dor no joelho"),
    "ombro": ("ortopedia", "sintoma", "dor no ombro"),
    "dor no ombro": ("ortopedia", "sintoma", "dor no ombro"),
    "tornozelo": ("ortopedia", "sintoma", "dor no tornozelo"),
    "torci o pe": ("ortopedia", "sintoma", "torção no pé"),
    "torci": ("ortopedia", "sintoma", "entorse ou torção"),
    "entorse": ("ortopedia", "sintoma", "entorse"),
    "fratura": ("ortopedia", "sintoma", "fratura"),
    "quebrei": ("ortopedia", "sintoma", "fratura"),
    "luxacao": ("ortopedia", "sintoma", "luxação"),
    "tendinite": ("ortopedia", "sintoma", "tendinite"),
    "bursite": ("ortopedia", "sintoma", "bursite"),
    "distensao": ("ortopedia", "sintoma", "distensão muscular"),
    "articulacao": ("ortopedia", "sintoma", "dor nas articulações"),
    "articulacoes": ("ortopedia", "sintoma", "dor nas articulações"),
    "juntas": ("ortopedia", "sintoma", "dor nas articulações"),
    "torcicolo": ("ortopedia", "sintoma", "torcicolo"),
    "pescoco travado": ("ortopedia", "sintoma", "pescoço travado"),
    "dor na perna": ("ortopedia", "sintoma", "dor na perna"),
    "dor no braco": ("ortopedia", "sintoma", "dor no braço"),
    "dor no pe": ("ortopedia", "sintoma", "dor no pé"),
    "quadril": ("ortopedia", "sintoma", "dor no quadril"),
    "pulso": ("ortopedia", "sintoma", "dor no punho"),
    "punho": ("ortopedia", "sintoma", "dor no punho"),
    "caimbra": ("ortopedia", "sintoma", "cãibra muscular"),
    # --- Cardiologia ---
    "cardiologia": ("cardiologia", "direta", "Cardiologia"),
    "cardiologista": ("cardiologia", "direta", "Cardiologia"),
    "cardio": ("cardiologia", "direta", "Cardiologia"),
    "medico do coracao": ("cardiologia", "popular", "médico do coração"),
    "medico de coracao": ("cardiologia", "popular", "médico do coração"),
    "doutor do coracao": ("cardiologia", "popular", "médico do coração"),
    "especialista em coracao": ("cardiologia", "popular", "especialista do coração"),
    "coracao": ("cardiologia", "sintoma", "saúde do coração"),
    "coracao acelerado": ("cardiologia", "sintoma", "coração acelerado"),
    "palpitacao": ("cardiologia", "sintoma", "palpitações"),
    "palpitacoes": ("cardiologia", "sintoma", "palpitações"),
    "arritmia": ("cardiologia", "sintoma", "arritmia"),
    "taquicardia": ("cardiologia", "sintoma", "taquicardia"),
    "pressao alta": ("cardiologia", "sintoma", "pressão alta"),
    "hipertensao": ("cardiologia", "sintoma", "hipertensão"),
    "pressao arterial": ("cardiologia", "sintoma", "pressão arterial"),
    "pressao subindo": ("cardiologia", "sintoma", "pressão alterada"),
    "sopro": ("cardiologia", "sintoma", "sopro cardíaco"),
    "eletrocardiograma": ("cardiologia", "sintoma", "avaliação cardíaca"),
    "risco cirurgico": ("cardiologia", "sintoma", "risco cirúrgico"),
    "checkup cardiaco": ("cardiologia", "sintoma", "check-up cardíaco"),
    # --- Dermatologia ---
    "dermatologia": ("dermatologia", "direta", "Dermatologia"),
    "dermatologista": ("dermatologia", "direta", "Dermatologia"),
    "dermato": ("dermatologia", "direta", "Dermatologia"),
    "medico de pele": ("dermatologia", "popular", "médico de pele"),
    "medico da pele": ("dermatologia", "popular", "médico de pele"),
    "doutor de pele": ("dermatologia", "popular", "médico de pele"),
    "pele": ("dermatologia", "sintoma", "cuidados com a pele"),
    "mancha na pele": ("dermatologia", "sintoma", "mancha na pele"),
    "manchas na pele": ("dermatologia", "sintoma", "manchas na pele"),
    "alergia na pele": ("dermatologia", "sintoma", "alergia na pele"),
    "coceira na pele": ("dermatologia", "sintoma", "coceira na pele"),
    "coceira": ("dermatologia", "sintoma", "coceira na pele"),
    "vermelhidao na pele": ("dermatologia", "sintoma", "vermelhidão na pele"),
    "bolinha na pele": ("dermatologia", "sintoma", "lesão na pele"),
    "micose": ("dermatologia", "sintoma", "micose"),
    "acne": ("dermatologia", "sintoma", "acne"),
    "espinha": ("dermatologia", "sintoma", "acne"),
    "espinhas": ("dermatologia", "sintoma", "acne"),
    "queda de cabelo": ("dermatologia", "sintoma", "queda de cabelo"),
    "caspa": ("dermatologia", "sintoma", "couro cabeludo"),
    "urticaria": ("dermatologia", "sintoma", "urticária"),
    "eczema": ("dermatologia", "sintoma", "eczema"),
    "psoriase": ("dermatologia", "sintoma", "psoríase"),
    "verruga": ("dermatologia", "sintoma", "verruga"),
    "pinta": ("dermatologia", "sintoma", "avaliação de pinta"),
    # --- Oftalmologia ---
    "oftalmologia": ("oftalmologia", "direta", "Oftalmologia"),
    "oftalmologista": ("oftalmologia", "direta", "Oftalmologia"),
    "oftalmo": ("oftalmologia", "direta", "Oftalmologia"),
    "oculista": ("oftalmologia", "popular", "oculista"),
    "medico de vista": ("oftalmologia", "popular", "médico de vista"),
    "medico da vista": ("oftalmologia", "popular", "médico de vista"),
    "medico dos olhos": ("oftalmologia", "popular", "médico dos olhos"),
    "medico de olho": ("oftalmologia", "popular", "médico dos olhos"),
    "doutor de vista": ("oftalmologia", "popular", "médico de vista"),
    "vista": ("oftalmologia", "sintoma", "saúde da visão"),
    "olhos": ("oftalmologia", "sintoma", "saúde dos olhos"),
    "olho": ("oftalmologia", "sintoma", "saúde dos olhos"),
    "visao embacada": ("oftalmologia", "sintoma", "visão embaçada"),
    "vista embacada": ("oftalmologia", "sintoma", "vista embaçada"),
    "vista cansada": ("oftalmologia", "sintoma", "vista cansada"),
    "oculos": ("oftalmologia", "sintoma", "exame de grau / óculos"),
    "miopia": ("oftalmologia", "sintoma", "miopia"),
    "astigmatismo": ("oftalmologia", "sintoma", "astigmatismo"),
    "catarata": ("oftalmologia", "sintoma", "catarata"),
    "glaucoma": ("oftalmologia", "sintoma", "glaucoma"),
    "conjuntivite": ("oftalmologia", "sintoma", "conjuntivite"),
    "tercol": ("oftalmologia", "sintoma", "terçol"),
    "olho vermelho": ("oftalmologia", "sintoma", "olho vermelho"),
    "olho seco": ("oftalmologia", "sintoma", "olho seco"),
    "dor nos olhos": ("oftalmologia", "sintoma", "dor nos olhos"),
    "enxergar": ("oftalmologia", "sintoma", "dificuldade para enxergar"),
    # --- Pediatria ---
    "pediatria": ("pediatria", "direta", "Pediatria"),
    "pediatra": ("pediatria", "direta", "Pediatria"),
    "medico de crianca": ("pediatria", "popular", "médico de criança"),
    "medico para crianca": ("pediatria", "popular", "médico de criança"),
    "medico infantil": ("pediatria", "popular", "médico infantil"),
    "medico de bebe": ("pediatria", "popular", "médico de bebê"),
    "crianca": ("pediatria", "popular", "atendimento infantil"),
    "bebe": ("pediatria", "popular", "atendimento para bebê"),
    "infantil": ("pediatria", "popular", "atendimento infantil"),
    "meu filho": ("pediatria", "popular", "atendimento infantil"),
    "minha filha": ("pediatria", "popular", "atendimento infantil"),
    "meu neto": ("pediatria", "popular", "atendimento infantil"),
    "minha neta": ("pediatria", "popular", "atendimento infantil"),
    # --- Ginecologia ---
    "ginecologia": ("ginecologia", "direta", "Ginecologia"),
    "ginecologista": ("ginecologia", "direta", "Ginecologia"),
    "gineco": ("ginecologia", "direta", "Ginecologia"),
    "saude da mulher": ("ginecologia", "popular", "saúde da mulher"),
    "medico da mulher": ("ginecologia", "popular", "saúde da mulher"),
    "medica da mulher": ("ginecologia", "popular", "saúde da mulher"),
    "preventivo": ("ginecologia", "sintoma", "exame preventivo"),
    "papanicolau": ("ginecologia", "sintoma", "exame preventivo"),
    "menstruacao": ("ginecologia", "sintoma", "ciclo menstrual"),
    "colica menstrual": ("ginecologia", "sintoma", "cólica menstrual"),
    "pre natal": ("ginecologia", "sintoma", "pré-natal"),
    "prenatal": ("ginecologia", "sintoma", "pré-natal"),
    "menopausa": ("ginecologia", "sintoma", "menopausa"),
    # --- Clínica Geral ---
    "clinica geral": ("clinica geral", "direta", "Clínica Geral"),
    "clinico geral": ("clinica geral", "direta", "Clínica Geral"),
    "clinica medica": ("clinica geral", "direta", "Clínica Geral"),
    "clinico": ("clinica geral", "direta", "Clínica Geral"),
    "medico de clinica geral": ("clinica geral", "direta", "Clínica Geral"),
    "medico geral": ("clinica geral", "popular", "médico geral"),
    "medico comum": ("clinica geral", "popular", "Clínica Geral"),
    "consulta geral": ("clinica geral", "popular", "consulta geral"),
    "check-up": ("clinica geral", "popular", "check-up"),
    "checkup": ("clinica geral", "popular", "check-up"),
    "consulta de rotina": ("clinica geral", "popular", "consulta de rotina"),
    "exames de rotina": ("clinica geral", "popular", "exames de rotina"),
    "avaliacao geral": ("clinica geral", "popular", "avaliação geral"),
    "febre": ("clinica geral", "sintoma", "febre"),
    "gripe": ("clinica geral", "sintoma", "gripe"),
    "gripado": ("clinica geral", "sintoma", "gripe"),
    "resfriado": ("clinica geral", "sintoma", "resfriado"),
    "tosse": ("clinica geral", "sintoma", "tosse"),
    "dor de garganta": ("clinica geral", "sintoma", "dor de garganta"),
    "dor de cabeca": ("clinica geral", "sintoma", "dor de cabeça"),
    "enxaqueca": ("clinica geral", "sintoma", "dor de cabeça"),
    "mal estar": ("clinica geral", "sintoma", "mal-estar"),
    "passando mal": ("clinica geral", "sintoma", "mal-estar"),
    "nao estou me sentindo bem": ("clinica geral", "sintoma", "mal-estar"),
    "tontura": ("clinica geral", "sintoma", "tontura"),
    "enjoo": ("clinica geral", "sintoma", "enjoo"),
    "nausea": ("clinica geral", "sintoma", "náusea"),
    "dor de barriga": ("clinica geral", "sintoma", "dor abdominal"),
    "dor no estomago": ("clinica geral", "sintoma", "dor de estômago"),
    "diarreia": ("clinica geral", "sintoma", "sintomas gastrointestinais"),
    "virose": ("clinica geral", "sintoma", "virose"),
    "cansaco": ("clinica geral", "sintoma", "cansaço"),
    "fraqueza": ("clinica geral", "sintoma", "fraqueza"),
    "corpo mole": ("clinica geral", "sintoma", "mal-estar"),
}

# Compatibilidade com módulos que consultam SINONIMOS_ESPECIALIDADE diretamente
SINONIMOS_ESPECIALIDADE: dict[str, str] = {
    termo: dados[0] for termo, dados in MAPA_SEMANTICO_ESPECIALIDADE.items()
}

# Frases que expressam pedido médico GENÉRICO (sem especialidade definida)
PADRAO_PEDIDO_GERAL = re.compile(
    r"\b("
    r"(quero|preciso|procuro|queria|gostaria de|busco)\s+(um\s+|uma\s+)?(medico|medica|doutor|doutora|consulta|especialista|atendimento)|"
    r"marcar\s+(uma\s+)?consulta|agendar\s+(uma\s+)?consulta|"
    r"medico\s+(de\s+maneira\s+geral|no\s+geral|qualquer)|"
    r"nao\s+sei\s+(qual|que)\s+(medico|especialidade)|"
    r"ver\s+(outras\s+)?especialidades|quais\s+especialidades|especialidades\s+disponiveis"
    r")\b",
    re.IGNORECASE,
)

# ----------------------------------------------------------------------------------------------
# Geografia Brasileira (Cidade -> UF, Estado, Região)
# ----------------------------------------------------------------------------------------------
MAPA_GEOGRAFIA_CIDADE: dict[str, dict[str, str]] = {
    "sao paulo": {"cidade": "São Paulo", "uf": "SP", "estado": "São Paulo", "regiao": "Sudeste"},
    "osasco": {"cidade": "Osasco", "uf": "SP", "estado": "São Paulo", "regiao": "Sudeste"},
    "carapicuiba": {"cidade": "Carapicuíba", "uf": "SP", "estado": "São Paulo", "regiao": "Sudeste"},
    "campinas": {"cidade": "Campinas", "uf": "SP", "estado": "São Paulo", "regiao": "Sudeste"},
    "santos": {"cidade": "Santos", "uf": "SP", "estado": "São Paulo", "regiao": "Sudeste"},
    "guarulhos": {"cidade": "Guarulhos", "uf": "SP", "estado": "São Paulo", "regiao": "Sudeste"},
    "salvador": {"cidade": "Salvador", "uf": "BA", "estado": "Bahia", "regiao": "Nordeste"},
    "lauro de freitas": {"cidade": "Lauro de Freitas", "uf": "BA", "estado": "Bahia", "regiao": "Nordeste"},
    "feira de santana": {"cidade": "Feira de Santana", "uf": "BA", "estado": "Bahia", "regiao": "Nordeste"},
    "rio de janeiro": {"cidade": "Rio de Janeiro", "uf": "RJ", "estado": "Rio de Janeiro", "regiao": "Sudeste"},
    "belo horizonte": {"cidade": "Belo Horizonte", "uf": "MG", "estado": "Minas Gerais", "regiao": "Sudeste"},
    "curitiba": {"cidade": "Curitiba", "uf": "PR", "estado": "Paraná", "regiao": "Sul"},
    "porto alegre": {"cidade": "Porto Alegre", "uf": "RS", "estado": "Rio Grande do Sul", "regiao": "Sul"},
    "florianopolis": {"cidade": "Florianópolis", "uf": "SC", "estado": "Santa Catarina", "regiao": "Sul"},
    "recife": {"cidade": "Recife", "uf": "PE", "estado": "Pernambuco", "regiao": "Nordeste"},
    "fortaleza": {"cidade": "Fortaleza", "uf": "CE", "estado": "Ceará", "regiao": "Nordeste"},
    "natal": {"cidade": "Natal", "uf": "RN", "estado": "Rio Grande do Norte", "regiao": "Nordeste"},
    "maceio": {"cidade": "Maceió", "uf": "AL", "estado": "Alagoas", "regiao": "Nordeste"},
    "brasilia": {"cidade": "Brasília", "uf": "DF", "estado": "Distrito Federal", "regiao": "Centro-Oeste"},
    "goiania": {"cidade": "Goiânia", "uf": "GO", "estado": "Goiás", "regiao": "Centro-Oeste"},
    "manaus": {"cidade": "Manaus", "uf": "AM", "estado": "Amazonas", "regiao": "Norte"},
    "belem": {"cidade": "Belém", "uf": "PA", "estado": "Pará", "regiao": "Norte"},
    "vitoria": {"cidade": "Vitória", "uf": "ES", "estado": "Espírito Santo", "regiao": "Sudeste"},
}

UF_PARA_ESTADO_REGIAO: dict[str, tuple[str, str]] = {
    "SP": ("São Paulo", "Sudeste"),
    "RJ": ("Rio de Janeiro", "Sudeste"),
    "MG": ("Minas Gerais", "Sudeste"),
    "ES": ("Espírito Santo", "Sudeste"),
    "BA": ("Bahia", "Nordeste"),
    "PE": ("Pernambuco", "Nordeste"),
    "CE": ("Ceará", "Nordeste"),
    "RN": ("Rio Grande do Norte", "Nordeste"),
    "AL": ("Alagoas", "Nordeste"),
    "PR": ("Paraná", "Sul"),
    "RS": ("Rio Grande do Sul", "Sul"),
    "SC": ("Santa Catarina", "Sul"),
    "DF": ("Distrito Federal", "Centro-Oeste"),
    "GO": ("Goiás", "Centro-Oeste"),
    "AM": ("Amazonas", "Norte"),
    "PA": ("Pará", "Norte"),
}

SINONIMOS_CIDADE: dict[str, str] = {
    "ssa": "salvador",
    "salvador ba": "salvador",
    "salvador bahia": "salvador",
    "capital da bahia": "salvador",
    "lauro": "lauro de freitas",
    "lauro de freitas ba": "lauro de freitas",
    "vilas do atlantico": "lauro de freitas",
    "feira": "feira de santana",
    "feira ba": "feira de santana",
    "feira de santana bahia": "feira de santana",
    "sampa": "sao paulo",
    "sp capital": "sao paulo",
    "sao paulo capital": "sao paulo",
    "paulista": "sao paulo",
    "bela vista": "sao paulo",
    "moema": "sao paulo",
    "pinheiros": "sao paulo",
    "tatuape": "sao paulo",
    "osasco sp": "osasco",
    "centro de osasco": "osasco",
    "carapicuiba sp": "carapicuiba",
    "campinas sp": "campinas",
    "cambui": "campinas",
    "rio": "rio de janeiro",
    "copacabana": "rio de janeiro",
    "barra da tijuca": "rio de janeiro",
    "bh": "belo horizonte",
    "savassi": "belo horizonte",
    "curitiba pr": "curitiba",
    "batel": "curitiba",
    "agua verde": "curitiba",
}

SINONIMOS_ESTADO: dict[str, str] = {
    "bahia": "BA",
    "ba": "BA",
    "estado da bahia": "BA",
    "estado de sao paulo": "SP",
    "interior de sao paulo": "SP",
    "sp": "SP",
    "minas gerais": "MG",
    "minas": "MG",
    "mg": "MG",
    "parana": "PR",
    "pr": "PR",
    "rio de janeiro estado": "RJ",
    "rj": "RJ",
    "pernambuco": "PE",
    "ceara": "CE",
    "rio grande do sul": "RS",
    "santa catarina": "SC",
    "distrito federal": "DF",
    "goias": "GO",
    "amazonas": "AM",
    "para": "PA",
    "espirito santo": "ES",
}

SINONIMOS_REGIAO: dict[str, str] = {
    "sudeste": "Sudeste",
    "regiao sudeste": "Sudeste",
    "nordeste": "Nordeste",
    "regiao nordeste": "Nordeste",
    "sul": "Sul",
    "regiao sul": "Sul",
    "norte": "Norte",
    "regiao norte": "Norte",
    "centro oeste": "Centro-Oeste",
    "centro-oeste": "Centro-Oeste",
    "regiao centro oeste": "Centro-Oeste",
}

PADRAO_MINHA_LOCALIZACAO = re.compile(
    r"\b(minha cidade|na minha cidade|meu bairro|minha regiao|na minha regiao|"
    r"meu estado|aqui perto|perto de mim|por aqui|onde eu moro|no meu endereco|usar minha cidade)\b",
    re.IGNORECASE,
)


def normalizar_texto(texto: str | None) -> str:
    """Remove acentos, converte para minúsculas e normaliza espaços."""
    if not texto:
        return ""
    texto_limpo = str(texto).strip().lower()
    nfkd = unicodedata.normalize("NFKD", texto_limpo)
    sem_acento = "".join(c for c in nfkd if not unicodedata.combining(c))
    return " ".join(sem_acento.split())


def normalizar_especialidade(especialidade: str | None) -> str:
    """Normaliza a especialidade e aplica o mapa semântico."""
    norm = normalizar_texto(especialidade)
    return SINONIMOS_ESPECIALIDADE.get(norm, norm)


def nome_exibicao_especialidade(especialidade: str | None) -> str:
    """Retorna o nome bonito da especialidade (ex.: 'clinica geral' -> 'Clínica Geral')."""
    norm = normalizar_especialidade(especialidade)
    if norm in NOMES_ESPECIALIDADE:
        return NOMES_ESPECIALIDADE[norm]
    return (especialidade or "").strip().title()


def normalizar_cidade(cidade: str | None) -> str:
    """Normaliza a cidade e aplica mapa de apelidos/abreviações."""
    norm = normalizar_texto(cidade)
    return SINONIMOS_CIDADE.get(norm, norm)


def _contem_termo(texto_norm: str, termo: str) -> bool:
    return bool(re.search(r"\b" + re.escape(termo) + r"\b", texto_norm))


# ----------------------------------------------------------------------------------------------
# Normalização dual de dataset (compatível com schema S3 lowercase e schema local uppercase)
# ----------------------------------------------------------------------------------------------
_DIAS_SEMANA_PT = {
    "segunda": 0,
    "terca": 1,
    "quarta": 2,
    "quinta": 3,
    "sexta": 4,
    "sabado": 5,
    "domingo": 6,
}


def _gerar_disponibilidade_de_texto(texto_disp: str, data_base: datetime.date | None = None) -> list[dict[str, Any]]:
    """
    Converte texto como 'Segunda a Sexta, 08h00 às 17h00' ou 'Terça, Quinta e Sexta, 09h00 às 18h00'
    em datas e horários estruturados (usado apenas quando o dataset traz Disponibilidade como string).
    """
    norm = normalizar_texto(texto_disp)
    dias_validos: set[int] = set()

    m_intervalo = re.search(
        r"\b(segunda|terca|quarta|quinta|sexta|sabado|domingo)\s+a\s+(segunda|terca|quarta|quinta|sexta|sabado|domingo)\b",
        norm,
    )
    if m_intervalo:
        ini = _DIAS_SEMANA_PT[m_intervalo.group(1)]
        fim = _DIAS_SEMANA_PT[m_intervalo.group(2)]
        if ini <= fim:
            dias_validos.update(range(ini, fim + 1))

    for dia_nome, dia_num in _DIAS_SEMANA_PT.items():
        if re.search(r"\b" + dia_nome + r"\b", norm):
            dias_validos.add(dia_num)

    if not dias_validos:
        dias_validos = {0, 1, 2, 3, 4}

    m_hora = re.search(r"(\d{1,2})h(\d{2})?\s*(?:as|a)\s*(\d{1,2})h(\d{2})?", norm)
    h_ini, m_ini, h_fim = 8, 30, 17
    if m_hora:
        h_ini = int(m_hora.group(1))
        m_ini = int(m_hora.group(2) or 0)
        h_fim = int(m_hora.group(3))

    # Monta 4 horários realistas dentro da janela do profissional (incluindo horário quebrado como 08:30!)
    candidatos_h = [
        (h_ini, 30 if m_ini == 0 else m_ini),
        (min(h_ini + 2, h_fim - 1), 0),
        (max(h_ini + 4, 14), 30),
        (min(max(h_ini + 6, 16), h_fim - 1), 0),
    ]
    horarios: list[str] = []
    for hh, mm in candidatos_h:
        if h_ini <= hh < h_fim:
            slot = f"{hh:02d}:{mm:02d}"
            if slot not in horarios:
                horarios.append(slot)
    if not horarios:
        horarios = ["08:30", "10:00", "14:30"]

    inicio = data_base or (datetime.date.today() + datetime.timedelta(days=1))
    agenda: list[dict[str, Any]] = []
    cursor = inicio
    while len(agenda) < 3 and (cursor - inicio).days < 21:
        if cursor.weekday() in dias_validos:
            agenda.append({"data": cursor.isoformat(), "horarios": list(horarios)})
        cursor += datetime.timedelta(days=1)
    return agenda


def _inferir_geografia_item(cidade: str, uf_explicita: str | None, crm: str | None) -> tuple[str, str, str]:
    """Retorna (uf, estado, regiao) para um especialista."""
    cid_norm = normalizar_cidade(cidade)
    if cid_norm in MAPA_GEOGRAFIA_CIDADE:
        g = MAPA_GEOGRAFIA_CIDADE[cid_norm]
        return g["uf"], g["estado"], g["regiao"]

    uf = (uf_explicita or "").strip().upper()
    if not uf and crm:
        m_crm = re.search(r"CRM[- ]?([A-Z]{2})\b", crm.upper())
        if m_crm:
            uf = m_crm.group(1)

    if uf in UF_PARA_ESTADO_REGIAO:
        estado, regiao = UF_PARA_ESTADO_REGIAO[uf]
        return uf, estado, regiao

    return uf or "SP", "São Paulo", "Sudeste"


def normalizar_dataset(raw_dataset: dict[str, Any]) -> dict[str, Any]:
    """
    Padroniza o dataset de especialistas para o formato canônico em memória,
    preservando 100% da compatibilidade com o JSON do S3 (esp-001) e com o guia-medico.json local (GM-001).
    """
    normalizados: list[dict[str, Any]] = []
    for item in raw_dataset.get("especialistas", []):
        if not isinstance(item, dict):
            continue
        id_val = str(item.get("id") or item.get("ID") or "").strip()
        nome = str(item.get("nome") or item.get("Nome") or "").strip()
        crm = str(item.get("crm") or item.get("CRM") or "").strip()
        esp_raw = str(item.get("especialidade") or item.get("Especialidade") or "").strip()
        esp_norm = normalizar_especialidade(item.get("especialidade_norm") or esp_raw)
        esp_display = nome_exibicao_especialidade(esp_norm)
        cidade = str(item.get("cidade") or item.get("Cidade") or "").strip()
        cidade_norm = normalizar_cidade(item.get("cidade_norm") or cidade)
        bairro = str(item.get("bairro") or item.get("Bairro") or "").strip()
        endereco = str(item.get("endereco") or item.get("Endereco") or "").strip()
        if bairro and bairro.lower() not in endereco.lower():
            endereco_completo = f"{endereco} - {bairro}" if endereco else bairro
        else:
            endereco_completo = endereco
        telefone = str(item.get("telefone") or item.get("Telefone") or "").strip()
        uf, estado, regiao = _inferir_geografia_item(cidade, item.get("uf") or item.get("UF"), crm)

        disp_raw = item.get("disponibilidade") if "disponibilidade" in item else item.get("Disponibilidade")
        if isinstance(disp_raw, list):
            disponibilidade = disp_raw
        elif isinstance(disp_raw, str):
            disponibilidade = _gerar_disponibilidade_de_texto(disp_raw)
        else:
            disponibilidade = []

        aceita = item.get("aceita_novos_pacientes", True)
        normalizados.append({
            "id": id_val,
            "nome": nome,
            "crm": crm,
            "especialidade": esp_display,
            "especialidade_norm": esp_norm,
            "cidade": cidade,
            "cidade_norm": cidade_norm,
            "bairro": bairro,
            "uf": uf,
            "estado": str(item.get("estado") or estado),
            "regiao": str(item.get("regiao") or regiao),
            "endereco": endereco_completo,
            "telefone": telefone,
            "aceita_novos_pacientes": bool(aceita),
            "disponibilidade": disponibilidade,
        })

    return {
        "operadora": raw_dataset.get("operadora", "VidaPlena Saúde"),
        "aviso": raw_dataset.get("aviso", ""),
        "especialistas": normalizados,
    }


# ----------------------------------------------------------------------------------------------
# Detecção dinâmica de especialidade, sintomas e localidades
# ----------------------------------------------------------------------------------------------
def detectar_especialidade_detalhada(
    texto: str | None,
    dataset: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Analisa a frase livre do usuário e identifica:
    - especialidade específica (por nome, termo popular ou sintoma) -> {'tipo': 'especifica', ...}
    - pedido médico genérico ("quero um médico", "preciso de consulta") -> {'tipo': 'geral', ...}
    - ou None se não mencionou necessidade médica.
    """
    txt = normalizar_texto(texto)
    if not txt:
        return None

    # 1. Busca por termos mais longos primeiro (ex.: 'medico de clinica geral' antes de 'clinico')
    candidatos = list(MAPA_SEMANTICO_ESPECIALIDADE.keys())
    if dataset:
        for e in dataset.get("especialistas", []):
            en = normalizar_texto(e.get("especialidade_norm") or e.get("especialidade"))
            if en and en not in MAPA_SEMANTICO_ESPECIALIDADE:
                candidatos.append(en)

    for termo in sorted(set(candidatos), key=len, reverse=True):
        if termo and _contem_termo(txt, termo):
            if termo in MAPA_SEMANTICO_ESPECIALIDADE:
                esp_norm, categoria, desc = MAPA_SEMANTICO_ESPECIALIDADE[termo]
            else:
                esp_norm, categoria, desc = normalizar_especialidade(termo), "direta", nome_exibicao_especialidade(termo)
            return {
                "tipo": "especifica",
                "especialidade": esp_norm,
                "especialidade_display": nome_exibicao_especialidade(esp_norm),
                "categoria": categoria,
                "motivo": desc,
                "termo_casado": termo,
            }

    # 2. Pedido genérico de médico/consulta (ex.: "quero um médico", "marcar consulta")
    if PADRAO_PEDIDO_GERAL.search(txt):
        return {
            "tipo": "geral",
            "especialidade": None,
            "especialidade_display": None,
            "categoria": "geral",
            "motivo": "consulta médica geral",
            "termo_casado": txt,
        }

    return None


def detectar_localidade_texto(
    texto: str | None,
    dataset: dict[str, Any],
    perfil_beneficiario: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """
    Detecta se o usuário mencionou:
    - uma cidade da rede (ou bairro/apelido dela)
    - 'minha cidade' / 'perto de mim' (resolvendo pelo cadastro do beneficiário)
    - um estado / UF (ex.: 'Bahia', 'BA', 'SP')
    - uma região (ex.: 'Nordeste', 'Sudeste', 'Sul')
    """
    txt = normalizar_texto(texto)
    if not txt:
        return None

    # 1. Referência explícita à localização cadastrada do usuário
    if perfil_beneficiario and PADRAO_MINHA_LOCALIZACAO.search(txt):
        return {
            "tipo": "minha_localizacao",
            "cidade": perfil_beneficiario.get("cidade"),
            "uf": perfil_beneficiario.get("uf"),
            "estado": perfil_beneficiario.get("estado"),
            "regiao": perfil_beneficiario.get("regiao"),
        }

    # 2. Cidades presentes no dataset + seus sinônimos/bairros
    oficiais = {
        normalizar_texto(e.get("cidade_norm") or e.get("cidade")): e["cidade"]
        for e in dataset.get("especialistas", [])
        if e.get("cidade")
    }
    bairros_para_cidade: dict[str, str] = {}
    for e in dataset.get("especialistas", []):
        b = normalizar_texto(e.get("bairro"))
        if b and len(b) >= 4 and e.get("cidade"):
            bairros_para_cidade[b] = e["cidade"]

    # Evita confundir "estado de são paulo" / "interior de são paulo" com a cidade São Paulo
    citou_estado_sp = bool(re.search(r"\b(estado de sao paulo|interior de sao paulo)\b", txt))

    candidatos_cidade = set(oficiais) | set(SINONIMOS_CIDADE) | set(bairros_para_cidade)
    for termo in sorted(candidatos_cidade, key=len, reverse=True):
        if not termo or not _contem_termo(txt, termo):
            continue
        if citou_estado_sp and termo == "sao paulo":
            continue
        if termo in bairros_para_cidade:
            cid_oficial = bairros_para_cidade[termo]
        else:
            cid_norm = normalizar_cidade(termo)
            cid_oficial = oficiais.get(cid_norm)
        if cid_oficial:
            g = MAPA_GEOGRAFIA_CIDADE.get(normalizar_cidade(cid_oficial), {})
            return {
                "tipo": "cidade",
                "cidade": cid_oficial,
                "uf": g.get("uf"),
                "estado": g.get("estado"),
                "regiao": g.get("regiao"),
            }

    # 3. Estado / UF (ex.: "na Bahia", "em SP", "Minas Gerais")
    for termo in sorted(SINONIMOS_ESTADO, key=len, reverse=True):
        if _contem_termo(txt, termo):
            uf = SINONIMOS_ESTADO[termo]
            estado, regiao = UF_PARA_ESTADO_REGIAO.get(uf, (uf, ""))
            return {
                "tipo": "estado",
                "cidade": None,
                "uf": uf,
                "estado": estado,
                "regiao": regiao,
            }

    # 4. Região (ex.: "no Nordeste", "Sudeste", "Sul")
    for termo in sorted(SINONIMOS_REGIAO, key=len, reverse=True):
        if _contem_termo(txt, termo):
            return {
                "tipo": "regiao",
                "cidade": None,
                "uf": None,
                "estado": None,
                "regiao": SINONIMOS_REGIAO[termo],
            }

    return None


# ----------------------------------------------------------------------------------------------
# Consultas ao dataset normalizado
# ----------------------------------------------------------------------------------------------
def _proxima_data_hora(especialista: dict[str, Any]) -> tuple[str, str]:
    """Retorna a tupla (data, horario) mais próxima para ordenação."""
    disponibilidade = especialista.get("disponibilidade", [])
    if not disponibilidade:
        return ("9999-12-31", "23:59")
    datas_ordenadas = sorted(
        disponibilidade,
        key=lambda d: (
            d.get("data", "9999-12-31"),
            d.get("horarios", ["23:59"])[0] if d.get("horarios") else "23:59",
        ),
    )
    primeira = datas_ordenadas[0]
    horarios = sorted(primeira.get("horarios", ["23:59"]))
    return (primeira.get("data", "9999-12-31"), horarios[0] if horarios else "23:59")


def buscar_especialistas(
    dataset: dict[str, Any],
    especialidade: str,
    cidade: str | None = None,
    limite: int = 3,
) -> list[dict[str, Any]]:
    """
    Filtra especialistas que aceitam novos pacientes por especialidade e (opcionalmente) cidade.
    Ordena pela disponibilidade mais próxima e limita o retorno (padrão: até 3).
    """
    esp_alvo = normalizar_especialidade(especialidade)
    cid_alvo = normalizar_cidade(cidade) if cidade else None

    if not esp_alvo:
        return []

    candidatos = []
    for esp in dataset.get("especialistas", []):
        if not esp.get("aceita_novos_pacientes", True):
            continue

        esp_item = normalizar_especialidade(esp.get("especialidade_norm") or esp.get("especialidade"))
        cid_item = normalizar_cidade(esp.get("cidade_norm") or esp.get("cidade"))

        if esp_item != esp_alvo:
            continue
        if cid_alvo and cid_item != cid_alvo:
            continue

        candidatos.append(esp)

    candidatos.sort(key=_proxima_data_hora)
    return candidatos[: max(1, limite)]


def listar_especialidades_disponiveis(dataset: dict[str, Any]) -> list[str]:
    """Retorna nomes de exibição das especialidades disponíveis no dataset."""
    esps: set[str] = set()
    for esp in dataset.get("especialistas", []):
        if not esp.get("aceita_novos_pacientes", True):
            continue
        en = normalizar_especialidade(esp.get("especialidade_norm") or esp.get("especialidade"))
        if en:
            esps.add(nome_exibicao_especialidade(en))
    return sorted(esps)


def listar_especialidades_na_cidade(dataset: dict[str, Any], cidade: str) -> list[str]:
    """Retorna especialidades disponíveis em uma cidade específica."""
    cid_alvo = normalizar_cidade(cidade)
    esps: set[str] = set()
    for esp in dataset.get("especialistas", []):
        if not esp.get("aceita_novos_pacientes", True):
            continue
        cid_item = normalizar_cidade(esp.get("cidade_norm") or esp.get("cidade"))
        if cid_item == cid_alvo:
            en = normalizar_especialidade(esp.get("especialidade_norm") or esp.get("especialidade"))
            if en:
                esps.add(nome_exibicao_especialidade(en))
    return sorted(esps)


def listar_cidades_disponiveis(dataset: dict[str, Any]) -> list[str]:
    """Retorna todas as cidades cobertas pelo dataset."""
    cidades = {
        esp["cidade"]
        for esp in dataset.get("especialistas", [])
        if esp.get("aceita_novos_pacientes", True) and esp.get("cidade")
    }
    return sorted(cidades)


def listar_cidades_com_especialidade(dataset: dict[str, Any], especialidade: str) -> list[str]:
    """Retorna a lista ordenada de cidades que possuem a especialidade solicitada."""
    esp_alvo = normalizar_especialidade(especialidade)
    cidades: set[str] = set()
    for esp in dataset.get("especialistas", []):
        if not esp.get("aceita_novos_pacientes", True):
            continue
        esp_item = normalizar_especialidade(esp.get("especialidade_norm") or esp.get("especialidade"))
        if esp_item == esp_alvo and esp.get("cidade"):
            cidades.add(esp["cidade"])
    return sorted(cidades)


def listar_cidades_por_filtro_geo(
    dataset: dict[str, Any],
    uf: str | None = None,
    regiao: str | None = None,
    especialidade: str | None = None,
) -> list[str]:
    """Retorna cidades do dataset que pertencem à UF ou região informada (e opcionalmente têm a especialidade)."""
    esp_alvo = normalizar_especialidade(especialidade) if especialidade else None
    uf_alvo = (uf or "").strip().upper() or None
    reg_alvo = normalizar_texto(regiao) if regiao else None

    cidades: set[str] = set()
    for esp in dataset.get("especialistas", []):
        if not esp.get("aceita_novos_pacientes", True):
            continue
        if esp_alvo:
            esp_item = normalizar_especialidade(esp.get("especialidade_norm") or esp.get("especialidade"))
            if esp_item != esp_alvo:
                continue
        if uf_alvo and (esp.get("uf") or "").upper() != uf_alvo:
            continue
        if reg_alvo and normalizar_texto(esp.get("regiao")) != reg_alvo:
            continue
        if esp.get("cidade"):
            cidades.add(esp["cidade"])
    return sorted(cidades)
