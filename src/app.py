"""FastAPI entry point implementing the ticket-triage contract."""
from __future__ import annotations

from fastapi import FastAPI, HTTPException

from .config import Config
from .schema import Decision, Ticket
from .service import Service

config = Config.load()
service = Service(config)

app = FastAPI(title="Larkfield Home Email Triage", version="1.0.0")


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/tickets")
def create_ticket(ticket: Ticket) -> dict:
    return service.handle_ticket(ticket.model_dump(by_alias=True))


@app.get("/runs/{run_id}")
def get_run(run_id: str) -> dict:
    run = service.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return run


@app.post("/runs/{run_id}/decision")
def decide(run_id: str, decision: Decision) -> dict:
    run = service.decide(run_id, decision.decision, decision.approver)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return run


@app.get("/ledger")
def get_ledger() -> list:
    return service.ledger()
