# Guia de implantação na AWS

Este roteiro descreve a ordem prática para subir o Guia Médico VidaPlena em uma conta AWS própria usando os artefatos deste repositório.

## Pré-requisitos

- Conta AWS com acesso ao Amazon Connect, Amazon Lex V2, AWS Lambda, Amazon S3 e IAM.
- Instância ativa do Amazon Connect (os fluxos foram testados em `us-west-2`, região com suporte a Polly Neural `Camila`, Contact Lens em `pt-BR` e Amazon Q in Connect).
- Python 3.11 ou superior caso queira empacotar ou testar os módulos da Lambda localmente.

## 1. Subir os dados simulados no Amazon S3

1. Crie um bucket S3 privado na mesma região da sua instância do Amazon Connect.
2. Envie o arquivo `data/guia-medico.json` para a chave `data/guia-medico.json` (ou outro prefixo que preferir).
3. Opcionalmente, envie um JSON de beneficiários simulados se quiser adicionar mais CPFs além do cadastro padrão (`123.456.783-05`) em `lambda/beneficiarios.py`.

## 2. Criar a função AWS Lambda

1. Empacote os arquivos de `lambda/*.py` em um `.zip` (sem subpasta extra na raiz do zip, para que `handler.lambda_handler` seja o handler direto).
2. Crie uma função Lambda com runtime Python 3.11+ e handler `handler.lambda_handler`.
3. Na role IAM da Lambda, conceda permissão `s3:GetObject` no bucket criado na etapa 1 (além da política básica de logs no CloudWatch).
4. Configure as variáveis de ambiente:

| Variável | Exemplo | Descrição |
| --- | --- | --- |
| `DATA_BUCKET` | `meu-bucket-guia-medico` | Nome do bucket S3 com o JSON de especialistas |
| `DATA_KEY` | `data/guia-medico.json` | Chave do dataset de especialistas no S3 |
| `BENEFICIARIOS_KEY` | `data/beneficiarios.json` | Opcional: chave com cadastros simulados extras |
| `INTERACTIVE_MESSAGES` | `auto` | `auto` (padrão), `always` ou `off` |
| `MAX_SESSION_TURNS` | `40` | Limite de turnos por sessão (proteção FinOps) |
| `LOG_LEVEL` | `INFO` | Nível de log estruturado no CloudWatch |

## 3. Importar o bot no Amazon Lex V2

1. Compacte o conteúdo da pasta `lex_bot/` (mantendo `Manifest.json` e a pasta `GuiaMedicoBot/` na raiz do `.zip`).
2. No console do Amazon Lex V2, importe o bot a partir desse `.zip`.
3. Faça o build do locale `pt_BR`, crie uma versão e aponte o alias `Producao` para essa versão.
4. No alias `Producao`, associe a função Lambda criada na etapa 2 como code hook do idioma `pt_BR` (permitindo `DialogCodeHook` e `FulfillmentCodeHook`).
5. No console do Amazon Connect (em *Flows -> Amazon Lex*), autorize o bot `GuiaMedicoBot` (alias `Producao`) na sua instância.

## 4. Configurar fila, expediente e Amazon Q in Connect

1. No Amazon Connect, crie uma fila chamada `Fila-N1-GuiaMedico` vinculada a um horário de expediente (*Hours of operation*) e a um perfil de roteamento com seu usuário de teste.
2. Caso queira usar a base de apoio do Amazon Q in Connect, crie um assistente/domínio na instância, associe à instância do Connect e envie os arquivos de `data/knowledge-base/` (`cardiologia.txt`, `clinica-geral.txt`, `pediatria.txt`).

## 5. Importar os 3 Contact Flows

Os arquivos em `connect-flows/` possuem placeholders no lugar de ARNs reais. A ordem recomendada de importação evita referências quebradas:

1. Importe e publique `connect-flows/GM-Erro-Generico.json` (não depende de outros fluxos).
2. Importe `connect-flows/GM-Transbordo-N1.json`, selecione a fila `Fila-N1-GuiaMedico` no bloco `SetWorkingQueueN1` e publique.
3. Importe `connect-flows/GM-Entrada-Principal.json`, atualize os apontamentos dos blocos abaixo pelo editor visual do Connect (ou substituindo os placeholders no JSON antes de importar) e publique:
   - `Amazon Q in Connect`: selecione seu assistente do Q in Connect (ou ligue a saída diretamente em `SetInitialChannelAttributes` se não for usar Q in Connect).
   - `InvokeGuiaMedicoBot` e `ContinuarAtendimentoBot`: selecione `GuiaMedicoBot` / alias `Producao`.
   - `TransferToTransbordoFlow`: aponte para `GM-Transbordo-N1`.
   - `TransferToGenericError`: aponte para `GM-Erro-Generico`.

## 6. Configurar o Communication Widget (`web/index.html`)

1. No Amazon Connect, acesse *Channels -> Communication widgets* e crie um widget com **Chat** e **Web Calling** habilitados, apontando para o fluxo `GM-Entrada-Principal`.
2. Libere o domínio local/hospedado nas configurações de segurança do widget.
3. Em `web/index.html`, substitua os placeholders `<SUA_INSTANCIA>`, `<CONNECT_WIDGET_ID>` e `<CONNECT_SNIPPET_ID>` pelos valores gerados no snippet oficial do seu widget.
4. Sirva o `index.html` em um servidor HTTP local (por exemplo, `python -m http.server 8080` dentro de `web/`) e teste tanto o chat interativo quanto a chamada de voz no navegador.

## Testes rápidos para validar tudo após o deploy

- Informe o CPF padrão `123.456.783-05` para autenticar o cadastro simulado (Izaac, São Paulo/SP).
- Digite `"tô com dor no coração"` e verifique se o fluxo direciona para Cardiologia em São Paulo.
- Na sequência, digite `"quero atendimento em Salvador"` e confirme que a lista muda para cardiologistas de Salvador sem reiniciar a conversa.
- Ao chegar na escolha de horário de um médico com vaga às `08:30`, digite `"8"` e confira a pergunta de confirmação.
- Abra uma nova sessão e, antes de informar o CPF, digite `"estou infartando"` para validar a orientação do SAMU 192 e o acionamento imediato do transbordo N1.
