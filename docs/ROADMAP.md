# Roadmap Master — ReproMend

Este documento separa a **Fase Inicial (MVP completo em Python)** — já concluída em código na v0.2.0 — das **6 Etapas Posteriores** que levam o projeto da validação em ERP piloto até uma plataforma open-source completa de código auto-gerenciável.

## O que é a v1.0.0

A v1.0.0 é a primeira versão estável **para aplicações Python ASGI com testes em `pytest`**. Ela reúne a Fase Inicial, o modo proativo da Etapa 1 (sem *mutation testing*) e a parte da Etapa 6 necessária para uso contínuo: limite mensal de tokens com bloqueio, validação de segurança do patch, histórico por incidente, retenção e `repromend doctor`.

O plano original punha a 1.0 depois de todas as etapas. As demais entram em versões 1.x, sem quebrar o que já funciona: outras linguagens, adaptadores de observabilidade, fila externa, memória semântica, *mutation testing*, limite de custo por incidente, métricas Prometheus e publicação no PyPI.

---

## Fase Inicial — Concluída (v0.1 -> v0.2.0)

| Entrega | Status | Arquivos principais |
| :--- | :--- | :--- |
| Contratos Pydantic v2 (`agent-scope.yaml` e eventos) | Concluído | `src/repromend/schemas/config.py`, `events.py` |
| SDK Middleware ASGI + Sanitização PII + Fingerprint | Concluído | `src/repromend/sdk/middleware.py`, `sanitizer.py` |
| Ingestão FastAPI + Cooldown SQLite + EventStore | Concluído | `src/repromend/daemon/api.py`, `cooldown.py`, `storage.py` |
| Roteamento de Escopo e Extração AST | Concluído | `src/repromend/daemon/scope/ast_mapper.py` |
| Sandbox Docker + Rede Interna + Postgres `tmpfs` | Concluído | `src/repromend/daemon/sandbox/runner.py` |
| Loop Red/Green com LiteLLM, Guardrails e Memória | Concluído | `src/repromend/daemon/orchestrator/loop.py` |
| Abertura Automática de PR (`PyGithub`) + Modo Draft | Concluído | `src/repromend/daemon/vcs/github_pr.py` |
| CLI operacional (`init`, `validate-config`, `serve`, `smoke`, `replay`) | Concluído | `src/repromend/daemon/cli.py` |
| Higiene Open-Source (`LICENSE`, `CONTRIBUTING`, `SECURITY`) e Testes | Concluído | `tests/`, raiz do repositório |

### Próximo marco prático antes da Etapa 1
Executar os 5 cases descritos em [ERP_BENCHMARK_CASES.md](ERP_BENCHMARK_CASES.md) contra o seu ERP real, ajustar prompts com base nos resultados reais de `repromend replay` e abrir o repositório para o público.

---

## Etapas Posteriores (Roadmaps Individuais)

Cada etapa abaixo possui um documento técnico dedicado com objetivo, escopo, arquitetura, entregas granulares, riscos e critérios de pronto (*Definition of Done*):

| Etapa | Versão Alvo | Foco | Roadmap Individual |
| :--- | :--- | :--- | :--- |
| **Etapa 1** | `v0.3.0` | **Modo Proativo em PRs** (Prevenção, Edge Cases e Mutation Testing) | [01_PROACTIVE_PR_MODE.md](roadmaps/01_PROACTIVE_PR_MODE.md) |
| **Etapa 2** | 1.x | **Suporte Multi-Linguagem com Tree-sitter** (TS/Node, Go e Runners Plugáveis) | [02_MULTILANG_TREESITTER.md](roadmaps/02_MULTILANG_TREESITTER.md) |
| **Etapa 3** | 1.x | **Adaptadores Nativos de Observabilidade** (OTel, Sentry, Loki, Logs JSON) | [03_OBSERVABILITY_ADAPTERS.md](roadmaps/03_OBSERVABILITY_ADAPTERS.md) |
| **Etapa 4** | 1.x | **Escala de Fila, Banco e Sandbox** (Redis/ARQ, Postgres `TEMPLATE`, Firecracker/E2B) | [04_SANDBOX_AND_QUEUE_SCALE.md](roadmaps/04_SANDBOX_AND_QUEUE_SCALE.md) |
| **Etapa 5** | 1.x | **Memória Semântica e Coordenação Multi-Agente** (Vetores + Contratos Cruzados) | [05_SEMANTIC_MEMORY_MULTIAGENT.md](roadmaps/05_SEMANTIC_MEMORY_MULTIAGENT.md) |
| **Etapa 6** | `v1.0.0` (parcial) e 1.x | **Governança, Orçamento, Métricas e Hardening Enterprise** | [06_GOVERNANCE_SECURITY_METRICS.md](roadmaps/06_GOVERNANCE_SECURITY_METRICS.md) |
