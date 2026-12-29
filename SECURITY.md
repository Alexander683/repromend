# Política de Segurança

O **ReproMend** interage com stack traces de runtime, código-fonte e automação de Pull Requests. Por isso, segurança é requisito de primeira classe.

## Controles ativos

- **Acesso ao daemon:** com `REPROMEND_TOKEN` (mínimo 16 caracteres), `POST /events` e a API do painel exigem `Authorization: Bearer <token>`, comparado em tempo constante. Sem token, o daemon só atende a própria máquina e `repromend serve` recusa escutar fora de `127.0.0.1`. O exemplo de Docker Compose publica a porta só em `127.0.0.1` e exige o token.
  - Sem token, além do cliente ser da própria máquina, o cabeçalho `Host` também precisa ser (`127.0.0.1`, `localhost` ou `[::1]`), o que barra *DNS rebinding* a partir do navegador.
  - Atrás de um proxy reverso na mesma máquina, todo acesso chega como local: nesse caso, defina `REPROMEND_TOKEN`.
  - O token viaja em texto puro no HTTP: fora da máquina, use uma rede interna (como a do Compose) ou HTTPS no proxy.
- **Sanitização na borda (SDK):** `repromend.sdk.sanitizer` redige recursivamente chaves sensíveis (`password`, `token`, `authorization`, `cpf`, `cnpj`, `api_key`, etc.) antes do payload sair da aplicação alvo.
- **Repositório alvo intocado:** o daemon não escreve no repositório da aplicação; toda modificação ocorre em um clone temporário descartável, que não compartilha arquivos do Git com o original (`--no-hardlinks`). No exemplo de Docker Compose, o repositório é montado como `:ro`. A pasta de estado (`REPROMEND_STATE_DIR`) é a única em que o daemon grava; deixe-a fora do repositório ou no `.gitignore`.
- **Isolamento de rede da sandbox:** Containers de validação sobem em rede Docker efêmera `internal=True` (sem saída para a internet), com `cap_drop=["ALL"]`, `no-new-privileges`, `pids_limit` e limites de CPU/RAM.
  - Nada roda como root: a aplicação usa o usuário do host (no Linux), e o Postgres, o usuário `postgres` da imagem.
  - De cada comando fica só o último 1 MB de cada saída. O espaço em disco do clone não tem limite: rode o daemon numa máquina em que encher o disco não derrube outro serviço.
  - O daemon controla o Docker, e quem controla o Docker tem, na prática, poder de administrador na máquina. No Compose, montar `/var/run/docker.sock` dá esse poder ao container do daemon: proteja o token como uma senha de administrador.
- **Tamanho das requisições:** corpo limitado a 1 MB (5 MB nos webhooks), conferido antes do token.
- **Dados de fora no prompt:** o evento e a saída da sandbox vão ao modelo marcados como dado externo, com um nonce por ciclo. Cabeçalhos ficam de fora, e o corpo vai cortado. Texto com cara de instrução gera aviso no PR. Título e corpo do PR não renderizam link, imagem, HTML nem menção vindos do erro ou do modelo.
- **Alertas:** e-mail, CPF, CNPJ, cartão, telefone e IP são mascarados antes do webhook (`REPROMEND_ALERT_DETAIL`: `masked`, `minimal` ou `full`).
- **Webhooks recebidos:** cada rota só existe com o segredo dela configurado, e toda entrega tem a assinatura HMAC-SHA256 conferida em tempo constante. O painel lista as últimas entregas válidas; as recusadas viram só um contador.
- **Notificações no computador:** o texto do erro chega ao sistema por variável de ambiente ou argumento separado, nunca dentro de um script, e segue o mesmo mascaramento dos alertas. Quem vê a tela vê o aviso: use `REPROMEND_DESKTOP_NOTIFICATIONS=off` numa máquina compartilhada.
- **Início automático:** só a CLI liga ou desliga, para o usuário atual e sem administrador. O daemon aberto assim escuta só em `127.0.0.1`, e `~/.repromend/autostart.json` guarda caminhos e porta, nenhuma chave.
- **Guardrails de escrita:** O orquestrador rejeita modificações fora de `owner_paths`, caminhos com *path traversal* (`..`) ou acima de `max_files_modified`.
- **Mudanças perigosas:** o patch e o teste de reprodução são analisados (AST) antes de rodar e de ir para o PR. É recusado o que acrescente `eval`, `exec`, `subprocess`, `os.system` e afins, teste pulado, checagem silenciada ou exceção engolida, ou que remova decorador ou dependência `Depends`/`Security`. O que já estava no arquivo não conta. A análise é estática e pode ser contornada por código ofuscado: a sandbox isola a execução, e uma pessoa aprova o PR.
- **Retenção:** `REPROMEND_RETENTION_DAYS` e `repromend prune` apagam incidentes antigos, com o evento, as conversas com o modelo e os rascunhos.
- **Leitura restrita ao repositório:** o `culprit_file` do evento só escolhe agente e só é lido se for um caminho relativo sem `..` que, resolvido, fica dentro do repositório. Antes, `app/x/../../../segredo` casava com `app/x/**` e o arquivo do host ia ao prompt.
- **Configurações do painel:** chaves salvas em Conexões ficam em `settings.json`, na pasta de estado do daemon (permissão 0600 no Linux/macOS), e a API devolve só os 4 últimos caracteres. Salvar e testar conexões exige, além do acesso normal, o cabeçalho `X-ReproMend-Panel`: sem token, o daemon confia na própria máquina, e um site aberto no navegador poderia mandar um POST simples para 127.0.0.1. O cabeçalho próprio obriga o navegador a pedir permissão (CORS), que o daemon não concede. Mensagens de erro dos testes de conexão saem sem as chaves configuradas.
- **Human-in-the-Loop:** `auto_merge` é `false` por padrão; toda correção passa por revisão humana em Pull Request.

## Reportando vulnerabilidades

Não abra Issues públicas para falhas de segurança (como *prompt injection* na sandbox, vazamento de PII ou escape de escopo). Reporte em particular pela aba **Security** do repositório, em [*Report a vulnerability*](https://github.com/Boarreto/repromend/security/advisories/new). Se o formulário não aparecer, abra uma Issue pedindo um contato privado, sem nenhum detalhe da falha.
