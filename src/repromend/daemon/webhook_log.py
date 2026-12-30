# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Vitor Alberto Boarreto
# Provided "AS IS", without warranty of any kind. See LICENSE.

"""Últimas entregas dos webhooks do GitHub e do Sentry, para o painel mostrar.

Antes, um webhook com o segredo errado ou uma auditoria que falhava só apareciam no log do
daemon: quem configurava não sabia se algo chegou. Aqui ficam as últimas entregas com
assinatura válida e o desfecho de cada uma. As recusadas viram só um contador: qualquer um
que alcance a porta pode mandar uma, e elas empurrariam as entregas de verdade para fora.
"""

import json
import logging
import os
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger("repromend.daemon")

WebhookSource = Literal["github", "sentry"]
SOURCES: tuple[WebhookSource, ...] = ("github", "sentry")
MAX_DELIVERIES = 20
MAX_DETAIL_CHARS = 300
_INTERNAL_FIELDS = frozenset({"audit", "resumed"})


def _now() -> str:
    return datetime.now(UTC).isoformat()


class WebhookLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._deliveries = self._read()
        self._rejected: dict[str, dict[str, Any]] = {}

    def _read(self) -> list[dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(raw, list):
            return []
        return [item for item in raw if isinstance(item, dict) and item.get("source") in SOURCES]

    def _save(self) -> None:
        # O registro é um apoio: sem espaço ou permissão, a entrega segue normalmente.
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._deliveries, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("Não deu para gravar as entregas de webhook: %s", type(exc).__name__)

    def record(
        self,
        source: WebhookSource,
        event: str,
        result: str,
        detail: str = "",
        *,
        event_id: str | None = None,
        audit: dict[str, Any] | None = None,
    ) -> str:
        """Guarda uma entrega com assinatura válida e devolve o id para `update`."""
        delivery: dict[str, Any] = {
            "id": uuid.uuid4().hex,
            "at": _now(),
            "source": source,
            "event": event[:60],
            "result": result,
            "detail": detail[:MAX_DETAIL_CHARS],
        }
        if event_id:
            delivery["event_id"] = event_id[:80]
        if audit is not None:
            delivery["audit"] = dict(audit)
        with self._lock:
            mine = [item for item in self._deliveries if item["source"] == source]
            others = [item for item in self._deliveries if item["source"] != source]
            self._deliveries = others + mine[-(MAX_DELIVERIES - 1) :] + [delivery]
            self._save()
        return str(delivery["id"])

    def update(self, delivery_id: str, result: str, detail: str = "") -> None:
        with self._lock:
            for item in self._deliveries:
                if item.get("id") == delivery_id:
                    item.update(result=result, detail=detail[:MAX_DETAIL_CHARS])
                    self._save()
                    return

    def mark_interrupted(self) -> int:
        """Ao iniciar: nenhuma entrega que ficou em andamento num daemon anterior ainda roda."""
        changed = 0
        with self._lock:
            for item in self._deliveries:
                if item.get("result") == "queued":
                    # Na 1.1.0, a entrega do Sentry que virava incidente ficava "queued".
                    item["result"] = "incident" if item["source"] == "sentry" else "interrupted"
                    changed += 1
            if changed:
                self._save()
        return changed

    def claim_resumable_audits(self) -> list[tuple[str, dict[str, Any]]]:
        """Seleciona auditorias de PR interrompidas que ainda podem ser tentadas uma vez.

        Pula auditorias substituídas por uma entrega mais recente do mesmo PR e nunca tenta
        de novo uma auditoria que já foi retomada antes.
        """
        claimed: list[tuple[str, dict[str, Any]]] = []
        changed = False
        with self._lock:
            latest_index: dict[tuple[str, int], int] = {}
            for idx, item in enumerate(self._deliveries):
                key = _audit_pr_key(item)
                if key is not None:
                    latest_index[key] = idx
            for idx, item in enumerate(self._deliveries):
                if item.get("source") != "github" or item.get("result") != "interrupted":
                    continue
                audit = _valid_audit(item.get("audit"))
                key = _audit_pr_key(item)
                if audit is None or key is None:
                    continue
                if latest_index.get(key, idx) > idx:
                    item["result"] = "ignored"
                    item["detail"] = f"PR #{audit['pr_number']}: substituído por commit mais novo."
                    changed = True
                    continue
                if item.get("resumed"):
                    continue
                item["result"] = "queued"
                item["resumed"] = True
                changed = True
                claimed.append((str(item["id"]), dict(audit)))
            if changed:
                self._save()
        return claimed

    def is_superseded_audit(self, delivery_id: str) -> bool:
        """Indica se já chegou uma entrega mais nova do mesmo PR após `delivery_id`."""
        with self._lock:
            target_idx = None
            target_key = None
            for idx, item in enumerate(self._deliveries):
                if item.get("id") == delivery_id:
                    target_idx = idx
                    target_key = _audit_pr_key(item)
                    break
            if target_idx is None or target_key is None:
                return False
            return any(
                _audit_pr_key(item) == target_key for item in self._deliveries[target_idx + 1 :]
            )

    def reject(self, source: WebhookSource) -> None:
        """Conta uma entrega com assinatura ausente ou errada (só em memória)."""
        with self._lock:
            before = self._rejected.get(source, {"count": 0})
            self._rejected[source] = {"count": before["count"] + 1, "at": _now()}

    def view(self, source: WebhookSource) -> dict[str, Any]:
        """As entregas de uma origem, da mais nova para a mais antiga."""
        with self._lock:
            mine = [
                {k: v for k, v in item.items() if k not in _INTERNAL_FIELDS}
                for item in self._deliveries
                if item["source"] == source
            ]
            return {"deliveries": mine[::-1], "rejected": self._rejected.get(source)}


def _valid_audit(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    base_sha = raw.get("base_sha")
    head_sha = raw.get("head_sha")
    pr_number = raw.get("pr_number")
    if (
        not isinstance(base_sha, str)
        or not base_sha
        or not isinstance(head_sha, str)
        or not head_sha
        or not isinstance(pr_number, int)
        or isinstance(pr_number, bool)
        or pr_number <= 0
    ):
        return None
    repo = raw.get("repo_full_name")
    title = raw.get("title")
    return {
        "base_sha": base_sha,
        "head_sha": head_sha,
        "pr_number": pr_number,
        "repo_full_name": repo if isinstance(repo, str) and repo else None,
        "title": title if isinstance(title, str) else "",
    }


def _audit_pr_key(item: dict[str, Any]) -> tuple[str, int] | None:
    if item.get("source") != "github":
        return None
    audit = _valid_audit(item.get("audit"))
    if audit is None:
        return None
    return ((audit["repo_full_name"] or "").lower(), int(audit["pr_number"]))
