from __future__ import annotations

import os as _os

import json
from datetime import date, timedelta

import httpx

from agentcore import memory, txindex
from agentcore.config import Settings
from agentcore.ledger import Ledger
from agentcore.llm.deepseek import DeepSeekClient, assistant_message
from agentcore.shell import register_shell
from agentcore.toolkit import register_shared
from agentcore import peers
from agentcore.tools import Registry

def _transfer_target(item: dict) -> str:
    text = str(item.get("description", "")).lower()
    if "vault" in text or "ahorro" in text or "traspaso" in text:
        return "Revolut Cuenta de ahorros"
    if "inversión" in text or "inversion" in text or "robo" in text or "digital assets" in text:
        return "Inversiones"
    return "Revolut"


def _safe_date(value) -> date | None:
    """Accept YYYY-MM-DD, DD/MM/YYYY or YYYY-MM-DDTHH:MM... without raising."""
    if not value:
        return None
    text = str(value).strip()[:10]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return date.fromisoformat(text) if fmt == "%Y-%m-%d" else date(*reversed(map(int, text.replace("-", "/").replace(".", "/").split("/"))))
        except (ValueError, TypeError):
            continue
    return None


_MEMORY_DIR = _os.environ.get("MEMORY_DIR", "/data/memory")

TOOL_RULES = """Herramientas y flujo:
- financial_summary(days), list_categories(), log_expense(amount, description, category, date).
- Categorías disponibles: {{categories}}.
- Si recibes texto OCR de una captura, extrae los movimientos y propone registrarlos.
- Responde en español y en texto plano apto para Telegram (sin Markdown decorativo)."""


def system_prompt(categories: list[str] | None = None) -> str:
    from agentcore.persona import load

    rules = TOOL_RULES.replace("{{categories}}", ", ".join(categories or []) or "las de Firefly")
    team = peers.describe_peers("finance")
    base = f"{load('finance')}\n\n{rules}\n\nCompañeros (usa ask_peer):\n{team}"
    from agentcore import facts as _facts

    memory_block = _facts.render_for_prompt()
    return f"{base}\n\n{memory_block}" if memory_block else base

REPORT_PROMPT = """Redacta un informe semanal de finanzas personales en español, en texto plano para Telegram.
No uses Markdown, asteriscos, almohadillas ni viñetas decoradas; usa líneas simples con guiones.
Estructura: total gastado, desglose por categoría con importes, comparación con la semana anterior,
dos observaciones y una recomendación concreta de ahorro. No inventes datos."""

MAX_TOOL_ROUNDS = 10


class FireflyClient:
    def __init__(self, settings: Settings) -> None:
        self.base = settings.firefly_url.rstrip("/")
        self.headers = {
            "Authorization": f"Bearer {settings.firefly_token}",
            "Accept": "application/vnd.api+json",
        }

    def _get(self, path: str, params: dict | None = None) -> dict:
        response = httpx.get(
            f"{self.base}/api/v1{path}", headers=self.headers, params=params, timeout=30
        )
        response.raise_for_status()
        return response.json()

    def _post(self, path: str, payload: dict) -> dict:
        response = httpx.post(
            f"{self.base}/api/v1{path}",
            headers={**self.headers, "Content-Type": "application/json"},
            json=payload,
            timeout=30,
        )
        response.raise_for_status()
        return response.json()

    def asset_accounts(self) -> list[dict]:
        return [
            {"id": a["id"], "name": a["attributes"]["name"]}
            for a in self._get("/accounts", {"type": "asset"})["data"]
        ]

    def categories(self) -> list[str]:
        return sorted(c["attributes"]["name"] for c in self._get("/categories")["data"])

    def transactions(self, start: date, end: date, kind: str = "withdrawal") -> list[dict]:
        page, collected = 1, []
        while True:
            data = self._get(
                "/transactions",
                {
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "type": kind,
                    "limit": 100,
                    "page": page,
                },
            )["data"]
            collected.extend(data)
            if len(data) < 100:
                return collected
            page += 1

    def summary(self, start: date, end: date) -> dict:
        by_category: dict[str, float] = {}
        withdrawals = self.transactions(start, end, "withdrawal")
        for group in withdrawals:
            split = group["attributes"]["transactions"][0]
            category = split.get("category_name") or "Sin categoría"
            by_category[category] = by_category.get(category, 0.0) + float(split["amount"])
        income = sum(
            float(group["attributes"]["transactions"][0]["amount"])
            for group in self.transactions(start, end, "deposit")
        )
        spent = round(sum(by_category.values()), 2)
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "spent": spent,
            "income": round(income, 2),
            "net": round(income - spent, 2),
            "by_category": {k: round(v, 2) for k, v in sorted(by_category.items(), key=lambda x: -x[1])},
            "transactions": len(withdrawals),
        }

    def search_transactions(self, query: str, limit: int = 20) -> list[dict]:
        data = self._get(
            "/search/transactions",
            {"query": query, "limit": limit},
        )["data"]
        out = []
        for group in data:
            split = group["attributes"]["transactions"][0]
            out.append(
                {
                    "id": group["id"],
                    "date": split["date"][:10],
                    "description": split["description"],
                    "amount": float(split["amount"]),
                    "category": split.get("category_name"),
                    "type": split["type"],
                    "account": split.get("source_name") or split.get("destination_name"),
                }
            )
        return out

    def delete_transaction(self, transaction_id: str) -> bool:
        response = httpx.delete(
            f"{self.base}/api/v1/transactions/{transaction_id}",
            headers=self.headers,
            timeout=30,
        )
        return response.status_code in (200, 204)

    def import_file(self, path: str, account: str | None = None) -> dict:
        """Parse a bank export into reviewable movements (expenses, income, transfers, investments)."""
        from agentcore import statements

        return statements.parse_file(path, account)

    def import_movements(self, movements: list[dict], account: str | None = None) -> dict:
        """Write several movements at once. Each item: amount, description, category, date."""
        created, failed = [], []
        skipped = 0
        notes: list[str] = []
        for item in movements[:2000]:
            try:
                if self.already_imported(item) or self.already_imported(external_id=item.get("fingerprint")):
                    skipped += 1
                    continue
                when = _safe_date(item.get("date"))
                kind = str(item.get("kind", "")).lower()
                if kind == "internal":
                    source = account or item.get("account") or "Revolut"
                    target = "Ajustes " + source
                    if target.strip().lower() == source.strip().lower():
                        target = "Ajustes"
                    created.append(
                        self.create_transfer(
                            float(item["amount"]),
                            str(item["description"])[:120],
                            source,
                            target,
                            when,
                            external_id=item.get("fingerprint"),
                        )
                    )
                    continue
                if kind == "transfer":
                    source = account or item.get("account") or "Revolut"
                    target = item.get("counter_account") or item.get("target") or _transfer_target(item)
                    if target.strip().lower() == source.strip().lower():
                        # Firefly rejects a transfer whose accounts match (HTTP 422).
                        # Record it as a plain movement so it is never lost, and
                        # remember it so re-imports skip it.
                        notes.append(f"interna simple: {item.get('description', '')[:50]}")
                        simple = self.create_expense(
                            float(item["amount"]),
                            f"{item['description'][:100]} (interna)",
                            "Transferencia Interna",
                            when,
                            account=source,
                            external_id=item.get("fingerprint"),
                        )
                        created.append(simple)
                        continue
                    created.append(
                        self.create_transfer(
                            float(item["amount"]),
                            str(item["description"])[:120],
                            source,
                            target,
                            when,
                            external_id=item.get("fingerprint"),
                        )
                    )
                    continue
                if kind == "investment":
                    created.append(
                        self.create_transfer(
                            float(item["amount"]),
                            str(item["description"])[:120],
                            account or item.get("account") or "Revolut",
                            "Inversiones",
                            when,
                            external_id=item.get("fingerprint"),
                        )
                    )
                    continue
                if kind == "income":
                    created.append(
                        self.create_income(
                            float(item["amount"]),
                            str(item["description"])[:120],
                            item.get("category") or "Otros",
                            when,
                            account=account,
                            external_id=item.get("fingerprint"),
                        )
                    )
                    continue
                result = self.create_expense(
                    float(item["amount"]),
                    str(item["description"])[:120],
                    item.get("category") or "Otros",
                    when,
                    source_id=item.get("source_id"),
                    account=account,
                    external_id=item.get("fingerprint"),
                )
                created.append(result)
            except Exception as exc:
                failed.append({"item": item, "error": f"{type(exc).__name__}: {exc}"})
        for item in movements[:2000]:
            if item.get("fingerprint"):
                txindex.remember(
                    txindex.movement_hash(
                        item.get("date"),
                        float(item.get("amount") or 0),
                        item.get("balance"),
                        item.get("description", ""),
                        account or item.get("account"),
                    ),
                    account=account or item.get("account"),
                    date=item.get("date"),
                    amount=float(item.get("amount") or 0),
                    description=item.get("description", ""),
                    root=_MEMORY_DIR,
                )
        return {
            "created": len(created),
            "skipped_duplicates": skipped,
            "notes": notes[:10],
            "failed": failed[:10],
            "ids": [c["id"] for c in created][:50],
        }

    def resolve_account(self, name: str | None) -> str | None:
        if not name:
            return None
        lowered = name.lower()
        for account in self.asset_accounts():
            if lowered in account["name"].lower():
                return account["id"]
        return None

    def already_imported(self, movement: dict | None = None, external_id: str | None = None) -> bool:
        """True when this movement is already in the local import index."""
        from agentcore import txindex

        if movement:
            tx_hash = txindex.movement_hash(
                movement.get("date"),
                float(movement.get("amount") or 0),
                movement.get("balance"),
                movement.get("description", ""),
                movement.get("account"),
            )
            if txindex.already_imported(tx_hash, _MEMORY_DIR):
                return True
        if not external_id:
            return False
        try:
            response = httpx.get(
                f"{self.base}/api/v1/search/transactions",
                headers=self.headers,
                params={"query": f'external_id_is:"{external_id}"', "limit": 1},
                timeout=20,
            )
            if response.status_code != 200:
                return False
            payload = response.json()
            # Firefly's search endpoint ignores `limit`; trust the exact meta count.
            meta = payload.get("meta", {}).get("pagination", {}).get("total")
            if isinstance(meta, int):
                return meta > 0
            return bool(payload.get("data"))
        except Exception:
            return False

    def ensure_account(self, name: str) -> str:
        """Return the account id for `name`, creating it if it does not exist yet."""
        existing = self.resolve_account(name)
        if existing:
            return existing
        payload = {
            "name": name,
            "type": "asset",
            "account_role": "defaultAsset",
            "currency_code": "EUR",
            "opening_balance": "0",
            "opening_balance_date": date.today().isoformat(),
        }
        created = self._post("/accounts", payload)
        return created["data"]["id"]

    def create_transfer(
        self,
        amount: float,
        description: str,
        source: str,
        destination: str,
        when: date | None = None,
        external_id: str | None = None,
    ) -> dict:
        payload = {
            "transactions": [
                {
                    "type": "transfer",
                    "date": (when or date.today()).isoformat(),
                    "amount": f"{amount:.2f}",
                    "description": description[:160],
                    "source_id": str(self.ensure_account(source)),
                    "destination_id": str(self.ensure_account(destination)),
                    "external_id": external_id,
                }
            ]
        }
        result = self._post("/transactions", payload)
        group = result["data"]["attributes"]["transactions"][0]
        return {"id": result["data"]["id"], "type": "transfer", "amount": group["amount"]}

    def create_income(
        self,
        amount: float,
        description: str,
        category: str,
        when: date | None = None,
        destination_id: str | None = None,
        account: str | None = None,
        external_id: str | None = None,
    ) -> dict:
        if amount <= 0:
            raise ValueError("el importe debe ser positivo")
        destination = destination_id or self.resolve_account(account) or self.asset_accounts()[0]["id"]
        payload = {
            "transactions": [
                {
                    "type": "deposit",
                    "date": (when or date.today()).isoformat(),
                    "amount": f"{amount:.2f}",
                    "description": description,
                    "category_name": category,
                    "source_name": "Ingresos",
                    "destination_id": str(destination),
                }
            ]
        }
        result = self._post("/transactions", payload)
        group = result["data"]["attributes"]["transactions"][0]
        return {"id": result["data"]["id"], "amount": group["amount"], "type": "deposit"}

    def create_expense(
        self,
        amount: float,
        description: str,
        category: str,
        when: date | None = None,
        source_id: str | None = None,
        account: str | None = None,
        external_id: str | None = None,
    ) -> dict:
        if amount <= 0:
            raise ValueError("el importe debe ser positivo")
        source = source_id or self.resolve_account(account) or self.asset_accounts()[0]["id"]
        payload = {
            "transactions": [
                {
                    "type": "withdrawal",
                    "date": (when or date.today()).isoformat(),
                    "amount": f"{amount:.2f}",
                    "description": description,
                    "category_name": category,
                    "source_id": str(source),
                    "destination_name": "Gastos",
                    "external_id": external_id,
                }
            ]
        }
        result = self._post("/transactions", payload)
        group = result["data"]["attributes"]["transactions"][0]
        return {"id": result["data"]["id"], "amount": group["amount"], "description": group["description"]}


class FinanceAgent:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.firefly = FireflyClient(settings)
        self.client = DeepSeekClient(settings, Ledger(f"{settings.data_dir}/ledger.jsonl"))
        self.tools = Registry()
        self.history: dict[int, list[dict]] = {}
        self._register_tools()
        register_shared(self.tools)
        register_shell(self.tools)
        self.tools.add(
            "ask_peer",
            "Pregunta a otro agente del equipo cuando el tema es suyo. Devuelve su respuesta.",
            {
                "type": "object",
                "properties": {
                    "peer": {"type": "string", "enum": ["secretary", "finance", "sysadmin"]},
                    "message": {"type": "string"},
                },
                "required": ["peer", "message"],
            },
            lambda peer, message: peers.ask(peer, message),
        )

    def _register_tools(self) -> None:
        self.tools.add(
            "financial_summary",
            "Resumen de ingresos, gastos por categoría y balance neto en los últimos N días.",
            {
                "type": "object",
                "properties": {"days": {"type": "integer", "minimum": 1, "maximum": 365}},
                "required": ["days"],
            },
            self._summary,
        )
        self.tools.add(
            "list_categories",
            "Lista las categorías disponibles en Firefly III.",
            {"type": "object", "properties": {}},
            self.firefly.categories,
        )
        self.tools.add(
            "chart_categories",
            "Genera un gráfico de barras del gasto por categoría en los últimos N días.",
            {"type": "object", "properties": {"days": {"type": "integer"}}},
            self._chart_categories,
        )
        self.tools.add(
            "chart_weekly",
            "Genera un gráfico de evolución del gasto semanal.",
            {"type": "object", "properties": {"weeks": {"type": "integer"}}},
            self._chart_weekly,
        )
        self.tools.add(
            "account_balances",
            "Saldos actuales de todas las cuentas y patrimonio neto total.",
            {"type": "object", "properties": {}},
            lambda: [
                {
                    "account": a["attributes"]["name"],
                    "balance": a["attributes"].get("current_balance"),
                    "currency": a["attributes"].get("currency_code"),
                }
                for a in self.firefly._get("/accounts", {"type": "asset"})["data"]
            ],
        )
        self.tools.add(
            "import_statement",
            "Lee un CSV, PDF o TXT de extracto bancario y devuelve los movimientos detectados con fecha, importe y tipo (gasto/ingreso) para revisarlos.",
            {
                "type": "object",
                "properties": {"path": {"type": "string"}, "account": {"type": "string"}},
                "required": ["path"],
            },
            self.firefly.import_file,
        )
        self.tools.add(
            "import_movements",
            "Registra en Firefly una lista de movimientos revisados. Cada uno: amount, description, category, date (YYYY-MM-DD). Indica account si el usuario la nombró.",
            {
                "type": "object",
                "properties": {
                    "movements": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "amount": {"type": "number"},
                                "description": {"type": "string"},
                                "category": {"type": "string"},
                                "date": {"type": "string"},
                            },
                            "required": ["amount", "description"],
                        },
                    },
                    "account": {"type": "string"},
                },
                "required": ["movements"],
            },
            self.firefly.import_movements,
        )
        self.tools.add(
            "log_transfer",
            "Registra una transferencia entre dos cuentas propias (Revolut, Santander, ahorro, Inversiones).",
            {
                "type": "object",
                "properties": {
                    "amount": {"type": "number"},
                    "description": {"type": "string"},
                    "source": {"type": "string"},
                    "destination": {"type": "string"},
                    "date": {"type": "string"},
                },
                "required": ["amount", "description", "source", "destination"],
            },
            lambda amount, description, source, destination, date=None: self.firefly.create_transfer(
                float(amount), description, source, destination, _safe_date(date)
            ),
        )
        self.tools.add(
            "log_income",
            "Registra un ingreso (nómina, transferencia recibida) en Firefly.",
            {
                "type": "object",
                "properties": {
                    "amount": {"type": "number"},
                    "description": {"type": "string"},
                    "category": {"type": "string"},
                    "date": {"type": "string"},
                    "account": {"type": "string"},
                },
                "required": ["amount", "description"],
            },
            lambda amount, description, category="Otros", date=None, account=None: self.firefly.create_income(
                float(amount), description, category, _safe_date(date), account=account
            ),
        )
        self.tools.add(
            "search_transactions",
            "Busca movimientos en Firefly por texto, para comprobar duplicados antes de importar.",
            {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
            self.firefly.search_transactions,
        )
        self.tools.add(
            "log_expense",
            "Registra un gasto en Firefly III. Importe en euros, concepto y categoría existente.",
            {
                "type": "object",
                "properties": {
                    "amount": {"type": "number"},
                    "description": {"type": "string"},
                    "category": {"type": "string"},
                    "date": {"type": "string", "description": "YYYY-MM-DD; omitir para hoy"},
                },
                "required": ["amount", "description", "category"],
            },
            self._log_expense,
        )

    def _category_cache(self) -> list[str]:
        if not hasattr(self, "_categories"):
            try:
                self._categories = self.firefly.categories()
            except Exception:
                self._categories = []
        return self._categories

    def _chart_categories(self, days: int = 7) -> dict:
        from agentcore import charts

        data = self._summary(days)
        values = list(data["by_category"].values())
        if not values:
            return {"error": "sin gastos en el periodo"}
        path = charts.bar_chart(
            list(data["by_category"].keys()),
            values,
            title=f"Gasto por categoría ({days} días)",
            ylabel="EUR",
        )
        return {"file": path, "total": data["spent"], "categories": len(values)}

    def _chart_weekly(self, weeks: int = 4) -> dict:
        from datetime import timedelta

        from agentcore import charts

        today = date.today()
        labels, totals = [], []
        for index in range(weeks, 0, -1):
            end = today - timedelta(days=7 * (index - 1))
            start = end - timedelta(days=6)
            summary = self.firefly.summary(start, end)
            labels.append(end.strftime("%d/%m"))
            totals.append(summary["spent"])
        path = charts.line_chart(labels, {"gasto semanal": totals}, title=f"Últimas {weeks} semanas")
        return {"file": path, "weeks": totals}

    def _summary(self, days: int) -> dict:
        end = date.today()
        start = end - timedelta(days=days - 1)
        return self.firefly.summary(start, end)

    def _log_expense(self, amount: float, description: str, category: str, date: str | None = None) -> dict:
        allowed = self.firefly.categories()
        match = next((c for c in allowed if c.lower() == category.lower()), None)
        if match is None:
            return {"error": f"categoría no válida; usa una de: {', '.join(allowed)}"}
        when = date.fromisoformat(date) if date else None
        return self.firefly.create_expense(float(amount), description, match, when)

    def reset(self, user_id: int) -> None:
        self.history.pop(user_id, None)
        memory.reset("finance", user_id, self.settings.data_dir + "/memory")

    def chat(self, user_id: int, text: str, *, deep: bool = False) -> str:
        history = memory.load("finance", user_id, self.settings.data_dir + "/memory")
        self.history[user_id] = history
        messages = [
            {"role": "system", "content": system_prompt(self._category_cache())},
            *history,
            {"role": "user", "content": text},
        ]
        turn = self.client.complete(
            messages,
            tools=self.tools.specs(),
            model=self.settings.model_main,
            thinking=False,
        )
        rounds = 0
        while turn.tool_calls and rounds < MAX_TOOL_ROUNDS:
            messages.append(assistant_message(turn, with_tools=True))
            for call in turn.tool_calls:
                output = self.tools.call(call.name, call.arguments)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": output})
            turn = self.client.complete(
                messages,
                tools=self.tools.specs(),
                model=self.settings.model_main,
                thinking=False,
            )
            rounds += 1

        answer = turn.content.strip() or "(sin respuesta)"
        memory.save_exchange("finance", user_id, text, answer, root=self.settings.data_dir + "/memory")
        return answer

    def weekly_report(self) -> str:
        today = date.today()
        current = self.firefly.summary(today - timedelta(days=6), today)
        previous = self.firefly.summary(today - timedelta(days=13), today - timedelta(days=7))
        turn = self.client.complete(
            [
                {"role": "system", "content": REPORT_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(
                        {"semana_actual": current, "semana_anterior": previous},
                        ensure_ascii=False,
                    ),
                },
            ],
            model=self.settings.model_main,
            thinking=False,
            max_tokens=1200,
        )
        return turn.content.strip()
