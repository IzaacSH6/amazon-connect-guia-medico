# Amazon Lex V2, módulos da Lambda e guardrails

Este documento cobre a modelagem do bot `GuiaMedicoBot` no Amazon Lex V2 e a divisão de responsabilidades entre os 7 módulos Python em `lambda/`.

## Modelagem no Amazon Lex V2 (`lex_bot/`)

O bot foi exportado em `lex_bot/GuiaMedicoBot` no locale `pt_BR`, configurado com:

- Voz: `Camila` (`engine: neural`), com foco em clareza de leitura para público idoso na ligação.
- `nluConfidenceThreshold`: `0.5`.
- Slot types customizados: `Cidade` e `Especialidade`.

| Intent | Função | Slots configurados |
| --- | --- | --- |
| `AutenticarCPF` | Captura CPF no início da conversa | `cpf` |
| `ConsultarEspecialidade` | Busca especialistas por especialidade | `especialidade` |
| `BuscarPorLocalidade` | Filtra rede por cidade ou região | `cidade`, `especialidade` |
| `AgendarConsulta` | Conduz marcação de médico, data e horário | `especialidade`, `cidade`, `profissional_id`, `data`, `horario` |
| `AtendenteHumano` | Pedido explícito de transbordo para N1 | nenhum |
| `EncerrarAtendimento` | Encerramento limpo sem transferir para fila | nenhum |
| `FallbackIntent` | Captura frases livres, sintomas e confirmações curtas | nenhum |

Além dessas 7 intents, o fluxo do Connect reconhece `AMAZON.QinConnectIntent` para consultas na base de conhecimento de especialidades (`data/knowledge-base/`).

## Por que o diálogo usa `ElicitIntent` em vez de `ElicitSlot`

Uma decisão central em `lambda/handler.py` é que a função `_responder_com_opcoes` retorna sempre `dialogAction.type = "ElicitIntent"`, salvo quando vai encerrar ou transbordar (`Close`).

Em bots tradicionais no Lex V2, entrar em `ElicitSlot` para um slot `AMAZON.Date` ou `AMAZON.Time` cria atrito real: se o paciente já escolheu o médico mas muda de ideia ("na verdade quero em Salvador" ou "quero falar com um atendente"), o Lex insiste em preencher o slot pendente ou cai em erro de validação. Mantendo o estado da etapa em `sessionAttributes` (`gm_etapa`: `autenticacao_cpf`, `aguardando_pedido`, `especialidade`, `cidade`, `medico`, `data`, `horario`, `confirmacao_final`, `pos_agendamento`) e usando `ElicitIntent`, a Lambda consegue interpretar cada turno livremente:

- Se a pessoa confirmar ou escolher uma opção, o fluxo avança.
- Se ela digitar outra cidade, outro sintoma ou pedir atendente no meio do agendamento, o contexto atualiza no mesmo turno sem reiniciar a sessão.

## Divisão dos módulos em `lambda/`

### `handler.py`
Orquestrador principal (`lambda_handler`). Executa na seguinte ordem fixa a cada turno:

1. Detecta canal (`VOICE` vs `CHAT`) e suporte a Interactive Messages.
2. Emite log estruturado em JSON com mascaramento de CPF via regex antes de gravar no CloudWatch.
3. Incrementa `gm_turnos_sessao` e encerra se passar de `MAX_SESSION_TURNS` (padrão `40`) para evitar loops infinitos e custo desnecessário (FinOps).
4. Carrega o dataset do S3 (com cache em `_DATASET_CACHE` e fallback local para `guia-medico.json`).
5. Roda os guardrails prioritários (emergência médica e prompt injection).
6. Checa pedidos explícitos de encerramento (`quer_encerrar`) ou transbordo humano (`quer_atendente`, respeitando negações como "não quero atendente" via `_REGEX_NEGACAO_ATENDENTE`).
7. Roda o guardrail de prescrição/automedicação.
8. Passa pela porta de autenticação por CPF (`conduzir_autenticacao_cpf`). Se o usuário já mandou o pedido junto com o CPF (ou antes dele), guarda em `gm_pedido_pendente` e já responde a busca no mesmo turno assim que o CPF é validado.
9. Conduz o fluxo de busca, escolha de profissional, data, horário, confirmação final e emissão de protocolo.

### `guardrails.py`
Reúne 5 proteções independentes aplicadas antes ou durante o fluxo:

1. `verificar_emergencia` detecta termos críticos (infarto, dor ou aperto no peito, AVC, falta de ar, desmaio, convulsão, hemorragia, intoxicação grave). Roda até antes da autenticação de CPF, devolve orientação para ligar para o SAMU (192) ou Bombeiros (193) adaptada para chat ou voz e força transbordo N1 (`emergencia_medica`).
2. `verificar_medicacao` bloqueia pedidos de receita, dosagem ou indicação de remédios e redireciona para agendamento de consulta.
3. `verificar_injecao` barra tentativas de sobrescrever instruções ou extrair dados e CPFs de outros pacientes.
4. `detectar_especialidade_fora_rede` e `detectar_cidade_fora_rede` comparam especialidades e cidades conhecidas dinamicamente contra o dataset carregado para responder com clareza quando não há cobertura local.
5. `validar_slot_contra_texto` descarta valores de slot que o Lex tenha inferido sem ocorrência ou sinônimo correspondente no texto real do usuário.

### `busca.py`
Escrito com funções puras (sem chamadas AWS) para facilitar testes locais:

- `MAPA_SEMANTICO_ESPECIALIDADE`: mapeia mais de 130 termos diretos, expressões populares ("médico de osso", "oculista", "médico da mulher") e sintomas ("dor no músculo", "palpitação", "visão embaçada", "febre") para as 7 especialidades da base.
- `MAPA_GEOGRAFIA_CIDADE`, `SINONIMOS_CIDADE`, `SINONIMOS_ESTADO` e `SINONIMOS_REGIAO`: resolve cidades, apelidos ("sampa", "ssa"), bairros cadastrados ("Paulista", "Moema", "Pituba", "Ondina"), UFs, regiões e referências relativas ("minha cidade", "perto de mim").
- `normalizar_dataset`: aceita tanto o schema JSON usado no S3 (`disponibilidade` em lista estruturada) quanto disponibilidade em string descritiva.
- `buscar_especialistas`: filtra quem aceita novos pacientes, ordena pela próxima vaga disponível (`_proxima_data_hora`) e limita o retorno a 3 opções por turno para não sobrecarregar a leitura no chat ou na voz.

### `beneficiarios.py`
Autenticação simulada por CPF com suporte aos dois canais:

- `extrair_cpf_texto`: extrai 11 dígitos em formatos com pontuação, espaços ou ditados por extenso na ligação (incluindo `"meia"` mapeado para `"6"`). Também separa o restante da frase caso o cliente diga o CPF e a especialidade na mesma mensagem.
- `mascarar_cpf`: retorna `***.***.783-05` para exposição segura em logs e atributos de transbordo (LGPD).
- `carregar_beneficiarios`: usa `BENEFICIARIOS_PADRAO` em memória e mescla registros adicionais de um JSON no S3 se `BENEFICIARIOS_KEY` estiver configurado.

### `interpretacao.py`
Traduz respostas livres de chat e voz para escolhas concretas da agenda:

- Seleção de médico por sobrenome, nome parcial, ordinal ("o primeiro", "opção 2") ou preferência ("mais próximo", "qualquer um").
- Datas em formato brasileiro (`10/11`, `10/11/2026`, `10 de novembro`), dia da semana ("terça", "quinta") e correção de inversão dia/mês eventualmente vinda de `AMAZON.Date`.
- Horários exatos e aproximados (`resolver_horario_com_sugestao`): reconhece `"08:30"`, `"8h30"`, `"oito e meia"`, `"de manhã"`, `"à tarde"`, converte `"2 e meia"` para `"14:30"` e, quando o usuário digita apenas `"8"` em um dia que só tem `"08:30"`, retorna `status = "sugerido"` para o bot pedir confirmação antes de agendar.
- `_desembrulhar_interativo`: extrai o título escolhido quando o canal entrega um JSON de `interactive.response`.

### `agendamento.py` e `respostas.py`
- `agendamento.py` valida profissional, data e horário contra o dataset e gera protocolo determinístico `GM-AAAAMMDD-XXXX` usando `hashlib.sha256` sobre `profissional_id|data|horario`, sem usar CPF ou nome no hash.
- `respostas.py` monta payloads válidos de `QuickReply` e `ListPicker` (garantindo mínimo de 2 e máximo de 10 itens, truncamento nos limites do Connect e títulos únicos) para o Chat, e texto natural pausado para a voz Camila na Polly.
