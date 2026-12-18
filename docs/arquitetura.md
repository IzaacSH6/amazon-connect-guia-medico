# Arquitetura e fluxos do Amazon Connect

Este documento detalha como os serviços AWS se conectam no Guia Médico VidaPlena, quais fluxos existem no Amazon Connect e qual contrato de atributos liga o Lex V2, a Lambda e o painel do atendente (CCP).

## Serviços utilizados

| Serviço | Papel na arquitetura | Configuração no projeto |
| --- | --- | --- |
| Amazon Connect | Orquestração omnichannel, fila N1, expediente e CCP | 3 contact flows publicados, Communication Widget em modo `CHAT_VOICE` |
| Amazon Polly Neural | Síntese de voz em português brasileiro | Voz `Camila`, engine `Neural`, idioma `pt-BR` |
| Contact Lens | Gravação e análise em tempo real na voz | Ativado condicionalmente quando `$.Channel == VOICE` (análise de sentimento em `pt-BR`) |
| Amazon Q in Connect | Consulta de apoio sobre especialidades | `CreateWisdomSession` ligada à base em `data/knowledge-base/` e intent `AMAZON.QinConnectIntent` |
| Amazon Lex V2 | Reconhecimento de fala/texto e roteamento de turnos | Bot `GuiaMedicoBot`, locale `pt_BR`, alias `Producao`, `nluConfidenceThreshold = 0.5` |
| AWS Lambda | Lógica de diálogo, busca, guardrails e formatação por canal | Python (7 módulos sem dependências externas além de `boto3` para S3) |
| Amazon S3 | Armazenamento da base simulada | `guia-medico.json` e arquivo opcional de beneficiários, com cache em memória na Lambda |

## Os três fluxos do Amazon Connect

Os arquivos exportados (com ARNs sanitizados) estão em `connect-flows/`.

### 1. `GM-Entrada-Principal.json`

É o ponto único de entrada tanto para Chat quanto para Voz (Web Calling):

1. Habilita logs do fluxo (`UpdateFlowLoggingBehavior = Enabled`) para facilitar troubleshooting no CloudWatch.
2. Configura TTS com voz `Camila` (`Neural`) e `LanguageCode = pt-BR`.
3. Compara `$.Channel`:
   - Se for `VOICE`, executa `UpdateContactRecordingAndAnalyticsBehavior`, ativando gravação de IVR, agente e cliente, além de Contact Lens em modo `RealTime` com análise de sentimento em `pt-BR`.
   - Se for `CHAT`, pula o bloco de gravação de voz para evitar erro de `ChannelMismatch`.
4. Cria a sessão do Amazon Q in Connect (`CreateWisdomSession`) e associa o `$.Wisdom.SessionArn` ao contato. Se o assistente falhar, o fluxo segue para o atendimento sem derrubar o cliente.
5. Grava os atributos iniciais (`gm_origem = omnichannel_connect`, `gm_fluxo = GM-Entrada-Principal`, `gm_canal = $.Channel`) e reproduz o aviso de boas-vindas informando que os dados são simulados.
6. Invoca o `GuiaMedicoBot` (`InvokeGuiaMedicoBot`) enviando `gm_canal`, `gm_origem`, `gm_autenticado = false` e `gm_etapa = autenticacao_cpf`.
7. Caso o usuário acione `AMAZON.QinConnectIntent`, o fluxo volta para o bloco `ContinuarAtendimentoBot`, preservando todos os `LexSessionAttributes` acumulados até aquele turno.
8. Quando o Lex fecha a intenção (`Close`), o bloco `VerificarDestinoPosBot` avalia `$.Lex.SessionAttributes.gm_destino`:
   - `transbordo_n1`: copia os atributos de contexto do Lex para Contact Attributes (`SetContextoTransbordo`) e transfere para `GM-Transbordo-N1`.
   - `encerrar`: persiste os dados de resumo e protocolo (`SaveContextAndClose`) e encerra o contato (`DisconnectContact`).
   - `erro_tecnico`: marca `gm_motivo_transbordo = erro_tecnico` e transfere para `GM-Erro-Generico`.
   - Sem correspondência (ex.: timeout): salva o contexto (`SaveContextAndCloseTimeout`), toca a mensagem de encerramento e desconecta.

### 2. `GM-Transbordo-N1.json`

Cuida de levar o contato para a equipe humana sem perder o contexto nem deixar o usuário sem retorno:

1. Reafirma logging e voz `Camila` (`pt-BR`).
2. Salva `gm_fila_destino = Fila-N1-GuiaMedico` e define a fila de trabalho (`UpdateContactTargetQueue`).
3. Executa `CheckHoursOfOperation`:
   - Dentro do expediente: avisa que está conectando com um atendente e transfere para a fila (`TransferContactToQueue`).
   - Fora do expediente: informa que o atendimento humano está fechado, lembra que o agendamento automático funciona 24 horas e desconecta.
4. Trata explicitamente `QueueAtCapacity` ("Todos os atendentes estão ocupados no momento") e falhas genéricas de fila (`FriendlyQueueError`).

### 3. `GM-Erro-Generico.json`

Fluxo dedicado de contingência. Sempre que ocorre uma exceção inesperada no fluxo principal ou erro no bot, ele registra `gm_motivo_transbordo = erro_tecnico` e `gm_resumo = Contingencia acionada via GM-Erro-Generico`, envia uma mensagem amigável e encerra o contato sem derrubar a chamada abruptamente.

## Contrato de atributos (Lex -> Connect -> CCP)

A comunicação entre a Lambda e os fluxos do Amazon Connect acontece por meio de `sessionAttributes` no Lex que são copiados para `Contact Attributes` no Connect antes do transbordo ou encerramento:

| Atributo | Origem | Uso no Connect / CCP |
| --- | --- | --- |
| `gm_canal` | Connect (`$.Channel`) | Informa à Lambda se o canal atual é `CHAT` ou `VOICE` |
| `gm_origem` | Connect (`omnichannel_connect`) | Permite à Lambda habilitar Interactive Messages automaticamente no chat |
| `gm_destino` | Lambda (`transbordo_n1`, `encerrar`, `erro_tecnico`) | Controla o desvio em `VerificarDestinoPosBot` |
| `gm_motivo_transbordo` | Lambda / Connect | Identifica se veio por `pedido_humano`, `emergencia_medica` ou `erro_tecnico` |
| `gm_beneficiario_nome` | Lambda (`beneficiarios.py`) | Identificação do paciente na tela do agente N1 |
| `gm_beneficiario_cpf_mascarado` | Lambda (`mascarar_cpf`) | CPF mascarado (`***.***.783-05`), nunca em texto puro nos logs |
| `gm_beneficiario_cidade` / `estado` / `regiao` | Lambda (`beneficiarios.py`) | Localização cadastral do beneficiário |
| `gm_especialidade` / `gm_localidade` | Lambda (`handler.py`) | Última especialidade e cidade buscadas no diálogo |
| `gm_protocolo` | Lambda (`agendamento.py`) | Protocolo `GM-AAAAMMDD-XXXX` quando o agendamento é concluído |
| `gm_resumo` | Lambda (`handler.py`) | Resumo em uma linha do que aconteceu no autoatendimento |
| `gm_turnos_sessao` | Lambda (`handler.py`) | Contador de turnos usado na trava FinOps (`MAX_SESSION_TURNS = 40`) |

## Diferenças de comportamento entre Chat e Voz

A detecção de canal fica isolada em `detectar_canal()` (`handler.py`) e `suporta_interativo()` (`respostas.py`):

- No **Chat** (`gm_origem == "omnichannel_connect"` ou header `x-amz-lex:channels:platform` contendo `connect`), a Lambda envia `CustomPayload` com templates `QuickReply` (atalhos de especialidade, datas, horários, confirmações) e `ListPicker` (lista de até 3 médicos com bairro e próximas vagas, mais botões de trocar cidade ou especialidade).
- Na **Voz** (`inputMode == "Speech"` ou `gm_canal == "VOICE"`), `suporta_interativo()` sempre retorna `False`. Datas viram texto falado ("10 de novembro"), horários viram fala natural ("8 e meia", "10 horas") e o protocolo final é soletrado com vírgulas e repetido duas vezes para a voz Camila da Amazon Polly.
- Quando testado direto no console do Lex V2 (fora do Connect), o modo `INTERACTIVE_MESSAGES=auto` cai automaticamente para `PlainText` limpo, permitindo testar sem precisar subir o widget.
