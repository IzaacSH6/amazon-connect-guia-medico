# Guia Médico VidaPlena (Amazon Connect Omnichannel)

Atendimento omnichannel (Chat e Voz) de um guia médico fictício construído sobre a stack de contact center da AWS: Amazon Connect, Amazon Lex V2, AWS Lambda (Python), Amazon Polly Neural, Contact Lens, Amazon Q in Connect e Amazon S3.

Todos os dados de beneficiários, médicos, CRMs, endereços e agendas presentes neste repositório são 100% simulados para fins de estudo e portfólio.

## O problema que este projeto resolve

Em muitos fluxos de contact center, chat e telefone acabam virando dois projetos separados: o cliente cai em menus numéricos engessados na URA, não consegue mudar de ideia no meio do caminho e, quando precisa falar com um humano, tem que repetir CPF, cidade e motivo do contato do zero.

Montei este projeto para resolver esse cenário com uma entrada única no Amazon Connect. O mesmo fluxo atende o Chat Interativo e a ligação por navegador (Web Calling), mantém a conversa aberta para linguagem natural (incluindo sintomas e trocas de contexto) e só transfere para a fila humana quando o usuário pede, após falhas repetidas de autenticação ou em caso de emergência médica, sempre levando o histórico e os atributos do contato para o painel do atendente (CCP).

## Visão geral da arquitetura

![Arquitetura do Guia Médico VidaPlena na AWS](docs/arquitetura-guia-medico.png)

```mermaid
flowchart LR
    subgraph Entrada["01. Canais de entrada"]
        W["Portal Web (index.html)<br/>Connect Communication Widget<br/>Chat Interativo + Web Calling"]
    end

    subgraph Core["02. Orquestração, NLU e regras serverless (AWS)"]
        C["Amazon Connect<br/>GM-Entrada-Principal<br/>Polly Neural (Camila pt-BR)<br/>Contact Lens (Voz) + Amazon Q"]
        L["Amazon Lex V2<br/>GuiaMedicoBot (pt-BR)<br/>7 intents + ElicitIntent"]
        F["AWS Lambda (Python)<br/>handler.py + guardrails + busca<br/>+ interpretação + respostas"]
        S3["Amazon S3<br/>guia-medico.json<br/>beneficiários (cache em memória)"]
    end

    subgraph Saida["03. Resolução e transbordo"]
        OK["Autoatendimento 24/7<br/>Protocolo GM-AAAAMMDD-XXXX"]
        N1["Transbordo N1<br/>GM-Transbordo-N1<br/>CheckHoursOfOperation + Fila-N1-GuiaMedico"]
        ERR["Contingência Técnica<br/>GM-Erro-Generico"]
    end

    W -->|"CHAT_VOICE"| C
    C <-->|"Sessão, texto/voz e intents"| L
    L <-->|"Dialog/Fulfillment Hook"| F
    F <-->|"Cache em memória"| S3
    C -->|"gm_destino = encerrar"| OK
    C -->|"gm_destino = transbordo_n1"| N1
    C -->|"gm_destino = erro_tecnico"| ERR
```

## Como o atendimento funciona na prática

1. O beneficiário abre o widget web e escolhe conversar por chat ou iniciar uma ligação pelo navegador.
2. O fluxo `GM-Entrada-Principal` configura a voz neural Camila (`pt-BR`), habilita logs, ativa gravação e análise de sentimento em tempo real do Contact Lens (somente quando o canal é `VOICE`) e inicia uma sessão do Amazon Q in Connect.
3. Antes mesmo de pedir o CPF, a Lambda roda o guardrail de emergência médica. Se a pessoa relatar algo como infarto, falta de ar ou dor forte no peito, o bot orienta ligar imediatamente para o SAMU (192) e já encaminha para transbordo N1.
4. No fluxo normal, o usuário informa o CPF (digitado com ou sem pontuação, ou falado por extenso na ligação, inclusive usando "meia" para o dígito 6). A Lambda carrega o perfil (nome, cidade, UF e região) e mascara o CPF nos logs (`***.***.783-05`).
5. Com o cadastro localizado, o paciente pode clicar nos botões interativos do chat (`QuickReply` e `ListPicker`) ou simplesmente escrever e falar naturalmente:
   - Sintomas e termos populares são mapeados para a especialidade certa (por exemplo, "tô com dor no coração" leva para Cardiologia; "dor no músculo" ou "médico de osso" leva para Ortopedia; "vista embaçada" leva para Oftalmologia).
   - O usuário pode trocar cidade, médico ou especialidade a qualquer momento sem reiniciar o atendimento (por exemplo, sair de São Paulo para Salvador mantendo a busca em Cardiologia).
   - Horários abreviados recebem confirmação natural (digitar "8" quando existe vaga às 08:30 faz o bot perguntar se a pessoa quer 08:30 mesmo).
6. Ao confirmar a consulta, a Lambda valida profissional, data e horário contra o dataset e gera um protocolo determinístico (`GM-AAAAMMDD-XXXX`, via SHA-256 sem dados pessoais). Na ligação, o protocolo é lido de forma pausada e repetido para facilitar a anotação.
7. Se o paciente pedir um atendente humano, o Connect salva os atributos de contexto (`gm_beneficiario_nome`, `gm_beneficiario_cidade`, `gm_especialidade`, `gm_localidade`, `gm_resumo`, `gm_motivo_transbordo`) e transfere para `GM-Transbordo-N1`, que checa o horário de expediente (`CheckHoursOfOperation`), trata fila cheia (`QueueAtCapacity`) e entrega o contato no CCP com o histórico completo.

## Decisões técnicas que valem destaque

### Canal único sem duplicar fluxo
Em vez de manter um contact flow para chat e outro para telefone, `GM-Entrada-Principal` lê `$.Channel`, ativa o bloco do Contact Lens apenas em `VOICE` e repassa `gm_canal` para a Lambda. O módulo `respostas.py` decide automaticamente entre enviar `CustomPayload` (`QuickReply` e `ListPicker`, respeitando o limite de 2 a 10 itens do Connect Chat) ou `PlainText` formatado para leitura na Polly.

### `ElicitIntent` em todos os turnos
Quem trabalha com Lex V2 sabe como `ElicitSlot` trava a conversa quando o usuário muda de assunto no meio de um agendamento, principalmente em slots como `AMAZON.Date` e `AMAZON.Time`. Usar `ElicitIntent` com estado controlado via `sessionAttributes` (`gm_etapa`, `gm_especialidade`, `gm_cidade`, `gm_profissional_id`) deixou o diálogo livre para trocas de contexto a qualquer momento.

### Anti-alucinação de slots e guardrails determinísticos
Com `nluConfidenceThreshold = 0.5` para português falado, o Lex pode resolver um slot sem respaldo na fala real. A função `validar_slot_contra_texto` em `guardrails.py` confere o slot inferido contra o texto do turno antes de aplicar o filtro. Além disso, a Lambda bloqueia pedidos de prescrição de medicamentos, barra tentativas de prompt injection e aplica um limite de 40 turnos por sessão (`MAX_SESSION_TURNS`) como trava de FinOps contra loops.

### Cache em memória na Lambda
Como a base simulada de especialistas (`guia-medico.json`, com 30 médicos em 7 especialidades e 6 cidades) muda pouco, o carregamento do S3 fica em cache no escopo global da execução (`_DATASET_CACHE` e `_BENEFICIARIOS_CACHE`), evitando leituras repetidas a cada turno da conversa.

## Estrutura do repositório

```text
.
├── README.md
├── docs/
│   ├── arquitetura.md          # Fluxos Connect, contrato de atributos e decisões de arquitetura
│   ├── lex-e-lambda.md         # Intents do Lex V2, módulos Python, NLU semântico e guardrails
│   └── implantacao.md          # Passo a passo para reproduzir na sua conta AWS
├── connect-flows/
│   ├── GM-Entrada-Principal.json
│   ├── GM-Transbordo-N1.json
│   └── GM-Erro-Generico.json
├── lambda/
│   ├── handler.py              # Entrada do Lex V2 e orquestração do diálogo
│   ├── guardrails.py           # Emergência, medicação, prompt injection e anti-alucinação
│   ├── busca.py                # Mapa semântico de sintomas, geografia e normalização de dataset
│   ├── beneficiarios.py        # Extração de CPF (texto e voz) e mascaramento LGPD
│   ├── interpretacao.py        # Interpretação natural de médico, data, horário e confirmação
│   ├── agendamento.py          # Validação de agenda e geração de protocolo SHA-256
│   └── respostas.py            # Camada omnichannel (QuickReply, ListPicker e texto para Polly)
├── lex_bot/                    # Exportação do GuiaMedicoBot (pt_BR) para importação no Lex V2
├── data/
│   ├── guia-medico.json        # 30 especialistas fictícios em SP e BA
│   └── knowledge-base/         # Documentos usados pelo Amazon Q in Connect
└── web/
    └── index.html              # Página mínima com Connect Communication Widget (CHAT_VOICE)
```

## Documentação detalhada

- [Arquitetura e fluxos do Amazon Connect](docs/arquitetura.md)
- [Amazon Lex V2, módulos da Lambda e guardrails](docs/lex-e-lambda.md)
- [Guia de implantação na AWS](docs/implantacao.md)

## Limitações conhecidas e próximos passos

Este é um projeto de portfólio/estudo e algumas simplificações foram feitas de propósito:

- O agendamento gera protocolo determinístico mas não persiste reservas em banco transacional; em produção, `agendamento.py` integraria com um DynamoDB ou API de agenda médica para bloquear o horário reservado.
- Os guardrails clínicos operam por regras determinísticas (regex e listas controladas), o que garante baixa latência e previsibilidade, mas não substitui triagem médica nem cobre todas as variações linguísticas possíveis.
- Os arquivos em `connect-flows/` e `web/index.html` foram sanitizados com placeholders (`<AWS_ACCOUNT_ID>`, `<CONNECT_INSTANCE_ID>`, `<CONNECT_SNIPPET_ID>`) para não expor recursos de conta real.
